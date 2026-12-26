# ==============================================================================
# TEST RESOURCE
# ==============================================================================
# PURPOSE:
# Verify O dependency replacement and mixed-source observation using Core.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: O-specific Resource integration assertions.
# Delegates: Resource lifecycle and dependency collection to Core.
# ==============================================================================

import tempfile

from queue         import Queue
from time          import monotonic, sleep
from unittest.mock import Mock

from almasi import a, o


class TestResource(o.Tester):

	RUNTIME_PREFIX = 'o_resource_'

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Require the O event independently of asynchronous file invalidations.
	# ----------------------------------------------------------------------
	@staticmethod
	def _wait_object_change(received, identifier, path):
		deadline = monotonic() + 5
		change   = received.get(timeout=5)

		while change == {path: a.DataManager.CHANGED} and monotonic() < deadline:
			print('Mixed source file notification before O delivery:', change)
			change = received.get(timeout=max(0, deadline - monotonic()))

		assert change == {identifier: a.DataManager.CHANGED}, change

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Replace O read dependencies while preserving the subscribed Resource.
	# ----------------------------------------------------------------------
	@classmethod
	def test_dependency_replacement(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state    = cls._patch_runtime()
		resource = a.Resource()
		received = Mock()

		try:
			Model  = o.T.extend('ResourceDependencies', value=int)
			first  = Model(value=1)
			second = Model(value=2)
			service._queue.flush()
			cls._flush_observations()

			with a.services.Tracker.track_reads(resource) as same:
				assert same is resource
				assert first.value == 1

			cls._observe(resource, received)
			received.assert_not_called()

			with a.services.Tracker.track_reads(resource):
				assert first.value == 1

			assert resource.callback is not None
			assert resource.observed_ids == {first.id}

			with a.services.Tracker.track_reads(resource):
				assert second.value == 2

			assert resource.callback is not None
			assert resource.observed_ids == {second.id}

			first.value = 3
			service._queue.flush()
			cls._flush_observations()
			received.assert_not_called()

			second.value = 4
			service._queue.flush()
			cls._flush_observations()
			received.assert_called_once_with({second.id: a.DataManager.CHANGED})

			with a.services.Tracker.track_reads(resource):
				assert True

			assert resource.observed_ids == set()
			assert resource.callback is not None
		finally:
			cls._release(resource)
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)

	# A failed refresh preserves the previous observation and callback.
	# ----------------------------------------------------------------------
	@classmethod
	def test_failed_refresh(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state    = cls._patch_runtime()
		resource = a.Resource()
		received = Mock()

		try:
			Model  = o.T.extend('ResourceFailedRefresh', value=int)
			first  = Model(value=1)
			second = Model(value=2)
			service._queue.flush()
			cls._flush_observations()

			with a.services.Tracker.track_reads(resource):
				assert first.value == 1

			cls._observe(resource, received)

			try:
				with a.services.Tracker.track_reads(resource):
					assert second.value == 2
					int('abort')
			except ValueError:
				assert resource.observed_ids == {first.id}

			assert resource.callback is not None
			first.value = 3
			service._queue.flush()
			cls._flush_observations()
			received.assert_called_once_with({first.id: a.DataManager.CHANGED})
		finally:
			cls._release(resource)
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)

	# The same Resource receives native file events and committed O changes.
	# Full O invalidation never admits or removes a file identity.
	# ----------------------------------------------------------------------
	@classmethod
	def test_mixed_source_delivery(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state    = cls._patch_runtime()
		resource = a.Resource()
		received = Queue()

		try:
			with tempfile.TemporaryDirectory() as root:
				directory = a.Directory(a, root, 'tracking.mixed_delivery')
				directory.save('settings.json', 1)
				Model = o.T.extend('ResourceMixedSources', value=int)
				item  = Model(value=7)
				path  = directory.join('settings.json')
				service._queue.flush()
				cls._flush_observations()

				with a.services.Tracker.track_reads(resource):
					assert directory.load('settings.json') == 1
					assert item.value == 7

				cls._observe(resource, received.put)

				try:
					assert received.get(timeout=2) == {path: a.DataManager.ADDED}
					assert resource.observed_ids == {path, item.id}
					sleep(0.5)

					item.value = 8
					cls._wait_object_change(received, item.id, path)

					service.submit(None, is_local=True)
					cls._wait_object_change(received, item.id, path)
					assert resource.observed_ids == {path, item.id}

					directory.save('settings.json', 2)
					assert received.get(timeout=5) == {path: a.DataManager.CHANGED}
					assert directory.load('settings.json') == 2
				finally:
					cls._release(resource)
		finally:
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)
