# ==============================================================================
# CACHE COUNTS EXPERIMENT
# ==============================================================================
# PURPOSE:
# Measure LMDB ownership accounting on actual O cache transitions.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Experimental count updates on first registration and final eviction.
# Delegates: Identity to Cache, transactions to Memory, release to native eviction.
# ==============================================================================

from almasi import o

from native_eviction import evict


class CacheCounts:

	_PREFIX = 'garbage/counts/'  # Independent runtime metadata in the same LMDB.

	_cache = None  # Existing O registry owner.

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Use production registration; the native release remains experimental.
	# ----------------------------------------------------------------------
	def __enter__(self):
		self._cache = o.services.Cache

		return self

	# Leave the runtime's canonical registration unchanged.
	# ----------------------------------------------------------------------
	def __exit__(self, exc_type, exc, tb):
		return False

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Read the shared count from storage, never from a cached Zone.
	# ----------------------------------------------------------------------
	def get_count(self, identifier):
		return o.services.Memory.get(f'{self._PREFIX}{identifier}', None)

	# Release cache-exclusive memberships before committing their count changes.
	# ----------------------------------------------------------------------
	def release(
		self,
		*identifiers  # Candidate identities in this maintenance batch.
	):
		released = []
		holding  = []

		for identifier in identifiers:
			entity = self._cache.entities.get(identifier)

			if entity is not None and not isinstance(entity, type):
				proto = entity.__proto__
				del entity

				result = evict(self._cache.entities, identifier, proto)

				if result:
					released.append(identifier)
					holding.append(result)

				del result

		if released:
			with o.services.Memory.write() as memory:
				for identifier in released:
					key   = f'{self._PREFIX}{identifier}'
					count = memory.get(key, None)

					if count is not None and count > 0:
						memory.set(key, count - 1, ())
					else:
						raise RuntimeError(f'Released instance had no counted membership: {identifier}')

		holding.clear()
		return released
