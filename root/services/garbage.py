# ==============================================================================
# GARBAGE SERVICE
# ==============================================================================
# PURPOSE:
# Reclaim persistent instances beyond the reach of all runtime owners.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Runtime retention, persistent reachability and reclamation.
# Delegates: Canonical wrappers to Cache and transactional storage to Memory.
# ==============================================================================

import fcntl
import importlib.util
import os
import re
import shlex
import subprocess
import sysconfig
import tempfile

from uuid import uuid4
from weakref import WeakValueDictionary

from almasi import o


class Garbage(o.Singleton):

	_RETAINED_PREFIX = 'garbage/retained/'  # Shared identity obligations.
	_ROOT_PROTO      = 'o.T.V._0'           # Persistent root identity.

	_session   = None  # Namespace of the current runtime's obligations.
	_snapshots = None  # Weak observations of native ID snapshots.
	_lifetime  = None  # Store membership retained until process termination.
	_evict     = None  # Native atomic cache-exclusive release.
	_sweep     = None  # Writer whose root observation must remain valid.

	class _SnapshotList(list):
		__slots__ = ('__weakref__',)  # Observe actual snapshot lifetime.

	class _SnapshotDict(dict):
		__slots__ = ('__weakref__',)  # Observe actual snapshot lifetime.

	# Join storage before materializing any persistent instance.
	# ----------------------------------------------------------------------
	def initialize(self):
		path            = o.services.Memory.path
		self._session   = self._RETAINED_PREFIX + uuid4().hex + '/'
		self._snapshots = WeakValueDictionary()
		admission       = os.open(path, os.O_RDONLY)

		try:
			fcntl.flock(admission, fcntl.LOCK_EX)
			self._lifetime = open(os.path.join(path, 'data.mdb'), 'rb')

			try:
				fcntl.flock(self._lifetime, fcntl.LOCK_EX | fcntl.LOCK_NB)
			except BlockingIOError:
				fcntl.flock(self._lifetime, fcntl.LOCK_SH)
			else:
				try:
					with o.services.Memory.write() as memory:
						memory.unset_all('garbage/', ())
						self.collect()
				finally:
					fcntl.flock(self._lifetime, fcntl.LOCK_SH)
		finally:
			os.close(admission)

	# Observe identity ownership without realizing any snapshot member.
	# ----------------------------------------------------------------------
	@staticmethod
	def _get_ids(owner):
		if isinstance(owner, o.T):
			ids = (owner.id,)
		elif isinstance(owner, dict):
			ids = owner.keys() | set(owner.values())
		else:
			ids = owner

		return ids

	# Publish each identity at most once per runtime, before exposing its owner.
	# ----------------------------------------------------------------------
	def retain(self, owner):
		if isinstance(owner, list):
			result = self._SnapshotList(owner)
		elif isinstance(owner, dict):
			result = self._SnapshotDict(owner)
		else:
			result = owner

		ids = self._get_ids(result)

		if ids:
			with o.services.Memory.write() as memory:
				is_instance = isinstance(result, o.T)
				late        = self._sweep is memory

				for identifier in ids:
					proto = result.__proto__ if is_instance else memory.get(f'ids/{identifier}', None)

					if proto is not None and memory.has(proto):
						key = f'{self._session}{identifier}'

						if late:
							memory.failed = True
							key += '/' + uuid4().hex

						if not memory.has(key):
							memory.set(key, [identifier], ())
					elif not isinstance(result, set):
						raise LookupError(f'Missing retained identity: {identifier}')

				if not is_instance:
					self._snapshots[id(result)] = result

		return result

	# Read stored instance identities without materializing wrappers.
	# ----------------------------------------------------------------------
	@staticmethod
	def _get_records(memory):
		return {
			int(key.rsplit('/', 1)[1]): proto
			for key, proto in memory.items('ids/')
			if re.fullmatch(r'_[0-9]+', proto.rsplit('.', 1)[-1])
		}

	# Reclaim exactly the graph outside the union of existing owners.
	# ----------------------------------------------------------------------
	def collect(self):
		with o.services.Memory.write() as memory:
			records  = self._get_records(memory)
			entities = o.services.Cache.entities
			cached   = records.keys() & entities.keys()

			if cached:
				o.services.Cache.invalidate(cached)
				evict = self._get_eviction()

				for identifier in cached:
					evict(entities, identifier, records[identifier])

			self._sweep = memory

			try:
				records = self._get_records(memory)
				roots   = records.keys() & entities.keys()

				for snapshot in tuple(self._snapshots.values()):
					roots.update(self._get_ids(snapshot))

				roots.intersection_update(records)
				pending = list(roots)
				root_id = o.services.Id.hash(self._ROOT_PROTO)

				for key, ids in list(memory.items(self._RETAINED_PREFIX)):
					identifier = ids[0]

					if key.startswith(self._session) and identifier not in roots:
						memory.unset(key, ())
					elif identifier in records:
						pending.append(identifier)

				if memory.has(self._ROOT_PROTO):
					pending.append(root_id)
				elif records:
					raise LookupError('Cannot collect without a persistent root')

				marked = set()

				while pending:
					identifier = pending.pop()

					if identifier not in marked:
						proto = records[identifier]

						if memory.has(proto):
							marked.add(identifier)
							pending.extend(self._get_edges(memory, proto))
							parent = memory.get(f'tree/parents/{identifier}', None)

							if parent is not None:
								pending.append(parent)
						else:
							raise LookupError(f'Live identity has no record: {identifier}')

				removed = records.keys() - marked

				for identifier in removed:
					proto    = records[identifier]
					class_id = o.services.Id.hash(proto.rsplit('.', 1)[0])
					memory.unset(proto, (identifier, class_id))
					memory.unset_all(f'{proto}.', identifier)
					o.services.Id.unset(identifier)
					memory.unset(f'tree/parents/{identifier}', identifier)
					memory.unset(f'{self._ROOT_PROTO}.__auth__/{identifier}', (root_id, identifier))
			finally:
				self._sweep = None

		return removed

	# Decode durable holding edges without realizing entities.
	# ----------------------------------------------------------------------
	@staticmethod
	def _get_edges(memory, proto):
		prefix = f'{proto}.'

		for key, value in memory.items(prefix):
			name = key[len(prefix):]

			if name == '__items__':
				if isinstance(value, bytes):
					if len(value) % 8 == 0:
						for offset in range(0, len(value), 8):
							yield int.from_bytes(value[offset:offset + 8], 'little')
					else:
						raise ValueError(f'Invalid collection storage: {proto}')
				elif isinstance(value, dict):
					yield from value.keys()
					yield from value.values()
				elif isinstance(value, list):
					yield from value
				else:
					raise TypeError(f'Unknown collection representation: {proto}')
			elif not name.startswith('_') and '.' not in name:
				if type(value) is int:
					yield value
				else:
					raise TypeError(f'Invalid holding edge: {key}')

	# Compile and load the native atomic release on first use.
	# ----------------------------------------------------------------------
	def _get_eviction(self):
		if self._evict is None:
			compiler = shlex.split(sysconfig.get_config_var('LDSHARED'))
			include  = sysconfig.get_path('include')
			suffix   = sysconfig.get_config_var('EXT_SUFFIX')
			source   = os.path.join(o.__path__, 'services', 'native_eviction.c')

			with tempfile.TemporaryDirectory(prefix='o_native_eviction_') as directory:
				path = os.path.join(directory, 'native_eviction' + suffix)
				subprocess.run(
					compiler + ['-I' + include, source, '-o', path],
					capture_output = True,
					text           = True,
					check          = True,
					timeout        = 60,
				)
				spec   = importlib.util.spec_from_file_location('native_eviction', path)
				module = importlib.util.module_from_spec(spec)
				spec.loader.exec_module(module)
				self._evict = module.evict

		return self._evict
