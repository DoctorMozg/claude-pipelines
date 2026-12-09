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

Group only consecutive integration merges from one shipment's integration worktree and one dependency frontier. A repository can hold several shipments, each with its own worktree, and a group never mixes them. Close at three units, 400 added/deleted lines, an auth/schema/interface/security risk, a waiting dependent or frontier exhaustion. A risky, binary or oversized unit reviews alone. Do not wait for a full cohort when that would stall the DAG. Groups of different shipments may review in parallel within worker capacity.

`EXEC group --worktree <shipment integration worktree> --snapshot-path <unique new detached worktree path>` returns the immutable base/head, shipment, member units, paths and snapshot. `--repo <repo>` is accepted instead, and then takes the next shipment that has unreviewed merges. `record-merge` stores each unit's shipment and refuses a worktree that already holds another shipment's merges. Never reuse a checkpoint probe for a review. Review against this snapshot, even when unrelated merges advance integration. A unit in a stacked shipment stays gated until its shipment's branch contains the merge commit of every dependency in an ancestor shipment, so sync the parent branch into the child worktree first. New overlapping unreviewed changes keep affected dependents gated. A rewritten integration history or changed spec/head invalidates evidence.

For a group with `repair_scope`, use `git --literal-pathspecs diff --no-renames <base> <head> -- <repair_scope.paths...>` on the snapshot. Pass the paths as literal arguments. An empty list means an empty scoped diff. Inspect each listed `intervening_merges` commit against its first parent on its listed paths and check the combined effect. Name any additional affected callers or renamed destinations and supply them as explicit review context. If the effect cannot be bounded, report the review as incomplete. Include the exact `repair_scope` object in the evidence JSON. These repairs review individually.

Older receipts may already include unrelated paths from a previous repair. When per-attempt paths are missing, retain the recorded paths as conservative review scope.

## Review dispatch

Isolation qualification is optional by default for grouped reviews. To require qualification, start or resume the controller with `MZ_ORCHESTRATE_GROUP_REVIEW_ISOLATION=required` in its environment. Read `group_review_isolation` from `EXEC init` on entry or resume. This setting applies only to these cohorts.

Read `<PLUGIN_ROOT>/shared/review-isolation.md`. In required mode, qualify each execution path and exact allowed inputs. In optional mode, use fresh typed reviewers with their normal tools and include `Grouped review isolation: optional` in the controller's instructions outside reviewed evidence (after `Mode:` for the questioner). Those attempts report `isolation: unqualified` and can complete with ambient runtime instructions. Keep the same explicit inputs and model/effort pins. When using `question_review.md` for an optional cohort, the qualification prerequisite is waived for its three steps. Keep its input boundaries, completion statuses, outputs and grading requirements.

- Dispatch one `mz-dev-pipe:pipeline-code-reviewer` over the cohort diff, member specs/acceptance criteria and explicitly named source list. Prefer named evidence paths over copying the same diff or logs into several prompts when the qualified role can read them. Require findings by unit plus cross-unit interactions. Its allowed inputs exclude author transcripts and other reviewers' findings.
- Use the independent snapshot review to verify testable design constraints settled in the approved spec or named assertion artifact. Pass objective assertions, IDs and their allowed source evidence without author reasoning or prior review verdicts. Record what the snapshot confirms and any deviations. The fresh design questioner independently checks actual deviations, choices exposed by the diff and gaps in the early analysis. Run the full question step whenever coverage is uncertain or the early evidence is missing or stale. Only the questioner's own `No questions.` result omits the answer and grade steps.
- Run `<PLUGIN_ROOT>/shared/question_review.md` for **each member unit**, with its changed diff in the shared snapshot. Preserve the eight-question limit per member, private rubrics, separate artifacts and blocking findings by unit. Answerers may read that member's decisions. Ask mode excludes them. Shared integration choices may also be questioned.
- For a compatible multi-unit group, send one fresh typed dispatch per design stage, with `Grouped design batch: yes` followed by separately labeled per-unit input and output blocks. Keep the existing role modes. The answerer sees no rubrics. Omit answer and grade steps for members reporting `No questions.` Send the batch only if the combined input fits one dispatch and each role may receive all of its listed inputs together. Use separate per-unit dispatches for incompatible inputs, large batches and singleton groups. Retry only incomplete members separately using fresh roles and the same snapshot. A missing or failing member still blocks the group.
- Scope/acceptance coverage must name every member and its tests. Critical findings and missing coverage block the cohort. A review that failed to complete stays unavailable in either mode.

Once actual role outputs pass, write an evidence JSON containing `group`, `base`, `head`, `units`, `coverage` (every member ID), `verdict: "PASS"`, `isolation`, `roles: ["code", "design"]` and `artifacts: [{"path": "<absolute actual output>", "sha256": "<file SHA-256>"}]`. Use `isolation: "qualified"` only when all required steps were qualified. Use `isolation: "unqualified"` for completed optional-mode reviews. Include the code result and every member's required question/answer/grade output. Call `EXEC review-result --group <id> --evidence <path>`. The controller determines the verdict and records the observed isolation status. Report missing, failed or unavailable checks after independent checks finish. Identify each group accepted with unqualified isolation in the final report.

If any design stage was batched, include `design_batch` mapping every unit ID to its distinct `questions`, `answers` and `grades` artifact paths. For `No questions.` include only `questions` for that member. Hash all mapped files in `artifacts` and include a separate code review artifact. Keep the rubric on disk for the grader.

For findings, preserve the failed snapshot and repair the original offending unit ID through its failed phase, keeping approved acceptance/verify criteria and owned scope. A change outside that contract uses the out-of-plan gate. A failing group releases its claims for fresh grouping but retains its failed evidence. Re-merge the repaired original unit and call `record-merge` with its updated DAG base/head; the helper invalidates affected group claims and preserves the original review base so the next review includes original implementation plus repair, not just the fix. Unaffected members can form new bounded groups from their actual merge history. Oversized repair spans review individually. Rerun checks and use fresh reviewers; never overwrite an old snapshot or resume its reviewers to manufacture a pass.

## Recovery

Worker-local phase receipts use `phase-save --request <JSON>` with unit, ordered phase (`test_author`, `test_review`, `red`, `implementation`, `verification`), worktree, nonempty inputs/artifacts paths, status complete, procedure_version v1 and current dependency_identity. Dependency identity maps IDs to semantic spec digests and head commits; context dependencies bind result artifact hashes. `phase-resume --unit <id> --phase <name> --worktree <same worktree>` revalidates identity and artifacts; stale phases invalidate successors. Reuse files only after validation; isolated reviewer processes always start fresh when rerun. Recovery unavailable on a backend is an explicit limit, not permission to reset a surviving worktree or claim cached verification.

Before final review, all merged change units need current passing group evidence. Final review still checks the original plan, cross-group interactions and the actual final integration tree after synchronization. Group verdicts do not replace that final review.
