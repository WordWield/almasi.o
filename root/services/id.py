# ==============================================================================
# ID SERVICE
# ==============================================================================
# Persist deterministic mappings between ontology identifiers and prototypes.
# ==============================================================================

from contextlib import contextmanager
from threading  import local

from almasi import o

UNDEFINED = o.Undefined


class Id(o.Singleton):

	_creation_scopes = local()  # Synchronous callers collecting newly allocated instance IDs.

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Open the identifier mapping in the initialized memory store.
	# ----------------------------------------------------------------------
	def initialize(self):
		self.zone = o.services.Memory.zone('ids/')

	# Calculate an identifier without writing a proto mapping.
	# ----------------------------------------------------------------------
	def hash(self, proto):
		return o.String.hash(proto, 15)

	# Store the proto associated with a deterministic numeric id.
	# ----------------------------------------------------------------------
	def set(self, proto):
		id     = self.hash(proto)
		scopes = getattr(self._creation_scopes, 'scopes', ())
		is_new = scopes and o.TMeta.is_instance_version(proto.rsplit('.', 1)[-1]) and not self.has(id)

		self.zone.set(id, proto, id)

		if is_new:
			for scope in scopes:
				scope.add(id)

		return id

	# Collect instance allocations during synchronous argument conversion.
	# ----------------------------------------------------------------------
	@contextmanager
	def track_creations(self):
		scopes = getattr(self._creation_scopes, 'scopes', None)

		if scopes is None:
			scopes = self._creation_scopes.scopes = []

		created = set()
		scopes.append(created)

		try:
			yield created
		finally:
			scopes.pop()

	# Resolve a previously stored numeric id to its prototype.
	# ----------------------------------------------------------------------
	def get(self, id, default=UNDEFINED):
		return self.zone.get(id, default)

	# Check whether the id has a persisted mapping.
	# ----------------------------------------------------------------------
	def has(self, id):
		return self.zone.has(id)

	# Remove an id mapping.
	# ----------------------------------------------------------------------
	def unset(self, id):
		self.zone.unset(id, id)
