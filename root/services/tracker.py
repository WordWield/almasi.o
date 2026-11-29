# ==============================================================================
# TRACKER SERVICE
# ==============================================================================
# PURPOSE:
# Retain O tracking scope logic until migration to Core Tracker.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Remaining legacy context collection pending removal.
# Delegates: Source-specific read interception to DataManager subclasses.
# ==============================================================================

import asyncio
import threading
import weakref

from contextlib import contextmanager
from functools  import partial

from almasi import o


class Tracker(o.Singleton):
	_lock        = threading.RLock()
	_thread      = threading.local()
	_task_scopes = weakref.WeakKeyDictionary()

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Select the current asynchronous task, if one is running.
	# ----------------------------------------------------------------------
	def _current_task(self):
		try:
			task = asyncio.current_task()
		except RuntimeError:
			task = None

		return task

	# Avoid asynchronous task lookup on ordinary synchronous reads.
	# ----------------------------------------------------------------------
	def _scopes(self, create=True):
		thread = self._thread

		if create:
			task = self._current_task()
		elif getattr(thread, 'async_count', 0):
			task = asyncio.current_task()
		else:
			task = None

		if task is None:
			scopes = getattr(thread, 'scopes', None)
			if scopes is None:
				scopes = []
				if create:
					thread.scopes = scopes
		else:
			scopes = self._task_scopes.get(task)
			if scopes is None:
				scopes = []
				if create:
					self._task_scopes[task] = scopes
					thread.async_count = getattr(thread, 'async_count', 0) + 1

		return scopes

	# Observe prospective identities without resolving or loading an object.
	# ----------------------------------------------------------------------
	def _record_id(self, entity_id):
		for reads in self._scopes(False):
			reads.append(entity_id)

	# Enter the read scope while sources manage their own instrumentation.
	# ----------------------------------------------------------------------
	def _enter(self, reads):
		with self._lock:
			o.DataManager.start_read_tracking(self._record_id)
			self._scopes().append(reads)

	# Exit the read scope and release source instrumentation.
	# ----------------------------------------------------------------------
	def _exit(self, reads):
		with self._lock:
			scopes = self._scopes()
			assert scopes[-1] is reads
			scopes.pop()
			o.DataManager.end_read_tracking()

			if not scopes:
				task = self._current_task()

				if task is not None:
					del self._task_scopes[task]
					self._thread.async_count -= 1

	# Record committed owners only in the scope's thread and async task.
	# A full invalidation supersedes all previously collected identities.
	# ----------------------------------------------------------------------
	def _record_write_change(self, writes, thread, task, changed):
		ids, local = changed

		if local and thread == threading.get_ident() and task is self._current_task():
			if ids is None:
				writes.clear()
				writes.add(None)
			elif None not in writes:
				writes.update(ids)

	# Preserve read observations when Changes also reports commit origins.
	# ----------------------------------------------------------------------
	def _observe_read_change(self, resource, changed):
		resource._observe_change(changed[0])

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Capture successful local commits in this thread or asynchronous task.
	# Subscriptions follow the same lifetime as the observation scope.
	# ----------------------------------------------------------------------
	@contextmanager
	def track_writes(self):
		writes       = set()
		callback     = partial(self._record_write_change, writes, threading.get_ident(), self._current_task())
		observation  = self.__lib__.services.Changes.watch_commits(callback)

		try:
			yield writes
		finally:
			observation()

	# Observe a supplied resource or create a fresh one for this scope.
	# ----------------------------------------------------------------------
	@contextmanager
	def track_reads(self, resource=None):
		resource    = o.resources.Computed() if resource is None else resource
		reads       = []
		observation = None

		resource._begin()

		try:
			# Observe new owners while the computation is in flight.
			# --------------------------------------------------------------
			observation = o.services.Changes.watch_commits(partial(self._observe_read_change, resource))

			self._enter(reads)

			try:
				yield resource
			except BaseException:
				raise
			else:
				resource._commit(reads, o.services.Changes)
			finally:
				self._exit(reads)
		finally:
			if observation is not None:
				observation()

			resource._end()
