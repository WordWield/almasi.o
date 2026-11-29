# ==============================================================================
# OBJECT MANAGER
# ==============================================================================
# PURPOSE:
# Match O change notifications to observed persistent identities.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Exact integer-ID matching and O event interpretation.
# Delegates: Observation lifecycle and delivery to DataManager; change
# processing and coalescing to ChangeQueue.
# ==============================================================================

from almasi import o


class ObjectManager(o.DataManager):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# O already receives changes independently of resource subscriptions.
	# ----------------------------------------------------------------------
	def _subscribe(self, ids):
		return None

	# O change reception does not depend on the remaining observed IDs.
	# ----------------------------------------------------------------------
	def _unsubscribe(self, ids):
		return None

	# Match native invalidation batches without acquiring new dependencies.
	# ----------------------------------------------------------------------
	def _match(self, ids, changes):
		matched = ids if changes is None else ids.intersection(changes)

		return {
			identifier: self.CHANGED
			for identifier in matched if type(identifier) is int
		}
