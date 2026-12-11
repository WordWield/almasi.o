# ==============================================================================
# GARBAGE SERVICE
# ==============================================================================
# PURPOSE:
# Reclaim persistent instances outside the closure of the ontology's roots.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Persistent reachability and atomic removal of unreachable records.
# Delegates: Storage and commit notification to Memory; identity to Id.
# Requires: An exclusive maintenance interval established by the caller.
# ==============================================================================

import re
from uuid import uuid4
from weakref import WeakValueDictionary

from almasi import o

ROOT_PROTO = 'o.T.V._0'


class Garbage(o.Singleton):

	_RETAINED_PREFIX = 'garbage/retained/'  # Durable identity obligations of native snapshots.
	_COUNT_PREFIX    = 'garbage/counts/'    # Materialized instance memberships in all runtimes.

	_session   = None  # Unique namespace for this runtime's retained records.
	_snapshots = None  # Weak ownership of the actual native ID containers.

	class _SnapshotList(list):
		__slots__ = ('__weakref__',)  # Observe native list lifetime without realizing its values.

	class _SnapshotDict(dict):
		__slots__ = ('__weakref__',)  # Observe native dict lifetime without realizing its values.

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Discover all persistent holding edges without materializing wrappers.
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

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Protect the actual native snapshot before any consumer can observe its IDs.
	# ----------------------------------------------------------------------
	def retain(
		self,
		snapshot  # Immutable-by-ownership list, dict or set of persistent IDs.
	):
		if isinstance(snapshot, list):
			result = self._SnapshotList(snapshot)
			ids    = set(result)
		elif isinstance(snapshot, dict):
			result = self._SnapshotDict(snapshot)
			ids    = set(result) | set(result.values())
		elif isinstance(snapshot, set):
			result = snapshot
			ids    = snapshot
		else:
			raise TypeError('Expected a native ID snapshot')

		if ids:
			with o.services.Memory.write() as memory:
				if self._session is None:
					self._session   = self._RETAINED_PREFIX + uuid4().hex + '/'
					self._snapshots = WeakValueDictionary()

				retained = []

				for identifier in ids:
					proto = memory.get(f'ids/{identifier}', None)

					if proto is not None and memory.has(proto):
						retained.append(identifier)
					elif not isinstance(result, set):
						raise LookupError(f'Snapshot identity is missing: {identifier}')

				if retained:
					key = self._session + uuid4().hex
					memory.set(key, retained, ())
					self._snapshots[key] = result

		return result

	# Reclaim unreachable instances only within a caller-owned maintenance interval.
	# Startup supplies no runtime roots; live maintenance must supply all roots.
	# ----------------------------------------------------------------------
	def collect(
		self,
		roots: set[int]  # Complete conservative union of live instance IDs.
	) -> set[int]:
		with o.services.Memory.write() as memory:
			records = {
				int(key.rsplit('/', 1)[1]): proto
				for key, proto in memory.items('ids/')
				if re.fullmatch(r'_[0-9]+', proto.rsplit('.', 1)[-1])
			}
			root_id = o.services.Id.hash(ROOT_PROTO)
			pending = list(roots)
			marked  = set()

			for key, count in memory.items(self._COUNT_PREFIX):
				identifier = int(key[len(self._COUNT_PREFIX):])

				if count > 0 and identifier in records:
					pending.append(identifier)

			# Retire only dead local snapshots; foreign obligations remain conservative.
			# --------------------------------------------------------------
			for key, ids in list(memory.items(self._RETAINED_PREFIX)):
				if self._session is not None and key.startswith(self._session) and key not in self._snapshots:
					memory.unset(key, ())
				else:
					pending.extend(identifier for identifier in ids if identifier in records)

			if memory.has(ROOT_PROTO):
				pending.append(root_id)
			elif records:
				raise LookupError('Cannot collect an ontology without its persistent root')

			while pending:
				identifier = pending.pop()

				if identifier not in marked:
					if identifier in records and memory.has(records[identifier]):
						marked.add(identifier)
						pending.extend(self._get_edges(memory, records[identifier]))

						if o.TREE_MODE:
							parent_id = memory.get(f'tree/parents/{identifier}', None)

							if parent_id is not None:
								pending.append(parent_id)
					else:
						raise LookupError(f'Live root or holding edge has no record: {identifier}')

			removed = records.keys() - marked

			for identifier in removed:
				proto    = records[identifier]
				class_id = o.services.Id.hash(proto.rsplit('.', 1)[0])

				memory.unset(proto, (identifier, class_id))
				memory.unset_all(f'{proto}.', identifier)
				o.services.Id.unset(identifier)
				memory.unset(f'{self._COUNT_PREFIX}{identifier}', ())

				if o.TREE_MODE:
					memory.unset(f'tree/parents/{identifier}', identifier)
					memory.unset(f'{ROOT_PROTO}.__auth__/{identifier}', (root_id, identifier))


		return removed
