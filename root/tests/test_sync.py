# ==============================================================================
# TEST SYNC
# ==============================================================================
# PURPOSE:
# Verify committed local/remote delivery, isolation, and LMDB integration.
#
# RESPONSIBILITY BOUNDARIES:
# Owns: Assertions for Changes delivery and transaction integration.
# Delegates: Notification matching and listener delivery to production code.
# ==============================================================================

import threading
from concurrent.futures import ThreadPoolExecutor
from functools          import partial
from queue              import Empty, Queue
from types              import SimpleNamespace
from unittest.mock      import Mock, patch

from almasi import o


class TestSync(o.Tester):

	# ======================================================================
	# PRIVATE METHODS
	# ======================================================================

	# Give each test an isolated Changes service using the real Core queue.
	# ----------------------------------------------------------------------
	@classmethod
	def _create_changes(cls):
		service_type = type('ChangesTest', (type(o.services.Changes),), {'_update': cls._update_test})
		service      = service_type()

		service._test_stop         = object()
		service._test_finished     = threading.Event()
		service._test_is_finishing = False

		service.initialize()

		return service

	# Recognize a test drain marker without changing ordinary O delivery.
	# ----------------------------------------------------------------------
	@staticmethod
	def _update_test(service, identifiers, local=True):
		if local is service._test_stop:
			service._test_finished.set()
		else:
			type(o.services.Changes)._update(service, identifiers, local)

	# Drain earlier notifications through the real worker without a shutdown API.
	# ----------------------------------------------------------------------
	@classmethod
	def _finish(cls, changes):
		if not changes._test_is_finishing:
			changes._test_is_finishing = True
			changes._queue.submit([0], group=changes._test_stop)

		assert changes._test_finished.wait(5), 'Changes queue did not drain'

	# Capture IDs and the actual delivery thread for worker-boundary assertions.
	# ----------------------------------------------------------------------
	@classmethod
	def _record_thread(cls, received, identifiers):
		received.put((identifiers, threading.get_ident()))

	# Record the unmodified native batch at Memory's commit publication boundary.
	# ----------------------------------------------------------------------
	@classmethod
	def _record_publication(cls, events, identifiers, local=True):
		events.append(('publish', identifiers, local))

	# Hold delivery while committed publications accumulate on the real queue.
	# ----------------------------------------------------------------------
	@classmethod
	def _block(cls, entered, release, identifiers):
		entered.set()
		assert release.wait(timeout=5), 'Changes worker did not resume'

	# Preserve the blocked notification before later queued publications arrive.
	# ----------------------------------------------------------------------
	@classmethod
	def _block_and_record(cls, entered, release, received, identifiers):
		cls._block(entered, release, identifiers)
		received.append(identifiers)

	# Publish independent transaction batches from concurrent producer threads.
	# ----------------------------------------------------------------------
	@classmethod
	def _write_transaction(cls, changes, pending, transaction):
		for identifier in range(transaction * 10, transaction * 10 + 5):
			pending.setdefault(transaction, []).append(identifier)

		changes.publish_change(pending.pop(transaction), local=True)

	# Exercise a sustained concurrent burst without losing any committed owner.
	# ----------------------------------------------------------------------
	@classmethod
	def _write_many(cls, changes, pending, barrier, worker):
		barrier.wait(timeout=5)

		for index in range(40):
			identifier  = worker * 1000 + index + 1
			transaction = worker * 1000 + index

			pending.setdefault(transaction, []).append(identifier)
			changes.publish_change(pending.pop(transaction), local=True)

	# Replace the current listener reentrantly through its cancellation handle.
	# ----------------------------------------------------------------------
	@classmethod
	def _replace_subscription(cls, changes, handles, first, second, identifiers):
		handles.pop()()
		changes.subscribe(second.put)
		first.put(identifiers)

	# Keep commit publication progressing while a receiver is blocked.
	# ----------------------------------------------------------------------
	@classmethod
	def _write_while_blocked(cls, changes, pending):
		for transaction in range(400, 600):
			pending.setdefault(transaction, []).append(transaction + 1000)
			changes.publish_change(pending.pop(transaction), local=True)

	# Read the actual committed LMDB value from the notification worker.
	# ----------------------------------------------------------------------
	@classmethod
	def _observe_memory(cls, received, memory, key, identifiers):
		received.put((identifiers, memory.get(key)))

	# Replace a listener while an earlier resource is delivering its update.
	# ----------------------------------------------------------------------
	@classmethod
	def _replace_listener(cls, changes, cancel, received, changed):
		cancel()
		changes.subscribe({2}, received.append)

	# ======================================================================
	# PUBLIC METHODS
	# ======================================================================

	# Commit publishes deduplicated IDs outside the writer thread.
	# ----------------------------------------------------------------------
	@classmethod
	def test_committed_change(cls):
		pending = {}
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(partial(cls._record_thread, results))
			pending.setdefault(7, []).append(11)
			pending.setdefault(7, []).append(11)
			pending.setdefault(7, []).append(22)
			changes.publish_change(pending.pop(7), local=True)

			ids, thread_id = results.get(timeout=2)
			assert ids == frozenset({11, 22})
			assert thread_id != threading.get_ident()
			assert pending == {}
		finally:
			cls._finish(changes)

	# A real worker coalesces adjacent events without crossing origin boundaries.
	# ----------------------------------------------------------------------
	@classmethod
	def test_coalesced_publication_order(cls):
		changes   = o.services.Changes
		entered   = threading.Event()
		release   = threading.Event()
		received  = Queue()
		forwarded = Queue()

		# Hold the existing worker while committed notifications accumulate.
		# --------------------------------------------------------------
		blocker  = changes.subscribe({1000001}, partial(cls._block, entered, release))
		listener = changes.subscribe({11, 22, 33, 44, 55}, received.put)
		sender   = changes.subscribe({11, 22, 33, 44, 55}, forwarded.put, local_only=True)

		try:
			changes.publish_change([1000001])
			assert entered.wait(timeout=5), 'Changes worker did not enter callback'

			changes.publish_change([11, 11])
			changes.publish_change([22])
			changes.publish_change([33], local=False)
			changes.publish_change([44])
			changes.publish_change(None)
			changes.publish_change([55])
			release.set()

			assert [received.get(timeout=5) for _ in range(3)] == [
				frozenset({11, 22}),
				frozenset({33}),
				None,
			]
			assert [forwarded.get(timeout=5) for _ in range(2)] == [
				frozenset({11, 22}),
				None,
			]
			assert received.empty() and forwarded.empty()
		finally:
			release.set()
			blocker()
			listener()
			sender()

	# A new subscriber observes future writes, not old unobserved commits.
	# ----------------------------------------------------------------------
	@classmethod
	def test_unobserved_local_changes_are_not_replayed(cls):
		changes  = cls._create_changes()
		received = Queue()

		try:
			changes.publish_change([11])
			callback = changes.subscribe(received.put)
			changes.publish_change([22])
			assert received.get(timeout=2) == frozenset({22})
			callback()
			changes.publish_change([33])
			changes.subscribe(received.put)
			changes.publish_change([44])
			assert received.get(timeout=2) == frozenset({44})
			assert received.empty()
		finally:
			cls._finish(changes)


	# Remote changes invalidate cached objects even without subscribers.
	# ----------------------------------------------------------------------
	@classmethod
	def test_unobserved_remote_change_invalidates_cache(cls):
		changes         = cls._create_changes()
		owner_id        = 1000002
		cache           = o.services.Cache.entities
		original        = cache.get(owner_id)
		changed         = threading.Event()
		cache[owner_id] = SimpleNamespace(__invalidate__=changed.set)

		try:
			changes.publish_change([owner_id], local=False)
			assert changed.wait(timeout=2), 'Remote invalidation was skipped'
		finally:
			if original is None:
				cache.pop(owner_id, None)
			else:
				cache[owner_id] = original

			cls._finish(changes)

	# Pending IDs must remain invisible until the outer commit publishes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_no_precommit_publication(cls):
		pending = {}
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(results.put)
			pending.setdefault(10, []).append(19)
			pending.setdefault(10, []).append(23)
			assert pending[10] == [19, 23]

			try:
				unexpected = results.get(timeout=0.05)
			except Empty:
				unexpected = None

			assert unexpected is None
			changes.publish_change(pending.pop(10), local=True)
			assert results.get(timeout=2) == frozenset({19, 23})
		finally:
			cls._finish(changes)

	# Both IPC and local commits reach subscribers through the same worker.
	# ----------------------------------------------------------------------
	@classmethod
	def test_single_local_remote_dispatch(cls):
		pending    = {}
		changes    = cls._create_changes()
		published  = Queue()
		subscribed = Queue()
		transport    = SimpleNamespace(
			send = partial(cls._record_thread, published),
		)

		try:
			changes.subscribe(transport.send, local_only=True)
			changes.subscribe(partial(cls._record_thread, subscribed))

			pending.setdefault(90001, []).append(90002)
			changes.publish_change(pending.pop(90001), local=True)

			local_out, local_thread     = published.get(timeout=2)
			local_in, subscriber_thread = subscribed.get(timeout=2)
			assert local_out == local_in == frozenset({90002})
			assert local_thread == subscriber_thread != threading.get_ident()

			changes.publish_change(frozenset({90003}), local=False)

			remote_in, remote_thread = subscribed.get(timeout=2)
			assert remote_in == frozenset({90003})
			assert remote_thread == local_thread
			assert published.empty()
		finally:
			cls._finish(changes)
	# Rollback removes pending IDs and never publishes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_abort(cls):
		pending = {}
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(results.put)
			pending.setdefault(20, []).append(17)
			pending.pop(20, None)
			assert pending == {}

			try:
				unexpected = results.get(timeout=0.15)
			except Empty:
				unexpected = None

			assert unexpected is None
		finally:
			cls._finish(changes)

	# None requests full invalidation for every subscriber.
	# ----------------------------------------------------------------------
	@classmethod
	def test_full_invalidation(cls):
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(results.put)
			changes.publish_change(None, local=True)
			assert results.get(timeout=2) is None
		finally:
			cls._finish(changes)


	# Global subscribers see every owner; selective subscribers see only
	# the intersection with the changed IDs, never unrelated owners.
	# ----------------------------------------------------------------------
	@classmethod
	def test_filtered_and_global_subscriptions(cls):
		pending  = {}
		changes  = cls._create_changes()
		global_q = Queue()
		filter_q = Queue()
		other_q  = Queue()

		try:
			changes.subscribe(global_q.put)
			changes.subscribe({11, 33}, filter_q.put)
			changes.subscribe({77}, other_q.put)

			for id in (11, 22, 33):
				pending.setdefault(801, []).append(id)

			changes.publish_change(pending.pop(801), local=True)

			assert global_q.get(timeout=2) == frozenset({11, 22, 33})
			assert filter_q.get(timeout=2) == frozenset({11, 33})

			try:
				unexpected = other_q.get(timeout=0.05)
			except Empty:
				unexpected = None

			assert unexpected is None
		finally:
			cls._finish(changes)

	# None invalidates all subscribers, including empty subscriptions.
	# ----------------------------------------------------------------------
	@classmethod
	def test_filtered_full_invalidation(cls):
		changes   = cls._create_changes()
		global_q  = Queue()
		filtered  = Queue()
		empty_ids = Queue()

		try:
			changes.subscribe(global_q.put)
			changes.subscribe(frozenset({55}), filtered.put)
			changes.subscribe(set(), empty_ids.put)
			changes.publish_change(None, local=True)

			for result in (global_q, filtered, empty_ids):
				assert result.get(timeout=2) is None
		finally:
			cls._finish(changes)

	# Snapshot the watched set and update the existing handle without duplication.
	# ----------------------------------------------------------------------
	@classmethod
	def test_filtered_subscription_snapshot_and_replace(cls):
		pending  = {}
		changes  = cls._create_changes()
		global_q = Queue()
		results  = Queue()
		watched  = {101}

		try:
			changes.subscribe(global_q.put)
			callback = changes.subscribe(watched, results.put)
			assert callable(callback)

			watched.clear()
			watched.add(102)
			pending.setdefault(803, []).append(101)
			changes.publish_change(pending.pop(803), local=True)

			assert global_q.get(timeout=2) == frozenset({101})
			assert results.get(timeout=2) == frozenset({101})

			callback()
			callback = changes.subscribe({102}, results.put)
			pending.setdefault(804, []).append(101)
			pending.setdefault(804, []).append(102)
			changes.publish_change(pending.pop(804), local=True)

			assert global_q.get(timeout=2) == frozenset({101, 102})
			assert results.get(timeout=2) == frozenset({102})

			try:
				unexpected = results.get(timeout=0.05)
			except Empty:
				unexpected = None

			assert unexpected is None
		finally:
			cls._finish(changes)

	# Canceling a selective subscription stops further notifications,
	# while a global callback continues to receive the same changes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_filtered_unsubscribe(cls):
		pending  = {}
		changes  = cls._create_changes()
		global_q = Queue()
		filtered = Queue()

		try:
			changes.subscribe(global_q.put)
			callback = changes.subscribe({121}, filtered.put)
			callback()

			pending.setdefault(805, []).append(121)
			changes.publish_change(pending.pop(805), local=True)
			assert global_q.get(timeout=2) == frozenset({121})

			try:
				unexpected = filtered.get(timeout=0.05)
			except Empty:
				unexpected = None

			assert unexpected is None
		finally:
			cls._finish(changes)
	# Preserve the callback keyword and reject unsupported ID collections.
	# ----------------------------------------------------------------------
	@classmethod
	def test_subscription_arguments(cls):
		pending = {}
		changes = cls._create_changes()
		results = Queue()

		try:
			callback = changes.subscribe(callback=results.put)
			assert callable(callback)
			pending.setdefault(807, []).append(141)
			changes.publish_change(pending.pop(807), local=True)
			assert results.get(timeout=2) == frozenset({141})

			failed = False

			try:
				changes.subscribe([141], results.put)
			except TypeError:
				failed = True

			assert failed
		finally:
			cls._finish(changes)

	# Cancel excludes a registration from future dispatch.
	# ----------------------------------------------------------------------
	@classmethod
	def test_unsubscribe(cls):
		pending  = {}
		changes  = cls._create_changes()
		results  = Queue()
		callback = changes.subscribe(results.put)

		try:
			callback()
			pending.setdefault(40, []).append(81)
			changes.publish_change(pending.pop(40), local=True)

			try:
				unexpected = results.get(timeout=0.1)
			except Empty:
				unexpected = None

			assert unexpected is None
		finally:
			cls._finish(changes)

	# A discarded batch cannot leak IDs into the next publication.
	# ----------------------------------------------------------------------
	@classmethod
	def test_transaction_id_reuse(cls):
		pending = {}
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(results.put)
			pending.setdefault(45, []).append(1)
			pending.pop(45, None)
			pending.setdefault(45, []).append(2)
			changes.publish_change(pending.pop(45), local=True)
			assert results.get(timeout=2) == frozenset({2})
		finally:
			cls._finish(changes)

	# Subscriber failures are logged without interrupting later deliveries.
	# ----------------------------------------------------------------------
	@classmethod
	def test_failing_subscriber(cls):
		pending = {}
		changes = cls._create_changes()
		results = Queue()
		errors  = []

		try:
			with patch('logging.exception', side_effect=errors.append):
				changes.subscribe(Mock(side_effect=ValueError('Expected subscriber failure')))
				changes.subscribe(results.put)

				for txn, id in ((50, 41), (51, 42)):
					pending.setdefault(txn, []).append(id)
					changes.publish_change(pending.pop(txn), local=True)
					assert results.get(timeout=2) == frozenset({id})

				cls._finish(changes)

			assert errors == ['Subscription callback failed'] * 2
		finally:
			cls._finish(changes)

	# Concurrent publishers keep their ID batches independent.
	# ----------------------------------------------------------------------
	@classmethod
	def test_concurrent_transactions(cls):
		pending = {}
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(results.put)

			with ThreadPoolExecutor(max_workers=4) as pool:
				list(pool.map(partial(cls._write_transaction, changes, pending), range(1, 5)))

			seen = set()

			for index in range(4):
				seen.update(results.get(timeout=2))
				if len(seen) == 20:
					break

			expected = (
				set(range(10, 15)) |
				set(range(20, 25)) |
				set(range(30, 35)) |
				set(range(40, 45))
			)
			assert seen == expected
		finally:
			cls._finish(changes)

	# Nested MemoryBatch writes publish once after the outer commit.
	# ----------------------------------------------------------------------
	@classmethod
	def test_memory_batch_uses_lmdb_transaction_id(cls):
		state   = cls._patch_runtime()
		memory  = o.services.Memory
		changes = memory.sync
		events  = []

		memory.sync = SimpleNamespace(
			publish_change = partial(cls._record_publication, events),
		)

		try:
			with memory.write() as batch:
				memory.set('changes/first', 1, 101)

				with memory.write() as nested:
					assert nested is batch
					memory.set('changes/second', 2, 202)

			assert events == [('publish', [101, 202], True)]
		finally:
			memory.sync = changes
			cls._restore_runtime(state)

	# Aborted MemoryBatch discards its IDs without publication.
	# ----------------------------------------------------------------------
	@classmethod
	def test_memory_batch_abort(cls):
		state   = cls._patch_runtime()
		memory  = o.services.Memory
		changes = memory.sync
		events  = []

		memory.sync = SimpleNamespace(
			publish_change = partial(cls._record_publication, events),
		)

		try:
			try:
				with memory.write() as batch:
					memory.set('changes/rolled_back', 3, 303)
					Mock(side_effect=ValueError('Rollback'))()
			except ValueError as error:
				assert str(error) == 'Rollback'

			assert events == []
			assert memory.get('changes/rolled_back') is o.Undefined
		finally:
			memory.sync = changes
			cls._restore_runtime(state)

	# A blocked worker receives a new publication without a wake timer.
	# ----------------------------------------------------------------------
	@classmethod
	def test_delivery_after_idle(cls):
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(results.put)
			changes.publish_change([71], local=True)
			assert results.get(timeout=2) == frozenset({71})
		finally:
			cls._finish(changes)

	# Repeated publications wake the blocking queue reader.
	# ----------------------------------------------------------------------
	@classmethod
	def test_repeated_delivery(cls):
		changes = cls._create_changes()
		results = Queue()

		try:
			changes.subscribe(results.put)

			for id in range(1, 21):
				changes.publish_change([id], local=True)
				assert results.get(timeout=2) == frozenset({id})
		finally:
			cls._finish(changes)

	# A burst of commits must deliver each publication without losing IDs.
	# ----------------------------------------------------------------------
	@classmethod
	def test_burst_delivery(cls):
		pending = {}
		changes = cls._create_changes()
		results = []

		try:
			changes.subscribe(results.append)

			for txn in range(1000):
				pending.setdefault(txn, []).append(txn + 1)
				changes.publish_change(pending.pop(txn), local=True)

			cls._finish(changes)

			ids = set()

			for batch in results:
				ids.update(batch)

			assert ids == set(range(1, 1001))
		finally:
			cls._finish(changes)


	# Concurrent writers must deliver every committed owner ID exactly once
	# without leaking aborted transaction records.
	# ----------------------------------------------------------------------
	@classmethod
	def test_many_concurrent_commits(cls):
		pending  = {}
		changes  = cls._create_changes()
		received = []
		barrier  = threading.Barrier(6)

		try:
			changes.subscribe(received.append)

			with ThreadPoolExecutor(max_workers=6) as pool:
				list(pool.map(partial(cls._write_many, changes, pending, barrier), range(6)))

			cls._finish(changes)

			observed = set()

			for batch in received:
				assert isinstance(batch, frozenset)
				observed.update(batch)

			expected = {
				worker * 1000 + index + 1
				for worker in range(6)
				for index in range(40)
			}
			assert observed == expected
			assert pending == {}
			assert changes._test_finished.is_set()
		finally:
			cls._finish(changes)
	# Callbacks may change subscriptions during delivery without deadlock.
	# A listener added to the same resource waits for its next update.
	# ----------------------------------------------------------------------
	@classmethod
	def test_subscriber_reentrancy(cls):
		pending = {}
		changes = cls._create_changes()
		first   = Queue()
		second  = Queue()

		handles = []

		try:
			handles.append(changes.subscribe(partial(cls._replace_subscription, changes, handles, first, second)))
			pending.setdefault(304, []).append(111)
			changes.publish_change(pending.pop(304), local=True)
			assert first.get(timeout=2) == frozenset({111})

			pending.setdefault(305, []).append(112)
			changes.publish_change(pending.pop(305), local=True)
			assert second.get(timeout=2) == frozenset({112})

			try:
				unexpected = first.get(timeout=0.1)
			except Empty:
				unexpected = None

			assert unexpected is None
		finally:
			cls._finish(changes)

	# Later resources use their live listeners, excluding canceled registrations.
	# ----------------------------------------------------------------------
	@classmethod
	def test_reentrant_cross_resource_subscriptions(cls):
		changes  = cls._create_changes()
		existing = []
		canceled = []
		added    = []

		try:
			# Register the earlier group before the later group.
			# ----------------------------------------------------------------------
			actions = []
			changes.subscribe({1}, actions.append)
			changes.subscribe({2}, existing.append)
			cancel = changes.subscribe({2}, canceled.append)
			changes.subscribe({1}, partial(cls._replace_listener, changes, cancel, added))

			changes._dispatch(frozenset({1, 2}))

			assert actions  == [frozenset({1})]
			assert existing == [frozenset({2})]
			assert canceled == []
			assert added    == [frozenset({2})]

			changes._dispatch(frozenset({2}))

			assert existing == [frozenset({2})] * 2
			assert canceled == []
			assert added    == [frozenset({2})] * 2
		finally:
			cls._finish(changes)

	# A blocked subscriber must not hold the writer's transaction path.
	# Confirmations queued during a callback must arrive after it resumes.
	# ----------------------------------------------------------------------
	@classmethod
	def test_slow_subscriber_does_not_block_writes(cls):
		pending  = {}
		changes  = cls._create_changes()
		entered  = threading.Event()
		release  = threading.Event()
		received = []

		try:
			changes.subscribe(partial(cls._block_and_record, entered, release, received))
			pending.setdefault(399, []).append(1399)
			changes.publish_change(pending.pop(399), local=True)
			assert entered.wait(timeout=2)

			with ThreadPoolExecutor(max_workers=1) as pool:
				result = pool.submit(cls._write_while_blocked, changes, pending)
				result.result(timeout=3)

			assert not release.is_set()
			release.set()
			cls._finish(changes)

			observed = set()

			for batch in received:
				observed.update(batch)

			assert observed == set(range(1399, 1600))
		finally:
			release.set()
			cls._finish(changes)

	# Registering the same callback twice creates independent subscriptions.
	# ----------------------------------------------------------------------
	@classmethod
	def test_independent_duplicate_callback_registrations(cls):
		changes  = cls._create_changes()
		received = Queue()

		try:
			first  = changes.subscribe({1001}, received.put)
			second = changes.subscribe({1002}, received.put)

			assert first is not second
			first()
			changes.publish_change([1001, 1002])
			assert received.get(timeout=2) == frozenset({1002})
			assert received.empty()
		finally:
			cls._finish(changes)

	# A local-only handle keeps its filter update and never echoes remote IPC.
	# ----------------------------------------------------------------------
	@classmethod
	def test_local_only_scope_replacement_and_cancel(cls):
		changes   = cls._create_changes()
		forwarded = Queue()

		try:
			handle = changes.subscribe({2001}, forwarded.put, local_only=True)
			handle()
			handle = changes.subscribe({2002}, forwarded.put, local_only=True)
			changes.publish_change([2001], local=True)
			changes.publish_change([2002], local=False)
			changes.publish_change([2002], local=True)
			assert forwarded.get(timeout=2) == frozenset({2002})

			handle()
			changes.publish_change([2002], local=True)
			assert forwarded.empty()
		finally:
			cls._finish(changes)

	# Equivalent raw observations share one source without sharing handles.
	# ----------------------------------------------------------------------
	@classmethod
	def test_shared_raw_observation(cls):
		changes = cls._create_changes()
		events  = []
		first   = changes.subscribe({7, 8}, events.append)
		second  = changes.subscribe({8, 7}, events.append)
		local   = changes.subscribe({7, 8}, events.append, local_only=True)

		try:
			assert first is not second
			assert len(changes._resources) == 2

			changes._dispatch(frozenset({7}), local=False)
			assert events == [frozenset({7})] * 2

			first()
			assert len(changes._resources) == 2
			events.clear()

			changes._dispatch(frozenset({8}))
			assert events == [frozenset({8})] * 2

			second()
			assert len(changes._resources) == 1
			local()
			assert not changes._resources
			assert not changes._by_id
		finally:
			first()
			second()
			local()
			cls._finish(changes)

	# Preserve registration order and matching scope through the sparse index.
	# ----------------------------------------------------------------------
	@classmethod
	def test_sparse_resource_dispatch(cls):
		changes  = cls._create_changes()
		received = []
		handles  = []

		try:
			for identifier in range(64):
				handles.append(changes.subscribe({identifier}, received.append))

			changes._dispatch(frozenset({31, 7, 52}))
			assert received == [frozenset({7}), frozenset({31}), frozenset({52})]

			handles[31]()
			received.clear()
			changes._dispatch(frozenset({31, 7, 52}))
			assert received == [frozenset({7}), frozenset({52})]
		finally:
			for handle in handles:
				handle()

			cls._finish(changes)

	# A real LMDB commit must be visible to subscribers running on the
	# worker thread, after the writer has finished the transaction.
	# ----------------------------------------------------------------------
	@classmethod
	def test_real_memory_commit_visibility(cls):
		state    = cls._patch_runtime()
		memory   = o.services.Memory
		original = memory.sync
		changes  = cls._create_changes()
		results  = Queue()
		key      = 'changes/correctness/committed'

		try:
			memory.sync = changes
			changes.subscribe(partial(cls._observe_memory, results, memory, key))
			memory.set(key, 42, 1701)

			assert results.get(timeout=2) == (frozenset({1701}), 42)
		finally:
			memory.sync = original
			cls._finish(changes)
			cls._restore_runtime(state)



if __name__ == '__main__':
	TestSync.run()
