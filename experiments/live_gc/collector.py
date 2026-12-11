# ==============================================================================
# COLLECTOR EXPERIMENT
# ==============================================================================
# PURPOSE:
# Test whether O's existing instance storage can be collected without
# maintaining per-mutation liveness information.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Experimental cache compaction.
# Delegates: Python object lifetime to native GC and persistent sweep to O.
# Requires: A caller-controlled quiescent maintenance interval; not a runtime API.
# ==============================================================================

import gc
import sys
import weakref

from types import GeneratorType

from almasi import o


class Collector:

	# Retire memberships released by a historical experimental compaction.
	# ----------------------------------------------------------------------
	@staticmethod
	def _release_counts(identifiers):
		if identifiers:
			with o.services.Memory.write() as memory:
				for identifier in identifiers:
					key   = f'garbage/counts/{identifier}'
					count = memory.get(key, 0)

					assert count > 0
					memory.set(key, count - 1, ())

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

		roots = {
			key for key, entity in entities.items()
			if type(key) is int and not isinstance(entity, type)
		}
		Collector._release_counts({key for key in references if type(key) is int} - roots)

		return roots

	# Release only proven cache-exclusive wrappers without evacuating live aliases.
	# Requires quiescent, GIL-enabled CPython without asynchronous reentry,
	# tracing or profiling during the individual eviction decision.
	# ----------------------------------------------------------------------
	@staticmethod
	def compact_conservatively() -> set[int]:
		entities = o.services.Cache.entities

		# Run native cycle finalizers while all wrappers remain canonical.
		# --------------------------------------------------------------
		gc.collect()

		enabled  = gc.isenabled()
		released = []
		gc.disable()

		try:
			for identifier in tuple(entities):
				if type(identifier) is int:
					entity = entities.get(identifier)

					if entity is not None and not isinstance(entity, type):
						proto = object.__getattribute__(entity, '__dict__').get('__proto__')

						if type(proto) is str and entities.get(proto) is entity:
							has_finalizer = any(
								'__del__' in type.__getattribute__(base, '__dict__')
								for base in type.__getattribute__(type(entity), '__mro__')
							)

							# Two aliases, one local and getrefcount's argument.
							# --------------------------------------------------------------
							if not has_finalizer and weakref.getweakrefcount(entity) == 0:
								if sys.getrefcount(entity) == 4:
									del entities[identifier]
									del entities[proto]
									released.append(identifier)

					del entity
		finally:
			if enabled:
				gc.enable()

		Collector._release_counts(released)

		return {
			key for key, entity in entities.items()
			if type(key) is int and not isinstance(entity, type)
		}

	# Recover holding snapshots from O's own suspended generators at a checkpoint.
	# Return None if native inspection cannot establish the required roots.
	# ----------------------------------------------------------------------
	@staticmethod
	def get_snapshot_roots() -> set[int] | None:
		roots = None

		if gc.get_freeze_count() == 0:
			collections = {
				o.List.__iter__.__code__ : type(iter([])),
				o.Dict.keys.__code__    : type(iter({})),
				o.Dict.items.__code__   : type(iter({}.items())),
			}
			instances = o.TMeta.__instances__.__code__
			roots     = set()

			for generator in gc.get_objects():
				if type(generator) is GeneratorType:
					code = generator.gi_code

					if code in collections or code is instances:
						if generator.gi_running:
							roots = None
							break
						elif generator.gi_suspended:
							if code is instances:
								state = generator.gi_frame.f_locals
								cls   = state['cls']

								roots.update(state['snapshot'])
							else:
								refs      = gc.get_referents(generator)
								iterators = [ref for ref in refs if type(ref) is collections[code]]

								if len(iterators) == 1:
									snapshots = [ref for ref in gc.get_referents(iterators[0]) if isinstance(ref, (list, dict))]

									if len(snapshots) == 1:
										snapshot = snapshots[0]
										roots.update(snapshot)

										if isinstance(snapshot, dict):
											roots.update(snapshot.values())
									else:
										roots = None
										break
								else:
									roots = None
									break

		return roots

	# Delegate the tested sweep to the single production reachability implementation.
	# ----------------------------------------------------------------------
	@staticmethod
	def collect(roots: set[int]) -> set[int]:
		return o.services.Garbage.collect(roots)
