# Execution receipts and grouped review

Use the `EXEC` helper defined in run.md. It never writes DAG. Exit 0 succeeds; 1 means an executed command or review failed; 2 means invalid input/version; 3 means stale identity; 4 means required evidence unavailable. Read the diagnostic and retain evidence; no nonzero status counts as a pass.

## Deterministic checks

Write a JSON request, then run `EXEC check --request <absolute request path>` directly through Bash:

```json
{
  "id": "merge-U1",
  "worktree": "/absolute/integration/worktree",
  "command": "make test",
  "timeout_seconds": 600,
  "cache_context": null
}
```

The command is the approved command, run in its named worktree. Null or incomplete cache context always executes. For a known hermetic command only, supply `cache_context: {"complete": true, "toolchain": "<validated toolchain identity>", "extra_inputs": ["<absolute external input path>"]}`. This is an explicit completeness assertion; never infer it from command spelling or a cached tooling description. Uncertain environment, network, clock or external services require null. The helper binds exact tracked/nonignored-untracked bytes and modes, Git worktree/index/HEAD, command, hashed environment, toolchain and declared external inputs. Failed or input-mutating commands cannot be reused. Worker and integration checkouts differ; their receipts are not interchangeable. Logs and state must be outside checked inputs or Git-ignored. Keep full logs on disk; forward at most 20 diagnostic lines.

## Close a cohort

Group only consecutive integration merges from one repository and dependency frontier. Close at three units, 400 added/deleted lines, an auth/schema/interface/security risk, a waiting dependent or frontier exhaustion. A risky, binary or oversized unit reviews alone. Do not wait for a full cohort when that would stall the DAG. Multiple repository groups may review in parallel within worker capacity.

`EXEC group --repo <repo> --snapshot-path <unique new detached worktree path>` returns the immutable base/head, member units, paths and snapshot. Never reuse a checkpoint probe for a review. Review against this snapshot, even when unrelated merges advance integration. New overlapping unreviewed changes keep affected dependents gated. A rewritten integration history or changed spec/head invalidates evidence.

## Review dispatch

Read `<PLUGIN_ROOT>/shared/review-isolation.md`; qualify each execution path and exact allowed inputs. Every reviewer is fresh. Preserve all existing model/effort pins and finish independent reviews before reporting unavailable isolation.

- Dispatch one `mz-dev-pipe:pipeline-code-reviewer` over the cohort diff, member specs/acceptance criteria and explicitly named source list. Require findings by unit plus cross-unit interactions. Its allowed inputs exclude author transcripts and other reviewers' findings.
- Run `<PLUGIN_ROOT>/shared/question_review.md` for **each member unit**, with its changed diff in the shared snapshot. Each member gets a fresh design questioner, its own private rubric, answerer and fresh grader. Preserve the eight-question limit per member; do not silently turn it into eight questions for the whole cohort. Answerers may read that member's decisions; questioners may not. Shared integration choices may also be questioned. Artifacts are named with group and unit IDs.
- Scope/acceptance coverage must name every member and its tests. Required Critical findings, missing coverage or unqualified reviews block the cohort. No unavailable review may become PASS or zero findings.

Once actual role outputs pass, write an evidence JSON containing `group`, `base`, `head`, `units`, `coverage` (every member ID), `verdict: "PASS"`, `isolation: "qualified"`, `roles: ["code", "design"]` and `artifacts: [{"path": "<absolute actual output>", "sha256": "<file SHA-256>"}]`. Include the code result and every member's question/answer/grade output. Call `EXEC review-result --group <id> --evidence <path>`. The helper verifies identity and integrity, not semantic judgment or runtime qualification; the controller must never manufacture those fields. Missing/failed/unavailable checks remain nonpassing and are reported together after independent checks finish.

For findings, preserve the failed snapshot and repair the original offending unit ID through its failed phase, keeping approved acceptance/verify criteria and owned scope. A change outside that contract uses the out-of-plan gate. A failing group releases its claims for fresh grouping but retains its failed evidence. Re-merge the repaired original unit and call `record-merge` with its updated DAG base/head; the helper invalidates affected group claims and preserves the original review base so the next review includes original implementation plus repair, not just the fix. Unaffected members can form new bounded groups from their actual merge history. Oversized repair spans review individually. Rerun checks and use fresh reviewers; never overwrite an old snapshot or resume its reviewers to manufacture a pass.

## Recovery

Worker-local phase receipts use `phase-save --request <JSON>` with unit, ordered phase (`test_author`, `test_review`, `red`, `implementation`, `verification`), worktree, nonempty inputs/artifacts paths, status complete, procedure_version v1 and current dependency_identity. Dependency identity maps IDs to semantic spec digests and head commits; context dependencies bind result artifact hashes. `phase-resume --unit <id> --phase <name> --worktree <same worktree>` revalidates identity and artifacts; stale phases invalidate successors. Reuse files only after validation; isolated reviewer processes always start fresh when rerun. Recovery unavailable on a backend is an explicit limit, not permission to reset a surviving worktree or claim cached verification.

Before final review, all merged change units need current passing group evidence. Final review still checks the original plan, cross-group interactions and the actual final integration tree after synchronization. Group verdicts do not replace that final review.
