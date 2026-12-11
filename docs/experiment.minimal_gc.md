# Minimal GC, independent research branch

Frozen reference: PR #44 at 037668aead4f727164d9f22908d5eb3bde5955e8. Both native interpreters and 27 GC tests passed (48718239654); standard performance 48718239768. Explicit collection only, ranked Q and automatic admission not certified. Do not modify or merge that branch. PR #18 remains protected.

Base: master 9379046a1bf77213b82520b473e207f3ba59d73f. Owner rejects code growth, number of touched files, topology branches in primitives and write regressions. Target: speed increase over master with no net production source growth. Prefer one third or less of reference implementation delta. P1 protects all production sources byte-for-byte, including List, Dict, atoms, TMeta, T, and Selection. Monitor remains passive. No new production entity or API. No merge.

## P1: eliminate mutation-time recursive reference accounting

The actual master already routes holding-edge notifications to Garbage. Both persistent collection encodings consist of consecutive eight-byte IDs, and ordinary object fields already store IDs. Tree parent facts are existing stored edges, not a reason to introduce new topology branching in primitives. At an exclusive startup, direct reachability needs neither recursive mutation-time propagation nor a new cache ownership mechanism.

Frozen acceptance:
- Actual O operations in graph and tree mode: isolated same-revision baseline vs only existing GC link/unlink hooks replaced with no-ops. Timer disabled; identical standard expanded workloads, three alternating fresh-process rounds of 1000 iterations per topology. Report every measurement and median; no performance gate waived, report regressions. This is an upper-bound experiment, not a complete live GC performance claim.
- Separate sequential producer/reopen processes exercise a service-only startup sweep using existing Memory and Id. No runtime wrapper materialization by traversal; preserve native keys, ordinary fields, list aliases, graph cycle deletion, tree parent law and exact known discarded records. No new per-edge metadata. No live sweep.
- Preserve the negative witness: a suspended native iterator can promise a detached ID without retaining its wrapper; after that promise is released, persistent state, Cache alias membership and target wrapper reference count are unchanged. These observations alone cannot authorize live deletion. Do not silently exclude such snapshots, ranked Q, unaccounted peers or in-flight birth/rollback from the final GC requirements.
- All production files identical to master, zero net production lines and no new production entities. All runs isolated, verified cleanup.

Next decision must follow results: distinguish necessary liveness information from unnecessary per-write persistence. Seek native commonality in Cache/Memory/Garbage before considering any primitive modification. Startup prototype is not permission to collect during arbitrary application execution or mixed-version multiprocess use.
