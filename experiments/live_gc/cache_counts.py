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

from unittest.mock import patch

from almasi import o

from native_eviction import evict


class CacheCounts:

	_PREFIX = 'garbage/counts/'  # Independent runtime metadata in the same LMDB.

	_cache    = None  # Existing O registry owner.
	_register = None  # Original registration operation for classes.
	_patch    = None  # Scoped experimental replacement.

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Instrument the current isolated runtime, not its application API.
	# ----------------------------------------------------------------------
	def __enter__(self):
		self._cache    = o.services.Cache
		self._register = self._cache.register
		self._patch    = patch.object(type(self._cache), 'register', self.register)
		self._patch.__enter__()

		return self

	# Restore the ordinary registration operation after the experiment.
	# ----------------------------------------------------------------------
	def __exit__(self, exc_type, exc, tb):
		return self._patch.__exit__(exc_type, exc, tb)

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Account for one newly materialized instance, never its two aliases.
	# ----------------------------------------------------------------------
	def register(
		self,
		entity  # Class or instance entering the canonical registry.
	):
		if isinstance(entity, type):
			self._register(entity)
		else:
			entities   = self._cache.entities
			identifier = entity.id

			if identifier not in entities:
				with o.services.Memory.write() as memory:
					if identifier not in entities:
						proto = entity.__proto__

						if memory.has(proto):
							key = f'{self._PREFIX}{identifier}'
							memory.set(key, memory.get(key, 0) + 1, ())

							entities[identifier] = entity
							entities[proto]      = entity
						else:
							raise LookupError(f'Instance missing during registration: {identifier}')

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

		for identifier in identifiers:
			entity = self._cache.entities.get(identifier)

			if entity is not None and not isinstance(entity, type):
				proto = entity.__proto__
				del entity

				if evict(self._cache.entities, identifier, proto):
					released.append(identifier)

		if released:
			with o.services.Memory.write() as memory:
				for identifier in released:
					key   = f'{self._PREFIX}{identifier}'
					count = memory.get(key, None)

					if count is not None and count > 0:
						memory.set(key, count - 1, ())
					else:
						raise RuntimeError(f'Released instance had no counted membership: {identifier}')

		return released
