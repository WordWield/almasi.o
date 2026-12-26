# ==============================================================================
# TEST OBJECT CHANGE QUEUE
# ==============================================================================
# PURPOSE:
# Verify O-specific delivery across real commits, the queue and Resources.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Assertions for origin, matching, commit visibility and worker behavior.
# Delegates: Queue scheduling, storage and observation to the actual runtime.
# ==============================================================================

import asyncio
import subprocess
import sys
import threading

from contextlib         import aclosing
from concurrent.futures import ThreadPoolExecutor
from functools          import partial
from queue              import Queue
from types              import SimpleNamespace
from unittest.mock      import DEFAULT, Mock, patch

from almasi import a, o


class TestObjectChangeQueue(o.Tester):

	RUNTIME_PREFIX = 'o_object_changes_'

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Hold the real worker while independent publications accumulate.
	# ----------------------------------------------------------------------
	@staticmethod
	def _block(entered, release, identifier, changes):
		if changes == frozenset({identifier}):
			entered.set()
			assert release.wait(timeout=5)

		return DEFAULT

	# Capture the committed value and the thread that delivered its changes.
	# ----------------------------------------------------------------------
	@staticmethod
	def _observe_commit(received, key, changes):
		received.put((changes, o.services.Memory.get(key), threading.get_ident()))

	# Publish one independent sequence of IDs on a producer thread.
	# ----------------------------------------------------------------------
	@staticmethod
	def _publish_many(base):
		for offset in range(40):
			o.services.ObjectChangeQueue.submit([base + offset], is_local=True)

	# Replace a consumed observation in its own event loop.
	# ----------------------------------------------------------------------
	@staticmethod
	async def _replace_resource(first, second, service):
		stream = a.stream(first, values=False)
		async with aclosing(aiter(stream)) as iterator:
			service.submit([1000006], is_local=True)
			assert await asyncio.wait_for(anext(iterator), 5) == {1000006: a.DataManager.CHANGED}

		del stream
		assert first.callback is None

		stream = a.stream(second, values=False)
		async with aclosing(aiter(stream)) as iterator:
			service.submit([1000007], is_local=True)
			assert await asyncio.wait_for(anext(iterator), 5) == {1000007: a.DataManager.CHANGED}

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Match only requested integer IDs and retain independent lifetimes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_selective_delivery(cls):
		service  = o.services.ObjectChangeQueue
		left     = a.Resource({11, 22})
		right    = a.Resource({22, 33})
		empty    = a.Resource()
		received = Queue()
		ignored  = Mock()

		service._queue.flush()
		cls._flush_observations()
		cls._observe(left, received.put)
		cls._observe(right, received.put)
		cls._observe(empty, ignored)

		try:
			assert received.empty()
			service.submit([22, 22, 44], is_local=True)
			service._queue.flush()
			cls._flush_observations()

			assert [received.get_nowait() for _ in range(2)] == [{22: a.DataManager.CHANGED}] * 2
			assert received.empty()
			cls._release(left)

			service.submit([11, 22, 33], is_local=True)
			service._queue.flush()
			cls._flush_observations()

			assert received.get_nowait() == dict.fromkeys((22, 33), a.DataManager.CHANGED)
			assert received.empty()
			assert right.observed_ids == {22, 33}
			ignored.assert_not_called()
		finally:
			cls._release(left)
			cls._release(right)
			cls._release(empty)

	# Preserve adjacent origin boundaries and never forward remote invalidations.
	# ----------------------------------------------------------------------
	@classmethod
	def test_origin_and_coalescing(cls):
		service   = o.services.ObjectChangeQueue
		entered   = threading.Event()
		release   = threading.Event()
		received  = Queue()
		resource  = a.Resource({11, 22, 33, 44, 55})

		service._queue.flush()
		cls._flush_observations()
		cls._observe(resource, received.put)

		try:
			with patch.object(o.services.Transport, 'send', side_effect=partial(cls._block, entered, release, 1000001)) as send, patch.object(o.services.Cache, 'invalidate') as invalidate:
				service.submit([1000001], is_local=True)
				assert entered.wait(timeout=5)

				service.submit([11, 11], is_local=True)
				service.submit([22], is_local=True)
				service.submit([33], is_local=False)
				service.submit([44], is_local=True)
				service.submit(None, is_local=True)
				service.submit([55], is_local=True)
				release.set()
				service._queue.flush()
				cls._flush_observations()

				assert [received.get_nowait() for _ in range(3)] == [
					dict.fromkeys((11, 22), a.DataManager.CHANGED),
					{33: a.DataManager.CHANGED},
					dict.fromkeys(resource.observed_ids, a.DataManager.CHANGED),
				]
				assert received.empty()
				assert [call.args for call in send.call_args_list] == [
					(frozenset({1000001}),),
					(frozenset({11, 22}),),
					(None,),
				]
				invalidate.assert_called_once_with(frozenset({33}))
		finally:
			release.set()
			service._queue.flush()
			cls._flush_observations()
			cls._release(resource)

	# Invalidate remote cache entries even when nobody subscribes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_remote_without_subscribers(cls):
		service = o.services.ObjectChangeQueue
		cache   = o.services.Cache.entities
		entity  = SimpleNamespace(__invalidate__=Mock())

		service._queue.flush()
		cls._flush_observations()

		with patch.dict(cache, {1000002: entity}):
			service.submit([1000002], is_local=False)
			service._queue.flush()
			cls._flush_observations()
			entity.__invalidate__.assert_called_once_with()

	# Remote cache invalidation must finish before the subscriber can run.
	# ----------------------------------------------------------------------
	@classmethod
	def test_remote_cache_before_delivery(cls):
		service  = o.services.ObjectChangeQueue
		cache    = o.services.Cache.entities
		entity   = SimpleNamespace(__invalidate__=Mock())
		resource = a.Resource({1000003})
		received = Mock()

		service._queue.flush()
		cls._flush_observations()
		cls._observe(resource, received)

		try:
			with patch.dict(cache, {1000003: entity}):
				manager = Mock()
				manager.attach_mock(entity.__invalidate__, 'invalidate')
				manager.attach_mock(received, 'receive')

				service.submit([1000003], is_local=False)
				service._queue.flush()
				cls._flush_observations()

				assert [call[0] for call in manager.mock_calls] == ['invalidate', 'receive']
				received.assert_called_once_with({1000003: a.DataManager.CHANGED})
		finally:
			cls._release(resource)

	# Observe an actual committed LMDB value from a separate delivery thread.
	# ----------------------------------------------------------------------
	@classmethod
	def test_real_commit_visibility(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state    = cls._patch_runtime()
		memory   = o.services.Memory
		key      = 'changes/committed'
		resource = a.Resource({1701})
		received = Queue()

		cls._observe(resource, partial(cls._observe_commit, received, key))

		try:
			with memory.write() as batch:
				batch.set(key, 42, 1701)
				service._queue.flush()
				cls._flush_observations()
				assert received.empty()

			changes, value, thread = received.get(timeout=5)
			assert changes == {1701: a.DataManager.CHANGED}
			assert value == 42
			assert thread != threading.get_ident()

			try:
				with memory.write() as batch:
					batch.set(key, 43, 1701)
					int('abort')
			except ValueError:
				assert memory.get(key) == 42

			service._queue.flush()
			cls._flush_observations()
			assert received.empty()
		finally:
			cls._release(resource)
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)

	# Keep publishing while a slow subscriber holds the queue worker.
	# ----------------------------------------------------------------------
	@classmethod
	def test_concurrent_producers_and_slow_receiver(cls):
		service  = o.services.ObjectChangeQueue
		entered  = threading.Event()
		release  = threading.Event()
		bases    = (20000, 21000, 22000, 23000)
		expected = {base + offset for base in bases for offset in range(40)}
		resource = a.Resource(expected)
		received = Queue()

		service._queue.flush()
		cls._flush_observations()
		cls._observe(resource, received.put)
		transport = patch.object(o.services.Transport, 'send', side_effect=partial(cls._block, entered, release, 1000004))
		transport.start()

		try:
			service.submit([1000004], is_local=True)
			assert entered.wait(timeout=5)

			with ThreadPoolExecutor(max_workers=4) as pool:
				jobs = [pool.submit(cls._publish_many, base) for base in bases]

				for job in jobs:
					job.result(timeout=3)

			assert received.empty()
			release.set()
			service._queue.flush()
			cls._flush_observations()

			assert received.get_nowait() == dict.fromkeys(expected, a.DataManager.CHANGED)
			assert received.empty()
		finally:
			release.set()
			service._queue.flush()
			cls._flush_observations()
			transport.stop()
			cls._release(resource)

	# A callback error must not prevent other callbacks or later batches.
	# ----------------------------------------------------------------------
	@classmethod
	def test_callback_failure(cls):
		service  = o.services.ObjectChangeQueue
		first    = a.Resource({1000005})
		second   = a.Resource({1000005})
		failure  = Mock(side_effect=ValueError('subscriber failed'))
		received = Mock()

		service._queue.flush()
		cls._flush_observations()
		cls._observe(first, failure)
		cls._observe(second, received)

		try:
			for _ in range(2):
				service.submit([1000005], is_local=True)
				service._queue.flush()
				cls._flush_observations()

			assert failure.call_count == 1
			assert received.call_count == 2
			assert received.call_args.args == ({1000005: a.DataManager.CHANGED},)
		finally:
			cls._release(first)
			cls._release(second)

	# Reentrant registration starts receiving future batches without deadlock.
	# ----------------------------------------------------------------------
	@classmethod
	def test_reentrant_registration(cls):
		service  = o.services.ObjectChangeQueue
		first    = a.Resource({1000006})
		second   = a.Resource({1000007})
		service._queue.flush()
		cls._flush_observations()
		asyncio.run(cls._replace_resource(first, second, service))
		service._queue.flush()
		cls._flush_observations()


	# Hand off the native batch unchanged and preserve its source flag.
	# ----------------------------------------------------------------------
	@classmethod
	def test_native_batch_handoff(cls):
		service = o.services.ObjectChangeQueue
		ids     = [11, 11, 22]

		service._queue.flush()
		cls._flush_observations()

		with patch.object(service._queue, 'submit') as submit:
			service.submit(ids, is_local=False)
			submit.assert_called_once_with(ids, group=False, accumulate=False)
			assert submit.call_args.args[0] is ids

			submit.reset_mock()
			service.submit(ids, is_local=True)
			submit.assert_called_once_with(ids, group=True, accumulate=True)
			assert submit.call_args.args[0] is ids

	# Cache corruption is fatal even though the Core queue catches callbacks.
	# ----------------------------------------------------------------------
	@classmethod
	def test_cache_invalidation_failure_is_fatal(cls):
		code = '''
import tempfile

from types import SimpleNamespace
from unittest.mock import patch

from almasi import o

with tempfile.TemporaryDirectory() as directory:
	type(o).__app__ = SimpleNamespace(__lib_path__=directory)
	o.start()
	service = o.services.ObjectChangeQueue
	service._queue.flush()
	cls._flush_observations()

	with patch.object(o.services.Cache, 'invalidate', side_effect=RuntimeError('cache failure probe')):
		service.submit([11], is_local=False)
		service._queue.flush()
		cls._flush_observations()

	print('continued')
'''
		result = subprocess.run(
			[sys.executable, '-c', code],
			capture_output = True,
			text           = True,
			timeout        = 30,
		)

		assert result.returncode == 1, result
		assert 'Critical cache invalidation failure' in result.stderr
		assert 'cache failure probe' in result.stderr
		assert 'continued' not in result.stdout

	# Invalidate a real atomic value without joining another thread's write batch.
	# ----------------------------------------------------------------------
	@classmethod
	def test_remote_invalidation_during_write(cls):
		service = o.services.ObjectChangeQueue
		service._queue.flush()
		cls._flush_observations()
		state = cls._patch_runtime()

		try:
			memory = o.services.Memory
			atom   = o.Int(1)
			key    = f'{atom.__proto__}.__value__'

			memory.set(key, 42, [])
			service._queue.flush()
			cls._flush_observations()

			with memory.write() as batch:
				batch.set(key, 99, [])
				service.submit([atom.id], is_local=False)
				service._queue.flush()
				cls._flush_observations()

				assert atom.__value__ == 42
				assert memory.get(key) == 99
				batch.set(key, 42, [])

			assert memory.get(key) == atom.__value__ == 42
		finally:
			service._queue.flush()
			cls._flush_observations()
			cls._restore_runtime(state)
