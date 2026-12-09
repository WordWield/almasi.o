# Monitor: passive ontology observation

Status: opt-in internal Monitor service with a subscription API; no automatic startup or application object API changes. This experiment belongs to PR #44 for convenient native CI; it does not depend on live GC being enabled.

## Intent and constraints

Observe the current ontology and its trends without adding a call, counter, hook, lock or branch to any ordinary O read, write or cache operation. Monitor is not a participant in GC, object lifetime, persistence or cache coherence. It must not materialize objects or write metrics into the monitored ontology.

An independent sampling thread can still consume CPU, the GIL, memory and IO. Zero new hot-path instructions does not imply zero measured interference. The initial experiment uses only existing O-owned LMDB and Cache state and standard OS statistics. No new dependencies.

## Cheap observation

- The LMDB read transaction supplies a consistent committed transaction ID and B-tree statistics (entries, page size, branch/leaf/overflow pages). A delta of committed transaction IDs over elapsed time describes store-wide write transaction progress, not the number of O assignments, put calls or physical writes.
- Environment information supplies map limit, last allocated page and reader-slot high-water mark. The latter is not a count of current readers or of read operations. Environment information and file sizes are sampled separately from the transaction snapshot.
- File logical size and allocated blocks distinguish apparent database size from disk allocation. B-tree page bytes are not total file bytes or exact live value bytes.
- Cache alias count is an O(1) process-local observation. It includes classes and both ID/proto aliases; it is not an exact instance count, reachability result or RAM footprint.
- OS process statistics supply current RSS (ps reports KiB on macOS/Linux), peak RSS, CPU time, block input/output operation counters and page faults. RSS includes the whole process and resident mmap pages. It cannot isolate O heap memory, and summing RSS across processes can double-count shared pages. Block IO is not logical reads/writes or necessarily bytes. OS values may be zero or platform-dependent. Sampling has its own cost, including the ps child.
- Monitor reports its own thread CPU and wall sampling duration; the former excludes child-process CPU. Only the preceding sample is retained by an active worker. Rates are derived from successive observations.

Exact logical O read/write counts, cache-hit rates and latency distributions cannot be derived from these observations. No extra hot-path instrumentation is authorized. Existing Timer has incomplete operation coverage and its public time/report interface does not provide a reliable general concurrent counter contract. No private Timer state is used; do not enable timing to obtain metrics. If existing instrumentation is available and sufficient, it may later be observed without adding work to ordinary calls. Otherwise label the metric unavailable, or separately evaluate statistical sampling as an estimate, not an exact count.

## Deep observation (excluded by owner decision)

Count persisted instances and classes from committed ID mappings; reuse the rooted collector's graph traversal after factoring the common read-only analysis into its natural owner. Do not duplicate the traversal or create O wrappers. Expensive observations require short/bounded read transactions or an explicit budget, because long-lived LMDB snapshots delay page reuse. Detached does not mean reclaimable, especially with multiple processes and disconnected persistent application records.

A future signal is derived from measured growth or pressure, not a permission to delete data. Monitor must not activate GC; a separate proven safe collector owns that decision. No threshold, history store or automatic GC lifecycle is introduced.

## Frozen first acceptance

1. Consecutive idle samples preserve the transaction ID, entries and every Cache alias; no O instances are materialized.
2. Ordinary cached reads do not advance the transaction ID; a committed write does. The monitor never labels either as an exact logical operation count.
3. Native LMDB and OS sizes are valid; the independent thread samples while real list reads/writes execute, preserves the same canonical list and terminates on its stop event.
4. Report alternating baseline/monitor-enabled measurements on Python 3.11 and 3.13, using a deliberately aggressive 50 ms sampling interval. This is a preliminary cost measurement, not a statistically rigorous non-regression proof or the proposed production interval. Report any measured degradation; do not activate Monitor automatically.
5. All prior native tests remain unchanged. No runtime files, public contracts or dependencies change.

## Subscription API

After a successful o.start(), infrastructure may call:

    o.services.Monitor.subscribe(callback, frequency=1000)
    o.services.Monitor.unsubscribe(callback)

The positive integer frequency is in milliseconds. The default is 1000, chosen provisionally based on the first experiment. Each synchronous, hashable callback receives its own metrics dict on the single daemon sampling thread. The first delivery is due immediately; the same callback replaces its schedule. Due subscribers share one sample. Callbacks run serially, outside the scheduler lock and outside any Monitor LMDB transaction. Slow callbacks delay others; missed periods are not replayed. Exceptions in a sample or callback are logged and do not terminate ordinary subscription delivery. Unsubscribe is idempotent and prevents future admission; an already admitted callback may still execute or finish. A callback may unsubscribe itself. The worker exits when there are no remaining subscribers, and starts lazily when needed. No persistent subscription state or hot-path calls are introduced.

The preceding experiment passed CI 48385001498 on both Python versions. At 50 ms, observed list read/write overhead was +1.38%/+4.43% on 3.11 and +3.26%/+2.71% on 3.13. These are preliminary medians, not a bound. The new subscription experiment retains this aggressive benchmark; the production default is less frequent.

GC consumes the subscription in the existing Strong Cache multiprocess experiment: after the peer has terminated and the application is explicitly quiescent, the monitor callback invokes the existing rooted collector and returns its actual deletion set. This proves that a subscriber can perform real cleanup through the shared Monitor. It does not establish a race-free automatic maintenance interval in a running ontology. Production Garbage must not subscribe for destructive cleanup until that independent safety condition and the disconnected persistence contract are resolved. Startup collection remains unchanged. No deep scans or logical read/write instrumentation are added.

Acceptance: existing tests remain; subscription callbacks share a worker, honor replacement/cancellation, survive a subscriber exception and self-unsubscription, and restart delivery after the last cancellation. The controlled GC subscription must reclaim the same persistent records as the previous direct invocation and preserve the surviving aliases. No application hot-path source changes.

## Concurrent maintenance admission: negative witness

PR #44 was updated with master e61154f0, preserving rollback restoration, class invalidation, dictionary index publication order and the updated Core pin. The Monitor code remains opt-in. Benchmark 48398151160 (no active subscription) confirmed List writes 75.828 → 46.467 µs, Dict writes 78.021 → 49.094 µs, attribute writes 166.609 → 104.885 µs. Read measurements were 0.618 → 0.615 µs, 1.162 → 1.115 µs and 0.049 → 0.049 µs respectively.

The new isolated negative test uses the real Monitor callback and the existing Garbage collector. A remote worker creates a detached list, then exits. The Monitor callback opens an LMDB write transaction and captures every currently cached instance ID. A normal cold reader in the surviving process acquires that list before the callback invokes the sweep. The required negative outcome is a live canonical wrapper whose committed record and ID mapping have been removed. LMDB writer exclusion is insufficient because materialization is a read and does not have to change the transaction ID. No Cache eviction is involved. The experiment deliberately confines the violation to a temporary ontology.

If reproduced, the witness disproves an automatic policy based solely on unchanged Cache roots, LMDB writer exclusion, elapsed idle time or unchanged commit counters. Rechecking roots once more only moves the race unless root publication and deletion are mutually excluded. A monitor signal cannot prove quiescence. A safe production solution must establish an existing lifecycle boundary that excludes new cold readers and protects previously acquired identities, or justify a necessary synchronization change separately. The requested absence of new hot-path work and unchanged public O contracts remain in force. Do not enable destructive automatic GC.

Additional Monitor acceptance exercises cancellation of a waiting subscriber during a running callback, self-unsubscription, actual worker exit, lazy restart and a fresh rate baseline. The scheduler constructs the due schedule in one pass instead of rebuilding it twice. All changes are confined to Monitor and native experiments.
