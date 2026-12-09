# Architecture: O committed change delivery

O uses the shared [Core Resource contract](https://github.com/WordWield/almasi.a/blob/master/docs/architecture.resources.md).
The former Sync/Changes service, O Tracker and Computed resource are removed.

| Owner | Responsibility |
| --- | --- |
| MemoryBatch | Accumulate explicit changed-owner IDs and submit after successful outermost LMDB commit |
| ObjectChangeQueue | Origin-dependent delivery using one independent Core ChangeQueue per started O runtime |
| Transport | Forward local invalidations to peers sharing the same LMDB path |
| Cache | Invalidate existing entities for remote changes before notification |
| ObjectManager | Match integer IDs and emit CHANGED mappings using inherited DataManager |
| Core Resource | Own observed IDs, one callback and subscription lifetime |
| Core Tracker | Collect scoped identities, not cached computed values |

Memory.submit_changes is bound to ObjectChangeQueue.submit outside write
tracking. Nested writes share the outer transaction within one thread.
Each thread owns its read and write batches; other threads see committed LMDB
snapshots rather than staged writes. Transaction scopes must remain synchronous
and in their owning thread; do not suspend a scope across an await. Rollback discards
notifications, clears tracked Zone caches, restores affected canonical identities,
and invalidates affected live object values against committed LMDB. Existing
changed-owner IDs identify aborted births; only removed canonical objects are
retained separately until the open write batch finishes. The same cache invalidation
restores committed class field views and instance values after rollback or remote
changes, with dictionary key indexes refreshed after their dependencies. Inherited
field defaults reuse the inherited type during class publication.
A post-commit submission failure
raises RuntimeError('LMDB committed; ObjectChangeQueue submission failed');
the database has already committed.

ObjectChangeQueue.submit(changes, is_local: bool) accepts native committed
list/set/frozenset batches or None (full invalidation), transferring the
batch without producer-side copying. Empty batches do not enqueue. Its
private Core queue coalesces adjacent same-origin batches with the inherited
100 ms accumulation window when a local batch starts a burst. Already
coalesced remote batches skip a new wait if they start a burst, but do not
interrupt an existing wait. Local and remote groups remain distinct; one
worker and one FIFO path serve both inputs and both outputs. Local delivery
calls Transport.send (a no-op without an active connection for the current
store), remote delivery invalidates Cache without echo. Both then call
ObjectManager.receive_updates. A remote cache invalidation failure logs
and exits with status 1. No per-write delivery or durable replay guarantee.

## Observe an O identity

```python
from almasi import a, o

with a.services.Tracker.track_reads() as resource:
	value = o.V.some_field

resource.subscribe(print)
try:
	o.V.some_field = 'new'
finally:
	resource.unsubscribe()
```

Use the Resource to observe identities rather than invoking O infrastructure
directly. The callback receives a mapping of matching IDs to
a.DataManager.CHANGED. O has no initial mapping; None matches all observed
integer IDs, not file paths. Current native ID-only events do not distinguish
ADDED or REMOVED. Callbacks execute on the delivery worker; reread the data
source and keep callback work bounded. Resource logs and suppresses ordinary
callback exceptions. Unsubscribe is idempotent, does not erase observed IDs
and does not wait for a callback already in progress.

There is no global subscription, local_only filter, returned cancellation
function, shared multi-listener Computed cache or synchronous conflict
detection. Core owns subscription registration across all loaded data sources.
Numeric ID collisions between independent O forks remain an explicitly
deferred correctness issue.

Startup and IPC are described in [forks](architecture.fork.md) and
[Transport](architecture.transport.md). Verification: test_object_change_queue.py,
test_resource.py, test_write_tracking.py and test_transport.py.

## Diagnostics

```bash
python root/tests/_test_performance_sync.py
python root/tests/_test_performance_sync_overhead.py
python root/tests/_test_performance_sync_overhead.py --size 300 --dispatch
```

The historical filenames remain the benchmark entry points. Modes measure
stubbed submission, real worker delivery, paused worker and active Resources;
the delivery script measures callback and IPC peer receipt latency.
Sparse/dense dispatch uses real ObjectManager matching. Independent delivery
to 32 Resources and unchanged dependency refresh are not the previous
multi-listener Computed cache metrics and must not be reported as identical
historical cases. No benchmark is a global latency guarantee.
