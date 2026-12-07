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

from almasi import o


class Selection(o.Module):

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Capture the union of the supplied candidate identities.
	# ----------------------------------------------------------------------
	def __init__(
		self,
		*candidates  # O types, nodes, IDs, selections or iterables of nodes/IDs.
	):
		ids = set()

		for candidate in candidates:
			if isinstance(candidate, o.TMeta):
				self._collect_instances(candidate, ids)
			elif isinstance(candidate, o.Selection):
				ids.update(candidate.ids)
			elif isinstance(candidate, o.T) or type(candidate) is int:
				ids.add(self._get_id(candidate))
			elif not isinstance(candidate, (str, bytes, type, o.Module)):
				for node in candidate:
					ids.add(self._get_id(node))
			else:
				raise TypeError('Expected O selection candidates')

		self.ids = frozenset(ids)

	# Resolve the original entities without retaining a second object cache.
	# ----------------------------------------------------------------------
	def __iter__(self):
		for node_id in self.ids:
			if o.services.Entity.exists(node_id):
				node = o.services.Entity.get(node_id)

				if node is not o.Undefined:
					yield node
				else:
					raise LookupError(f'Selected node is missing: {node_id}')
			else:
				raise LookupError(f'Selected node is missing: {node_id}')

	# Report the number of captured identities without resolving entities.
	# ----------------------------------------------------------------------
	def __len__(self):
		return len(self.ids)

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Collect persisted instances of a type and its persisted descendants.
	# ----------------------------------------------------------------------
	def _collect_instances(self, candidate, ids):
		self._get_id(candidate)
		pending = [candidate]

		while pending:
			node_type = pending.pop()

			if o.services.Entity.exists(node_type.id):
				ids.update(node.id for node in node_type.__instances__())
				pending.extend(node_type.__subclasses__())

	# Validate identities against this selection's ontology.
	# ----------------------------------------------------------------------
	def _get_id(self, node):
		if isinstance(node, (o.T, o.TMeta)) or type(node) is int:
			node_id = node if type(node) is int else node.id

			if o.services.Entity.exists(node_id):
				result = node_id
			else:
				raise LookupError(f'Selected node is missing: {node_id}')
		else:
			raise TypeError('Expected an O node or integer ID from this ontology')

		return result

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Retain matching identities without changing the input selection.
	# ----------------------------------------------------------------------
	def filter(
		self,
		predicate  # Python callable receiving each selected O node.
	):
		return type(self)(node for node in self if predicate(node))
