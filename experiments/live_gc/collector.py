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

from almasi import o


class Collector:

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

		enabled = gc.isenabled()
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

					del entity
		finally:
			if enabled:
				gc.enable()

		return {
			key for key, entity in entities.items()
			if type(key) is int and not isinstance(entity, type)
		}

	# Protect IDs retained by native iterator snapshots without instrumenting reads.
	# Requires quiescent CPython; a frozen GC generation makes inspection incomplete.
	# ----------------------------------------------------------------------
	@staticmethod
	def get_iterator_roots() -> set[int] | None:
		roots = None

		if gc.get_freeze_count() == 0:
			iterator_types = (
				type(iter([])),
				type(iter({})),
				type(iter({}.items())),
				type(iter(set())),
			)
			records = {}
			versions = {}

			with o.services.Memory.read() as memory:
				for key, proto in memory.items('ids/'):
					version = proto.rsplit('.', 1)[-1]

					if o.TMeta.is_instance_version(version) and memory.has(proto):
						identifier = int(key.rsplit('/', 1)[1])
						records[identifier] = proto
						versions.setdefault(version, set()).add(identifier)

			roots = set()

			for obj in gc.get_objects():
				if type(obj) in iterator_types:
					for snapshot in gc.get_referents(obj):
						if type(snapshot) is dict:
							for key, value in snapshot.items():
								if type(key) is int and key in records:
									roots.add(key)

								if type(value) is int and value in records:
									roots.add(value)
						elif type(snapshot) in (list, set):
							for value in snapshot:
								if type(value) is int and value in records:
									roots.add(value)
								elif type(value) is str and value in versions:
									roots.update(versions[value])

		return roots

	# Delegate the tested sweep to the single production reachability implementation.
	# ----------------------------------------------------------------------
	@staticmethod
	def collect(roots: set[int]) -> set[int]:
		return o.services.Garbage.collect(roots)
