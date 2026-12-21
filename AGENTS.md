# AGENTS.md

## Canonical code style

Before writing, reviewing, or modifying code, read the current `style.code.md` directly from the `master` branch of `WordWield/almasi.culture`:

https://github.com/WordWield/almasi.culture/blob/master/style.code.md

This file is the sole authority for code style. Do not rely on copies in chats, project attachments, memory, or local directories: they may be outdated.

If the canonical file cannot be retrieved, report that limitation and do not claim compliance. Re-read the canonical file for each new code task rather than assuming previously retrieved rules are still current.

## Performance record before merge

Every change merged into O must have fresh results from the complete standard
O performance benchmark against the final candidate runtime and dependencies.

- Intermediate commits and open pull requests do not require a benchmark or
  changes to `docs/performance.txt`. Run native correctness tests on the PR.
- Before merging, run the complete standard O performance benchmark and
  replace the latest results in `docs/performance.txt` with actual measurements.
- Record the benchmark configuration, Python version, Almasi dependency
  revision, date and run reference where available. Compare with a compatible
  baseline and identify regressions.
- Keep the historical record in Git. Never reuse stale numbers or invent timings.
- If execution is available only in CI, benchmark the final candidate and
  incorporate its results into the PR before merging. Documentation-only
  recording of that run does not require another benchmark.
- If a fresh run cannot be obtained, report the blocker and do not merge.

## Codex review

Codex reviews, including automatic reviews, must assess adherence to the current applicable [Almasi Culture](https://github.com/WordWield/almasi.culture/blob/master/AGENTS.md) rules in addition to technical correctness. Read and follow the canonical [review requirements](https://github.com/WordWield/almasi.culture/blob/master/style.git.md#codex-review-of-culture-adherence).
