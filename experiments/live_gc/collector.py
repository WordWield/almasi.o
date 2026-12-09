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

	# Delegate the tested sweep to the single production reachability implementation.
	# ----------------------------------------------------------------------
	@staticmethod
	def collect(roots: set[int]) -> set[int]:
		return o.services.Garbage.collect(roots)
