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
- Direct invocation of internal `__read__`, `__write__`, `__cast_in__`, `__cast_out__`, `__save_items__`, `__load_items__` and similar lifecycle/storage hooks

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
It is not a general-purpose JSON Schema implementation. Strict uses the
prepared method schema directly, including the null schema for None results.
Deserializer uses the same validator before reconstructing entities.

## Strict result representation

Core prepares the checked signature through `_prepare_signature(signature)`
before wrapping a method. The hook returns the prepared signature; Core's
default returns it unchanged. O extends this hook to attach JSON schemas to
concrete input and output types, allowing None only as a result. Core alone
owns method decoration and checked invocation.


A public method on `o.base.Strict` declares a concrete O type (or `None`
for a no-result method). Inputs remain checked O values on ordinary Python
calls; external inputs are validated before conversion by `__to_o__`.
This hook accepts native JSON-compatible data or an existing O entity.
For an O entity, its JSON representation is validated before casting the
original entity through Entity.cast. A compatible entity retains its identity;
other valid representations are cast using the existing O conversion rules.
The hook does not copy or retain a compatible entity: its existing disk ownership
and lifetime remain unchanged. JSON validation still materializes its data;
no new O entity is constructed when the type already matches.

The Controller framework hook `__arguments_to_o__(method_name, arguments)` resolves
the named method's prepared signature and returns a native Python dictionary
of parameter names to converted O values, ready for `method(**arguments)`.
The supplied dictionary must contain exactly the declared input names,
including any declared defaults (no default filling or variadic expansion).
Missing or extra names raise TypeError before conversion.
Each value is validated and converted by `__to_o__`, preserving compatible
O identity. The hook does not invoke the method or grant permission to call it;
the controller owns exposure and the supported signature profile.

A method may return either an instance of the declared O type (including
a compatible subtype), or ordinary JSON-compatible Python data that
satisfies that type's JSON Schema. Ordinary calls preserve the returned
representation: native values are validated without constructing an O
entity, and O values retain their identity and undergo the existing type
check. The transport hook `__from_o__(field, value)` additionally serializes
O values and validates their external representation; native values are
validated directly. No output coercion or default filling is performed.

```python
from almasi import o

class Report(o.base.Strict):

	def count(self) -> o.Int:
		return 42
```

A string such as `'42'` violates the integer schema and raises
TypeError. Non-JSON-serializable values raise
`TypeError`; non-finite numbers raise `ValueError`. An incompatible O
instance raises `TypeError` even if its serialized data would fit the schema.

## Method schemas

`o.JsonSchema.from_fields({'name': o.Str, 'age': o.Int})` returns a closed
JSON Schema object for required named types, sharing definitions and
references across fields. It reads type declarations without creating O
classes or instances. An empty mapping describes an empty object.

On an `o.base.Controller` instance, `__get_method_schema__(method_name)` returns a native
dictionary with `description` (method docstring or empty string), `inputs`
(the closed schema of all declared named arguments) and `output` (the
prepared schema of the direct result, including null for None). All names
are required, matching `__arguments_to_o__`; the hook does not fill defaults
or expand variadic arguments. Controllers remain responsible for restricting
the supported signature profile and packaging the transport result.

## Method classification

Reflection provides `__is_method__(name)`, `__is_public_method__(name)`
and `__is_private_method__(name)` as boolean predicates on string attribute
names. Method signatures always contain the `declaration` string (`instancemethod`,
`classmethod` or `staticmethod`), boolean `is_async`,
`inputs` and `output`. These four mandatory fields describe the method
contract, not its transport representation. See Core's
architecture.reflection.md for the full contract. Strict and Controller
share this classification.

## External controllers

`o.base.Controller` inherits `a.ReloadableSingleton` and `o.base.Strict`.
Its source-backed instances retain singleton identity and the native reload
lifecycle. Strict remains responsible for ordinary checked calls and individual
value conversion.

- `__list_operations__()` returns a dictionary of exposed names to bound methods.
  By default these are public application instance methods declared by Controller
  subclasses, including inherited application methods. Framework and private
  methods are excluded. Exposed operations must be asynchronous and accept only
  required named parameters; invalid declarations raise TypeError when the
  controller subclass is created, before operation discovery or invocation.
- `__get_api__()` returns a dictionary keyed by operation name, with name,
  description, inputs and output per operation.
- `await __invoke__(method_name, arguments)` resolves only exposed operations,
  converts the exact named argument mapping and returns the ordinary checked
  result unchanged. Unknown operations raise AttributeError; invalid arguments
  raise the existing validation errors.
- `__get_method_schema__` and `__arguments_to_o__` belong to Controller, not
  Strict. These describe and prepare an operation, not individual values.

Transport specializations may override operation selection. All public method
declarations of controller subclasses must satisfy the common signature profile;
`__is_valid_method__(name)` is the overridable classmethod predicate,
evaluated for public declarations when the subclass is created. It accepts a
method name and returns bool: public, asynchronous instance methods with
required named parameters are valid; private or missing methods are not.
The required named parameter restriction follows from the closed input schema
and exact argument mapping used by Controller. Coroutine identity comes from
Reflection, not transport-specific inspection.
Specializations may extend this predicate through `super()` to impose
transport-specific restrictions. Non-public declarations are not rejected
merely because they are not valid external operations.
Protocol envelopes, serialization, resource subscriptions and routing remain
the transport's responsibility.
