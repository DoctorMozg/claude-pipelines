# Phase 3: Ship a Shipment

Expand `<PROJECT_ROOT>`, `<SKILL_DIR>`, `<PLUGIN_ROOT>` and `<TASK_DIR>` before every Read, command and dispatch prompt. `DAG`, `dag.sh`, `integrate.sh`, `EXEC` and `DAG_VIEW` are as in run.md and SKILL.md. This file runs once per shipment `<s>`, started by run.md Step 4d when the shipment is `done`. Its state is `integration.<s>` (`repo`, `start_branch`, `start_checkout`, `integration_branch`, `worktree`, `tip`, `remote`), its `final_round.<s>`, and its folder `<SHIP>` = `<TASK_DIR>/ship/<s>/`. `<base_ref>` is the branch the shipment is based on: `orchestrate/<task_name>/<parent>` when it is stacked, else its `start_branch`. `<base>` is the basename of its `start_checkout`, so a `--bg` session's own repository keeps its real name.

The shipment's units are merged. This phase checks the shipment as a whole, fixes findings under the saved mode, and applies its delivery gate. Under `delivery: pr` an approved shipment is pushed and opened as a pull request; under `delivery: local` it is fast-forwarded into the start branch. A waiting gate holds only this shipment's descendants.

Mechanical suite, lint and type commands run directly through `EXEC check`, as run.md and review_groups.md define. Do not start a model session only to execute a known command. Tooling detection runs only when its named configuration evidence is missing or stale. Benchmarks retain their specialized measurement runner; independent integration review retains its review unit. Git steps use `integrate.sh`.

## Step 0: Enter or resume

Set `final_round.<s>` to 1 unless state already has one, `Phase: run` (or `ship` when nothing is left to dispatch) and `phase_complete: false`. After a restart, `dag.sh DAG ship-list` says where each shipment stands: `done` starts at Step 1, reattaching first to any detached final-suite check through its saved request and keeping its worktree fixed until that job ends; `verified` goes to Step 7, which first confirms the evidence still covers the tip; `open`, `landed`, `merged`, `skipped` and `blocked` need nothing.

## Step 1: Sync

The branch the shipment sits on may have moved during the run. Bring it in so the suite and the review see what shipping would produce:

1. A stacked shipment merges its parent's branch, a root shipment its start branch: `integrate.sh merge <worktree> <base_ref> "orch sync <base_ref>"`. A root shipment merges the local start branch only; a remote's copy of it is the user's to bring in.
1. `state=up-to-date`: nothing to sync. `state=staged`: leave the merge open for Step 2. Exit 3: resolve it as run.md, Step 4.3, says, with `sync` as the unit id and every merged unit of this shipment whose `owns` covers a conflicted file; when the resolver fails, `integrate.sh abort <worktree>` and record `sync: conflict` for the shipment, which Step 4 lists like a failing test.

In automatic PR delivery, fetch the destination base in the integration worktree when the base exists remotely and sync against that ref, leaving the start checkout alone. If the parent PR was already merged, use the start branch as the PR base and verify and review again against its fetched head. If an unshipped parent has no remote branch yet, verify locally and recheck the remote base when its gate opens.

## Step 2: Full suite, lint, types and user workflows

Reuse validated `<TASK_DIR>/final/<base>/tooling.md` from run.md Step 1; dispatch `mz-dev-pipe:pipeline-tooling-detector` (model as pinned) only when the artifact or its configuration identity is missing or stale.

The shipment's files are those `git -C <worktree> diff --name-only --diff-filter=d <base_ref>...HEAD` prints. Then, in one wave:

- When tooling names a test command, write a check request naming this worktree, the command, timeout, `id: final-tests-<s>-<final_round>` and `cache_context: null`. Use the detached procedure in run.md for a long check against a fixed, clean checkout. Save its request path for resume. Use synchronous `EXEC check` for a staged sync or a command that changes its tracked inputs. Save the receipt and log under `<SHIP>`. Without a test command, record `suite: not-run` and ask nothing.
- Run the configured lint/format checks the same way with distinct IDs. For projects using pre-commit, use `pre-commit run --files <the shipment's files>`; do not bypass it with direct linters. Otherwise use tooling's check-mode commands. Never silently rewrite files during verification.
- Run the configured whole-project type check through `EXEC check` with its own ID and receipt. Record explicitly when no type checker is configured. A changed sync/index/worktree identity invalidates earlier receipts; uncertainty always executes.

Report command IDs, actual exit status and log paths as checks finish. Commands that mutate one worktree must serialize. Read full failure artifacts when needed, forwarding at most 20 diagnostic lines:

- Green, with a sync staged: `integrate.sh conclude <worktree>` and record the new `tip`.
- Red, with a sync staged: `integrate.sh abort <worktree>`; record `suite: red after sync` and the failing tests.
- Red without a sync: record `suite: red` and the failing tests.
- Lint, format or type errors in the shipment's files: record them as `lint` or `types` findings with `file:line` and rule. Errors in other files were there before the run: record only their count.

**Definition of Done.** After sync, read `source_plan.md`, the shipment's unit specs and saved unit results for user workflows, including deferred scenarios, and the shipment's `standalone` line. Run the integrated shipment through its normal entry points with realistic data and the relevant connected components. For public contracts, persisted state or shared workflows, check the applicable adjacent case against its contract or invariant. Run known commands through `EXEC check` with `cache_context: null`. Record the checked revision or staged working state, relevant inputs, action, expected outcome, actual outcome and evidence for each criterion. A relevant change invalidates the affected evidence. A unit receipt or green suite alone does not cover the integrated workflow. Explain inapplicable checks. Treat failed or unavailable required outcomes as open items. Record comparable evidence for approved performance criteria or why measurement is unavailable.

**Benchmarks.** After that wave, for each `merged` unit of this shipment whose skill is `mz-dev-pipe:optimize`, one at a time and with nothing else running, so the numbers don't share the machine: dispatch `mz-dev-pipe:pipeline-measure-runner` with `measure_command: cd <worktree> && <the measurement command from the unit's spec>`, the approved sample, warmup and noise settings (default 10 repetitions, three warmups, CV ceiling 0.10), and `output_path: <SHIP>/bench_<id>_<final_round>.md`. Match the approved workload, measurement inputs and units, and record the measured tree. Compare only reliable evidence with the unit's `result` line and its spec's target. A missed target, or a median worse than the banked value by more than twice the measured CV in the metric's direction, is a `bench` finding: `<id>: <metric> <banked> → <median now>`. Treat an unreliable required benchmark as an unverified Definition of Done item. Report a missing exploratory benchmark as a limitation.

## Step 3: Review the shipment

First ensure every merged change has current passing cohort evidence under the policy reported by `EXEC init`. Pending, failed or unavailable current groups remain open items. For a completed protected retry, identify the current aggregate PASS on the descendant merge receipt in the shipment handoff and retain the superseded failed group as historical evidence. The initial full review covers the actual post-sync tree, the shipment's plan acceptance, cross-group interactions and integration completeness. Supply prior qualified cohort artifacts only to roles whose inputs permit them. Start each review with fresh agents and keep prior findings and author notes out of blind reviews.

First run `git -C <worktree> diff --quiet <base_ref>...HEAD`. Exit 0 means the shipment changed nothing (a sync merge alone doesn't count, since the three-dot diff starts at the merge base): record `review: no changes`, which Step 4 treats as a review with no findings, and add no unit for it. A review of an empty diff checks nothing, and a report of one reads like a pass.

When the suite isn't red, add a review unit and run it through the normal loop, so it goes to a review-role peer when one fits and to a subagent or a session otherwise. `<ship_index>` is the shipment's stable 1-based position in `dag.sh DAG ship-list`. Keep that numbering across review rounds and resumes.

1. For the first review attempt, use full scope. On later rounds or authorized retries of an incomplete review, use the most recent full-scope review record of this worktree that has validated coverage. Trace the fix and its affected callers, contracts, tests and cross-group interactions. Use `EXEC final-review-scope --request <JSON>` with `worktree`, `start_ref` (`<base_ref>`), `plan` (the absolute source plan path), `prior` (the full-scope review record), `affected_paths` (repository-relative paths from the impact analysis), `impact_complete` and `high_risk_impact`. Set `impact_complete: true` only when you have bounded the impact. Set `high_risk_impact: false` only after checking for public interface, schema, auth and security changes. The helper returns `mode: full` for uncertain changed-head impact, moved start refs, unknown or risky merges, stale reports or dirty snapshots.
1. Gather the coder notes. Concatenate the `<TASK_DIR>/units/<id>_decisions.md` files of this shipment's `merged` change units that have one into `<SHIP>/decisions.md`, each unit's text preceded by a line `# Unit <id>: <title>`; the entries keep their `## <choice>` headings. For a delta, include only notes relevant to the affected scope. Skip this when no unit has notes.
1. Write `<SHIP>/review_<final_round>.json` (or one file `<SHIP>/review_<final_round>_<providerInstanceId>.json` per vendor when `## Providers` lists multiple `reviews` targets):
   - Single reviewer (or outside T3): `{"id": "FR<final_round>-<ship_index>_Review", "title": "Final review of <shipment>", "kind": "review", "repo": "<repo>", "shipment": "<shipment>", "skill": "mz-dev-git:review-branch", "owns": [], "verify": "true", "depends_on": [], "backend": "auto", "estimate_minutes": 10, "spec": "<spec>"}`.
   - Multi-vendor review panel (`## Providers` lists 2+ targets on `- reviews:`): add one independent unit per target in parallel with id `FR<final_round>-<ship_index>_<providerInstanceId>_Review` (sanitizing non-alphanumeric characters in `<providerInstanceId>` to `-`) and `backend: "t3:<providerInstanceId>/<model>"`, using the exact same `<spec>` so every vendor reviews the same tree independently without seeing another vendor's findings.
   - The spec opens with `Base branch: <base_ref>.`, which review-branch's worker mode diffs against, and says: review every change between `<base_ref>` and this branch's head (`git diff <base_ref>...HEAD`), the work of this shipment, whose plan is `<TASK_DIR>/source_plan.md` and whose self-contained claim is `<standalone>`; honor the unit's `estimate_minutes` active review budget (reporting exact `reviewed_scope` vs any `unreviewed_scope` and remaining ETA if target is reached); apply the shipment-focus scope rule (a finding is `critical` or `major` only when a realistic trigger in supported workflows breaks an explicit acceptance criterion, stated invariant or core workflow, introduces a regression, or risks data loss or material privacy/security harm; speculative hardenings and exotic edge cases beyond acceptance are `minor` follow-ups); report findings with a severity of `critical`, `major` or `minor`, a `file:line`, a realistic trigger, frequency, user-visible impact and a one-line fix; change nothing. When the notes file exists, the spec ends with the line `Coder notes: <absolute path of <SHIP>/decisions.md>`; keep the JSON valid, so the line sits in the string as `\n`.
1. `dag.sh DAG add <that file> <REGISTRY>` for each review unit file (leave the registry out when there is none). It prints `lint: ok`.

For a full attempt, append `Final review scope: full`, `Expected head: <head>`, `Final start commit: <start>` and `Final plan SHA256: <sha256 of the source plan>` to the spec. For `mode: delta`, use the returned prior full-review commit as `Base branch:` and include `Final review scope: delta`, `Expected head: <head>`, and the returned list of affected paths.

For `mode: resume`, keep the returned original start commit as `Base branch:`, even at the same head. Save the helper's response under `<SHIP>/` before dispatch. Include `Final review scope: resume`, `Final review scope file: <absolute JSON path>`, `Final review scope SHA256: <sha256>`, and the same expected head, start commit and plan SHA256 fields as for a full attempt. A missing dimension reviews the full current scope. Completed dimensions can reuse exact-head evidence or recheck the bounded delta. Keep prior findings outside the Unit spec. For delta and resume, the controller must independently confirm each prior open item as fixed or carry it forward by ID using the new review's evidence. An empty delta findings list is insufficient to close an item.

On a retry in the same round, preserve the original unit and use the first unused `FR<final_round>-<ship_index>_R<n>_Review` with `n` starting at 1. If a scoped worker reports `final_review_scope: full required` or its checkout differs from the expected tip, record the attempt as incomplete in place of the generic retry gate in run.md. Add one full review with a distinct ID `FR<final_round>-<ship_index>_Full_Review` in the same round, using the next unused retry ID if that ID already exists. Name retry request and scope files with the new unit ID to preserve previous inputs. Use the full attempt's report at triage.

Then run run.md Steps 2 to 4 until no `FR<final_round>-*_Review` unit of this shipment is `running` or `pending`, and come back to Step 4 here. Each report lands at `<TASK_DIR>/units/<id>.md`. A review unit that ends anything but `done` counts as `review: not-run`, with the reason.

After a full-scope attempt or a same-head resume, save a record with `mode: "full"`, canonical `worktree`, exact `start_commit` and reviewed `head`, `plan_sha256`, absolute saved `report` and `report_sha256`. Set `complete: true` only after all required reviewers actually complete. On incomplete attempts keep `complete: false` and preserve the entire report, including its final coverage block, even when the worker is blocked. It lists completed dimensions independently of the report verdict. A changed-head scoped attempt is not a new full-scope record. Preserve the attempt's report and record under distinct paths. Reuse only through the scope helper's validated result.

## Step 4: Triage

Before collecting, filter the merged review findings against the run's ledger `<TASK_DIR>/settled.md`, as `<PLUGIN_ROOT>/shared/settled-findings.md` defines: label a materially new case `re-raised` and reassess it. Otherwise retain downgraded findings at their recorded severity and drop other closed findings. Keep any fixed finding that returns as a regression. Record `settled: <n> dropped, <n> re-raised` in `state.md` and list the dropped findings with their reasons in the final report. Reviewers never receive the ledger.

Apply `<SKILL_DIR>/references/review-triage.md` through `EXEC triage --request <path>` (`stage: "shipment"`) to all merged findings, including those carried across rounds, in `manual`, `auto` and `resume` modes alike. Use the post-triage decisions for open items, fixes and delivery in every mode: minor and auto-deferred findings consume no findings gate, retries or fix round (`disposition: accepted_with_deferrals`, preserving `raw_verdict`), whereas mandatory overrides and failed required checks, isolation or coverage are never waived. Keep deferred findings in the report even when the findings gate is skipped.

Collect the suite result and failing tests, a sync conflict, lint and type errors in the shipment's files, Definition of Done results, `bench` findings, and the post-triage review findings (merging all reports when a multi-vendor `reviews` panel ran, labeling each finding with its vendor and marking findings corroborated by multiple vendors). Only findings that remain blocking (`Critical`) after shipment-focus triage, every failing test, every lint or type error in the shipment's files, every `bench` finding, unverified or failing required Definition of Done criteria, and incomplete required final coverage are the **open items** (including any panel vendor whose review unit did not finish cleanly). List missing coverage with its reason, even with zero findings. Preserve valid findings from an incomplete report. `minor` and auto-deferred findings and errors that predate the run consume no gate or repair and are recorded in the deferred ledgers and final report.

No open items: go to Step 6.

## Step 5: The findings gate

**This orchestrator** presents this gate; it is a variant gate with named actions (when related operational gates share the exact same `(shipment, revision)`, batch them through `EXEC gate-consolidate`, dropping stale revisions while keeping external `shipment_delivery`, `protected_retry` and `dag_replan` approvals distinct). Write `<SHIP>/findings_<final_round>.md` with the suite result and its failing tests, the lint and type errors in the shipment's files, the Definition of Done results, the `bench` findings, then a table of findings (`severity | file:line | finding | fix`), and the minor findings after it.

**Automatic** (`mode: auto`): skip the selector and choose a response from the evidence. Treat critical findings, failed required checks and missing required coverage as delivery blockers.

1. Fix reproducible check failures and open findings after triage, starting with what prevents meaningful checks or review. The Fix response still creates change units. Use the candidate procedure from the mode reference when adding them: leave the existing IDs intact, order overlaps after their verified units, and include any necessary adjacent paths and regression checks. Keep the shipment in the run until the repairs merge and pass group review.
1. Retry unavailable required checks or review when there is evidence the retry can complete. A red suite requires a fix or a blocker; missing review alone does not justify editing code. After a fix, rerun affected checks and use fresh review for the current tip. Carry unresolved findings across rounds by ID and expand review to the full shipment when impact cannot be bounded.
1. Continue while each round fixes a finding or tests a materially different supported approach. The manual `MAX_FINAL_ROUNDS` cap does not apply. Use the no-progress rule in the mode reference for recurring findings and unavailable checks. When work cannot proceed, mark the shipment blocked if any delivery blocker remains. Continue independent shipments. Once only nonblocking findings remain, report any that could not be resolved and proceed to Step 6.

Journal the reason, chosen action and evidence for each round as the mode reference says.

**State**: `awaiting approval: findings gate <s> round <final_round>` in `what_remains`.

**Surface 1.** Emit as a chat message:

```text
## Final review of <s>, round <final_round>

<verbatim contents of <SHIP>/findings_<final_round>.md>

---
**Fix** — add fix units for the open items, run them, then check again; type which items to fix to narrow it  ·  **Continue** — defer the open findings as follow-ups and go to the shipment gate  ·  **Stop** — end here; this shipment does not ship
```

When required coverage is incomplete, replace **Continue** with **Retry review** — review the missing coverage before shipping. Offer **Fix** only if there are other fixable items and `final_round.<s>` is below `MAX_FINAL_ROUNDS`. When the fix rounds are used up, say so. Always offer **Stop**.

When a required Definition of Done check fails or is unavailable, withhold **Continue** even when review coverage is complete. Offer **Fix** for reproducible failures under the existing retry limit. For an unavailable check, offer **Retry checks**, record the blocker, and rerun Step 2 once the blocker is resolved.

**Surface 2.** AskUserQuestion, question `Round <final_round> of <s> found open items. What next?`, header `Findings`, with the same options and summaries as Surface 1. Without AskUserQuestion in your tool list, this is **No answer**.

**Response handling**:

- **Retry review**: return to Step 3 with a fresh unit ID and preserve valid final-check receipts under their existing identity rules. Keep open findings from the prior review by ID until reconciled. Exclude missing coverage from every **Fix** request.
- **Retry checks**: rerun the blocked Definition of Done checks from Step 2 against the same tree and return to Step 4. If the tree changed, start a new final round. If the same check is still unavailable, save `Status: blocked` with the affected criteria in `what_remains`.
- **Fix**, or typed text, which is Fix narrowed to the items it names: check `EXEC repair-status --shipment <s>` first (invalid/unavailable review evidence stays separate from failed reviews; honor `reassess_approach` on a second failed repair of the same invariant, `coverage_analysis` on a third failed review, and `recommend_decomposition` on a fifth cumulative repair or failed review), then dispatch `orchestrate-plan-compiler` (model: **opus**, as pinned) with the Phase 1 compile prompt plus `Fix round <final_round> for shipment <s>: add change units in shipment <s> with ids of FX<final_round>-<n> followed by a name for what each fixes, such as FX1-1_Lint_Errors, that fix these items: <the items, verbatim>. Set repair_of on each fix unit when an item traces to specific merged unit(s). At most one unit for tests, bugs, lint and types: mz-dev-pipe:debug for failing tests and bugs, mz-dev-pipe:polish for the rest. A bench finding gets its own mz-dev-pipe:optimize unit with exclusive: true, whose spec repeats the original unit's measurement command, metric and target. Each unit's verify runs the repository's full suite. Keep every existing unit unchanged.` Run `dag.sh DAG lint <REGISTRY>` and show `dag.sh DAG render` in chat. Add a `(review)` line under `## Lessons` for each item that a later plan should avoid. Set `final_round.<s>` to one more, `dag.sh DAG ship-mark <s> running`, `Phase: run`, and continue with run.md Step 2; run.md Step 4d starts this flow again at Step 1 once the fixes are merged and reviewed.
- **Continue**: go to Step 6 only if required coverage is complete and required Definition of Done checks passed. Otherwise record `Status: blocked` and the missing evidence in `what_remains`. Record each open review finding as deferred with `by: user` through `EXEC findings-upsert --request <path>` (`actor: "user"`, `lifecycle: "owner_deferred"`), syncing `<TASK_DIR>/deferred.md`, `<PROJECT_ROOT>/.mz/reports/<task_name>_deferred.md`, `<PROJECT_ROOT>/.mz/reports/deferred.md` and `<TASK_DIR>/settled.md` as `<SKILL_DIR>/references/review-triage.md` describes; failing tests, lint and type errors are not findings and stay listed as open items.
- **Stop**: `dag.sh DAG ship-mark <s> blocked note=stopped at findings gate` and go to Step 8.
- **No answer**: `Status: blocked` with the gate in `what_remains`, and stop.

**Unattended** (`unattended: true`): skip both surfaces. Choose **Fix** for fixable items if any exist and `final_round.<s>` is 1. Otherwise, choose **Continue** when review coverage is complete and the required Definition of Done checks passed, or record `Status: blocked` with the missing evidence in `what_remains`. Log the choice under `## Auto-approvals` as `<PLUGIN_ROOT>/shared/approval-gate.md`, "Unattended mode", says.

Journal the gate as `<PLUGIN_ROOT>/shared/approval-gate.md` says, with `<SHIP>/findings_<final_round>.md` as the artifact.

## Step 6: Size and PR text

For the shipment's current tip, once required evidence still covers it (advance `final_round.<s>` and return to Step 1 when the tip or a check input changed):

1. **Size.** `git -C <worktree> diff --shortstat <base_ref>...HEAD`; the diff size is insertions plus deletions. Warn above about 1000 lines: a reviewer will struggle with it, and the user may want it split.
1. **Facts.** Write `<SHIP>/facts.md`: the shipment's title and `standalone`; its units with a one-line result each; its stack position (`Stacked on #N (<branch>) — merge after it`, or `Based on <start_branch>`) and merge order among its siblings; the suite, lint and type commands with their ids, exit status and log paths (restack reads these commands from here); the review verdict and finding counts; the diff size. It never holds an attribution line.
1. `dag.sh DAG ship-mark <s> verified diff_lines=<n>`.
1. **PR text** (`delivery: pr`). Draft `<SHIP>/pr.md` from `facts.md` alone: line 1 `# <PR title>`, then the body, with the merge order near the top when the shipment is stacked. Then naturalize it in place with the Skill `mz-creative:naturalize`, args `@file:<SHIP>/pr.md preserve:<branch names, PR numbers, unit ids, file paths, commands>`. Only the naturalized `pr.md` goes to the gate and to GitHub. A failed pass, or a missing file after it, is `dag.sh DAG ship-mark <s> blocked note=naturalize failed: <reason>`, unattended included; it is never skipped. Under `delivery: local`, write `<SHIP>/landing.md` instead, a plain summary of what lands and where, with no naturalize pass.

## Step 7: The shipment gate and delivery

A stacked shipment's gate waits, unasked, until its parent is `open` (`pr`) or `landed` (`local`); other work keeps moving. In automatic PR delivery, a parent confirmed `merged` also releases the gate after Step 1 reselects and verifies the base. A blocked parent blocks undelivered descendants.

**Automatic** (`mode: auto`): require current passing group review, complete required final coverage, passing required checks and zero open critical findings. Match evidence to the current base and tip and confirm delivery matches startup authorization. An unresolved sync conflict blocks delivery. On stale evidence return to Step 1. Show the artifact and record the approval and delivery intent in state before any side effect. Include the repository, base ref and SHA, head branch and verified SHA. Follow the matching Approve path without the selector, with these recovery rules:

- **PR**: before creating, and after an interrupted or ambiguous create, look up the exact head and base via `gh pr list --repo <owner/repo> --head <branch> --base <base> --state all`, then GitHub MCP, then T3 `mcp__t3-code__pull_request_list` as `<PLUGIN_ROOT>/shared/host-t3.md` describes. Use the matching PR's detail read when the list lacks the head repository or SHA. Adopt an open or merged matching PR and record its receipt and status. A closed or mismatching PR is a blocker. Only create or fall through to another create tool after confirming absence. On resume, compare the remote ref with the intended SHA before deciding whether it still needs pushing.
- **Local**: if the target branch already contains the intended verified SHA, record the landing. If the checkout is inaccessible or a safe fast-forward fails after sync and re-verification, mark the shipment blocked and keep its branch and evidence.

Use the base from the verified delivery intent when creating the PR. On delivery conflict or missing capability, try evidence-backed recovery under the mode reference. If recovery is unavailable, mark the shipment blocked and continue independent work. Never force a push or land.

Under `pr`, a naturalized `pr.md` must exist for the current tip. Write `<SHIP>/gate.md`: the shipment id and title, `standalone`, its units, diff size with the warning when it applies, stack position, open items left, and for `pr` the base branch and `pr.md` verbatim, for `local` the landing target and `landing.md`. Regenerate `dag.html` through DAG_VIEW and show it.

**State**: before Surface 1, `what_remains: ["awaiting approval: shipment gate <s>"]`.

Under `local` delivery, first run `EXEC gate-policy` (`kind: final_land`, `push: false`, with the fast-forward, checks and open-Critical facts): on `auto`, take the **Approve**, `local` path below without asking and log it as run.md Step 5 says. A `pr` shipment always asks. Open the gate with `EXEC gate-policy` `{"op": "open", ...}` and batch it with other open gates (`EXEC gate-consolidate`); put the deferred findings of this shipment in it, and start the message with a one-line summary.

**Surface 1.** Emit as a chat message, through `mcp__t3-code__send_to_user` under `host: t3`, as `<PLUGIN_ROOT>/shared/approval-gate.md` says:

```text
## Shipment gate: <s>

<one line: what ships, where, checks and open items>

<verbatim contents of <SHIP>/gate.md>

---
**Approve** → <pr: push <branch> and open the PR against <base>  ·  local: fast-forward <start_branch> to <approved_sha>>  ·  **Reject** → ship nothing; the branch stays
```

**Surface 2.** AskUserQuestion, question `Shipment <s> is ready.`, header `Ship`, options **Approve** and **Reject**. Any other answer is feedback: apply it, rebuild `gate.md` (and `pr.md`, naturalized again), and emit the whole message again. Without AskUserQuestion, nobody can answer: that is **No answer**.

**Response handling**:

- **Approve**, `pr`: confirm the tip still equals the gate's. `integrate.sh push <repo> <remote> orchestrate/<task_name>/<s>` and quote its `pushed=… sha=…` line; exit 1 means the remote moved, so never force: sync, verify again and re-gate. Then create the PR through the chain, with `<owner/repo>` from `git -C <repo> remote get-url <remote>`: `gh pr create --repo <owner/repo> --base <base> --head <branch> --title <pr.md line 1> --body-file <body file>`, then GitHub MCP `create_pull_request` (`mcp__github__*`, `mcp__plugin_github_github__*`), then under `host: t3` `mcp__t3-code__pull_request_create`, then `Status: blocked` with the push and `gh pr create` commands in `what_remains`, asking the user to sign in to `gh`, connect a GitHub MCP server, or run inside T3 Code. `<base>` is the parent's branch when stacked, else the start branch. Take the PR number and URL from the reply, `dag.sh DAG ship-mark <s> open pr_number=<n> pr_url=<url> base_branch=<base> branch=<branch>`, record them under `integration.<s>.pr`, and under T3 call `mcp__t3-code__link_pull_request` with the URL unless `pull_request_create` made it. No remote: the same blocked ending. Regenerate and show `dag.html`.
- **Approve**, `local`: sync the start branch first: `integrate.sh merge <worktree> <start_branch> "orch sync <start_branch>"` and re-verify as Step 2 does. When that changed the tip, or `land` says `merge <start_branch> into <approved_sha> first`, advance `final_round.<s>`, return to Step 1 and gate again. Otherwise `integrate.sh land <start_checkout> <start_branch> <approved_sha>`: `tip=<sha>` is `dag.sh DAG ship-mark <s> landed landed=<sha>`; any other failure, such as a checkout on another branch or uncommitted edits in the way, records `landed: no` with the message and the command for the user, never forced. When `start_checkout` is not a repository this session may touch (a `--bg` worktree), record `landed: user` and tell the user `git -C <start_checkout> merge --ff-only <approved_sha>`.
- **Reject**: `dag.sh DAG ship-mark <s> blocked note=rejected`. Its descendants wait and are reported in Step 8.
- **No answer**: `Status: blocked` with `awaiting approval: shipment gate <s>`, and stop.

**Unattended**: emit Surface 1 and skip Surface 2, but never push and never land: both change something outside this machine or the user's branch. Leave the shipment `verified`, and log it under `## Auto-approvals` as not approved.

**Fresh context.** In automatic mode keep dispatching from the saved state. In manual mode, after a shipment is delivered, when no unit, check or review is running and other shipments still wait, end the message with one line: `Nothing is running: /clear, then /orchestrate resume <task_name>, continues from the state on disk with a fresh context.` Never suggest it while a subagent runs, because subagents die with the session.

Journal the gate with `<SHIP>/gate.md` as the artifact. A `pr.md` edit after an approved gate, such as a restack note, always goes through naturalize again.

## Step 8: Report and finish

Run once every shipment in `dag.sh DAG ship-list` is `open`, `landed`, `merged`, `skipped` or `blocked`, or `verified` in an unattended run. A shipment still `pending`, `running` or `done`, or `verified` with a gate that can still be asked, keeps the run open. Write `<PROJECT_ROOT>/.mz/reports/<task_name>.md`:

- **Shipments**: one line per shipment in tree order: its status; for `open`, the PR URL, its base and the merge order (`merge #11, then #12`); for `landed`, `landed <sha> on <start_branch>`; for others the reason (`not shipped: <reason>`, `waiting on <parent>`, or the `gh pr create` commands when the chain ended blocked); the diff size; the worktree that remains. End with the absolute path of `dag.html`, regenerated through DAG_VIEW.
- **Units**: the output of `dag.sh DAG render`.
- **Final checks**: per shipment and round, the suite, lint and type results, the observed Definition of Done outcomes, the re-measured benchmarks, the review's finding counts by severity, plus each checkpoint with the merge it blamed, if any.
- **Grouped reviews**: list each passing group whose receipt records `isolation: unqualified` and its member units.
- **Open items**: what is left, with `file:line`, and the minor findings that were not deferred.
- **Deferred findings**: run `EXEC findings-sync` so `<TASK_DIR>/deferred.md`, `<PROJECT_ROOT>/.mz/reports/<task_name>_deferred.md`, `<PROJECT_ROOT>/.mz/reports/deferred.md` (repository-wide deferred ledger across runs) and `<TASK_DIR>/settled.md` reflect the final `findings` state in `execution.json`. Include every line of `<TASK_DIR>/deferred.md`, grouped by class, each with location, trigger, impact, who deferred it and why. `<PROJECT_ROOT>/.mz/reports/<task_name>_deferred.md` carries a one-line heading naming the run so it can be handed to `/build`, `/debug` or `/orchestrate-plan` as its own task. Write `None.` when nothing was deferred.
- **Concerns**: what workers raised in `DONE_WITH_CONCERNS` results.
- **Kept branches**: failed attempts whose branches and worktrees stay for inspection.
- **Auto-decided gates**, when present: one line per `auto_decisions` entry in `execution.json` (and per automatic-mode decision): the gate kind, unit, the `rule` that decided it and its `reason`. Write `None.` otherwise.
- **Automatic decisions**, when present: the mode, gate outcomes, revised scope, evidence and any unresolved blocker.

Clean up only landed shipments, after all of them: `integrate.sh cleanup <repo> <worktree> <integration_branch> <start_branch>` when the tip is unchanged and the worktree is clean, otherwise keep it and say why. Worktrees of `open` shipments stay, because restack and feedback need them.

Show the report's Shipments lines in chat with the report's path, then the deferred findings as a short list (`<count> deferred:` and one line per class with its location) and the path of `<task_name>_deferred.md`. Set `Phase: done`, `phase_complete: true`. `Status` is `aborted_by_user` after Abort, `blocked` when a unit or shipment ended `blocked` or a gate is unanswered (its reason stays in `what_remains`), and otherwise `complete` with `what_remains: []`.

The orchestration ends here, whatever the `Status`: stop closing messages with the `dag.sh DAG summary` line, including for any work the user asks for afterwards in this session. A later `restack` or `feedback` input starts those phases.
