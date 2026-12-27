# ==============================================================================
# TEST TRACKER WRITES
# ==============================================================================
# Verify committed write observation, origin filtering and execution isolation.
# ==============================================================================

import asyncio
import threading

from concurrent.futures import ThreadPoolExecutor
from queue              import Queue
from unittest.mock      import patch

from almasi import a, o


class TestTrackerWrites(o.Tester):

	RUNTIME_PREFIX = 'o_tracker_writes_'

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Record a local commit in an overlapping producer thread.
	# ----------------------------------------------------------------------
	@classmethod
	def _write_thread(cls, owner, barrier, lock):
		with a.services.Tracker.track_writes() as writes:
			barrier.wait(timeout=10)

			with lock:
				o.services.Memory.set(f'tracker/writes/thread_{owner}', owner, owner)

			barrier.wait(timeout=10)

		return writes.observed_ids

	# Record a local commit in an interleaved async task.
	# ----------------------------------------------------------------------
	@classmethod
	async def _write_task(cls, owner):
		with a.services.Tracker.track_writes() as writes:
			await asyncio.sleep(0)
			o.services.Memory.set(f'tracker/writes/task_{owner}', owner, owner)
			await asyncio.sleep(0)

		return writes.observed_ids

	# Interleave write tracking in independent tasks.
	# ----------------------------------------------------------------------
	@classmethod
	async def _write_tasks(cls):
		return await asyncio.gather(cls._write_task(1101), cls._write_task(1102))

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Record owners of successful O writes, without duplicates.
	# ----------------------------------------------------------------------
	@classmethod
	def test_committed_owner_ids(cls):
		state = cls._patch_runtime()

		try:
			memory  = o.services.Memory
			tracker = a.services.Tracker

			with tracker.track_writes() as writes:
				memory.set('tracker/writes/one', 1, 101)
				memory.set('tracker/writes/one', 2, 101)
				memory.set('tracker/writes/two', 3, 202)
				assert not writes.observed_ids

			assert writes.observed_ids == {101, 202}
		finally:
			cls._restore_runtime(state)

	# Public O mutations must report the owner that changed.
	# ----------------------------------------------------------------------
	@classmethod
	def test_public_ontology_mutation(cls):
		state = cls._patch_runtime()

		try:
			items = o.Dict({'value': 1})

			with a.services.Tracker.track_writes() as writes:
				items['value'] = 2
				items['extra'] = 3
				del items['extra']

			assert items.id in writes.observed_ids
			assert items['value'] == 2
			assert 'extra' not in items
		finally:
			cls._restore_runtime(state)

	# Reads and out-of-scope writes must not enter a write trace.
	# ----------------------------------------------------------------------
	@classmethod
	def test_read_only_and_scope_boundary(cls):
		state = cls._patch_runtime()

		try:
			memory  = o.services.Memory
			tracker = a.services.Tracker
			memory.set('tracker/writes/previous', 1, 301)

			with tracker.track_writes() as writes:
				assert memory.get('tracker/writes/previous') == 1
				assert writes.observed_ids == set()
				memory.set('tracker/writes/current', 2, 302)

			memory.set('tracker/writes/later', 3, 303)
			assert writes.observed_ids == {302}
		finally:
			cls._restore_runtime(state)

	# The outer transaction confirms all owners only after its commit.
	# ----------------------------------------------------------------------
	@classmethod
	def test_nested_transaction_commits_once(cls):
		state = cls._patch_runtime()

		try:
			memory = o.services.Memory

			with a.services.Tracker.track_writes() as writes:
				with memory.write() as batch:
					with a.services.Tracker.track_writes() as pending:
						batch.set('tracker/writes/outer', 1, 401)

						with memory.write() as nested:
							assert nested is batch
							nested.set('tracker/writes/inner', 2, 402)

					assert pending.observed_ids == set()

				assert not writes.observed_ids

			assert writes.observed_ids == {401, 402}
		finally:
			cls._restore_runtime(state)

	# A rolled-back transaction must never publish its pending owners.
	# ----------------------------------------------------------------------
	@classmethod
	def test_rollback_omits_writes(cls):
		state = cls._patch_runtime()

		try:
			memory = o.services.Memory

			with a.services.Tracker.track_writes() as writes:
				try:
					with memory.write() as batch:
						batch.set('tracker/writes/abort', 1, 501)
						raise ValueError('Abort')
				except ValueError:
					pass

				assert not memory.has('tracker/writes/abort')

			assert writes.observed_ids == set()
		finally:
			cls._restore_runtime(state)

	# A failure in a nested batch aborts even if the caller catches it.
	# ----------------------------------------------------------------------
	@classmethod
	def test_nested_failed_batch_omits_writes(cls):
		state = cls._patch_runtime()

		try:
			memory = o.services.Memory
			failed = False

			with a.services.Tracker.track_writes() as writes:
				try:
					with memory.write() as outer:
						outer.set('tracker/writes/nested_abort', 1, 601)

						try:
							with memory.write() as inner:
								inner.set('tracker/writes/nested_abort_2', 2, 602)
								raise ValueError('Abort')
						except ValueError:
							pass
				except RuntimeError:
					failed = True

			assert failed
			assert writes.observed_ids == set()
			assert not memory.has('tracker/writes/nested_abort')
		finally:
			cls._restore_runtime(state)

	# Broader scopes observe nested commits; inner scopes do not see outer-only work.
	# ----------------------------------------------------------------------
	@classmethod
	def test_nested_write_scopes(cls):
		state = cls._patch_runtime()

		try:
			memory  = o.services.Memory
			tracker = a.services.Tracker

			with tracker.track_writes() as outer:
				memory.set('tracker/writes/start', 1, 701)

				with tracker.track_writes() as inner:
					memory.set('tracker/writes/nested', 2, 702)

				memory.set('tracker/writes/end', 3, 703)

			assert outer.observed_ids == {701, 702, 703}
			assert inner.observed_ids == {702}
		finally:
			cls._restore_runtime(state)

	# The source flag distinguishes real local commits from remote invalidations.
	# ----------------------------------------------------------------------
	@classmethod
	def test_remote_origin_is_excluded_even_in_same_thread(cls):
		state = cls._patch_runtime()

		try:
			memory = o.services.Memory

			with a.services.Tracker.track_writes() as writes:
				memory.submit_changes([801], is_local=False)
				o.services.Memory.set('tracker/writes/local', 1, 802)

			assert writes.observed_ids == {802}
		finally:
			cls._restore_runtime(state)

	# The producer thread must own the commit observation.
	# ----------------------------------------------------------------------
	@classmethod
	def test_other_thread_events_are_excluded(cls):
		state = cls._patch_runtime()

		try:
			with a.services.Tracker.track_writes() as writes:
				thread = threading.Thread(
					target = o.services.Memory.submit_changes,
					args   = ([901],),
					kwargs = {'is_local': True},
				)
				thread.start()
				thread.join(timeout=5)
				assert not thread.is_alive()
				assert writes.observed_ids == set()

				o.services.Memory.set('tracker/writes/local', 1, 902)

			assert writes.observed_ids == {902}
		finally:
			cls._restore_runtime(state)

	# Two concurrent producer threads must retain separate ID sets.
	# ----------------------------------------------------------------------
	@classmethod
	def test_concurrent_threads(cls):
		state = cls._patch_runtime()

		try:
			barrier = threading.Barrier(2)
			lock    = threading.Lock()

			with ThreadPoolExecutor(max_workers=2) as pool:
				first  = pool.submit(cls._write_thread, 1001, barrier, lock)
				second = pool.submit(cls._write_thread, 1002, barrier, lock)

				assert first.result(timeout=15) == {1001}
				assert second.result(timeout=15) == {1002}
		finally:
			cls._restore_runtime(state)

	# Concurrent async tasks in one thread must not share write scopes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_concurrent_async_tasks(cls):
		state = cls._patch_runtime()

		try:
			first, second = asyncio.run(cls._write_tasks())

			assert first == {1101}
			assert second == {1102}
		finally:
			cls._restore_runtime(state)

	# Unknown owner invalidation does not erase known write identities.
	# ----------------------------------------------------------------------
	@classmethod
	def test_unknown_owner_reports_full_invalidation(cls):
		state = cls._patch_runtime()

		try:
			with a.services.Tracker.track_writes() as writes:
				o.services.Memory.set('tracker/writes/unknown', 1, None)
				o.services.Memory.set('tracker/writes/known', 2, 1201)

			assert writes.observed_ids == {1201}
		finally:
			cls._restore_runtime(state)

	# Preserve prior dependencies and restore the direct producer on failure.
	# ----------------------------------------------------------------------
	@classmethod
	def test_exception_closes_observation(cls):
		state = cls._patch_runtime()

		try:
			tracker  = a.services.Tracker
			memory   = o.services.Memory
			original = memory.submit_changes
			resource = a.Resource({1300})

			try:
				with tracker.track_writes(resource):
					memory.set('tracker/writes/before_error', 1, 1301)
					raise ValueError('Expected')
			except ValueError as error:
				assert str(error) == 'Expected'

			assert memory.submit_changes == original
			assert resource.observed_ids == {1300}
			assert memory.get('tracker/writes/before_error') == 1
		finally:
			cls._restore_runtime(state)

	# Read observation and write observation must not alter each other's work.
	# ----------------------------------------------------------------------
	@classmethod
	def test_read_tracking_coexists_with_write_tracking(cls):
		state = cls._patch_runtime()

		try:
			Model   = o.T.extend('TrackerWriteReadCoexist', value=int)
			person  = Model(value=1)
			tracker = a.services.Tracker

			with tracker.track_reads() as resource:
				with tracker.track_writes() as writes:
					assert person.value == 1
					o.services.Memory.set('tracker/writes/read_coexist', 2, 1401)

			assert writes.observed_ids == {1401}
			assert person.id in resource.observed_ids
		finally:
			cls._restore_runtime(state)

	# Record committed writes without replacing their asynchronous delivery.
	# ----------------------------------------------------------------------
	@classmethod
	def test_tracking_preserves_delivery(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state    = cls._patch_runtime()
		resource = a.Resource({1801})
		received = Queue()
		cls._observe(resource, received.put)

		try:
			with a.services.Tracker.track_writes() as writes:
				o.services.Memory.set('tracking/delivery', 1, 1801)
				assert received.get(timeout=5) == {1801: a.DataManager.CHANGED}

			assert writes.observed_ids == {1801}
			o.services.Memory.set('tracking/delivery', 2, 1801)
			assert received.get(timeout=5) == {1801: a.DataManager.CHANGED}
			assert writes.observed_ids == {1801}
		finally:
			cls._release(resource)
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)

	# A failed recorder cannot suppress delivery of an already committed write.
	# ----------------------------------------------------------------------
	@classmethod
	def test_recording_failure_preserves_delivery(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state    = cls._patch_runtime()
		resource = a.Resource({1802})
		received = Queue()
		memory   = o.services.Memory
		cls._observe(resource, received.put)

		try:
			failed = False

			try:
				with a.services.Tracker.track_writes():
					with patch.object(o.services.ObjectManager, '_record_writes', side_effect=ValueError('record failure')):
						memory.set('tracking/record_failure', 7, 1802)
			except RuntimeError as error:
				failed = str(error) == 'LMDB committed; ObjectChangeQueue submission failed'

			assert failed
			assert memory.get('tracking/record_failure') == 7
			assert received.get(timeout=5) == {1802: a.DataManager.CHANGED}
			assert memory.submit_changes == service.submit
		finally:
			cls._release(resource)
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)


if __name__ == '__main__':
	TestTrackerWrites.run()
