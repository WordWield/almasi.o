# ==============================================================================
# MEMORY SERVICE
# ==============================================================================
# Record changed owner IDs during writes; confirm after LMDB commits.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: One LMDB environment and thread-local nested transaction batches.
# Delegates: Committed change delivery to ObjectChangeQueue.
# ==============================================================================

import os
from threading import local

import lmdb
import msgpack

from almasi import o
UNDEFINED = o.Undefined


class MemoryBatch:



	# Create batch with lazily tracked rollback caches.
	# ----------------------------------------------------------------------
	def __init__(self, memory, write=True):
		self.memory     = memory
		self.write      = write
		self.ctx        = None
		self.tx         = None
		self.depth      = 0
		self.ids        = None
		self.failed     = False
		self.zones      = None
		self.identities = None

	# Join an existing transaction or open a new outer transaction.
	# ----------------------------------------------------------------------
	def __enter__(self):
		if self.tx is None:
			self.ctx        = self.memory.env.begin(write=self.write)
			self.tx         = self.ctx.__enter__()
			self.ids        = [] if self.write else None
			self.failed     = False
			self.zones      = None
			self.identities = None

		self.depth += 1
		return self

	# Commit once, or roll back every change after any nested failure.
	# Clear cached zone values whenever LMDB does not commit.
	# ----------------------------------------------------------------------
	def __exit__(self, exc_type, exc, tb):
		self.depth -= 1

		if exc_type is not None:
			self.failed = True

		if self.ctx is not None and self.depth == 0:
			memory    = self.memory
			aborted   = self.failed
			committed = False
			ids       = self.ids

			try:
				if aborted:
					self.ctx.__exit__(RuntimeError, RuntimeError('Transaction aborted'), None)
				else:
					self.ctx.__exit__(exc_type, exc, tb)
					committed = exc_type is None
			finally:
				zones      = self.zones
				identities = self.identities

				transactions = memory._transactions.__dict__

				if self.write:
					transactions['write'] = None
				else:
					transactions['read'] = None

				self.ids        = None
				self.failed     = False
				self.zones      = None
				self.identities = None
				self.tx         = None
				self.ctx        = None

				if not committed and self.write:
					if zones is not None:
						for zone in zones:
							zone.cache.clear()

						if ids is not None:
							ids = set(ids)
							ids.update(zone.owner_id for zone in zones if zone.owner_id is not None)

					if ids is None or ids or identities:
						o.services.Cache.restore(ids, identities)


			if committed and self.write and (ids is None or ids):
				try:
					memory.submit_changes(ids, is_local=True)
				except Exception as error:
					raise RuntimeError('LMDB committed; ObjectChangeQueue submission failed') from error

			if aborted and exc_type is None:
				raise RuntimeError('Transaction aborted after an earlier failure')

		return False

	# Track a zone only when another scope owns the open write transaction.
	# ----------------------------------------------------------------------
	def _track_zone(self, zone):
		if self.zones is None:
			self.zones = set()

		self.zones.add(zone)

	# Delegation
	# ----------------------------------------------------------------------
	def __getattr__(self, name):
		return getattr(self.memory, name)


	# Send every affected ID; each write operation owns its notification.
	# ----------------------------------------------------------------------
	def _notify(self, owner_id):
		if owner_id is None:
			self.ids = None
		elif type(owner_id) is int:
			if self.ids is not None:
				self.ids.append(owner_id)
		elif self.ids is not None:
			self.ids.extend(owner_id)

	# Store a value, aborting the transaction when a write or notification fails.
	# ----------------------------------------------------------------------
	def set(self, key, value, owner_id):
		try:
			memory = self.memory
			self.tx.put(memory._key(key), memory.to_bytes(value))

			self._notify(owner_id)
		except Exception:
			self.failed = True
			raise

	# Remove an existing key and report its changed owner.
	# ----------------------------------------------------------------------
	def unset(self, key, owner_id):
		try:
			deleted = self.tx.delete(self.memory._key(key))

			if deleted:
				self._notify(owner_id)
		except Exception:
			self.failed = True
			raise

	# Notify all known owners before deleting their stored prefix.
	# ----------------------------------------------------------------------
	def unset_all(self, key_prefix, owner_id):
		try:
			prefix = self.memory._key(key_prefix)
			cursor = self.tx.cursor()
			ok     = cursor.set_range(prefix)

			if ok and cursor.key().startswith(prefix):
				self._notify(owner_id)

			while ok:
				key = cursor.key()

				if not key.startswith(prefix):
					break

				cursor.delete()
				ok = cursor.set_range(prefix)
		except Exception:
			self.failed = True
			raise

	# Resolve stored value
	# ----------------------------------------------------------------------
	def get(self, key, default=UNDEFINED):
		memory = self.memory
		value  = default
		data   = self.tx.get(memory._key(key))

		if data is not None:
			value = memory.from_bytes(data)

		return value

	# Check whether key exists
	# ----------------------------------------------------------------------
	def has(self, key):
		key_bytes = self.memory._key(key)
		result    = False

		with self.tx.cursor() as cur:
			result = cur.set_key(key_bytes)

		return result

	# Iterate stored keys by prefix.
	# ----------------------------------------------------------------------
	def _pairs(self, prefix=''):
		key      = self.memory._key(prefix)
		cursor   = self.tx.cursor()
		has_item = cursor.set_range(key) if key else cursor.first()

		while has_item:
			key_bytes = cursor.key()

			if not key_bytes.startswith(key):
				break

			yield key_bytes.decode('utf-8'), cursor.value()
			has_item = cursor.next()

	# Iterate stored items by prefix
	# ----------------------------------------------------------------------
	def items(self, prefix=''):
		decode = self.memory.from_bytes
		for key, value_bytes in self._pairs(prefix):
			yield key, decode(value_bytes)

	# Iterate stored keys by prefix
	# ----------------------------------------------------------------------
	def keys(self, prefix=''):
		for key, value in self._pairs(prefix):
			yield key


class Zone:

	# Constructor
	# ----------------------------------------------------------------------
	def __init__(self, prefix):
		self.prefix   = prefix
		self.cache    = {}
		self.memory   = o.services.Memory
		self.owner_id = None

		if prefix.startswith('o.T.') and prefix.endswith('.'):
			proto = prefix[:-1]

			if proto.endswith('._'):
				proto = proto[:-2]

			self.owner_id = o.String.hash(proto, 15)

	# Get memory key
	# ----------------------------------------------------------------------
	def _key(self, key):
		return f'{self.prefix}{key}'

	# Get value
	# ----------------------------------------------------------------------
	def get(self, key, default=UNDEFINED):
		if key not in self.cache:
			self.cache[key] = self.memory.get(self._key(key), UNDEFINED)

		value = self.cache[key]

		if value is UNDEFINED:
			value = default

		return value

	# Check value
	# ----------------------------------------------------------------------
	def has(self, key):
		if key not in self.cache:
			self.cache[key] = self.memory.get(self._key(key), UNDEFINED)

		return self.cache[key] is not UNDEFINED



	# Store a zone value, preserving its cache through commit confirmation.
	# ----------------------------------------------------------------------
	def set(self, key, value=None, owner_id=None):
		try:
			with self.memory.write() as batch:
				if batch.depth > 1:
					batch._track_zone(self)

				batch.set(self._key(key), value, self.owner_id if owner_id is None else owner_id)
				self.cache[key] = value
		except Exception:
			self.cache.pop(key, None)
			raise

	# Remove a zone key; failed writes cannot leave a stale cached value.
	# ----------------------------------------------------------------------
	def unset(self, key, owner_id=None):
		try:
			with self.memory.write() as batch:
				if batch.depth > 1:
					batch._track_zone(self)

				batch.unset(self._key(key), self.owner_id if owner_id is None else owner_id)
				self.cache[key] = UNDEFINED
		except Exception:
			self.cache.pop(key, None)
			raise

	# Clear a zone prefix and discard cached reads of its former contents.
	# ----------------------------------------------------------------------
	def clear(self, owner_id=None):
		try:
			with self.memory.write() as batch:
				if batch.depth > 1:
					batch._track_zone(self)

				batch.unset_all(self.prefix, self.owner_id if owner_id is None else owner_id)
		finally:
			self.cache.clear()

	# Iterate zone items
	# ----------------------------------------------------------------------
	def items(self, prefix=''):
		offset = len(self.prefix)

		for key, value in self.memory.items(self._key(prefix)):
			key = key[offset:]
			self.cache[key] = value

			yield key, value

	# Iterate zone keys
	# ----------------------------------------------------------------------
	def keys(self, prefix=''):
		offset = len(self.prefix)

		for key in self.memory.keys(self._key(prefix)):
			yield key[offset:]


class Memory(o.Singleton):

	# ======================================================================
	# CLASS PUBLIC METHODS
	# ======================================================================

	# Encode value into LMDB bytes
	# ----------------------------------------------------------------------
	@classmethod
	def to_bytes(cls, value):
		return msgpack.packb(value, use_bin_type=True)

	# Decode LMDB bytes into value
	# ----------------------------------------------------------------------
	@classmethod
	def from_bytes(cls, data):
		return msgpack.unpackb(data, raw=False, strict_map_key=False)

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Encode key
	# ----------------------------------------------------------------------
	def _key(self, key):
		return str(key).encode('utf-8')

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Open LMDB with the durability policy supplied by o.start().
	# sync=False skips the commit-time disk flush; crashes may lose data.
	# Use sync=True if committed data must survive an OS crash or power loss.
	# ----------------------------------------------------------------------
	def initialize(self, sync: bool = False):
		path = os.path.realpath(os.path.join(o.__path__, o.DATA_DIR))

		os.makedirs(os.path.dirname(path), exist_ok=True)

		self.path = path
		self.size = o.MEMORY_SIZE
		self.env  = lmdb.open(
			path,
			create   = True,
			lock     = True,
			map_size = self.size,
			max_dbs  = 1,
			subdir   = True,
			sync     = sync,
		)

		self._transactions  = local()
		self.root_id        = o.String.hash('o.T', 15)
		self.submit_changes = o.services.ObjectChangeQueue.submit

	# Reuse the read batch of this thread or create its next transaction.
	# ----------------------------------------------------------------------
	def read(
		self
	):
		transactions = self._transactions.__dict__
		batch        = transactions.get('read')

		if batch is None:
			batch                = MemoryBatch(self, False)
			transactions['read'] = batch

		return batch
	
	# Reuse only this thread's write batch; LMDB serializes independent writers.
	# ----------------------------------------------------------------------
	def write(
		self
	):
		transactions = self._transactions.__dict__
		batch        = transactions.get('write')

		if batch is None:
			batch                 = MemoryBatch(self, True)
			transactions['write'] = batch

		return batch

	# Preserve the first identity affected by registration in an open write.
	# ----------------------------------------------------------------------
	def track_identity(self, entity):
		batch = self._transactions.__dict__.get('write')

		if batch is not None and batch.tx is not None:
			if batch.identities is None:
				batch.identities = {}

			batch.identities.setdefault(entity.id, entity)

	# Get memory zone
	# ----------------------------------------------------------------------
	def zone(self, prefix):
		return Zone(prefix)

	# Store a value with its affected ID or iterable of IDs.
	# None requests full invalidation for unknown owners.
	# ----------------------------------------------------------------------
	def set(self, key, value, owner_id):
		with self.write() as batch:
			batch.set(key, value, owner_id)

	# Remove a key and notify its affected owners when present.
	# ----------------------------------------------------------------------
	def unset(self, key, owner_id):
		with self.write() as batch:
			batch.unset(key, owner_id)

	# Delete a prefix; report every affected owner or None.
	# ----------------------------------------------------------------------
	def unset_all(self, key_prefix, owner_id):
		with self.write() as batch:
			batch.unset_all(key_prefix, owner_id)


	# Resolve the current transaction's value, including pending writes.
	# ----------------------------------------------------------------------
	def get(self, key, default=UNDEFINED):
		batch = self._transactions.__dict__.get('write')

		if batch is not None and batch.tx is not None:
			value = batch.get(key, default)
		else:
			with self.read() as batch:
				value = batch.get(key, default)

		return value

	# Check existence against pending writes before committed storage.
	# ----------------------------------------------------------------------
	def has(self, key):
		batch = self._transactions.__dict__.get('write')

		if batch is not None and batch.tx is not None:
			result = batch.has(key)
		else:
			with self.read() as batch:
				result = batch.has(key)

		return result

	# Iterate stored items with read-your-writes consistency.
	# ----------------------------------------------------------------------
	def items(self, prefix=''):
		batch = self._transactions.__dict__.get('write')

		if batch is not None and batch.tx is not None:
			yield from batch.items(prefix)
		else:
			with self.read() as batch:
				yield from batch.items(prefix)

	# Iterate stored keys with read-your-writes consistency.
	# ----------------------------------------------------------------------
	def keys(self, prefix=''):
		batch = self._transactions.__dict__.get('write')

		if batch is not None and batch.tx is not None:
			yield from batch.keys(prefix)
		else:
			with self.read() as batch:
				yield from batch.keys(prefix)

