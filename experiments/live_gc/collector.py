# ==============================================================================
# COLLECTOR EXPERIMENT
# ==============================================================================
# PURPOSE:
# Test whether O's existing instance storage can be collected without
# maintaining per-mutation liveness information.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Experimental cache compaction and reachability over committed O records.
# Delegates: Python object lifetime to native GC and atomic storage to LMDB.
# Requires: A caller-controlled quiescent maintenance interval; not a runtime API.
# ==============================================================================

import gc
import weakref

from almasi import o


class Collector:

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
					assert len(value) % 8 == 0, f'Invalid collection storage: {proto}'

					for offset in range(0, len(value), 8):
						yield int.from_bytes(value[offset:offset + 8], 'little')
				elif isinstance(value, dict):
					yield from value.keys()
					yield from value.values()
				elif isinstance(value, list):
					yield from value
				else:
					raise TypeError(f'Unknown collection representation: {proto}')
			elif not name.startswith('_') and '.' not in name:
				assert type(value) is int, f'Invalid holding edge: {key}'
				yield value

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Let native Python GC release instances retained only by Strong Cache.
	# Caller must exclude concurrent cache operations and reentrant finalizers.
	# ----------------------------------------------------------------------
	@staticmethod
	def compact() -> set[int]:
		entities = o.services.Cache.entities
		references = {
			key: weakref.ref(entity)
			for key, entity in entities.items()
			if not isinstance(entity, type)
		}

		for key in references:
			del entities[key]

		gc.collect()

		for key, reference in references.items():
			entity = reference()

			if entity is not None:
				entities[key] = entity

		return {
			key for key, entity in entities.items()
			if type(key) is int and not isinstance(entity, type)
		}

	# Delete instances outside the committed closure of all supplied roots.
	# Caller must hold the maintenance barrier until peer caches are refreshed.
	# ----------------------------------------------------------------------
	@classmethod
	def collect(
		cls,
		roots: set[int]  # Complete union of live process-local instance IDs.
	) -> set[int]:
		with o.services.Memory.write() as memory:
			records = {
				int(key.rsplit('/', 1)[1]): proto
				for key, proto in memory.items('ids/')
				if o.TMeta.is_instance_version(proto.rsplit('.', 1)[1]) and memory.has(proto)
			}
			pending = list(roots | {o.V.id})
			marked  = set()

			while pending:
				identifier = pending.pop()

				if identifier not in marked:
					if identifier in records:
						marked.add(identifier)
						pending.extend(cls._get_edges(memory, records[identifier]))
					else:
						raise LookupError(f'Live root or holding edge has no record: {identifier}')

			removed = records.keys() - marked

			for identifier in removed:
				proto    = records[identifier]
				class_id = o.services.Id.hash(proto.rsplit('.', 1)[0])

				memory.unset(proto, (identifier, class_id))
				memory.unset_all(f'{proto}.', identifier)
				o.services.Id.unset(identifier)

				if o.TREE_MODE:
					memory.unset(f'tree/parents/{identifier}', identifier)
					memory.unset(f'{o.V.__proto__}.__auth__/{identifier}', (o.V.id, identifier))

				# Keep the unchanged master runtime usable in this experiment.
				# --------------------------------------------------------------
				o.services.Garbage.refcounts.unset(identifier, identifier)
				o.services.Garbage.garbage.unset(identifier, identifier)

		return removed
