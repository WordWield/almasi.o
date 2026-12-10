# Live GC: independent experiment

Status: rooted GC replaces persistent refcounts at exclusive startup. The cooperative live maintenance experiment calls the same collector, but the automatic live barrier is not integrated. Do not merge as a complete live GC implementation.

## Intent

Remove per-mutation garbage bookkeeping without changing O's object representation, persistent identity, lazy loading, public API, tree/graph contracts or multiprocess access. Only objects reachable from o.V are required to survive a complete ontology reload. During active use, live Python instances also keep their persistent closure alive.

This branch starts directly from master 907af3a7. It does not depend on any previous GC experiment branch or its implementation.

## Necessary boundary

Persistent reclamation cannot be delegated to Python alone: the committed O graph contains IDs, not Python references. Conversely, LMDB cannot detect live Python references. The sufficient conservative root set is o.V plus the union of live materialized instance IDs of all participating processes. Mark committed holding edges, including both dictionary keys and values, and sweep other instance records in one LMDB write transaction. Classes are not GC candidates. A numeric Selection ID is not a lifetime pin: the existing Selection contract already raises LookupError for a deleted member.

Cache compaction and persistent collection are independent. A process may retain additional strong Cache entries; that delays collection but does not authorize unsafe deletion. The prototype removes Cache's own strong references temporarily, invokes native GC and restores surviving entries into the original registry. It requires local quiescence and does not yet permit arbitrary finalizer reentry or resurrection.

## Frozen first-stage acceptance

The native experiment must run with real O objects, real shared LMDB and independent Python interpreters, not a simulated graph:

1. Cache-only cyclic instances disappear; a live local wrapper and both its identity aliases survive.
2. The collector retains a remote detached object while the remote process remains alive.
3. The collector cannot acquire the exclusive gate while a peer holds the shared work gate.
4. A paused peer remains a live ontology member; a lifetime lock distinguishes it from a dead peer.
5. A detached stale child is reclaimed, its ID mapping removed, and the peer's stale container and ID cache are refreshed before ordinary writes resume.
6. Rooted dictionary keys survive, and a Selection holding only a deleted ID raises LookupError.
7. Killing an active participant releases both OS locks; its formerly protected detached graph can then be reclaimed without terminating the collector.
8. Killing a process during an uncommitted LMDB deletion leaves committed storage unchanged.

Run using the existing native O CI environment:

    python -m unittest discover -s o/experiments/live_gc -v

## First-stage results

Commit 04d1231 passed native CI 48366987420 on Python 3.11 and 3.13: 607 existing test methods and the complete experimental protocol on each interpreter. All eight frozen criteria passed within the cooperative test interval. The added follow-up assertions distinguish persistent ID cycles from genuine Python reference cycles, and check both identity aliases directly.

Performance run 48366987821 completed but is not a clean estimate: this commit changed no runtime code, yet reported list writes +49.0%, dictionary writes +27.2%, and object creation +28.6%. Correctness and benchmark jobs overlapped. No performance improvement or non-regression is claimed from that run.

## First production increment: membership-gated startup GC

An independent O process can currently invoke legacy startup GC while another process holds a detached instance. This increment moves the collection decision from Garbage initialization to Ontology startup. Each canonical LMDB directory has an admission lock and a lifetime lock. Startups serialize admission; the first opener takes the exclusive lifetime lock and runs legacy collection, then downgrades to a shared lifetime lock before releasing admission. Other openers acquire shared lifetime membership and skip legacy collection. Locks are released by the OS when their final owning descriptors close. No lock or GC work is added to object operations.

Proof scope: among cooperating updated O processes, admission prevents a competing exclusive claim during lock conversion, and a live shared member excludes first-opener collection. A failed or disconnected transport does not affect membership. A failed startup conservatively retains shared membership until exit if it already acquired the lock. Raw OS fork inheritance can conservatively prolong membership; inherited LMDB runtimes are not supported. Mixed old/new processes are not safe for this protocol and require a coordinated upgrade. This is not a live collection protocol: it does not authorize deletion with active peers.

The new native regression checks a second startup while the first process holds a previously linked detached object, and a first startup after a killed final member. The legacy collector is otherwise unchanged.

## Second production increment: one rooted collector

Native CI 48369603264 passed on both Python 3.11 and 3.13 (607 existing methods and two experimental tests on each). The strengthened cycle and alias tests passed.

The new runtime sweep is the same committed-record traversal developed in the independent experiment. Garbage owns the single implementation; the experiment delegates to it. The startup path uses an empty runtime-root set under the existing exclusive lifetime lock. It recognizes instance records directly by their stored proto suffix, does not load classes or wrappers, preserves the canonical o.V root, and removes legacy GC metadata atomically. The absent root on an empty database is allowed; a missing root with existing instance mappings, or a dangling marked edge, aborts rather than deleting data. Old orphan ID mappings are removed if unreachable. Tree-mode traversal includes the parent relation so a live detached child never loses its existing parent during maintenance; at startup this does not expand the closure of o.V in a valid tree. Removed tree authorization and parent rows are cleaned with their instance records.

Refcount hooks, propagation, stored candidates and instance refcount slots are deleted. Tree-mode structural checks remain. The ordinary object path receives no additional synchronization. Restart regressions replace assertions about removed private refcount internals, and verify real root reachability, cycles, aliases, keys, tree metadata, identity mapping and removal of legacy metadata. The frozen cooperative acceptance tests remain intact.

This increment does not authorize automatic live sweeping. Garbage.collect is an internal maintenance operation and requires an externally established safe interval and complete roots; it is not an application API. A coordinated runtime upgrade is required before opening the same ontology from multiple processes.

## Runtime integration audit

Native CI 48370944155 identified a legacy global collection call in Job.erase(). Job owns the removal of the job from its rooted registry and the erasure of its files, not the reclamation of the ontology. Remove the call; an erased Job handle still raises ReferenceError through its existing registry contract. Physical reclamation is deferred to the next safe maintenance interval. The existing job lifecycle tests remain and a regression covers an unrelated detached live instance during erasure.

Benchmark 48370943962 reported median list writes 56.874 → 37.982 µs, dictionary writes 58.668 → 41.580 µs, attribute writes 134.648 → 89.258 µs, construction 148.061 → 125.380 µs, list reads 0.504 → 0.504 µs, dictionary reads 0.906 → 0.929 µs, attribute reads 0.039 → 0.039 µs. These are measured first-runtime-increment results, not final acceptance; automatic live synchronization is not included.

## Minimal production direction (remaining work)

- Garbage: retain the single rooted transactional collection; no reference counts or candidate propagation remain on the mutation path.
- Cache: own independent compaction and conservative live-instance snapshots. Preserve the existing strong registry and its identity aliases. Establish a safe policy for arbitrary Python finalizers, including resurrection, and concurrent invalidation.
- T / TMeta: remove GC bookkeeping but retain tree topology validation. Serialize creation through complete initialization, and protect every cold materialization with an existence check in a fresh storage view.
- Memory: keep the existing transaction mechanism. Establish the barrier before a transaction or constructor can produce unprotected state. The collector cannot rely on LMDB's writer lock alone.
- Ontology: extend the existing startup membership boundary to live collection; prevent new membership during a live collection, discover all members, and handle inherited file descriptors without treating disconnects as death.
- Transport: request a maintenance epoch and acknowledgments using existing host-local transport. Missing acknowledgment from a live process must abort collection. Transport disconnect is not process death.
- After commit, refresh ID and entity caches before reopening operations, including recovery if the collector dies after commit. A durable epoch may be necessary, but must be justified by that failure case.

The experiment uses a deliberately coarse, externally controlled file-lock gate and a parent-owned Pipe handshake as a correctness reference. It does not implement dynamic membership discovery, automatic peer quiescence, reconnect recovery, generation tracking, arbitrary finalizers, or the final low-overhead synchronization path. It does not run ordinary O Transport during the cooperative maintenance interval. The experiment invokes the same rooted collector as startup; refcount bookkeeping is no longer active.

Production integration requires a race-free protocol covering cold reads, construction gaps, cached collection writes, suspended iterators, stale ID/Zone state, startup, concurrent schema operations, explicit drops, fork isolation, tree mode, notifications, peer failure and collector failure on both sides of commit. No full correctness or performance claim follows from this first-stage experiment.

Before merge, run the complete standard O benchmark against the same current master and dependency revisions. Ordinary hot-path gains must be measured, not inferred from a historical experiment.

Tree-mode live child parent retention is now represented as a reachability edge. Native live tree-mode acceptance is still required.

## Third production increment: eliminate graph-only obsolete work

CI 48371455805 verified 617 existing native methods plus two experimental tests on each of Python 3.11 and 3.13. Benchmark 48371455720 measured List write 60.698 → 38.044 µs, Dict write 60.813 → 40.234 µs, attribute write 167.182 → 102.186 µs, construction 151.662 → 144.730 µs. Read measurements were List 0.514 → 0.500 µs, Dict 0.907 → 0.914 µs, attribute 0.038 → 0.041 µs. Final non-regression requires repeat measurements.

After eliminating refcounts, graph-mode link/unlink have no remaining effect. Do not materialize an old child just to invoke a no-op. Only tree mode computes edge additions/removals and invokes topology validation. Preserve all existing persistence and commit notifications. Move mutable collection state acquisition inside the existing write scope (including Dict deletion lookup and tree replacement edge accounting); publish the reconstructed Dict key index inside the same scope.

## Automatic live GC: necessary synchronization boundaries

Two native negative witnesses are added, without relaxing the first-stage acceptance:

1. A suspended List iterator retains an old native array of integer IDs, not the O wrappers. After deletion, compaction, collection and Cache refresh, resuming the iterator can yield Undefined. Refreshing Cache is not enough to cover state previously extracted from it. List/Dict iterators and class enumeration need either a verified invalidation contract or retention of their outstanding identities; do not silently change their public semantics.
2. A cyclic native Python Holder has a finalizer that retains its O wrapper and calls Entity.get. The current evacuation compactor clears Cache aliases before native GC. Weak references to the unreachable isolate may be cleared before finalization; reentry can construct a second wrapper with the same ID. Merely holding a reentrant lock while evacuating Cache cannot guarantee identity. Arbitrary finalizers must be accommodated before this compactor can run automatically.

The production boundary must cover complete cold materialization (including subclass initialization), registry transitions and invalidation, and acquisition/publication of mutable collection state. It must also account for outstanding identity-only readers and finalizer reentry. Ordinary cached attribute reads need not acquire a GC lock if all live wrappers remain canonical and their durable closure is retained. These are necessary conditions, not a claim that the full sufficient protocol has been proved. The tree live-parent regression separately exercises the chosen conservative parent-retention policy.

Automatic live GC remains disabled. Do not add a timer around the experimental compactor or treat transport acknowledgments as proof of process quiescence. The negative witnesses deliberately demonstrate current experimental limitations; their green status is not live-GC acceptance.

## Fourth experiment: conservative native reference inspection

Intent: preserve existing O identity and public contracts, with no new hot-path counters or changes to runtime. The original evacuation and its negative witnesses remain unchanged as the baseline.

Alternative: call native GC while every wrapper is still strongly owned by its existing canonical Cache aliases. Then inspect individual instance reference counts with CPython's sys.getrefcount, only during a quiescent maintenance interval. The exact admissible count is four: the two existing Cache aliases, one local reference and the argument to getrefcount. Verify both aliases, exclude classes, instances with finalizers and instances with any weak references. Remove only the proven cache-exclusive pair. The registry remains the canonical owner of all surviving wrappers. No ongoing custom reference counting is introduced. Automatic cyclic GC is disabled only during the inspection pass and its previous setting is restored.

Conditional proof: with GIL-enabled CPython, and without concurrent or asynchronous reference acquisition during the check and alias removal, a count of four proves that no other strong reference exists. No weak observer can acquire the evicted instance. An instance with a finalizer is not eligible. A native finalizer that runs during the initial gc.collect can obtain the existing canonical wrapper; a later deallocation callback that only knows an ID can obtain a new wrapper, and the final root snapshot includes any such rematerialization. This proof assumes normal Python object semantics, not adversarial native pointer manipulation, tracing, signal-handler reentry or concurrent use. The count is implementation-specific, not a portable Python language guarantee. This is an experimental local compactor, not a complete race-free live GC protocol.

Frozen fourth-experiment acceptance:
1. The existing resurrection/identity-duplication counterexample must still reproduce under old evacuation. Under the candidate, the original wrapper must survive with both aliases unchanged, and a finalizer resolving by ID alone must obtain the original wrapper. O objects created during finalization must also be preserved.
2. A live instance, a weakly observed instance and an instance with its own finalizer remain canonical and persistent. No finalizer is triggered by evicting its own wrapper.
3. A cache-exclusive ordinary wrapper and a persistent ID cycle with no external references must actually be reclaimed, not merely hidden from Cache.
4. An ambiguous Python strong-reference cycle must remain intact. Existing cache invalidation, performed separately while aliases remain strong, must allow reclamation of a cycle consisting of ordinary cached O field edges. Arbitrary Python cycles may conservatively remain until full restart; this is a limitation, not complete replacement acceptance of the original cycle-collection capability.
5. Deallocation of a cache-exclusive wrapper may invoke an outgoing native object's finalizer that resolves the same ID. If the original has no accessible reference or observer, rematerialization is allowed; the resulting canonical wrapper must be included in the final root snapshot and survive persistent collection.
6. All original acceptance tests remain, including the suspended-iterator negative witness. No public contract, runtime code or benchmarked hot path changes in this experiment.

The candidate deliberately avoids Cache.invalidate_all inside compaction: it is a separate existing operation, whose safe timing and callback effects must still be established for automatic collection. The conservative candidate does not solve identity-only suspended iterators, automatic quiescence, dynamic multiprocess membership or post-commit recovery. Do not enable it automatically on the basis of these tests alone.

## Fifth experiment: atomicity, native iterator roots and physical reclamation

The fourth experiment passed native CI 48378201518 on Python 3.11 and 3.13: 617 ordinary methods and eight experimental tests per interpreter.

The candidate's conditional reference-count proof does not extend to a concurrent interpreter: reference inspection and deletion of two dictionary aliases are separate operations. CPython's sys.getrefcount is a query, not a compare-and-delete operation; sys.setswitchinterval sets a scheduling interval, not an exclusion boundary. A debugger trace is an existing supported Python capability that can execute between the decision and deletion. The fifth experiment deliberately schedules a second thread's ordinary Entity.get at that boundary, even with a long switch interval. A duplicated live identity is the negative witness. It does not prove a particular uninstrumented instruction sequence always switches threads; it refutes reliance on a GIL or switch interval as a universal O contract. No supported standard-library atomic reference-count-and-evict primitive has been established for both pinned interpreters.

An independent conservative iterator-root candidate inspects the existing native list, dict-key, dict-item and set iterator objects via gc.get_objects and gc.get_referents during maintenance. It intersects integer snapshot members with committed instance IDs; for class enumeration it conservatively protects all existing instance IDs matching a captured version suffix. This is intentionally overinclusive and performs no work on ordinary iteration or mutation. It does not infer that an arbitrary application numeric ID is a lifetime pin. It may preserve unrelated records while an incidental iterator holds a matching integer or version name. If gc.freeze has hidden tracked objects, return None (no complete root set; the caller must skip collection). Python documentation does not guarantee complete referents for all types, and these exact built-in layouts are implementation-specific. The scan is not sufficient for arbitrary readers, running frames, outstanding transactions, concurrent new iterator creation or asynchronous reentry. No production protocol or API change is implied.

Frozen fifth-experiment criteria:
1. An existing Python trace schedules acquisition after reference-count admission, before alias deletion; the current candidate loses canonical identity. A long switch interval does not fix the witness.
2. Under caller-controlled quiescence, suspended List, Dict.keys, Dict.items and class iterators retain their old identities through a sweep without changing iterator implementation. Once those iterators close, their former roots are no longer retained by the scanner and eligible records can be reclaimed.
3. A frozen GC generation declines root discovery rather than returning an incomplete set.
4. A separate process opens LMDB read-only without importing or starting O, before and after the live experimental sweep. It must observe deletion of all candidate instance records, numeric ID mappings and instance-zone rows, while retained records and zones are byte-identical. This verifies logical storage reclamation, not immediate shrinking of data.mdb (LMDB may reuse pages).
5. All earlier positive and negative experiments remain. No runtime files or public contracts change.

If the witness succeeds, the current compactor is not a production solution. The iterator scan is only a candidate for a verified quiescent interval. Before automatic live GC can be approved, either establish a genuine native exclusion boundary across all acquisitions and cache publication or prove a different mechanism that remains correct under interleaving. No undocumented interpreter-global pause or blanket application thread restriction is accepted.

## Sixth experiment: live collection without cache eviction

Native CI 48381469841 passed on both Python 3.11 and 3.13 (617 ordinary methods and 12 experimental tests per interpreter). The independent read-only LMDB process observed removal of all five selected lost instances' mappings, records and zones and byte-identical preservation of the three selected retained records. The iterator tests preserved and subsequently released List, Dict and class-enumeration snapshots, and declined inspection of a frozen generation. The negative atomicity witness reproduced duplicate identity. None of these results constitutes automatic concurrent collection acceptance.

Hypothesis: retain every Strong Cache instance as a conservative root and eliminate eviction from the maintenance algorithm. The existing Cache.register stores each constructed or materialized instance under both ID and proto. Therefore every successfully created instance retained by a continuously running creator's cache is necessarily protected, even if it has no application reference or path from o.V. No progress bound for that creator's garbage or RAM is possible without eviction or runtime termination. In contrast, records created by an exited worker can become reclaimable while other processes remain alive, provided no surviving root reaches them.

Frozen sixth-experiment acceptance: two independent native runtimes each create 32 detached dictionaries and a detached persistent cycle. The worker also creates a rooted list and a detached empty list loaded by the coordinator. At cooperative quiescent checkpoints, collect using the union of all instance cache IDs without any cache eviction, native refcount inspection or explicit Python GC. No detached object of either active creator may disappear. After the worker terminates normally, collect using the surviving cache roots only; all worker workload records except the instance materialized in the surviving process must disappear from committed LMDB, including ID mappings and instance zones. The survivor's own detached workload, cross-process instance, and rooted record must remain. Every original surviving cache alias must still refer to the same Python object. A count of local and remote reclaimed records distinguishes safety from effectiveness. The scenario has no suspended O iterators, and does not generalize to arbitrary readers.

The test isolates the narrow question of whether a complete, stable union of unmodified caches is useful. It is not a replacement for the previous iterator-root tests or a protocol for dynamic membership. Even without eviction, a cold materialization can race with the root snapshot and sweep; a stale collection can contain an ID not materialized in any current cache; and class iterators may hold identities without wrappers. A complete live protocol must prevent those acquisitions from escaping the root set, preserve outstanding reader snapshots and prevent stale writes, including after collector failure. Ordinary Cache hits on already captured aliases need not participate in eviction synchronization because eviction does not occur, but the wider maintenance interval still needs proof. A purely Strong Cache approach is not a general solution to unbounded allocation in long-running processes. No runtime behavior, public API or hot-path code changes in this experiment.

## Seventh experiment: separate native wrapper release from persistent deletion

The latest Monitor CI 48398628210 passed both CPython 3.11 and 3.13 (621 ordinary methods, 14 live GC experiments, three Monitor tests). The negative cold-materialization witness reproduced on both. Benchmark 48398628383 reports List write -34.5%, Dict write -36.0%, attribute write -23.8%, object creation -20.0%, and class definition +11.0% against master. Active Monitor at 50 ms added 0.57–3.96% in the measured workloads; definition needs repeat measurement.

Strong Cache retention is not an invariant. Canonical identity of accessible wrappers is. Instead of replacing the registry or querying Python reference counts between bytecode instructions, the new experiment uses one GIL-held CPython C operation: verify that both existing primitive aliases refer to one ordinary instance, exclude classes, finalizers and weak observers, verify exactly two owning references, keep the instance until both aliases are removed, then release it. No persistent record is touched. On ordinary Python heap objects with the stated registry invariant, another Python thread cannot acquire an alias between the decision and deletion. Outgoing finalizers run after both aliases are absent. Objects retained by other wrappers, Python cycles, weak observers or finalizers may remain conservatively. Free-threaded CPython and custom native deallocators are outside this proof. The native C API is not the stable limited ABI.

A standalone CPython 3.13.5 probe passed cache-only release, live reference preservation, weak observer and own finalizer exclusion, outgoing finalizer reentry and 1000 deterministic concurrent live acquisitions. This is not a native O or performance result. The new isolated CI test compiles the operation only in a temporary directory, checks actual native O instances, verifies committed records and ID mappings remain, repeats 100 acquisitions and tests a cyclic external finalizer. No application API, runtime source or normal-operation instruction is changed. The compiler is a test-only dependency; production introduction of native code is not authorized by this experiment.

Persistent deletion is a distinct responsibility. A candidate-driven collector can avoid treating all uncached records as dead: keep every noncandidate as a root, and consider only previously established garbage candidates. This preserves disconnected persistent records that the current master deliberately does not mark as garbage. The master distinguishes a never-linked object from an otherwise identical final graph reached by unlinking; the information in garbage/items and refcounts cannot simply be discarded while preserving that distinction. Candidate-driven collection also conservatively preserves unregistered births unless a different observer has materialized and released the newborn before the creator publishes it. That exception still needs a birth/publication boundary. Candidate sets alone do not prove safety.

A complete live sweep must still exclude new cold acquisitions across all participating runtimes through commit and preserve old holding snapshots and in-flight births. Existing LMDB writer exclusion is insufficient. Do not turn native eviction success into a persistent deletion permission. Keep Monitor unchanged and do not enable destructive automatic GC.

## Seventh experiment audit and candidate admission law

Native CI 48449611255 passed on GIL-enabled Python 3.11 and 3.13: 622 ordinary methods, 15 GC experiments and three Monitor experiments on each interpreter. The actual O native eviction test passed 100 deterministic held-reference acquisitions per interpreter, surviving committed records and cyclic finalizer identity. This establishes the tested conditional cache-release primitive, not general concurrent cold materialization or persistent deletion. Benchmark 48449611231 (native eviction inactive) reports List read 0.622 → 0.635 us, Dict read 1.132 → 1.110 us, attribute read 0.050 → 0.050 us, List write 70.654 → 51.448 us, Dict write 79.705 → 58.632 us, attribute write 166.033 → 148.746 us, creation 189.653 → 171.041 us, definition 169.814 → 171.666 us. The earlier definition +11% did not reproduce (+1.1%). Active Monitor at 50 ms measured +1.69–4.75% across the tested List operations. No evidence yet for active native eviction overhead or a rigorous non-regression bound.

### Persistence contract correction

Master 9379046a1bf77213b82520b473e207f3ba59d73f has an explicitly commented restart test in root/tests/test_garbage.py: never-attached objects surviving restart are described as a known runtime defect, not a changed persistence contract. The root law in docs/o_gc_concept.md likewise allows sweeping records unreachable from o.V. The earlier statement that master deliberately preserves disconnected records as a contract was too strong: the behavior exists, but the documented intent is different.

However, Discovery master root/services/graph.py currently creates disconnected Statement objects inside Memory.write(), returns their integer IDs, retrieves them using Selection(id), searches by Statement class and deletes through drop(). This consumer relies on storage independent of a path from o.V. It is unsafe to merge a root-only collector without resolving that conflict. No modification to either library is authorized here. A semantic holding root need not imply a scientific relation; Discovery ownership and scientific incidence are distinct responsibilities.

### Minimal safe candidate-driven deletion

Let V be committed instance IDs, C an explicitly authorized candidate set, E the committed holding edges (including dict keys and values and required tree parent edges), and L all protected runtime identities, including outstanding acquisitions and reader snapshots. Let R contain the persistent root, all noncandidates V minus C, schema-dependent roots where required, and L. Then D = C minus Reach_E(R) is the maximal eligible subset under those inputs. Equivalently D = V minus Reach_E(R). Keeping noncandidates as roots also preserves every object they transitively hold, not merely the noncandidate records themselves. No separate recursive candidate propagation or reference counts are necessary for this graph calculation. This is a conditional deletion rule, not a claim that the existing root collector already accepts C.

The proof requires complete E and L, valid persistent eligibility, a consistent committed graph, exclusion or safe validation of concurrent acquisitions through the commit, and no live stale writes into deleted records. If these preconditions are not established, skip deletion. Atomic wrapper release is independent and never authorizes persistent deletion. A monitor sample is a scheduling observation only.

A strictly history-dependent eligibility policy cannot be reconstructed from occasional snapshots. For example, a detached object in two identical committed graph snapshots might have been attached and detached between the observations, or never attached at all. If these histories require different deletion outcomes, some durable evidence of that distinction must be retained or observed at the existing mutation boundary. There is no exact stateless replacement for such a contract. Conservatively using the existing garbage/items set preserves eligibility but retaining its producer does not eliminate master refcount work. Sampling a subset of historical candidates may be safe with complete protection, but is incomplete and has no general progress guarantee. If root-only persistence is confirmed, the historical distinction is unnecessary and candidate eligibility can be derived directly from the current graph. Discovery must then have its own persistent holding root.

The minimal remaining safety problem is not finding more roots via Monitor. It is an admission boundary for acquisition of identities that are not yet protected, including direct creation publication, old iterator snapshots and all processes. Existing LMDB writer exclusion does not provide this; the verified negative witness already refutes it. A cold-only lock does not cover unregistered births or prior iterator promises. No additional synchronization on cached reads or ordinary mutations is approved. Do not activate automatic destructive GC or merge PR #44 until these semantic and concurrency obligations are satisfied.

## Eighth experiment: native Core execution boundaries

The owner directs GC coordination to use existing Almasi async mechanisms. The pinned Core 5879d93e974c521d67424b2347a623b3afac0045 supplies a.Thread.run(operation, *args, delay=0, **kwargs), a.Future.get_result/aget_result, a.await_all/await_first, a.Future.get_current and a.Lock. No separate async runtime, future, task registry or lock implementation is justified.

Monitor owns scheduling, not collection authority. For production migration, reuse a.Thread for delayed observations and a.Future for the scheduled execution's terminal outcome. Thread.stop/astop drains its own admitted work; a stopped Thread cannot be restarted. A subscriber may unsubscribe itself, so never wait on its own executing Future or externally drain the worker from itself. Preserve lazy worker ownership, single shared samples, independent callback periods, cancellation semantics and explicit shutdown. This is a design constraint, not a completed Monitor migration.

### Minimal rooted collection rule

With explicit persistent ownership, there is no history-dependent candidate distinction. Let V be committed instances and E their complete persistent holding relation. Let P be persistent roots (o.V and required schema dependencies), L the protected canonical wrappers of every live runtime, and S unresolved holding snapshots and identities already promised to a reader or creator. Remove exactly V minus Reach_E(P union L union S), subject to conservative retention where a root cannot be classified safely. Discovery owns its independent Things through an ordinary persistent holding root, not through scientific relation predicates. No new O public root API is necessary for that use case.

Use native atomic eviction only for wrappers proven cache-exclusive; this does not delete records. Retain ambiguous wrappers. Perform eviction before a protected root snapshot, with arbitrary outgoing finalizers allowed to finish before the snapshot. A closed maintenance interval must exclude unaccounted acquisitions, mutations and reentry throughout root acquisition, traversal, deletion commit and required cache coherence. Read the graph and capture the roots within existing writer exclusion after admission is closed; the writer alone is not a maintenance interval. A failure before commit aborts through Memory.write. A failure after commit must not be described as rollback. Do not admit stale readers or writers after commit.

### Required synchronization and its natural owner

The operation-admission owner, not Cache, Monitor or Garbage, knows which executions may enter O. Where all uses of an ontology already belong to a controlled execution domain, close that domain's admission, await the actual terminal outcomes of all previously admitted operations using Core Futures, protect retained results/snapshots, and run the synchronous sweep on an owned Thread. Reopen admission only after completion and cache coherence. This needs no new work in O's cached reads or ordinary mutations. All relevant background and synchronous callers must be covered, and every live process must participate; existing OS lifetime membership can exclude other openers at a controlled boundary. The existing Transport is asynchronous invalidation only, not an acknowledged maintenance barrier; socket disconnection is not process exit.

Core a.Lock is nonreentrant, process-local and rejects contended synchronous waits on a running event loop. It cannot transparently surround synchronous O cold lookups without changing their behavior. A lock spanning a read that may enter a write can also deadlock against GC acquiring the LMDB writer first. Do not hold an admission lock while waiting for work that needs it. a.Future.get_current supplies a handle on demand, not a global enumeration of all O users. a.await_all only waits for supplied handles; Thread.stop cannot forcibly terminate running synchronous callables, does not drain foreign loops and is not a process-wide pause. Do not infer exclusion from delayed callbacks, idle samples or Future completion.

A generic O runtime still has no established all-client admission/drain contract. It permits direct synchronous access and independent processes, and an iterator may outlive its originating operation. A complete automatic collector cannot be certified under a requirement that forbids all relevant coordination; the weaker requirement of no extra O hot-path instructions is consistent when an existing external execution owner can supply the closed interval. The current startup-exclusive collection is the special case with no surviving runtime roots. Universal live collection is not approved. Do not introduce an O-facing admission API or change existing application contracts without establishing necessity and owner approval.

### Frozen experiment

Extend the existing native eviction test, without replacing earlier witnesses. Use a.Thread, a.Future outcomes and a.await_all (no new scheduler or raw thread for the new scenario) to produce a rooted independent object and an outstanding List iterator. After every supplied operation is terminal, prove native eviction can release the wrapper of an ID still promised by the iterator. At a deliberately controlled single-process checkpoint, supply that known snapshot identity as a root and run the existing collector on the Core Thread. Both the snapshot record and independently rooted record must survive even though neither wrapper is cached. Resume the iterator and verify the original identity and data. Close the iterator, evict the now unheld wrapper and perform another controlled sweep; the expired record and ID mapping must disappear while the independent root survives. No runtime, public API, Monitor implementation or normal-operation path is changed. This demonstrates the sufficiency of a *supplied* closed maintenance interval and complete roots for this case, and disproves using managed execution completion alone as the root oracle. It does not generalize to unregistered external callers, arbitrary native snapshots or multiprocess admission.
