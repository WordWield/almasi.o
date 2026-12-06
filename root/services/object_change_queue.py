# ==============================================================================
# OBJECT CHANGE QUEUE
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


class ObjectChangeQueue(o.Singleton):

	# ======================================================================
	# FRAMEWORK METHODS
	# ======================================================================

	# Deliver committed changes before normal interpreter exit.
	# ----------------------------------------------------------------------
	def __flush__(self):
		self._queue.flush()

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Forward local changes or invalidate remote caches before observation.
	# ----------------------------------------------------------------------
	def _on_change(self, changes, is_local):
		if is_local:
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
		self._queue           = o.ChangeQueue(on_change=self._on_change)

	# Queue a committed ID batch without copying it on the producer thread.
	# Callers must supply a boolean local/remote origin.
	# ----------------------------------------------------------------------
	def submit(
		self,
		changes,          # Committed ID batch or full invalidation.
		is_local : bool   # Whether changes originate in this process.
	):
		self._queue.submit(
			changes,
			group      = is_local,
			accumulate = is_local
		)
