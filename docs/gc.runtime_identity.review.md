# Runtime identity GC review candidate

**Draft only. Do not merge.** This branch materializes the exact tested production projection from PR #46, commit d03c770921cfd6122ca890baff2e7e03683d7216, onto master 9379046a1bf77213b82520b473e207f3ba59d73f. The reference P14 and frozen PR #44 remain untouched.

The retained identity representation is one normal durable obligation per runtime and identity, shared by strong Cache membership and native snapshots. Conflicting same-writer reentry uses an exceptional additional publication for rollback conservation. No scalar reference counts. No additional TREE distinctions in primitives. Existing Entity, Ontology, Job, Migration, V and Monitor are unchanged.

Reference CI: https://github.com/WordWield/almasi.o/actions/runs/49027117615
Both Python 3.11 and 3.13 passed the 622-method candidate native suite and the specified P14 witnesses. The unmodified master suite ran 631 methods. This is not a full safety or performance acceptance: observed Dict set regressions reached 19.02%; List get/set and class definition also regressed in measured configurations. Attribute set and creation improved. Q ranked membership, crash-time retirement, complete concurrent canonical publication, arbitrary reentry, mixed-version safety and autonomous scheduling remain open obligations. The old mechanism-specific refcount tests were replaced in the candidate. Explicit review of changed GC service contracts is still required before approval. No claim of globally minimal architecture.

Production projection: 9 files +499/-174. The actual candidate branch is tested independently using the same witness harness and paired master benchmark. Test and CI changes are separate from production.

No merge until all five owner criteria are satisfied, the exact final runtime has passed the full required acceptance, and fresh canonical performance results are recorded.
