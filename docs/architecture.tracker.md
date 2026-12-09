# Architecture: O read and write tracking

**Status:** Resource migration, O PR #26. Shared public contracts belong to
[Core Resources](https://github.com/WordWield/almasi.a/blob/master/docs/architecture.resources.md).

Applications access persistent state through the [public O object API](architecture.public_api.md).
Do not bypass it using Memory, Zone, raw storage or internal object attributes
and expect automatic read dependencies.

## Public tracking API

```python
from almasi import a, o

# After starting an ontology.
with a.services.Tracker.track_reads() as resource:
	value = o.V.some_field

resource.subscribe(print)
try:
	with a.services.Tracker.track_reads(resource):
		value = o.V.some_field
finally:
	resource.unsubscribe()

with a.services.Tracker.track_writes() as writes:
	o.V.some_field = 'updated'
```

Both context managers accept an optional existing Resource and yield it or a
new Resource. On successful exit they replace its observed_ids with a set.
Unchanged IDs preserve registration; changed IDs unsubscribe and resubscribe
the same callback when nonempty. During the scope, previous IDs remain.
Exceptions preserve previous dependencies; handling already committed writes
inside a subsequently failed write scope is unresolved. Nested matching scopes
collect independently; thread and asyncio task contexts are isolated.
Read and write scopes are independent. The API does not accept a caller-owned
list, cache a value, or validate a computed result against intervening writes.

O supplies ObjectManager as a direct DataManager subclass. It installs
ObjectReadTracking through Core Installer, and records successful local
MemoryBatch submissions synchronously by temporarily replacing
Memory.submit_changes. Remote and aborted writes are not recorded. Normal
delivery is attempted even if recording fails; the last write scope restores
direct submission. No write interception is added to individual object
mutators. Installer failures log CRITICAL and terminate with status 1;
the O write hook is not an Installer.

## Read interception mechanism

ObjectReadTracking temporarily installs only the instrumentation needed to observe reads:

- **Fields:** `DynamicClassAttribute` intercepts cached accesses and cache misses while preserving normal set/delete behavior without logging writes.
- **Collections:** descriptors around `__items__` observe list/dictionary indexing, iteration, membership and length; dictionary membership also uses `Dict.__contains__` interception.
- **Dynamic fields:** `TMeta.__publish_field__` instruments fields published while tracking is active.
- **Conversion:** public `to_data()` and `to_data_shallow()` calls record their receivers; nested conversion records the traversed entities. `to_json()` uses the data conversion path.
- **Serialization and rendering:** `Serializer._serialize_instance()` and `Tree._render_node()` observe participating entities.
- **Class enumeration:** `Class.__instances__()` and `Class.__subclasses__()` record their owning class, including an empty result.
- **Existence checks:** `Entity.exists(...)` tracks a requested/prospective identity, or the root identity for route-style queries. This is infrastructure observation, not a general application API.

Original class attributes/descriptors are restored when the last read scope closes. No write interceptors are installed on `T.__setattr__`, `T.__delattr__`, collection saves, constructors, class mutators, or route operations.

Direct atom conversion, some schema reflection, custom rendering callbacks and administrative authorization remain outside fully verified read coverage. Observing a method does not prove that every dependency of an arbitrary computation is recorded.


## Dependency correctness

The necessary condition within one ontology is that a committed mutation
capable of changing a result intersects the IDs recorded for the previous
result. Notifications are asynchronous invalidation hints, not value snapshots.
See [change delivery](architecture.sync.md). A read trace may also include
reads performed by mutation logic. Integer IDs are not globally unique
across forks yet; combined observation of independent stores is not guaranteed.
No new ID qualification scheme is implemented.

## Verification and diagnostics

Run the native suite with `python root/test.py`.
See test_tracker.py, test_tracker_public_api.py, test_tracker_transparency.py,
test_tracker_writes.py, test_write_tracking.py, test_object_read_tracking.py
and test_resource.py under root/tests.

```bash
python root/tests/_test_performance_tracker.py --workload expanded
python root/tests/_test_performance_write_tracking.py --mode native
python root/tests/_test_performance_write_tracking.py --mode stub
python root/tests/_test_performance_write_tracking.py --mode tracked
```

The tracking benchmark measures native versus read-tracked operations;
the write diagnostic measures storage/commit submission with the real queue,
a no-op producer, or an active write scope. No network latency is implied.

## Controller invocation boundary

`await controller.__invoke__(method_name, resource, **arguments)` observes the
operation body and directly returned O values, not infrastructure conversions.
`o.services.Id.track_creations()` is a synchronous framework context manager
that yields a set of newly allocated instance IDs; its scope must not span an
await. It records instance ID mappings created in that thread, including nested
scopes, not class mappings or writes to existing instances. Controller uses it
only around synchronous input conversion, then removes these IDs before
publishing the collected dependencies. It is not a transaction or a substitute
for committed write tracking. Ordinary invocations need no creation scope.
