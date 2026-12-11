# ==============================================================================
# SELECTION
# ==============================================================================
# PURPOSE:
# Retain selected ontology identities for repeated filtering and traversal.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Materialized membership and deterministic filtering.
# Delegates: Type discovery and entity resolution to O, predicates to Python.
# ==============================================================================

from almasi import a, o


class Selection(o.Module):

	_members = None  # Private captured identities, never mutated after construction.

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Capture the union of the supplied candidate identities.
	# ----------------------------------------------------------------------
	def __init__(
		self,
		*candidates  # O types, nodes, IDs, selections or iterables of nodes/IDs.
	):
		with o.services.Memory.write():
			ids = set()

			for candidate in candidates:
				if isinstance(candidate, o.TMeta):
					ids.update(node.id for node in candidate)
				elif isinstance(candidate, o.Selection):
					ids.update(candidate.ids)
				elif isinstance(candidate, o.T) or type(candidate) is int:
					ids.add(self._get_id(candidate))
				elif not isinstance(candidate, (str, bytes, type, o.Module)):
					for node in candidate:
						ids.add(self._get_id(node))
				else:
					raise TypeError('Expected O selection candidates')

			self._members = o.services.Garbage.retain(ids)

	# Resolve the original entities without retaining a second object cache.
	# ----------------------------------------------------------------------
	def __iter__(self):
		for node_id in self.ids:
			node = o.services.Entity.get(node_id) if o.services.Entity.exists(node_id) else o.Undefined

			if node is not o.Undefined:
				yield node
			else:
				raise LookupError(f'Selected node is missing: {node_id}')

	# Report the number of captured identities without resolving entities.
	# ----------------------------------------------------------------------
	def __len__(self):
		return len(self._members)

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Validate identities against this selection's ontology.
	# ----------------------------------------------------------------------
	def _get_id(self, node):
		if isinstance(node, (o.T, o.TMeta)) or type(node) is int:
			node_id = node if type(node) is int else node.id

			proto = o.services.Memory.get(f'ids/{node_id}', None)

			if proto is not None and o.services.Entity.exists(node_id) and o.services.Memory.has(proto):
				result = node_id
			else:
				raise LookupError(f'Selected node is missing: {node_id}')
		else:
			raise TypeError('Expected an O node or integer ID from this ontology')

		return result

	# Retain validated identities in the representation owned by this selection.
	# ----------------------------------------------------------------------
	def _retain(self, ids):
		return o.services.Garbage.retain(set(ids))

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Traverse captured identities without exposing the membership container.
	# ----------------------------------------------------------------------
	@property
	def ids(self):
		return iter(self._members)

	# Traverse original ontology entities through the native iterator.
	# ----------------------------------------------------------------------
	@property
	def nodes(self):
		return iter(self)

	# Observe the selected identities through an independent Core Resource.
	# ----------------------------------------------------------------------
	def to_resource(self):
		return a.Resource(self.ids)

	# Retain matching identities without changing the input selection.
	# ----------------------------------------------------------------------
	def filter(
		self,
		predicate  # Python callable receiving each selected O node.
	):
		result = type(self)()
		result._members = self._retain(self._get_id(node) for node in self if predicate(node))

		return result
