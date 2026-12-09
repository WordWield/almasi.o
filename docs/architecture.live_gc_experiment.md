# Live GC: independent experiment

Status: experimental code only. Not enabled in O. Do not merge as a runtime implementation.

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

## Minimal production direction (not implemented)

- Garbage: own one rooted transactional collection; remove reference counts and candidate propagation from the mutation path.
- Cache: own independent compaction and conservative live-instance snapshots. Preserve the existing strong registry and its identity aliases. Establish a safe policy for arbitrary Python finalizers, including resurrection, and concurrent invalidation.
- T / TMeta: remove GC bookkeeping but retain tree topology validation. Serialize creation through complete initialization, and protect every cold materialization with an existence check in a fresh storage view.
- Memory: keep the existing transaction mechanism. Establish the barrier before a transaction or constructor can produce unprotected state. The collector cannot rely on LMDB's writer lock alone.
- Ontology: register process membership before opening or loading the store; an OS lifetime lock distinguishes a live but disconnected process from a dead process. Prevent new membership during a collection. Isolate membership by the canonical storage path and handle forked file descriptors.
- Transport: request a maintenance epoch and acknowledgments using existing host-local transport. Missing acknowledgment from a live process must abort collection. Transport disconnect is not process death.
- After commit, refresh ID and entity caches before reopening operations, including recovery if the collector dies after commit. A durable epoch may be necessary, but must be justified by that failure case.

The experiment uses a deliberately coarse, externally controlled file-lock gate and a parent-owned Pipe handshake as a correctness reference. It does not implement dynamic membership discovery, automatic peer quiescence, reconnect recovery, generation tracking, arbitrary finalizers, or the final low-overhead synchronization path. It does not run ordinary O Transport during the cooperative maintenance interval. Existing O refcounts remain active outside the prototype; the experimental sweep removes only their rows for deleted records.

Production integration requires a race-free protocol covering cold reads, construction gaps, cached collection writes, suspended iterators, stale ID/Zone state, startup, concurrent schema operations, explicit drops, fork isolation, tree mode, notifications, peer failure and collector failure on both sides of commit. No full correctness or performance claim follows from this first-stage experiment.

Before merge, run the complete standard O benchmark against the same current master and dependency revisions. Ordinary hot-path gains must be measured, not inferred from a historical experiment.
