# ==============================================================================
# TEST TRACKER
# ==============================================================================
# Verify reversible tracking of persistent fields and collection mutations.
# ==============================================================================

import asyncio
import tempfile
import threading

from concurrent.futures import ThreadPoolExecutor
from types import DynamicClassAttribute

from almasi import a, o


class TestTracker(o.Tester):

	RUNTIME_PREFIX = 'o_tracker_'

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Collect reads in one of two overlapping thread scopes.
	# ----------------------------------------------------------------------
	@classmethod
	def _read_thread(cls, item, barrier):
		with a.services.Tracker.track_reads() as resource:
			barrier.wait(timeout=10)
			item.value
			item.value

		return resource.observed_ids

	# Collect reads across an async task suspension.
	# ----------------------------------------------------------------------
	@classmethod
	async def _read_task(cls, item):
		with a.services.Tracker.track_reads() as resource:
			item.value
			await asyncio.sleep(0)
			item.value

		return resource.observed_ids

	# Interleave two independent read scopes on one thread.
	# ----------------------------------------------------------------------
	@classmethod
	async def _read_tasks(cls, first, other):
		return await asyncio.gather(cls._read_task(first), cls._read_task(other))

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Collect distinct identities from repeated cached attribute reads.
	# ----------------------------------------------------------------------
	@classmethod
	def test_cached_field_reads(cls):
		state = cls._patch_runtime()

		try:
			Model = o.T.extend('TrackerCachedReads', value=int)
			first = Model(value=11)
			other = Model(value=22)

			with a.services.Tracker.track_reads() as reads:
				assert first.value == 11
				assert other.value == 22
				assert first.value == 11

			assert reads.observed_ids == {first.id, other.id}
			assert first.value == 11
			assert reads.observed_ids == {first.id, other.id}
		finally:
			cls._restore_runtime(state)

	# Read an uncached field without mistaking its cache fill for a write.
	# ----------------------------------------------------------------------
	@classmethod
	def test_cache_miss_observes_read(cls):
		state = cls._patch_runtime()

		try:
			Model  = o.T.extend('TrackerCacheMiss', value=int)
			item   = Model(value=5)
			del item.__dict__['value']

			with a.services.Tracker.track_reads() as reads:
				assert item.value == 5
				assert item.value == 5

			assert reads.observed_ids == {item.id}
		finally:
			cls._restore_runtime(state)

	# Keep class-side field defaults visible while tracking instance access.
	# ----------------------------------------------------------------------
	@classmethod
	def test_field_defaults_and_inheritance(cls):
		state = cls._patch_runtime()

		try:
			Base   = o.T.extend('TrackerInheritedBase', value=o.F(int, default=17))
			Child  = Base.extend('TrackerInheritedChild', other=int)
			item   = Child(other=9)

			with a.services.Tracker.track_reads() as reads:
				assert Base.value == 17
				assert Child.value == 17
				assert item.value == 17
				assert item.other == 9

			assert reads.observed_ids == {item.id}
		finally:
			cls._restore_runtime(state)

	# Include classes and fields published after tracking has already begun.
	# ----------------------------------------------------------------------
	@classmethod
	def test_new_class_and_field_inside_scope(cls):
		state = cls._patch_runtime()

		try:

			with a.services.Tracker.track_reads() as reads:
				Model = o.T.extend('TrackerNewClassInScope', value=int)
				item  = Model(value=8)

				assert item.value == 8
				Model.extra = o.F(str, default='hello')
				assert item.extra == 'hello'

			assert item.id in reads.observed_ids
			assert item.extra == 'hello'
		finally:
			cls._restore_runtime(state)

	# Instrument collection reads through their common in-memory index.
	# ----------------------------------------------------------------------
	@classmethod
	def test_list_reads(cls):
		state = cls._patch_runtime()

		try:
			items = o.List([1, 2])

			with a.services.Tracker.track_reads() as reads:
				assert items[0] == 1
				assert len(items) == 2
				assert list(items) == [1, 2]

			assert reads.observed_ids == {items.id}
		finally:
			cls._restore_runtime(state)

	# Observe dictionary lookup, membership, length and iteration.
	# ----------------------------------------------------------------------
	@classmethod
	def test_dict_reads(cls):
		state = cls._patch_runtime()

		try:
			mapping = o.Dict({'a': 1})

			with a.services.Tracker.track_reads() as reads:
				assert mapping['a'] == 1
				assert 'a' in mapping
				assert len(mapping) == 1
				assert list(mapping.keys()) == ['a']
				assert list(mapping.items()) == [('a', 1)]

			assert reads.observed_ids == {mapping.id}
		finally:
			cls._restore_runtime(state)

	# Observe membership even though dictionary lookup uses a separate index.
	# ----------------------------------------------------------------------
	@classmethod
	def test_dict_membership_only(cls):
		state = cls._patch_runtime()

		try:
			mapping = o.Dict({'a': 1})

			with a.services.Tracker.track_reads() as reads:
				assert 'a' in mapping

			assert reads.observed_ids == {mapping.id}
		finally:
			cls._restore_runtime(state)

	# Collect nested observations in every matching scope.
	# ----------------------------------------------------------------------
	@classmethod
	def test_nested_scopes(cls):
		state = cls._patch_runtime()

		try:
			Model        = o.T.extend('TrackerNested', value=int)
			first        = Model(value=1)
			other        = Model(value=2)
			
			with a.services.Tracker.track_reads() as outer_reads:
				first.value

				with a.services.Tracker.track_reads() as inner_reads:
					other.value
					other.value = 4

				first.value

			assert {first.id, other.id} <= outer_reads.observed_ids
			assert other.id in inner_reads.observed_ids
		finally:
			cls._restore_runtime(state)

	# Restore the class dictionary and hook implementations after an error.
	# ----------------------------------------------------------------------
	@classmethod
	def test_exception_restores_descriptors(cls):
		state = cls._patch_runtime()

		try:
			Model           = o.T.extend('TrackerException', value=int)
			item            = Model(value=1)
			tracker         = a.services.Tracker
			original_save   = o.List.__dict__['__save_items__']
			original_publish = o.TMeta.__dict__['__publish_field__']
			failed          = False

			try:
				with a.services.Tracker.track_reads() as reads:
					assert isinstance(Model.__dict__['value'], DynamicClassAttribute)
					assert isinstance(o.List.__dict__['__items__'], DynamicClassAttribute)
					item.value
					raise ValueError('Expected failure')
			except ValueError:
				failed = True

			assert failed
			assert reads.observed_ids == set()
			assert 'value' not in Model.__dict__
			assert '__items__' not in o.List.__dict__
			assert o.List.__dict__['__save_items__'] is original_save
			assert o.TMeta.__dict__['__publish_field__'] is original_publish
		finally:
			cls._restore_runtime(state)

	# Reject unsupported tracking targets and restore interception.
	# ----------------------------------------------------------------------
	@classmethod
	def test_invalid_tracking_arguments(cls):
		tracker = a.services.Tracker

		for ids in ([], (), 'ids', {}):
			failed = False

			try:
				with tracker.track_reads(ids):
					assert ids is not None
			except (TypeError, AttributeError):
				failed = True

			assert failed

		assert '__items__' not in o.List.__dict__

	# Separate simultaneous callers even when class descriptors are shared.
	# ----------------------------------------------------------------------
	@classmethod
	def test_concurrent_threads(cls):
		state = cls._patch_runtime()

		try:
			Model   = o.T.extend('TrackerThreaded', value=int)
			first   = Model(value=1)
			other   = Model(value=2)
			barrier = threading.Barrier(2)

			with ThreadPoolExecutor(max_workers=2) as pool:
				first_job = pool.submit(cls._read_thread, first, barrier)
				other_job = pool.submit(cls._read_thread, other, barrier)

				assert first_job.result(timeout=15) == {first.id}
				assert other_job.result(timeout=15) == {other.id}
		finally:
			cls._restore_runtime(state)

	# Keep concurrently interleaved asynchronous tasks independent.
	# ----------------------------------------------------------------------
	@classmethod
	def test_concurrent_async_tasks(cls):
		state = cls._patch_runtime()

		try:
			Model   = o.T.extend('TrackerAsync', value=int)
			first   = Model(value=1)
			other   = Model(value=2)

			first_ids, other_ids = asyncio.run(cls._read_tasks(first, other))

			assert first_ids == {first.id}
			assert other_ids == {other.id}
		finally:
			cls._restore_runtime(state)

	# Ensure read-only observation leaves write hooks uninstalled.
	# ----------------------------------------------------------------------
	@classmethod
	def test_read_only_does_not_patch_writes(cls):
		state = cls._patch_runtime()

		try:
			Model           = o.T.extend('TrackerReadOnly', value=int)
			item            = Model(value=1)
			items           = o.List([1])
			original_assign = o.T.__dict__['__setattr__']
			original_save   = o.List.__dict__['__save_items__']

			with a.services.Tracker.track_reads() as reads:
				assert isinstance(Model.__dict__['value'], DynamicClassAttribute)
				assert isinstance(o.List.__dict__['__items__'], DynamicClassAttribute)
				assert o.T.__dict__['__setattr__'] is original_assign
				assert o.List.__dict__['__save_items__'] is original_save
				assert item.value == 1
				assert items[0] == 1
				item.value = 2
				items.append(3)

			assert item.id in reads.observed_ids
			assert items.id in reads.observed_ids
			assert o.List.__dict__['__save_items__'] is original_save
		finally:
			cls._restore_runtime(state)

	# Collect file and object identities in the same Core scope.
	# ----------------------------------------------------------------------
	@classmethod
	def test_mixed_read_tracking(cls):
		state = cls._patch_runtime()

		try:
			with tempfile.TemporaryDirectory() as root:
				directory = a.Directory(a, root, 'tracking.mixed')
				Model     = o.T.extend('TrackerMixedReads', value=int)
				item      = Model(value=7)

				directory.write('value.json', 11)

				with a.services.Tracker.track_reads() as resource:
					assert directory.read('value.json') == 11
					assert item.value == 7

				assert resource.observed_ids == {directory.join('value.json'), item.id}
		finally:
			cls._restore_runtime(state)


if __name__ == '__main__':
	TestTracker.run()
