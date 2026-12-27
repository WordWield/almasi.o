# Computed results and O observation

The former o.resources.Computed implementation has been removed in O PR #26.
A Resource is an observation, not a value container or a computation cache.
Use [Core Resources](https://github.com/WordWield/almasi.a/blob/master/docs/architecture.resources.md)
and [O tracking](architecture.tracker.md).

A consuming application may compute a value while tracking reads, retain
that value separately and consume a.stream(resource, values=False). On a change
notification, recompute as needed and replace dependencies using the same
Resource. The consumer owns the result's lifetime, invalidation and
recomputation policy. The current contract does not supply an atomic
read-to-observation handoff, synchronous conflict detection, staging of
computed values, global multiprocess linearizability or automatic caching.
The MCP/Web integration is subsequent work.
