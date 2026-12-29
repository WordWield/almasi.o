# Architecture: Public API of O

**Status:** Normative boundary for applications; observation coverage describes the current implementation and must be verified by tests.
**Companions:** [Read Tracker](architecture.tracker.md), [Change notifications](architecture.sync.md).
**Sources:** `o.py`, `root/t.py`, `root/t_meta.py`, `root/v.py`, `root/list.py`, `root/dict.py`, `root/installers/object_read_tracking.py`, `root/services/memory.py`, `root/services/object_manager.py`.
**Related:** [Fork architecture](architecture.fork.md), [Tree mode](tree_mode.md).

## Foundational rule

> **Application code MUST access persistent O state through the documented public object API only. Bypassing it voids the Tracker dependency guarantee.**

**Public API is a necessary condition, not a magic guarantee for every exported method.** Read tracking observes documented read boundaries. Persistent write notifications originate at O storage boundaries, not in Tracker. A reactive result requires both a verified read dependency and matching committed-write invalidation; unverified operations must be tested or excluded from automatic subscriptions.

In particular, a Python-visible method is not automatically a supported *application* API just because it is named `get`, `set`, or appears under `o.services`.

## Layers and ownership

```text
Application controllers
    |
Application services             business logic; only public O objects
    |
O public object API              o.V, o.T fields, o.List, o.Dict, modeled types
    |
O internals                      Entity, Id, Cache, Route, Memory, Zone, LMDB
    |
Persistent storage
```

Application controllers orchestrate services. Application services read and modify O through public objects. The web framework owns tracking scopes, dependency bookkeeping and subscriptions. The underlying O services are implementation details except for explicitly documented infrastructure interfaces such as `a.services.Tracker.track_reads(resource=None)`.

Trusted server infrastructure may require administrative APIs (authorization, migrations, storage operations). **Administrative use must not be mistaken for dependency-safe application data access.**

## Public API: ordinary applications

### Initialize and select a world

```python
from almasi import o

o.start()
other = o.fork('other')
other.start()
```

Each runtime accepts one `start()` attempt; repeated calls raise `RuntimeError`, including after a failed startup. Use a different fork for another ontology or a fresh process to reopen a store.

Each started ontology and fork has separate runtime state, classes, service instances and persistence. Numeric IDs can collide across independent forks; combined observation of independent stores is not guaranteed. Global uniqueness remains deferred. See [architecture.fork.md](architecture.fork.md).

### Declare data and access the persistent graph

```python
Finance = o.T.extend('Finance', salary=int)
Employee = o.T.extend('Employee', finance=Finance)

employee = Employee(finance=Finance(salary=200000))
o.V.employee = employee

salary = o.V.employee.finance.salary
o.V.employee.finance.salary = 250000
del o.V.employee
```

`o.T.extend(...)` defines persistent types; `o.F(...)` supplies field metadata, type and defaults. Class/field declarations and migrations are **schema operations** and are distinct from normal instance field access.

`o.V` is the persistent application root. Application code reads and writes declared instance fields with Python attribute syntax. The current implementation also permits dynamic root fields and class-level field changes; those are schema-changing operations and warrant separate observation tests.

Inside a read-tracking scope, each normal field read records the **ID of the object owning that field**. Persistent assignments and deletions notify affected owners through Memory/Zone writes. Deep nesting works when the corresponding dependency and committed-owner notification are both covered; ordinary field access need not propagate every child change to all ancestors.

`entity.id` is a persistent identity, **not a state dependency**. Reading only `id`, `type(entity)`, or other Python metadata does not mean that the underlying content was read.

### Persistent collections

```python
people = o.List([employee])
by_name = o.Dict({'alice': employee})

first = people[0]
count = len(people)
all_people = list(people)

present = 'alice' in by_name
lead = by_name['alice']
all_keys = list(by_name.keys())
all_pairs = list(by_name.items())

people.append(employee)
by_name['alice'] = employee
del by_name['alice']
```

Normal list and dictionary access, iteration, membership, length and mutators use the persistent collection contract. Tracker reads the **collection owner's ID** when its item index is accessed. Structural saves persist through O storage and notify that collection ID there, not through a Tracker write hook. This permits invalidation for insertions and removals even when a new child was absent on the previous read.

Reading `employee.finance.salary` after retrieving `employee` from a collection also registers the nested finance object's ID. Mutating the nested salary later invalidates that read even if the collection's own items did not change.

A collection can contain references, and tree mode imposes additional ownership restrictions. The tracking identity model is the same for graph and tree ontologies; topology-specific mutations still require tests. See [tree_mode.md](tree_mode.md).

## Deterministic selection

After starting the ontology, use `o.Selection(*candidates)` to capture a
materialized set of identities. Each argument can be an O type (all persisted
instances of that type and its descendants), an individual O node, an integer
ID in this ontology, another Selection, or an iterable of O nodes/IDs.
A class supplied inside an iterable or by ID selects the class node itself.
A persistent O collection passed directly selects that collection node;
pass `iter(collection)` to select its contents if they are O nodes.
An empty constructor produces an empty selection. `o.Selection(o.T)`
selects persisted instances across the type hierarchy.

```python
selection = o.Selection(Employee, employee)
result = (
	selection
	.filter(lambda item: item.finance.salary > 100000)
	.filter(lambda item: item.finance.salary < 300000)
)

ids = list(result.ids)
nodes = list(result.nodes)
assert len(result) == len(ids)

ids = {item.id for item in Employee if item.finance.salary > 100000}
```

`ids` returns a fresh iterator over captured ontology IDs with no ordering
guarantee. `nodes` returns a fresh iterator over the same original entities;
`iter(selection)` is equivalent to `selection.nodes`. Use `set(selection.ids)`
for set comparisons, or `list(selection.ids)` for materialization. Membership
is private and is not exposed for mutation.
Iteration resolves the original entities in the owning ontology. Class
iteration discovers instances directly, without constructing a Selection.
Selection materializes membership from that same native type iteration.
`filter(predicate)` invokes an ordinary Python callable on each selected
node, returns a new Selection of the same concrete Python class, and
does not mutate the input. Predicate exceptions propagate. There is no
query language, expression analysis, optimizer, or independent cache.

Membership is captured at construction, not automatically recomputed.
Objects are live, not historical copies. Invalid candidate IDs and
iteration over deleted members raise LookupError. Combining existing
selections copies their captured IDs, even if a member was subsequently
deleted. Unsupported candidates
raise TypeError. Raw integer IDs are interpreted in the receiving ontology;
do not combine identities from independent forks.

Construct and filter inside an existing read-tracking scope when a
controller needs recomputation. Type enumeration, existence checks and
ordinary field reads use existing observation boundaries. Selection is
a result value, not a subscription or a persistent O entity.
`selection.to_resource()` returns a fresh, inactive `a.Resource` observing
exactly the captured IDs (including an empty set). It does not subscribe,
re-evaluate selection membership, observe future instances or modify the
selection. Each Resource has an independent subscription lifetime.

```python
resource = selection.to_resource()
resource.subscribe(print)
try:
	# Perform application work with the selected nodes.
	print(list(selection.nodes))
finally:
	resource.unsubscribe()
```

For changing type membership, use the existing read-tracking scope around
selection construction, which records the relevant class identities.

## Read dependencies and committed write notifications

`a.services.Tracker.track_reads(resource=None)` collects read-owner IDs into the yielded Resource on successful exit. The independent `track_writes(resource=None)` scope records committed local owner IDs. Write-owner IDs are supplied explicitly by O at persistence boundaries and delivered by ObjectChangeQueue and ObjectManager. These are distinct mechanisms; their identities must agree for a reactive result to become invalidated correctly.

| Operation family | Read dependencies via Tracker | Write invalidation via O persistence |
| --- | --- | --- |
| Instance fields | Owning instance ID on cached and uncached reads | Instance zone writes notify the owning instance ID |
| `o.List` / `o.Dict` | Collection ID for index, iteration, length and membership reads | Persisted collection changes notify the collection ID |
| `to_data()`, `to_data_shallow()`, `to_json()` | Converted receiver and, where traversed, nested receiver IDs | Underlying stored owners provide invalidation IDs |
| `serialize()` and `to_tree()` | IDs of serialized/rendered nodes | Relevant stored owners are notified; custom render dependencies need separate verification |
| `Class.__instances__()` | Class ID, even for empty enumeration | Instance creation/deletion notifies the class ID; changed instance state notifies its own ID |
| `Class.__subclasses__()` | Parent class ID | Class creation/deletion notifies its parent class ID |
| `Entity.exists(id/proto)` (infrastructure) | Requested/prospective ID; coarse root ID for route queries | ID mappings, lifecycle and route changes notify affected identities |
| Class schema and reflection | Read coverage is incomplete | Class/schema storage changes notify the owning class ID |

`Entity.exists` is infrastructure-facing despite Tracker instrumentation. O's `Memory`/`Zone` APIs are also internal and are not ordinary application-facing data APIs.

Read tracking does **not** intercept assignments, deletions, entity construction, class changes, collection saves, or route writes to collect writes. These operations report their owners through `MemoryBatch`. Atomic entity membership enumeration, certain reflective reads, custom callbacks, and specialized operations still require coverage tests.

**Interception does not mean every read path is fully observable.** Missing fields, class schema, authorization and operations outside the instrumented boundaries need separate verification.

## Public transformations and reflection: important limits

O exposes convenience APIs such as:

- `entity.to_data()`, `entity.to_data_shallow()`, `entity.to_json()`, `entity.to_tree()`
- `entity.serialize()`, `SomeType.deserialize(spec)`
- `SomeType.to_json_schema()`, `SomeType.to_prompt_schema()`, `SomeType.to_prompt()`
- `SomeType.has_persistent_instances()`, `entity.drop()`
- Python scalar operators on O atomic values

These may be useful and public, **but their complete reactive semantics have not all been proven**. Public `to_data()`, `serialize()` and `to_tree()` are observed through conversion/traversal boundaries, avoiding extra tracking in internal garbage collection. Direct atom conversion, custom render callbacks, schema reflection and operations outside those boundaries remain outside verified read coverage. `drop()` produces persistence-level invalidations for deleted entities and affected membership owners; full lifecycle and reference coverage still needs dedicated tests.

If a service wants a fully reactive result today, prefer reading and composing normal object fields and collections explicitly. If a higher-level public method is needed, add observation and a read/change/re-read regression test before depending on it for subscriptions.

## Disallowed application access

An application service claiming automatic dependency/invalidation correctness **MUST NOT** bypass public objects using:

- `o.services.Memory` or LMDB reads/writes, zones, disk keys, `__zone__`, `__items__`, `__key_ids__`, or `__value__`
- `o.services.Entity.get()/value()/cast()`, `o.services.Id`, `o.services.Cache`, `o.services.Route` to read or mutate domain state directly
- `object.__getattribute__`, `object.__setattr__`, direct `__dict__` inspection or mutations to bypass normal persistent field access
- Direct invocation of internal `__read__`, `__write__`, `__cast__`, `__cast_in__`, `__cast_out__`, `__save_items__`, `__load_items__` and similar lifecycle/storage hooks

Some internals are intentionally called **by O itself** while executing public operations; that is legitimate. The restriction applies to application code crossing the abstraction boundary.

The fact that `Tracker` itself may use internal O facilities to instrument an operation does not grant application code permission to do so.

## Reactive correctness condition

Let `R` be owner IDs observed while computing one result, and `W` be owner IDs **confirmed after a committed mutation**, within the same ontology world:

```text
A change capable of changing the result must intersect its prior
read dependencies, or the result can remain stale.

          result_before != result_after
                   implies
                   R_before ∩ W_committed != ∅
```

This is a necessary correctness condition, not a claim that all public transformations already satisfy it.

Tracker collects scoped read IDs and committed local write IDs, but does not determine transaction success. `MemoryBatch` collects affected owner IDs during LMDB write
transactions, publishes them through `Memory.submit_changes(ids, is_local=True)`
only after a successful outermost commit, and discards them on rollback.
O initializes ObjectChangeQueue with its ontology; the former `Memory.ipl` callback API
no longer exists.

Infrastructure writes require an owner ID or an iterable of affected owner
IDs. `None` means full invalidation when ownership is unknown; `0`
is not a special invalidation value. `Zone` normally supplies its owner ID,
and `Memory` does not infer ownership by parsing LMDB keys. Deleting a
missing key or an empty prefix does not notify. These methods are
**internal**, not the public application object API.

Nested write scopes in the same thread share one transaction; an inner failure
poisons the outer transaction even if caught. Independent threads own independent
read snapshots and write batches; LMDB serializes writers. Do not transfer a batch
between threads or suspend a transaction scope across an await. Rollbacks restore tracked Zone caches
and internal Memory reads during an open write see staged changes. If
post-commit queue submission fails, LMDB **has committed** and O raises
`RuntimeError('LMDB committed; ObjectChangeQueue submission failed')`.

ObjectChangeQueue delivers committed owner-ID invalidations asynchronously through
its process-lifetime worker, without speculative pre-commit notifications.
Consumers must refetch committed state and replace tracked dependencies
on recomputation. The queue's exact scheduling/filtering contract is in
[architecture.sync.md](architecture.sync.md); optional host-local IPC is
described in [architecture.transport.md](architecture.transport.md).

Coverage must be established **with tests**, including initially absent fields, empty collections/enumerations, nested references, class changes and tree-mode authorization. These gaps are recorded rather than silently represented as guarantees.

## Verification and performance

Relevant tests and benchmarks:

- `root/tests/test_tracker.py`: read instrumentation, cached/uncached fields, collections, nested scopes and threads/tasks.
- `root/tests/test_tracker_transparency.py`: public behavior with no read tracking versus `'r'`.
- `root/tests/test_tracker_public_api.py`: traversal, empty enumerations, lifecycle dependency intersections and existence checks.
- `root/tests/test_write_tracking.py`: explicit write owners, queue producer callbacks, commit/rollback boundaries and write-cache recovery.
- `root/tests/test_object_change_queue.py`: in-process delivery, filters, concurrency and commit visibility.
- `root/tests/_test_performance_tracker.py`: compare `none` with `r`, not removed `w`/`rw` modes.
- `root/tests/_test_performance_write_tracking.py`: compare native queue with a producer stub and write tracking (`--mode native`, `--mode stub`, `--mode tracked`); network IPC is outside the benchmark.

Tracker read interceptors remain **temporary**. Outside active read scopes original Python descriptors must be restored. Committed write notifications are independent of Tracker scopes. A new feature must be verified for both read dependencies and committed write-owner coverage before claiming reactive correctness.

See [architecture.tracker.md](architecture.tracker.md) for read instrumentation and [architecture.sync.md](architecture.sync.md) for post-commit write notifications, worker lifetime and subscriber behavior.

## Native data validation

`SomeOType.validate(value)` checks native JSON-compatible data against the
concrete O type's current JSON Schema and returns the original value unchanged.
It does not cast, construct an O entity, or write data to the ontology.
Invalid data raises TypeError; non-serializable data
raises TypeError and non-finite numbers raise ValueError. The type must
support JSON Schema export. For example, `o.Int.validate(42)` returns 42,
while `o.Int.validate('42')` raises a validation error.

`o.JsonSchema.validate(schema, value)` checks schemas generated by O and the
native serializer schema, returning the original value on success. It supports
local definitions and references, boolean schemas, anyOf, not, nullable types,
objects, required properties, additionalProperties, arrays and minLength.
It is not a general-purpose JSON Schema implementation. Deserializer uses the same validator before reconstructing entities.
Strict does not use JSON validation.

## Strict

See [architecture.strict.md](architecture.strict.md) for the checked method
contract and binary atomic type. Core owns checked execution and O supplies
the same existing Entity.cast operation for inputs and outputs.

## Method schemas

`o.JsonSchema.from_fields({'name': o.Str, 'age': o.Int})` returns a closed
JSON Schema object for named types, sharing definitions across fields.
It does not allocate O entities. An empty mapping describes an empty object.

`o.base.Controller.__get_method_schema__(method_name)` returns a dictionary
containing the method's docstring (description), named inputs and output.
Schemas are projected on request, not while declaring Strict methods.
Defaults determine requiredness and nullability. None results have a null
schema. `bytes` and `o.Bytes` are described by `{'type': 'string', 'format': 'binary'}`
for discovery, including nested fields. This is a binary format annotation,
not an encoding or a change to invocation: Strict still accepts native bytes.
`JsonSchema.validate` remains a JSON-data validator and does not accept raw bytes.
Other types without a JSON representation remain valid Strict declarations;
a protocol requesting their schema must provide an appropriate representation
or report that generic JSON Schema is unavailable.

## Method classification

Reflection owns method discovery and signatures. A signature contains
declaration, is_async, inputs and output, not a transport schema.
See Core's architecture.reflection.md.

## External controllers

`o.base.Controller` inherits `a.ReloadableSingleton` and `o.base.Strict`.
Its source-backed instances preserve singleton identity and native reload.

- Public application operations must be asynchronous instance methods with
  named parameters (ordinary named or keyword-only, not positional-only or
  variadic). Defaults are allowed. Invalid declarations fail at class creation.
- Native `__get_method__(name, **attributes)` and
  `__list_methods__(**attributes)` discover only exposed controller operations,
  including inherited operations. Private and inherited framework methods are
  excluded. No additional operation catalog is maintained.
- `__get_api__()` describes every exposed operation by name.
- `await __invoke__(method_name, resource=None, /, **arguments)` is the only supported operation
  invocation. The method name and optional Resource are positional-only. Only declared named
  inputs are passed to Strict; undeclared argument names are ignored without casting or tracking.
  Missing required inputs and invalid declared inputs still raise StrictInputError. Ordinary
  Strict calls retain their original binding contract. Method schemas describe the declared
  input fields, not incidental caller metadata. The result is an O value or None. Unknown
  operation names raise AttributeError. Ordinary direct calls to exposed methods fail with RuntimeError.
  Supply an existing or new `a.Resource()` to collect reads during the operation
  body; bound O argument IDs are excluded before tracking ends. Argument and
  result conversion are outside that scope. The caller owns subscription lifetime.
  Omitting the Resource leaves ordinary invocation untracked by Controller.
- StrictInputError from argument preparation describes the external input.
  StrictInputError escaping the operation body is an internal execution
  failure and becomes RuntimeError with the original exception as cause.
  StrictOutputError retains its distinct result-failure meaning.

Example, after starting O:

```python
class Numbers(o.base.Controller):

	async def double(self, value: o.Int) -> o.Int:
		return value.to_data() * 2

result = await Numbers().__invoke__('double', value='21')
assert result.to_data() == 42
```

`__is_valid_method__(name)` remains the framework predicate through which
protocol specializations restrict eligible declarations. They own protocol
metadata, serialization, subscriptions and routing. Controller does not know
about HTTP or MCP.
