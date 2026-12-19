# Phase 2: Run the DAG

Expand `<PROJECT_ROOT>`, `<SKILL_DIR>`, `<PLUGIN_ROOT>` and `<TASK_DIR>` before every Read, command and dispatch prompt. `DAG` is `<TASK_DIR>/dag.json`; `dag.sh` and `integrate.sh` are the scripts under `<PLUGIN_ROOT>/scripts/`. Every unit status change goes through `dag.sh mark` and every shipment status change through `dag.sh ship-mark`. Use the existing `state.md` for phase, integration worktrees, gates and the launch and recovery records in backends.md.

Execution evidence uses schema version 1. Ordinary runs use `<TASK_DIR>/dag.json`, `<TASK_DIR>/execution.json` and `<TASK_DIR>/state.md`. For a protected run recover the private coordinator directory from the saved locator and the coordinator's T3 thread. Load its authoritative DAG, execution sidecar and run state before reconciliation, including when resuming the ship phase. A missing private file in a previously moved run stops reconciliation. Set `<helper_path>` to `<PLUGIN_ROOT>/scripts/execution.py`, then expand `EXEC` to `python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>"` using the resolved controller paths. Use the same DAG for `dag.sh` and render the same state.

Run `python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" init` to create or validate the sidecar. Unsupported versions stop the run without overwriting evidence. DAG remains the source of unit status. The sidecar distinguishes implemented, merged and reviewed. Read `<SKILL_DIR>/phases/review_groups.md` before the first merge.

For a long deterministic check or eval on a fixed worktree, save the normal check request with a unique ID for the exact attempt. Use the same absolute request path to start the check and retrieve its status.

```text
python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" check-start --request "<check_request_path>" --compact
python3 "<helper_path>" --dag "<dag_path>" --state "<state_path>" check-status --request "<check_request_path>" --compact
```

Keep the checkout, request and required external inputs stable through completion. A replacement controller can observe the pinned launch environment without using that environment itself. A pass requires `status: complete`, zero helper exit status, command `exit_code: 0` and a validated log. Start an unknown job or restart a lost job with the original inputs and launch environment after confirming that retry is safe. A stale job with `running: true` still owns its probe. Wait for it before starting a new attempt ID. Use a new attempt ID for changed inputs, a changed launch environment on retry, or a completed failure. Keep GPU and other exclusive-resource runs serialized. Eligible commands run in the foreground within the job and write outputs outside tracked inputs.

Protected retries use the stricter verification and recovery procedure in Step 5.

You orchestrate only. Workers write the code; the resolver resolves conflicts; you dispatch, merge, verify and ask.

While `Phase` is `run` or `ship`, every status message you post, whether a watchdog check, a merge, a wave rollup, a result or a gate, ends with the line `dag.sh DAG summary <UNIT_DEADLINE in minutes> <MAX_WORKERS> <state_path> <resolved state.md>` prints (or the 2-argument form before `<state_path>` exists), quoted as it is. It counts the units done, running and waiting, the dependency waves left, an evidence-based ETA range once multiple units have measured durations, and the shipment-focus rollup (accepted clean vs deferred, review rounds, first-pass, repeats, open blockers, auto vs owner deferrals, reopened, verification/cache time saved and waiting gates/quota; structured JSON is also available via `EXEC metrics`). Refer to a unit by its id, which already carries its name.

Wave rollups, gates and the final report also regenerate `<TASK_DIR>/dag.html` through DAG_VIEW and show it, as SKILL.md says; watchdog lines and single results don't. Do it after the message is written, so a failed script or render never delays it.

Read `<SKILL_DIR>/phases/backends.md` before the first dispatch: it says how each backend is dispatched, how its result comes back, and how silent units are caught.

## Step 0: Reconcile after a restart

Run this step when resuming `Phase: run` or reconciling shipments mid-flow. A controller restart does not prove a worker exited.

1. Reconcile protected retries first using Step 5's protected retry procedure. For each other shipment under `integration`: when `git -C <worktree> rev-parse -q --verify MERGE_HEAD` succeeds, a merge was cut short: `integrate.sh abort <worktree>`. When its worktree folder is gone but its status in `dag.sh DAG ship-list` is `running`, `done` or `verified`, run Step 2's `init` again, which checks the branch out into a new worktree. A shipment that is `open`, `landed`, `merged`, `skipped` or `blocked` needs nothing here; the shipment flows below pick up the rest.
1. When REGISTRY lists attached peers, re-attach them, because their attachment names the old session's address: invoke `mz-orchestrate:orchestrate-attach` with each peer's name and its stored `role.note`.
1. For each ordinary unit `dag.sh DAG list done` prints with `kind: change`: merge it (Step 4). Protected launches stay in Step 5 reconciliation.
1. For each ordinary unit `dag.sh DAG list running` prints, use its current `## Worker launches` entry and backends.md, "Launch records and terminal evidence":
   - On a peer send `ORCH-STATUS`, on T3 query the saved `task_id`, and on a background session query `session.sh state` using its stored session ID. For a headless session or Codex run, look up its recorded host job. Keep live workers running with their original launch identity; refresh a live T3 child's deadline so the watchdog can see a lost wake. Record and escalate unknown status without starting another worker or cleaning up.
   - Reconcile an authenticated terminal result. If none arrived, look for a commit beyond `base_commit` on the recorded branch (`git -C <repo> rev-list --count <base_commit>..<branch>`). On a linked machine first use `integrate.sh fetch <repo> origin <branch>`. Reuse validated verification evidence for that exact tip or run the exact approved verify in a fixed checkout of the tip. Follow Step 3 with that candidate, checking scope and running integration verification separately.
   - With no usable result or committed candidate, handle cancellation, quota, API and reviewer outcomes under their existing policies. For authenticated terminal connectivity evidence use Step 3 and the one retained-worktree recovery in backends.md. Check the persisted consumed marker before dispatch. Log the absolute checkout and branch for already consumed, unsupported or otherwise blocked recovery and continue independent work.
   - For an ordinary lost attempt eligible for requeue, retain required evidence and inspect the surviving checkout first. If `integrate.sh cleanup` refuses, record the refusal and preserve the worktree and branch. Escalate with the reason and continue safe independent work. Requeue only after successful cleanup.
1. When a checkpoint was running, query its saved `checkpoint_request` with `EXEC check-status` and continue Step 4b. Keep its probe until the job reaches a terminal state. Start an unknown check or restart a lost one on the same fixed probe when retry is safe. If an older checkpoint has no saved request, reconcile its probe and schedule a fresh checkpoint.
1. Read the group review isolation policy from `EXEC init`. Reconcile merged changes with their recorded merge commit and integration worktree using `record-merge`. The same call replays an already completed protected receipt. Leave any unrecorded protected merge in Step 5 reconciliation, then resume pending groups on their frozen snapshots. In optional mode, also retry each group marked `unavailable` once on resume. Dispatch fresh reviewers and submit new evidence under the existing group ID. If the review still cannot complete, report the blocker. Do not release dependents through raw DAG status.
1. For each shipment `dag.sh DAG ship-list done` and `ship-list verified` print, resume its ship flow at the step its status implies, as ship.md, Step 0, says. Its units are not touched.
1. Say in chat what was merged, re-queued and asked, then continue with Step 2.

## Step 1: Prepare

1. Read the group review isolation policy from `EXEC init`. Detect tooling once per repository in `repos` with `mz-dev-pipe:pipeline-tooling-detector` (existing model pin), writing `<TASK_DIR>/final/<repo basename>/tooling.md`; reuse that named artifact only while its configuration inputs match. No worktree exists yet: each shipment gets its own at its first dispatch, in Step 2.
1. Read delivery from the first line of `dag.sh DAG render`. In automatic mode compare it to the saved startup authorization before dispatch. If they differ, block the run and preserve both records. In manual mode the DAG's delivery wins.
1. Set `Phase: run`, `phase_complete: false`.

## Step 2: Dispatch ready units

Run `EXEC ready` and `dag.sh DAG list running`. When the owner has authorized a protected retry in Step 5, run `EXEC ready --retry-unit <id>` for that unit. The helper intersects DAG readiness/exclusive rules with current passing review evidence, and holds a stacked unit until its shipment's branch contains the merge commit of every dependency in the parent shipment. Choose each eligible unit's backend as backends.md says while a slot is free. A shipment's suite and review, run by ship.md, take worker slots like any unit. Never use `dag.sh DAG ready` alone for dispatch. When review is the only thing preventing progress, close the pending cohort and run Step 4c; do not wait indefinitely for three units. Review jobs share worker slots; unrelated ready work continues as results arrive. An `exclusive` unit runs alone.

### Open the shipment

A shipment has no worktree until its first unit is dispatched. Before building that unit's envelope:

1. Pick the base ref. A root shipment starts from the start branch: `HEAD` for the first shipment of a repository, afterwards the `start_branch` recorded for it. A stacked shipment starts from its parent's branch, `orchestrate/<task_name>/<parent>`, which exists because the parent's first unit was dispatched before this one became ready.
1. `integrate.sh init <repo> <task_name> <shipment> <base ref> <PROJECT_ROOT>/.mz/worktrees/<task_name>/<shipment>`. Record `start_branch`, `start_checkout`, `integration_branch`, `worktree` and `tip` under `integration.<shipment>`, with `repo` and, for `delivery: pr`, `remote: origin`. When the repository is a `--bg` session's worktree, `start_branch` and `start_checkout` are the branch and checkout the session left, not the worktree's own. When it prints `dirty=yes`, tell the user once per repository that uncommitted edits in their checkout are not part of the run; `dirty=unknown` means the session can't see them.
1. `dag.sh DAG ship-mark <shipment> running branch=<integration_branch> base_branch=<start branch, or the parent's integration branch>`.
1. Take the baseline in the new worktree directly with `EXEC check --request <JSON file>` using the repository test command, worktree, timeout and `cache_context: null`. Save the receipt and full log under checkpoints; record actual pre-existing failing tests as `baseline_failures` and `checkpoint: <tip>` for this shipment. A repository without a test command gets `checkpoint: off`. A file existing is not proof a check is current.

### Sync a stacked shipment

Before each dispatch into a stacked shipment, bring its parent in: `integrate.sh merge <worktree> orchestrate/<task_name>/<parent> "orch sync <parent>"`, then verify it as Step 4 verifies any merge. `state=up-to-date` needs nothing. On `state=staged`, run the repository's test command from tooling through `EXEC check` in the worktree; with none, there is nothing to run. Exit 3 goes to `orchestrate-merge-resolver` as Step 4.3 says, with `sync` as the unit id. Then `integrate.sh conclude <worktree>` and record the new `tip`. A red sync is aborted and goes to Step 5 with reason `red after parent sync`.

### Design decisions before dispatch

Read the approved unit spec and any deferred dependency questions before marking it running. Resolve only the named facts that could change acceptance, an interface or failure behavior. Check the current approved dependency artifacts and integration tree. Record short assertions with IDs, evidence, an expected observable result, the approved spec identity and the relevant dependency heads or context artifact hashes in `<TASK_DIR>/units/<id>.design.md`. Refresh stale assertions when those inputs change. Add the artifact to the authorized handoff for this unit. Units without a material open question need no extra reviewer or artifact. If a choice changes an approved requirement or remains unresolved, use Step 5 for that unit and keep unrelated ready units moving.

### Build and send the envelope

For each unit:

1. Its base is the current `tip` of its shipment's integration worktree (`git -C <integration worktree> rev-parse HEAD`), after the shipment is open and, when it is stacked, synced. Its branch is `orch/<task_name>/<id>` on the first attempt and `orch/<task_name>/<id>.<attempt>` on a retry, so a failed attempt's branch and worktree stay for inspection.

1. For an ordinary dispatch, `dag.sh DAG mark <id> running base_commit=<base> branch=<branch> deadline=<now plus UNIT_DEADLINE> extended=no`. For a protected retry, prepare the envelope, then use `EXEC retry-claim` at dispatch as described in Step 5. The claim performs the counted running transition.

1. Build the envelope from the unit, in the `ORCH-UNIT` format of `<PLUGIN_ROOT>/skills/orchestrate-worker/references/protocol.md`: `owns` comma-separated, `deadline` now plus `UNIT_DEADLINE`, and the unit's `spec` after `--- spec ---`. For full-profile dispatch, append a short handoff with a `tooling: <TASK_DIR>/final/<repo basename>/tooling.md` line, so the worker runs known test and lint commands itself instead of dispatching detector or runner agents, and each context dependency's ID, required outcome or interface, and absolute path to its report. Do the same on retry for the failed stage, actionable finding and any owner decision. Keep complete context reports and retry evidence as named artifacts. When the backend cannot read those paths, inline the required evidence in that dispatch.

1. For complete approved change units of `mz-dev-pipe:build`, `mz-dev-pipe:debug` or `mz-dev-pipe:polish`, write the controller execution contract described by the protocol and set `execution-profile: approved-unit-v1`, `execution-contract: <absolute contract path>`. Project the existing approved unit (including optional `risk_level` from `risk` and `invariant_matrix` from `invariants` when the unit defines them; do not fabricate an invariant matrix on low-risk units that omitted it), reading list, dependency interfaces, test strategy and current tooling; do not re-plan it. The lean profile costs about half of `full` per unit and runs about 40 minutes shorter, so `full` for one of these skills is the exception: when acceptance, test strategy or interface context is missing, add it to the contract from the approved plan when the plan states it; otherwise use `full`, add `- full-profile <id>: <missing fact>` under `## Notes` in state.md (not the unit's `note`, which a `--bg` session's id uses) and repeat that reason in the dispatch manifest. Other skills use `execution-profile: full`, `execution-contract: none`. Persist these fields in every backend's envelope and brief.

   For this profile keep the envelope spec byte-equivalent to the approved unit spec. In the contract reading list, lead with a short handoff naming the approved outcome, owned paths, acceptance checks and the dependency interfaces needed for this unit. Link the full dependency reports and necessary retry evidence there. Load the required interfaces and only the sections of supporting artifacts needed for the current phase. Give blind reviewers only their permitted evidence, excluding previous findings and retry rationale.

1. Dispatch it on its backend, as backends.md says.

Emit the manifest first, then send every dispatch of the batch in one message:

```text
Dispatching units, batch <b> — <N> agents in parallel
Purpose: run ready units of <task_name> in their own worktrees
- <orchestrate-unit-runner | session <name> | peer <name> | t3 <provider>/<model>> — <id>: <title>
```

Don't wait for the batch. Each result arrives on its own, as a notification or a message; handle it in Step 3, then come back here, so a freed slot is filled as soon as a unit ends. When every runner of a batch has reported, emit its rollup:

```text
Wave complete (units, batch <b>) — <returned>/<dispatched> agents returned
- <worker>: <STATUS> — <id> <merged|gate|retry>
<dag.sh DAG summary line>
```

## Step 3: Handle a result

On a normal wake or restart, apply the same launch ID and terminal evidence checks from backends.md. Ignore results from superseded launches. Without an authenticated result or recoverable committed candidate, a confirmed terminal connectivity error takes the single retained-worktree path there. If it is unavailable, record the checkout and blocker and use Step 5 while preserving the branch and all local bytes. Do not send this outcome through generic fresh retry or cleanup.

Use Step 5 to reconcile a protected launch before ordinary result handling. A passing committed candidate receipt for the same launch and tip is required before Step 4. Preserve the checkout and return to the owner gate when the candidate failed or the launch cannot be confirmed.

Take the last `ORCH-RESULT` envelope in the worker's output or message (for a T3 child, the one backends.md builds from `task_status`); the unit's `worktree` and `worktree_branch` are in DAG by now. When its `--- report ---` section isn't `none`, Write that text to `<TASK_DIR>/units/<id>.md`; the unit's worktree may already be gone. When its `--- decisions ---` section is present and isn't `none`, Write that text to `<TASK_DIR>/units/<id>_decisions.md` too; a missing section counts as `none`. Output with no envelope counts as `status: FAILED` with note `no result from the worker`.

- **`DONE` or `DONE_WITH_CONCERNS`, `kind: change`.** Require `verify: pass` for the reported branch tip and check that `head-commit` equals that tip. Missing, stale or failed worker verification follows the failure path. Run `integrate.sh scope <repo> <base_commit> <branch> <owns globs…> | dag.sh DAG strays <id>`. Exit 0 means the unit stayed inside `owns`, or its edits outside it are small enough to stand without asking: at most 2 files and 20 changed lines in all, no binary, lockfile or migration, and no file another unit owns that can run in parallel. Add each `accepted` line to the unit's concerns for the final summary. Exit 3 prints one `gate:` line per reason: go to Step 5 with reason `edited outside owns` and those lines. Any other exit is an error to report. On exit 0, `dag.sh DAG mark <id> done head_commit=<sha> result=<one line>` and merge it (Step 4). Keep the concerns for the final summary. For an `mz-dev-pipe:optimize` unit, the one line is the metric with its baseline and banked values from the worker's results block, such as `p50 latency ms: 16.2 → 4.1`, because the final phase measures it again against that value.
- **`DONE` or `DONE_WITH_CONCERNS`, `kind: review` or `kind: context`.** `dag.sh DAG mark <id> done result=<TASK_DIR>/units/<id>.md`, keep review findings for the final summary, and clean up as in Step 4. A context unit whose `--- report ---` is `none` has nothing for its dependents: treat it as `FAILED` with note `no report`.
- **`BLOCKED`, final review unit.** Mark the review blocked, retaining the blocker and saved report. Follow ship.md for fallback, coverage recovery and triage. A partial report is evidence for that procedure; it cannot complete the review gate.
- **`FAILED`, or verify `fail`.** Before retrying, retain phase and check evidence. Repair only the failed phase and invalid successors on a compatible surviving worktree; run fresh reviewers where review is invalid. Never replay research/planning or valid test authorship merely because a later check failed. If recovery cannot be validated, retry fresh. The existing `MAX_AUTO_RETRIES` bound still applies; then Step 5 with reason `failed twice`.
- **`BLOCKED`.** Normally Step 5 with the worker's question and options. An authenticated approved-unit result with `verify: not-run`, `retry: test-review-findings` and `retry-evidence: <absolute path>` may use the remaining `MAX_AUTO_RETRIES` allowance for one retained-worktree continuation. Require the original worktree, branch and base to match and be safely re-enterable. Record the blocked attempt and count the new attempt through `dag.sh DAG mark` transitions out of and back into `running`. Pass the retry evidence path as `recovery-evidence:` in the envelope, preserving the approved spec and contract bytes. Keep the same branch, base and worktree and start a fresh worker. It revalidates the evidence before dispatching fresh reviewers. If any prerequisite fails, return to Step 5.
- **`REFUSED`.** Step 5 with the refusal reason.

For an eligible continuation, follow the corresponding retained-worktree recovery path in backends.md, honoring the unit's approved backend and model pins. Finding-specific and connectivity authorizations use separate envelope fields.

A unit that ends any way but merged and whose branch adds no commits (`git -C <repo> rev-list --count <base_commit>..<branch>` prints 0) is normally cleaned up as in Step 4. Retain the checkout through the finding-specific decision or confirmation and through any connectivity escalation. A branch with commits stays, with its worktree, for the user.

## Step 4: Merge

Use Step 5 for a protected merge. Ordinary merges into one shipment's worktree run one at a time, in the order results arrive; shipments merge independently. Use the integration worktree of the unit's `shipment`. Use the exact approved command as the unit's verification on both the worker and integration paths. If the command needs to change, use the out-of-plan gate. Checkpoints and final verification still run the full suite.

1. `integrate.sh merge <integration worktree> <branch> "orch merge <id>: <title>"`.
1. `state=up-to-date`: the unit added nothing. Still record its verified identity and review coverage; `merged` alone cannot satisfy a dependency. Use an existing recorded merge containing its head when one exists; otherwise record an explicit no-change concern and keep dependents gated until review is resolved. Do not fabricate a merge receipt.
1. Exit 3 with `conflicted=<file>` lines: dispatch `orchestrate-merge-resolver` (model: **opus**, as pinned) with the integration worktree, the conflicted files, `DAG`, the unit id, the ids of merged units whose `owns` cover those files, and their verify commands. When `## Providers` sets `merge` to a target other than this session's own provider, run the resolver as a T3 child instead: `delegate_task` with `role: "implementation"`, `isolation: "shared"`, `mode: "async"`, that target and its effort, and a `task` that says: work only in the absolute integration worktree path, resolve the conflicted files so every listed unit's spec still holds, `git add` them, run the verify commands there, commit nothing, and end with `STATUS: DONE` or `STATUS: BLOCKED` and a short report. Wait with `t3_background_wait`, then read `task_status`. Quota follows `phases/providers.md`, "Quota fallback". On `DONE`, continue with 4. On anything else, `integrate.sh abort <integration worktree>` and go to Step 5 with reason `merge conflict` and the resolver's report.
1. Run the unit's `verify` through `EXEC check --compact --request <JSON file>` in the **integration worktree with its staged merge/index**, never the worker checkout. Default `cache_context` is null; reuse requires the complete explicit context in review_groups.md. Report status, observed duration and log path. Inspect relevant log sections for an ambiguous failure or baseline comparison. Red: `integrate.sh abort <integration worktree>` and Step 5 with reason `red after merge`.
1. `integrate.sh conclude <integration worktree>`, record the new `tip`, `dag.sh DAG mark <id> merged`, then `EXEC record-merge --unit <id> --worktree <integration worktree> --commit <tip>`. Include `--approved-repair` for an ordinary repair when Step 5 granted it. Preserve required worker evidence before running `integrate.sh cleanup <repo> <worktree> <branch> <integration_branch>`. On guard refusal, record its reason, path and branch, leave both in place and continue independent work. Only after successful cleanup remove the harness branch when safe and run `session.sh forget <worktree>` for fresh sessions. A failed receipt stops dependent dispatch. A failed forget leaves the verification outcome as recorded.
1. `integrate.sh merges <integration worktree> <checkpoint>` lists the merges since the shipment's last green checkpoint. With `CHECKPOINT_EVERY` or more, and no checkpoint already running for this shipment and no `checkpoint: off`, start Step 4b.

Then run Step 4c when a risk unit, three-unit/400-line bound, frontier exhaustion or waiting dependent closes a cohort, and Step 4d when this merge or review may have finished the shipment; otherwise return to Step 2.

## Step 4b: Checkpoint

A unit's own `verify` passing on the merged tree doesn't show that the other units' tests still pass. A checkpoint runs the full suite on a fixed commit in a probe worktree, `<PROJECT_ROOT>/.mz/worktrees/<task_name>/<shipment>.probe`, so merges and dispatch go on while it runs. Checkpoints belong to a shipment worktree, not to the repository.

1. `integrate.sh probe <repo> <probe> <tip>` with the shipment's tip. Save the checkpoint-specific request for that probe and record its path as `checkpoint_request` alongside `checkpoint_running: <tip>`. Start it through `EXEC check-start --request <path>`. Say in chat `Checkpoint <shipment> at <tip short sha>: <n> merges`. Continue independent merges and check job status on a liveness wakeup or before finish. Keep a watchdog wakeup scheduled while any checkpoint is pending, even with no workers.
1. When the job completes, read its artifact. A helper error or invalid input is a blocked checkpoint, even when the command exited zero. Apply the existing baseline-failure policy only to an actual test result with valid inputs and log. On green, set `checkpoint: <that tip>` and remove `checkpoint_running` and `checkpoint_request`.
1. Red: bisect the merges between `checkpoint` and checked tip with deterministic `EXEC check` runs in the probe. Keep the half with the first new failure until one merge remains; its subject names the unit. Three merges need at most two additional suite runs, with no model runner per command.
1. Dispatch `orchestrate-plan-compiler` (model: **opus**, as pinned) with the Phase 1 compile prompt plus `Checkpoint fix: add one change unit in shipment <shipment> with an id of CK<n> followed by a name for the broken tests, such as CK1_Search_Tests, and exclusive: true that makes these tests pass again: <the new failures, verbatim>. They broke at the merge of unit <id> (<title>); its diff is git -C <repo> show <merge sha>. Use mz-dev-pipe:debug, and a verify that runs the repository's full suite. Make every pending unit that owns a file it needs depend on it. Keep every other unit unchanged.` Run `dag.sh DAG lint <REGISTRY>` and show `dag.sh DAG render` in chat. Because the fix unit is `exclusive`, `ready` starts nothing else until it has run, so no other unit builds on the broken tree. Remove `checkpoint_running`; `checkpoint` stays at the last green tip, so the fix unit's merge brings the next checkpoint.
1. When the fix unit itself fails, Step 3 handles it like any unit, and its second failure reaches Step 5.

In automatic mode, stage checkpoint fixes through Step 5's reviewed candidate procedure before changing the live DAG. Apply the no-progress rule if the same checkpoint failure returns after a fix.

Add a `## Lessons` line when the culprit's `owns` or `verify` should have covered the broken tests.

## Step 4c: Grouped production review

Follow `<SKILL_DIR>/phases/review_groups.md`. `EXEC group --worktree <shipment integration worktree> --snapshot-path <unique new path>` freezes the next bounded group of that shipment. Dispatch its independent code and design reviews under the effective isolation policy, then record actual evidence with `EXEC review-result --group <id> --evidence <JSON file>`. A failed or unavailable review keeps dependents gated. Every pending group of a shipment must finish or be explicitly reported before the shipment is `done`. Continue handling unrelated unit results while reviews run.

In automatic mode, diagnose failed evidence and repair the original unit through the same-ID procedure in review_groups.md, with its repair scope check, `MAX_REVIEW_REPAIRS` budget and size check. A spent budget or a repair that grew the unit blocks that unit and its dependents; automatic mode never passes `--approved-repair`. Save the failed group and repair status before requeueing it. If that specific unit needs additional paths, first mark it blocked for the failed review, retaining its merge and receipt. Use Step 5's candidate procedure to revise its contract and requeue the same ID. Keep the repair based on the current integration tip. Wait for its verified descendant merge and refreshed receipt before grouping that shipment again. The next review must cover the original change and repair. Use fresh reviewers when missing coverage has a recoverable cause. If recovery cannot restore required evidence, mark the shipment blocked and stop scheduling it. Continue independent shipments.

## Step 4d: A shipment is done

After each merge, skip and group result, check the shipments `dag.sh DAG ship-list running` prints. A shipment is finished when every one of its change units is `merged` or `skipped` and no cohort of it is pending or running. Read its units from `dag.sh DAG render`, which groups them by shipment.

- At least one change merged and each current merge receipt has passing group evidence: `dag.sh DAG ship-mark <shipment> done`, then start its ship flow, ship.md Step 1, now. For a completed protected retry, the fresh aggregate group bound to the descendant receipt is the current gate. Keep the original failed group as historical evidence. Dispatch goes on meanwhile, and the flow's suite, review and fix units use worker slots like any other unit. Do not wait for sibling shipments.
- Every change unit skipped: `dag.sh DAG ship-mark <shipment> skipped note=<why>`. A stacked child of a skipped shipment has all its units skipped as well, so it ends `skipped` the same way.
- A unit still `blocked` or `failed` keeps the shipment `running`; Step 6 reports it.

## Step 5: The out-of-plan gate

**Automatic** (`mode: auto`): skip both surfaces. Preserve failure evidence and use the decision policy in the mode reference. Retry when a new fact or repair makes a different outcome credible. Re-plan when acceptance needs an adjacent path, prerequisite or corrected verify command that preserves required coverage. Stop or detach a timed-out attempt, record the terminal attempt status with `dag.sh DAG mark`, and ignore late results from the superseded attempt. Use the candidate procedure and install through `dag.sh DAG apply-replan`; keep `Phase: run` and record the candidate review and its restart point separately. Handle final review retries in ship.md. When nothing safe resolves a unit, block it and its dependents with the original reason and what was attempted. Continue independent work and journal the decision.

When retained-worktree recovery is blocked, include the absolute checkout path, branch and recovery reason in the gate. Preserve that state for manual recovery. A generic Retry or automatic re-plan must not silently replace the retained launch with a fresh checkout or a different account.

**This orchestrator** (not a subagent) presents this gate. This step is interactive and must not be delegated. Units already running keep running while it waits; their results queue until it is answered. When multiple pending gates share the same `(shipment, revision)` (for example, related out-of-plan findings and a provider quota fallback on the same integration tip), run `EXEC gate-consolidate --request <path>` to batch them into one turn packet and drop stale-revision gates, while preserving every distinct required approval (`protected_retry` `Retry <binding_digest>`, reviewed `dag_replan` hash, and external `shipment_delivery` push/land always require their own explicit confirmation and are never blanket-approved).

**State**: write `awaiting approval: out-of-plan gate <id>` in `what_remains`.

**Surface 1.** Emit as a chat message:

```text
## Out of plan: <id> — <title>

Reason: <reason>
<the worker's notes, the verify output or the conflicted files, verbatim>

<when a failed group review sent it here: Blocking findings, one line each as `F<n> <severity> <file:line> — <finding>; trigger: …; impact: …`>

Downstream: <ids that depend on it, directly or not>
Still running: <ids, or none>
<dag.sh DAG summary line>

<output of dag.sh DAG render>

---
**Retry** — run the unit again; type guidance to send with it  ·  **Defer** — accept the blocking findings as follow-ups and unblock the unit; type `defer F1, F3` to defer only those  ·  **Re-plan** — rewrite this unit and its dependents  ·  **Skip** — drop it and everything downstream  ·  **Abort** — dispatch nothing more, finish what runs, report
```

Offer **Defer** only when a failed group review sent the unit here (`repair budget spent`, `repair grew the unit`); leave it out of Surface 1 otherwise.

**Surface 2.** For a reviewed `protected_retry` transition use the T3 owner reply below. For other units use AskUserQuestion, question `<id> left the plan. What next?`, header `Out of plan`, options **Retry**, **Re-plan**, **Skip** and **Abort**, each with its one-line summary. When **Defer** is offered, the options are **Retry**, **Defer**, **Re-plan** and **Abort**; a typed reply starting with `skip` is Skip and one starting with `defer` is Defer narrowed to the findings it names.

**Response handling**:

- **Retry**, or typed text, which is Retry with that text as guidance: for an ordinary retry, `dag.sh DAG mark <id> pending note=<guidance>`. For an ordinary retry with reason `repair budget spent` or `repair grew the unit`, record that repair's merge with `record-merge --approved-repair`; each Retry approves one more repair. A reviewed `protected_retry` transition uses the separate one-use grant below.
- **Defer**, or typed `defer <F ids>`: for each deferred finding record the structured owner deferral in `execution.json` (`actor: user`, `lifecycle: owner_deferred`) and sync `<TASK_DIR>/deferred.md`, `<PROJECT_ROOT>/.mz/reports/<task_name>_deferred.md`, `<PROJECT_ROOT>/.mz/reports/deferred.md` and `<TASK_DIR>/settled.md` as `<SKILL_DIR>/references/review-triage.md` describes. When every blocking finding of the group is deferred, write `{"deferred": [{"key": "<ledger key>", "reason": "<user's reason, or deferred by user at the out-of-plan gate>"}, ...]}` and call `EXEC review-defer --group <failed group> --deferred <path>` (which updates `findings`, passes the failed group on its own snapshot and evidence with `disposition: accepted_with_deferrals` and `deferred_by: user`, syncs the deferred ledgers, and releases the unit's dependents; it refuses a group that was unavailable, regrouped or repaired since). When only some findings are deferred, persist those owner deferrals via `EXEC findings-upsert --request <path>` (`actor: "user"`, `lifecycle: "owner_deferred"`), leaving the others blocking, and ask this gate again listing only them. A deferral never counts as a repair.
- **Re-plan**: dispatch the compiler with the Phase 1 compile prompt plus `Re-plan: rewrite unit <id> and its dependents <ids> because <reason>. Keep every unit whose status is merged or done unchanged.` When adding a replacement unit for an existing change unit, set `"replaces": "<original_unit_id>"` (or `"repair_of": "<original_unit_id>"`) so cumulative repair accounting tracks the lineage across replacement, replan and final repairs (`EXEC repair-status --unit <id>`), surfacing `reassess_approach`, `coverage_analysis` and `recommend_decomposition` advisories. Lint it, run the Phase 1 review loop, and show the change as a DAG gate with the `render` output before and after. On Approve, continue; on Reject, keep the old DAG and ask this gate again.
- **Skip**: `dag.sh DAG skip <id>`; list the skipped ids in chat.
- **Abort**: set `abort: true` in state. Dispatch nothing more; handle the results of running units as usual, then finish with `Status: aborted_by_user`.
- **No answer**: this variant gate never auto-approves. Set `Status: blocked` with the unit and its question in `what_remains`, dispatch nothing more, and stop.

**Unattended** (`unattended: true`): nobody can answer, and the rest of the plan doesn't depend on this unit. Skip Surfaces 1 and 2: run `dag.sh DAG skip <id>`, then `dag.sh DAG mark <id> blocked note=<reason>`, so the unit stays visible as blocked and only its dependents are skipped. Put the unit, its reason and its question in `what_remains`, and keep dispatching.

### Protected retry after a reviewed replan

Use this procedure for a paused, exclusive local Codex change with a revised contract, a spent repair budget and a retained single-unit failed review. Before reviewing the candidate DAG, set the blocked unit's `protected_retry` to the SHA-256 of its exact retained `merges[<id>]` object. Compute it using the execution helper's `execution_state.digest` (sorted compact JSON). Treat the field as part of the reviewed transition. Ordinary repairs follow the ordinary Retry procedure above.

1. Keep the canonical controller DAG, execution sidecar and run state in the same dedicated directory, outside the repositories, worktrees and worker handoff. The directory must be owned by the coordinator, mode `0700`, on a path with trusted ancestors. Use mode `0600` for the files. If moving an existing paused run, copy the exact DAG and state into that directory during the approved cutover and update only the sidecar's `dag_path` to the canonical new DAG path. Copy `state.md` there as part of the same cutover and record worker launch IDs and integration tips in that private copy. Save the canonical directory as the restart locator in the original `state.md` and in the coordinator's T3 gate message. Use these same private paths for all controller operations from then on. Store the owner reply record there. Keep the worker contract and its launch-time DAG snapshot in the handoff area so the masked worker can read them. Check that local Bubblewrap can create a mount and PID namespace before asking for Retry. Keep the unit blocked if private storage, the namespace or the T3 owner reply is unavailable.

1. With the approved full DAG installed and the unit still blocked, run `EXEC retry-preview --unit <id> --group <failed group> --candidate <reviewed full DAG> --sha256 <reviewed candidate hash> --baseline <pre-replan DAG> --baseline-sha256 <reviewed baseline hash>`. Compare the binding with the reviewed plan and retained evidence. In the coordinator's T3 thread show the owner the unit, group, frozen merge, reviewed contract and next counted attempt. Ask the owner to reply in the web or mobile UI with `Retry <binding_digest>` on its own line and optional exact guidance after a blank line.

1. Recover that reply using the coordinator's `t3_thread_read` as described in backends.md, “Recovering a protected Retry reply”. Store the actual host item under its `t3:<threadId>:<messageId>` key in `retry-owner-decisions.json` beside the sidecar with mode `0600`. Add `decision_ref` and the exact guidance or empty string to the preview object in a separate request. Run `EXEC retry-authorize --request <file>`. It matches the reply against the binding, persists the one-use grant and writes the pending transition and guidance. Use `EXEC retry-revoke --unit <id> --decision-ref <reference>` when the owner withdraws an outstanding approval. Require a new reviewed snapshot and owner decision if the binding changes.

1. Budget **7,200 seconds per full check** before consuming the grant. The earlier staged repair took 2,864 seconds, and Round 4 adds focused invocations to the full command. The helper defaults both the protected candidate and staged checks to 7,200 seconds and refuses a shorter explicit timeout. The separate OSV check uses the ordinary timeout. Confirm the local toolchain and capacity for both runs before dispatch.

1. Use `EXEC ready --retry-unit <id>`. Prepare the envelope with the exact unit spec and `verify-json` from the DAG, and put guidance in the separate handoff artifact. Immediately before dispatch run `EXEC retry-claim --unit <id> --run-task <task_name> --branch <worker branch> --deadline <deadline>`. Use the active orchestration name for both `--run-task` and the envelope’s `task`. The DAG keeps its source planning task name. Save the launch, counted attempt, expected checkout and output path in the private launch record and add `retry-launch: <launch>` to the envelope. Use `codex.sh run-retry <repo> <name> <envelope> <out> <private DAG> <private sidecar>` once. Bind the returned host job ID with `EXEC retry-bind-job --unit <id> --launch <launch> --job-id <id> --worktree <checkout>` and save the ID in the launch record. The wrapper checks the claim, masks the private directory, commits the scoped work and waits for the durable candidate check against the clean committed tip. The coordinator requires its passing receipt for the authenticated terminal result. On failure, preserve the checkout and enter the owner gate before integration. Release no dependents and do not requeue the same grant.

1. Once the candidate passes, record the terminal result and stage the merge. A conflict or tree mismatch stops the protected flow. Save two private requests for the integration checkout, each with a distinct ID, `retry_unit`, `retry_launch` and `cache_context: null`. For the exact unit command set `retry_stage: "staged"` and `timeout_seconds: 7200`. For the separate command below set `retry_stage: "osv"`. Start each phase with `EXEC check-start --request <file>` and observe it with `EXEC check-status --request <same file>`. Run the OSV phase after the staged check passes. The OSV hook must report Passed. Both checks must see the candidate tree and leave its inputs unchanged.

   ```bash
   test -z "${SKIP:-}" && uv run --locked pre-commit run osv-scanner --hook-stage pre-push --all-files
   ```

   Keep the OSV request's worktree set to the staged integration checkout. The controller runs the literal command in a temporary standalone Git checkout of the verified staged tree, using that tree's pinned pre-commit configuration. It materializes regular tracked files from raw Git blobs without checkout filters and keeps the uv environment and scan log outside the checkout. Before and after scanning, it checks the snapshot for changes and extra files, including ignored files. The OSV receipt records the scan tree alongside the original integration checkout identity.

1. Run `EXEC retry-seal --unit <id> --launch <launch> --candidate-check retry-<launch>-candidate --check <staged ID> --osv-check <OSV ID>`, then `integrate.sh conclude <integration worktree>`. Run `EXEC record-merge --unit <id> --worktree <integration worktree> --commit <tip> --retry-launch <launch> --approved-repair`. It revalidates all three receipts and records the descendant and grant completion. Retain their logs and the owner reply. A fresh aggregate PASS is required before delivery or dependent dispatch.

1. On restart, inspect the latest grant first. For a running unit, use the protected liveness procedure in backends.md. Wait for the bound worker or durable candidate check while it is live. If the original Codex job is confirmed terminal and its wrapper result is missing, use its retained `last.txt` and worktree with `codex.sh finish-retry <worktree> <envelope> <new output directory> <last.txt> <private DAG> <private sidecar>` on the same launch. It observes the passing candidate job or starts candidate verification if none was reserved.

1. For a claimed launch already marked `done`, verify its authenticated result, passing candidate receipt, worker branch tip and recorded head all identify the same candidate. Require the integration HEAD to match the frozen tip. If there is no `MERGE_HEAD`, require a clean integration checkout and no staged or OSV reservation, then run `integrate.sh merge <integration worktree> <worker branch> "orch merge <id>: <title>"` once. Require `state=staged`. For a new or existing merge, require `MERGE_HEAD` to match the candidate, no conflicts or unstaged changes, and `git write-tree` to match the verified candidate tree. Stop at the owner gate on any mismatch.

1. Recover saved requests in order, staged then OSV. Recreate a missing request from the definitions above only for an unreserved phase. Use `check-status` for each request. Start it only for `unknown` (exit 4) with no reservation for that phase on the grant. Keep a one-shot wake or active observation through both checks even when no worker remains. Carry forward each validated completed receipt, then seal and conclude as above. A reserved job with no lease or receipt is lost. On a failed, stale, overdue or lost check, unknown launch or incomplete claim, preserve the checkout and phase evidence and return to the owner gate. Start no replacement with the spent grant.

1. For a sealed grant with `MERGE_HEAD` still present, replay the seal with the same receipt IDs before concluding. If Git already concluded, call `record-merge` with that exact tip and launch, including after an interrupted sidecar write. For a completed grant, the regular reconciliation call replays the receipt and revalidates the three proofs even after fresh review. Leave the protected checkout and evidence intact on any mismatch.

Add a `## Lessons` line in state when the cause is one a later plan should avoid, such as a shared file left out of `owns`. Journal the gate as `<PLUGIN_ROOT>/shared/approval-gate.md` says, then go back to Step 2.

## Step 6: Finish dispatching

The run is over when no units are running, `EXEC ready` is empty, no checkpoint/review is running, and every merged change outside blocked shipments has current passing group evidence. An empty ready set with unreviewed work in an eligible shipment triggers Step 4c. Record failed or unavailable reviews for blocked shipments and their descendants as open blockers. Run `integrate.sh unprobe <repo> <probe>` for each checkpoint probe, retain review evidence and snapshots while needed, show `dag.sh DAG render`, set `Phase: ship`, `phase_complete: true`, and read `<SKILL_DIR>/phases/ship.md`:

- A shipment still `running` here holds a unit that ended `blocked` or `failed`: `dag.sh DAG ship-mark <shipment> blocked note=unit <id> <status>`, and Step 4d never ships it.
- After Abort, or when no change unit is `merged`, go straight to ship.md's Step 8, the report; nothing ships.
- Otherwise ship.md Step 8 waits on the shipment flows still open. A fix round from ship.md Step 5 comes back to Step 2 with `Phase: run`, and Step 4d starts that shipment's flow again with its next `final_round`.
