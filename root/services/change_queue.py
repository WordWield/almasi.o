# ==============================================================================
# CHANGE QUEUE SERVICE
# ==============================================================================
# PURPOSE:
# Process local and remote O changes in one ordered asynchronous stream.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Origin-dependent processing of committed O changes.
# Delegates: Coalescing to ChangeQueue, IPC to Transport, cache invalidation
# to Cache, and observation delivery to ObjectManager.
# ==============================================================================

import logging
import os

from almasi import o


class ChangeQueue(o.Singleton):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Forward local changes or invalidate remote caches before observation.
	# ----------------------------------------------------------------------
	def _on_change(self, changes, local):
		if local:
			o.services.Transport.send(changes)
		else:
			try:
				o.services.Cache.invalidate(changes)
			except Exception:
				logging.exception('Critical cache invalidation failure')
				os._exit(1)

		self._receive_updates(changes)

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Start one worker after ObjectManager is available in this ontology.
	# ----------------------------------------------------------------------
	def initialize(self):
		self._receive_updates = o.services.ObjectManager.receive_updates
		self._queue           = o.ChangeQueue(
			on_change   = self._on_change,
			interval_ms = 0.1
		)

	# Queue a committed ID batch without copying it on the producer thread.
	# ----------------------------------------------------------------------
	def submit(self, changes, local: bool):
		if type(local) is bool:
			self._queue.submit(changes, group=local)
		else:
			raise TypeError('local must be bool')
