# Phase 3: Final Review, Final Gate and Report

Expand `<PROJECT_ROOT>`, `<SKILL_DIR>`, `<PLUGIN_ROOT>` and `<TASK_DIR>` before every Read, command and dispatch prompt. `DAG`, `dag.sh` and `integrate.sh` are as in run.md. Each repository under `integration` in state has a `start_branch`, a `start_checkout`, an `integration_branch` and a `worktree`; `<base>` below is the basename of its `start_checkout`, so a `--bg` session's own repository keeps its real name instead of its worktree's.

The units are merged. This phase checks each integration branch as a whole, fixes what that check finds when the user says so, and brings each branch into the user's branch only after the final gate. It never pushes.

Mechanical suite, lint and type commands run directly through `EXEC check`, as run.md and review_groups.md define. Do not start a model session only to execute a known command. Tooling detection runs only when its named configuration evidence is missing or stale. Benchmarks retain their specialized measurement runner; independent final integration review retains its review unit. Git integration steps use `integrate.sh`; immutable review snapshots and evidence use execution.py.

Set `Phase: final`, `phase_complete: false`, and `final_round: 1` unless state already has one. Before repeating Step 1 on resume, use the saved final-suite requests to reattach to any detached checks. Keep their worktrees fixed until those jobs reach a terminal state.

When reopening the gate after a revision moves, run Steps 1–6 for pending repositories only. Preserve recorded landing results and evidence for repositories that already landed. Include them in Step 7 without accessing their cleaned-up worktrees.

## Step 1: Sync with the start branch

The user's branch may have moved during the run. For each repository, bring it in so the suite and the review see what landing would produce:

1. `integrate.sh merge <worktree> <start_branch> "orch sync <start_branch>"`.
1. `state=up-to-date`: nothing to sync. `state=staged`: leave the merge open for Step 2. Exit 3: resolve it as run.md, Step 4.3, says, with `sync` as the unit id and every merged unit whose `owns` covers a conflicted file; when the resolver fails, `integrate.sh abort <worktree>` and record `sync: conflict` for the repository, which Step 4 lists like a failing test.

## Step 2: Full suite, lint, types and user workflows

Reuse validated `<TASK_DIR>/final/<base>/tooling.md` from run.md Step 1; dispatch `mz-dev-pipe:pipeline-tooling-detector` (model as pinned) only when the artifact or its configuration identity is missing or stale.

The run's files in a repository are those `git -C <worktree> diff --name-only --diff-filter=d <start_branch>...HEAD` prints. Then, in one wave, for each repository:

- When tooling names a test command, write a check request naming this worktree, the command, timeout, `id: final-tests-<base>-<final_round>` and `cache_context: null`. Use the detached procedure in run.md for a long check against a fixed, clean checkout. Save its request path for resume. Use synchronous `EXEC check` for a staged sync or a command that changes its tracked inputs. Save the receipt and log with the final artifacts. Without a test command, record `suite: not-run` and ask nothing.
- Run the configured lint/format checks the same way with distinct IDs. For projects using pre-commit, use `pre-commit run --files <run files>`; do not bypass it with direct linters. Otherwise use tooling's check-mode commands. Never silently rewrite files during final verification.
- Run the configured whole-project type check through `EXEC check` with its own ID and receipt. Record explicitly when no type checker is configured. A changed sync/index/worktree identity invalidates earlier receipts; uncertainty always executes.

Report command IDs, actual exit status and log paths as checks finish. Commands in different repositories may run concurrently; commands that mutate one worktree must serialize. Read full failure artifacts when needed, forwarding at most 20 diagnostic lines:

- Green, with a sync staged: `integrate.sh conclude <worktree>` and record the new `tip`.
- Red, with a sync staged: `integrate.sh abort <worktree>`; record `suite: red after sync` and the failing tests.
- Red without a sync: record `suite: red` and the failing tests.
- Lint, format or type errors in the run's files: record them as `lint` or `types` findings with `file:line` and rule. Errors in other files were there before the run: record only their count.

**Definition of Done.** After sync, read `source_plan.md`, unit specs and saved unit results for user workflows, including deferred scenarios. Run the integrated system through its normal entry points with realistic data and the relevant connected components. For public contracts, persisted state or shared workflows, check the applicable adjacent case against its contract or invariant. Run known commands through `EXEC check` with `cache_context: null`. Record the checked revision or staged working state, relevant inputs, action, expected outcome, actual outcome and evidence for each criterion. A relevant change invalidates the affected evidence. A unit receipt or green suite alone does not cover the integrated workflow. Explain inapplicable checks. Treat failed or unavailable required outcomes as open items. Record comparable evidence for approved performance criteria or why measurement is unavailable.

**Benchmarks.** After that wave, for each `merged` unit whose skill is `mz-dev-pipe:optimize`, one at a time and with nothing else running, so the numbers don't share the machine: dispatch `mz-dev-pipe:pipeline-measure-runner` with `measure_command: cd <worktree> && <the measurement command from the unit's spec>`, the approved sample, warmup and noise settings (default 10 repetitions, three warmups, CV ceiling 0.10), and `output_path: <TASK_DIR>/final/<base>/bench_<id>_<final_round>.md`. Match the approved workload, measurement inputs and units, and record the measured tree. Compare only reliable evidence with the unit's `result` line and its spec's target. A missed target, or a median worse than the banked value by more than twice the measured CV in the metric's direction, is a `bench` finding: `<id>: <metric> <banked> → <median now>`. Treat an unreliable required benchmark as an unverified Definition of Done item. Report a missing exploratory benchmark as a limitation.

## Step 3: Review each integration branch

First ensure every merged change has current passing cohort evidence under the policy reported by `EXEC init`. Pending, failed or unavailable groups remain open items. The initial full final review covers the actual post-sync tree, original plan acceptance, cross-group interactions and integration completeness. Supply prior qualified cohort artifacts only to roles whose inputs permit them. Start each review with fresh agents and keep prior findings and author notes out of blind reviews.

First run `git -C <worktree> diff --quiet <start_branch>...HEAD` for each repository. Exit 0 means the run changed nothing there (a sync merge alone doesn't count, since the three-dot diff starts at the merge base): record `review: no changes`, which Step 4 treats as a review with no findings, and add no unit for it. A review of an empty diff checks nothing, and a report of one reads like a pass.

For each other repository whose suite isn't red, add a review unit and run it through the normal loop, so it goes to a review-role peer when one fits and to a subagent or a session otherwise. `<repo_index>` is its stable 1-based position among all repositories under `integration` in state, including those skipped here. Keep that order across review rounds and resumes. The numeric reference keeps IDs valid and distinct even when repository basenames contain punctuation, are long or repeat.

1. For the first final review attempt, use full scope. On later rounds or authorized retries of an incomplete review, use the most recent full-scope review record of this integration worktree that has validated coverage. Trace the fix and its affected callers, contracts, tests and cross-group interactions. Use `EXEC final-review-scope --request <JSON>` with `worktree`, `start_ref` (the original start branch), `plan` (the absolute source plan path), `prior` (the full-scope review record), `affected_paths` (repository-relative paths from the impact analysis), `impact_complete` and `high_risk_impact`. Set `impact_complete: true` only when you have bounded the impact. Set `high_risk_impact: false` only after checking for public interface, schema, auth and security changes. The helper returns `mode: full` for uncertain changed-head impact, moved start refs, unknown or risky merges, stale reports or dirty snapshots.
1. Gather the coder notes. Concatenate the `<TASK_DIR>/units/<id>_decisions.md` files of this repository's `merged` change units that have one into `<TASK_DIR>/final/<base>/decisions.md`, each unit's text preceded by a line `# Unit <id>: <title>`; the entries keep their `## <choice>` headings. For a delta, include only notes relevant to the affected scope. Skip this when no unit has notes.
1. Write `<TASK_DIR>/final/<base>/review_<final_round>.json`:
   `{"id": "FR<final_round>-<repo_index>_Review", "title": "Final review of <base>", "kind": "review", "repo": "<repo>", "skill": "mz-dev-git:review-branch", "owns": [], "verify": "true", "depends_on": [], "backend": "auto", "spec": "<spec>"}`. The spec opens with `Base branch: <start_branch>.`, which review-branch's worker mode diffs against, and says: review every change between `<start_branch>` and this branch's head (`git diff <start_branch>...HEAD`), the work of the whole run, whose plan is `<TASK_DIR>/source_plan.md`; report findings with a severity of `critical`, `major` or `minor`, a `file:line` and a one-line fix; change nothing. When the notes file exists, the spec ends with the line `Coder notes: <absolute path of <TASK_DIR>/final/<base>/decisions.md>`; keep the JSON valid, so the line sits in the string as `\n`.
1. `dag.sh DAG add <that file> <REGISTRY>` (leave the registry out when there is none). It prints `lint: ok`.

For a full attempt, append `Final review scope: full`, `Expected head: <head>`, `Final start commit: <start>` and `Final plan SHA256: <sha256 of the source plan>` to the spec. For `mode: delta`, use the returned prior full-review commit as `Base branch:` and include `Final review scope: delta`, `Expected head: <head>`, and the returned list of affected paths.

For `mode: resume`, keep the returned original start commit as `Base branch:`, even at the same head. Save the helper's response under `<TASK_DIR>/final/<base>/` before dispatch. Include `Final review scope: resume`, `Final review scope file: <absolute JSON path>`, `Final review scope SHA256: <sha256>`, and the same expected head, start commit and plan SHA256 fields as for a full attempt. A missing dimension reviews the full current scope. Completed dimensions can reuse exact-head evidence or recheck the bounded delta. Keep prior findings outside the Unit spec. For delta and resume, the controller must independently confirm each prior open item as fixed or carry it forward by ID using the new review's evidence. An empty delta findings list is insufficient to close an item.

On a retry in the same round, preserve the original unit and use the first unused `FR<final_round>-<repo_index>_R<n>_Review` with `n` starting at 1. If a scoped worker reports `final_review_scope: full required` or its checkout differs from the expected tip, record the attempt as incomplete in place of the generic retry gate in run.md. Add one full review with a distinct ID `FR<final_round>-<repo_index>_Full_Review` in the same round, using the next unused retry ID if that ID already exists. Name retry request and scope files with the new unit ID to preserve previous inputs. Use the full attempt's report at triage.

Then run run.md Steps 2 to 4 until no `FR<final_round>-*_Review` unit is `running` or `pending`, and come back to Step 4 here instead of going on to run.md Step 6. Each report lands at `<TASK_DIR>/units/<id>.md`. A review unit that ends anything but `done` counts as `review: not-run` for its repository, with the reason.

After a full-scope attempt or a same-head resume, save a record with `mode: "full"`, canonical `worktree`, exact `start_commit` and reviewed `head`, `plan_sha256`, absolute saved `report` and `report_sha256`. Set `complete: true` only after all required reviewers actually complete. On incomplete attempts keep `complete: false` and preserve the entire report, including its final coverage block, even when the worker is blocked. It lists completed dimensions independently of the report verdict. A changed-head scoped attempt is not a new full-scope record. Preserve the attempt's report and record under distinct paths. Reuse only through the scope helper's validated result.

## Step 4: Triage

Collect, per repository: the suite result and failing tests, a sync conflict, lint and type errors in the run's files, Definition of Done results, `bench` findings, and the review findings by severity. Findings marked `critical` or `major`, every failing test, every lint or type error in the run's files, every `bench` finding, unverified or failing required Definition of Done criteria, and incomplete required final coverage are the **open items**. List missing coverage with its reason, even with zero findings. Preserve valid findings from an incomplete report. `minor` findings and errors that predate the run are only reported.

No open items in any repository: go to Step 6.

## Step 5: The findings gate

**This orchestrator** presents this gate; it is a variant gate with named actions. Write `<TASK_DIR>/final/findings_<final_round>.md` with, per repository, the suite result with its failing tests, the lint and type errors in the run's files, the Definition of Done results, the `bench` findings, then a table of findings (`severity | file:line | finding | fix`), and the minor findings after it.

**State**: `awaiting approval: findings gate round <final_round>` in `what_remains`.

**Surface 1.** Emit as a chat message:

```text
## Final review, round <final_round>

<verbatim contents of <TASK_DIR>/final/findings_<final_round>.md>

---
**Fix** — add fix units for the open items, run them, then check again; type which items to fix to narrow it  ·  **Continue** — go to the final gate with the open items listed  ·  **Stop** — end here; nothing lands
```

When required coverage is incomplete, replace **Continue** with **Retry review** — review the missing coverage before landing. Offer **Fix** only if there are other fixable items and `final_round` is below `MAX_FINAL_ROUNDS`. When the fix rounds are used up, say so. Always offer **Stop**.

When a required Definition of Done check fails or is unavailable, withhold **Continue** even when review coverage is complete. Offer **Fix** for reproducible failures under the existing retry limit. For an unavailable check, offer **Retry checks**, record the blocker, and rerun Step 2 once the blocker is resolved.

**Surface 2.** AskUserQuestion, question `Round <final_round> found open items. What next?`, header `Findings`, with the same options and summaries as Surface 1. Without AskUserQuestion in your tool list, this is **No answer**.

**Response handling**:

- **Retry review**: return to Step 3 with a fresh unit ID and preserve valid final-check receipts under their existing identity rules. Keep open findings from the prior review by ID until reconciled. Exclude missing coverage from every **Fix** request.
- **Retry checks**: rerun the blocked Definition of Done checks from Step 2 against the same integration tree and return to Step 4. If the tree changed, start a new final round. If the same check is still unavailable, save `Status: blocked` with the affected criteria in `what_remains`.
- **Fix**, or typed text, which is Fix narrowed to the items it names: dispatch `orchestrate-plan-compiler` (model: **opus**, as pinned) with the Phase 1 compile prompt plus `Fix round <final_round>: add change units with ids of FX<final_round>-<n> followed by a name for what each fixes, such as FX1-1_Lint_Errors, that fix these items: <the items, verbatim, with their repositories>. At most one unit per repository for tests, bugs, lint and types: mz-dev-pipe:debug for failing tests and bugs, mz-dev-pipe:polish for the rest. A bench finding gets its own mz-dev-pipe:optimize unit with exclusive: true, whose spec repeats the original unit's measurement command, metric and target. Each unit's verify runs that repository's full suite. Keep every existing unit unchanged.` Run `dag.sh DAG lint <REGISTRY>` and show `dag.sh DAG render` in chat. Add a `(review)` line under `## Lessons` for each item that a later plan should avoid. Set `final_round` to one more, `Phase: run`, and continue with run.md Step 2; run.md Step 6 brings the run back to Step 1 here.
- **Continue**: go to Step 6 only if required coverage is complete and required Definition of Done checks passed. Otherwise record `Status: blocked` and the missing evidence in `what_remains`.
- **Stop**: set `landed: no` for each pending repository and go to Step 7 with `Status: aborted_by_user`.
- **No answer**: `Status: blocked` with the gate in `what_remains`, and stop.

**Unattended** (`unattended: true`): skip both surfaces. Choose **Fix** for fixable items if any exist and `final_round` is 1. Otherwise, choose **Continue** when review coverage is complete and the required Definition of Done checks passed, or record `Status: blocked` with the missing evidence in `what_remains`. Log the choice under `## Auto-approvals` as `<PLUGIN_ROOT>/shared/approval-gate.md`, "Unattended mode", says.

Journal the gate as `<PLUGIN_ROOT>/shared/approval-gate.md` says, with `<TASK_DIR>/final/findings_<final_round>.md` as the artifact.

## Step 6: The final gate

For each pending repository, confirm that the required evidence still covers the integration tip, including staged-sync checks whose checked inputs match the committed tree. If the tip or any required check inputs changed, advance `final_round` and return to Step 1 for that repository. Record the exact verified integration SHA in the gate. When `start_checkout` is not the repository path this session uses, the session runs in a `--bg` worktree and landing uses the user's command `git -C <start_checkout> merge --ff-only <approved_sha>`. Every other repository lands through `integrate.sh land` using that SHA.

Write `<TASK_DIR>/final_gate.md` with one section per pending repository: `start_branch` and `start_checkout`; the exact verified `approved_sha`; the commits and diffstat for that revision against the start branch; the suite result; lint and type errors in the run's files; the Definition of Done results; each optimize unit's banked and re-measured value; the checkpoints and the fix units they added; open items left; the units that ended `blocked`, `skipped` or `failed`; and how it lands.

**State**: before Surface 1, edit `state.md`: `what_remains: ["awaiting approval: final gate"]`.

**Surface 1.** Emit as a chat message:

```text
## Final gate: <task_name>

<verbatim contents of <TASK_DIR>/final_gate.md>

---
**Approve** → fast-forward each start branch to its integration branch  ·  **Reject** → land nothing and keep the integration branches
```

**Surface 2.** AskUserQuestion, question `The integration branches above are ready to land.`, header `Final gate`, options **Approve** — fast-forward each start branch; never pushes · **Reject** — land nothing, keep the branches. When AskUserQuestion isn't in your tool list, as in a headless run, nobody can answer: that is **No answer** below, so edit `state.md` to `Status: blocked` before you end the turn. Asking for "approve" in prose instead leaves the run marked `running` with nobody to reply.

**Response handling**:

- **Approve**: for each repository that lands through the script, confirm the integration tip still matches the gate, then run `integrate.sh land <start_checkout> <start_branch> <approved_sha>`:
  - `tip=<sha>`: record `landed: <sha>`. Run `integrate.sh cleanup <repo> <worktree> <integration_branch> <start_branch>` only when the integration tip is unchanged and the worktree has no uncommitted changes. Otherwise preserve it and report the reason.
  - Integration tip changed or `merge <start_branch> into <approved_sha> first`: mark that repository pending, preserve any repositories already landed, and advance `final_round` before reopening Steps 1–6. Refresh affected checks and independent review and obtain final approval for that revision before landing it.
  - Any other failure, such as a checkout on another branch or uncommitted edits in the way: record `landed: no` with the message and the command for the user. Never force it.
  - For a `--bg` repository, record `landed: user` and keep its integration worktree.
- **Reject**: record `landed: no` for each pending repository.
- **No answer**: `Status: blocked` with `awaiting approval: final gate`, and stop.

**Unattended**: emit Surface 1 and skip Surface 2, but don't land; landing changes the user's branch, which unattended mode never does. Record `landed: no` and log it under `## Auto-approvals` as not approved.

Journal the gate with `<TASK_DIR>/final_gate.md` as the artifact.

## Step 7: Report and finish

Write `<PROJECT_ROOT>/.mz/reports/<task_name>.md`:

- **Outcome**: one line per repository: `landed <sha> on <start_branch>`, `land it yourself: <command>`, or `not landed: <reason>`, plus the integration branch and worktree that remain.
- **Units**: the output of `dag.sh DAG render`.
- **Final checks**: per repository and round, the suite, lint and type results, the observed Definition of Done outcomes, the re-measured benchmarks and the review's finding counts by severity, plus each checkpoint with the merge it blamed, if any.
- **Grouped reviews**: list each passing group whose receipt records `isolation: unqualified` and its member units.
- **Open items**: what is left, with `file:line`, and the minor findings.
- **Concerns**: what workers raised in `DONE_WITH_CONCERNS` results.
- **Kept branches**: failed attempts whose branches and worktrees stay for inspection.

Show the report's Outcome lines in chat with the report's path. Set `Phase: done`, `phase_complete: true`. `Status` is `aborted_by_user` after Abort or Stop, `blocked` when a unit ended `blocked` (its question stays in `what_remains`), and otherwise `complete` with `what_remains: []`.

The orchestration ends here, whatever the `Status`: stop closing messages with the `dag.sh DAG summary` line, including for any work the user asks for afterwards in this session.
