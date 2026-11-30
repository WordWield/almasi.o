# ==============================================================================
# OBJECT MANAGER
# ==============================================================================
# PURPOSE:
# Observe persistent O identities and interpret their change notifications.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Exact ID matching, O event interpretation and committed write capture.
# Delegates: Resource delivery to DataManager, change processing to
# ObjectChangeQueue, and read interception to ObjectReadTracking.
# ==============================================================================

import threading

from almasi import o


class ObjectManager(o.DataManager):

	_lock                 = threading.RLock()
	_write_tracking_count = 0
	_record_writes        = None

	_read_tracking = o.installers.ObjectReadTracking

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

	# Activate O read interception for the current tracking scope.
	# ----------------------------------------------------------------------
	def _start_read_tracking(self, record):
		self._read_tracking.install(record)

	# Release O read interception for the completed scope.
	# ----------------------------------------------------------------------
	def _end_read_tracking(self):
		self._read_tracking.uninstall()

	# Record committed local IDs before forwarding them to normal delivery.
	# ----------------------------------------------------------------------
	def _submit_tracked(self, changes, is_local):
		try:
			if is_local is True:
				self._record_writes(changes)
		finally:
			o.services.ObjectChangeQueue.submit(changes, is_local=is_local)

	# Observe successful commits while at least one write scope is active.
	# ----------------------------------------------------------------------
	def _start_write_tracking(self, record):
		with self._lock:
			if self._write_tracking_count == 0:
				self._record_writes = record
				o.services.Memory.submit_changes = self._submit_tracked

			self._write_tracking_count += 1

	# Restore direct delivery after the last write scope exits.
	# ----------------------------------------------------------------------
	def _end_write_tracking(self):
		with self._lock:
			self._write_tracking_count -= 1

			if self._write_tracking_count == 0:
				o.services.Memory.submit_changes = o.services.ObjectChangeQueue.submit
