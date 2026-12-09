# Monitor: passive ontology observation

Status: isolated experiment, not enabled in production. No application API changes. This experiment belongs to PR #44 for convenient native CI; it does not depend on live GC being enabled.

## Intent and constraints

Observe the current ontology and its trends without adding a call, counter, hook, lock or branch to any ordinary O read, write or cache operation. Monitor is not a participant in GC, object lifetime, persistence or cache coherence. It must not materialize objects or write metrics into the monitored ontology.

An independent sampling thread can still consume CPU, the GIL, memory and IO. Zero new hot-path instructions does not imply zero measured interference. The initial experiment uses only existing O-owned LMDB and Cache state and standard OS statistics. No new dependencies.

## Cheap observation

- The LMDB read transaction supplies a consistent committed transaction ID and B-tree statistics (entries, page size, branch/leaf/overflow pages). A delta of committed transaction IDs over elapsed time describes store-wide write transaction progress, not the number of O assignments, put calls or physical writes.
- Environment information supplies map limit, last allocated page and reader-slot high-water mark. The latter is not a count of current readers or of read operations. Environment information and file sizes are sampled separately from the transaction snapshot.
- File logical size and allocated blocks distinguish apparent database size from disk allocation. B-tree page bytes are not total file bytes or exact live value bytes.
- Cache alias count is an O(1) process-local observation. It includes classes and both ID/proto aliases; it is not an exact instance count, reachability result or RAM footprint.
- OS process statistics supply current RSS (ps reports KiB on macOS/Linux), peak RSS, CPU time, block input/output operation counters and page faults. RSS includes the whole process and resident mmap pages. It cannot isolate O heap memory, and summing RSS across processes can double-count shared pages. Block IO is not logical reads/writes or necessarily bytes. OS values may be zero or platform-dependent. Sampling has its own cost, including the ps child.
- Monitor reports its own thread CPU and wall sampling duration; the former excludes child-process CPU. Only the latest sample is retained. Rates are derived from successive observations.

Exact logical O read/write counts, cache-hit rates and latency distributions cannot be derived from these observations. No extra hot-path instrumentation is authorized. Existing Timer has incomplete operation coverage and its public time/report interface does not provide a reliable general concurrent counter contract. No private Timer state is used; do not enable timing to obtain metrics. If existing instrumentation is available and sufficient, it may later be observed without adding work to ordinary calls. Otherwise label the metric unavailable, or separately evaluate statistical sampling as an estimate, not an exact count.

## Deep observation (not implemented)

Count persisted instances and classes from committed ID mappings; reuse the rooted collector's graph traversal after factoring the common read-only analysis into its natural owner. Do not duplicate the traversal or create O wrappers. Expensive observations require short/bounded read transactions or an explicit budget, because long-lived LMDB snapshots delay page reuse. Detached does not mean reclaimable, especially with multiple processes and disconnected persistent application records.

A future signal is derived from measured growth or pressure, not a permission to delete data. Monitor must not activate GC; a separate proven safe collector owns that decision. No threshold, history store, notification pipeline or production lifecycle is introduced until measurements establish necessity.

## Frozen first acceptance

1. Consecutive idle samples preserve the transaction ID, entries and every Cache alias; no O instances are materialized.
2. Ordinary cached reads do not advance the transaction ID; a committed write does. The monitor never labels either as an exact logical operation count.
3. Native LMDB and OS sizes are valid; the independent thread samples while real list reads/writes execute, preserves the same canonical list and terminates on its stop event.
4. Report alternating baseline/monitor-enabled measurements on Python 3.11 and 3.13, using a deliberately aggressive 50 ms sampling interval. This is a preliminary cost measurement, not a statistically rigorous non-regression proof or the proposed production interval. Report any measured degradation; do not activate Monitor automatically.
5. All prior native tests remain unchanged. No runtime files, public contracts or dependencies change.
