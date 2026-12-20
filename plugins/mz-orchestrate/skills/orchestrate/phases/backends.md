# Backends: Dispatch, Results and Liveness

Read by `phases/run.md`. `session.sh`, `codex.sh` and `peers.sh` are the scripts under `<PLUGIN_ROOT>/scripts/`. `REGISTRY` is the peer registry; it may not exist. The T3 backend follows `<PLUGIN_ROOT>/shared/host-t3.md`, which holds the detection, quota and failure rules this file leans on.

## Choosing a backend

Resolve each ready unit's `backend` when it is dispatched, not at compile time, because peers come and go:

- `peer:<name>`: that peer, when `dag.sh DAG fits <id> REGISTRY` prints its name; otherwise the unit waits for it.
- `subagent`: a subagent.
- `session`: a fresh session.
- `codex`: a Codex run. Only a unit whose `backend` says so goes there; `auto` never picks it.
- `t3` or `t3:<providerInstanceId>/<model>`, and any unit with an `env`: a T3 child, when `state.md` says `host: t3`. `t3` runs on the orchestrator's own provider and model, whichever family that is. See "T3 child" below.
- `auto`: the first name `dag.sh DAG fits <id> REGISTRY` prints, when REGISTRY exists, because the user attached those peers for such units. Otherwise, under `host: t3`, a T3 child on the orchestrator's own provider and model, or on the target of a `T3 worker: <providerInstanceId>/<model>` line in CLAUDE.md. Otherwise a subagent when `repo` is PROJECT_ROOT, and a fresh session when it isn't. A unit in another repository never goes to T3, because a T3 child starts in the project checkout.

Outside T3, a plain `t3` unit resolves as `auto` does, since it asked for nothing but a worker. A unit that names a provider (`t3:<providerInstanceId>/<model>`) or has an `env` goes to the out-of-plan gate with reason `no T3 host`: running it on another provider or machine than the one the user approved would change the plan silently.

Subagents, sessions, Codex runs and T3 children together take at most `MAX_WORKERS` slots. Each peer runs one unit at a time, outside that limit; `fits` leaves out a peer that is busy.

Every backend transports the same `budget-minutes`, `budget-breakdown`, `budget-id`, `budget-dag`, optional `budget-controller-state`, `execution-profile` and `execution-contract` fields verbatim; the brief retains them. Detect runtime and transport capabilities via `EXEC budget-capabilities --backend <backend> --driver-kind <driverKind>` across T3 and standalone Claude Code, Codex and Antigravity equally. Universal worker-side and concurrent reviewer reminders run inside every checkout (separate linked checkouts, T3 worktrees, review snapshots, Codex `workspace-write` sandboxes and `bwrap` checkouts via `dag.snapshot.json` and `controller-budget.snapshot.json`) through Turn-1 startup prompt blocks, `mz-base` lifecycle hooks at tool/invocation boundaries (scoped to `.git` worktree roots, filtering out subagents/blind readers, and failing safe to no-op when a host omits caller identity), and `EXEC budget-status` with zero extra model calls and zero tool-permission expansion. Only `"finalized"` units (`planning_tier` omitted or `"finalized"`) with `freshness: "current"` may dispatch on any backend (`subagent`, `session`, `codex`, `t3`, `peer`). Complete approved build, debug and polish change units use `approved-unit-v1`, as the worker protocol defines; other units use `full`. Do not substitute `direct` for substantive work. The profile names the required procedure and agents, not a deadline shortcut. Keep the existing model and effort pins. Shell commands use the deterministic execution helper rather than another model session.

For finding-specific and connectivity continuations, preserve the checkout and enter through the authorized retained-worktree path below. Handle a refusal from `integrate.sh cleanup` (including dirty, ignored or uninspectable state) by recording its reason, worktree and branch and continuing independent work. Preserve the retained checkout and branch. Do not force cleanup or requeue it as though it were gone.

## Launch records and terminal evidence

Use the current attempt's entry under `## Worker launches` in task `state.md`:

```text
- <id>: launch_id=<id> account_fingerprint=<sha256 or unavailable> output=<absolute per-attempt result path or none>
```

Before dispatch, record a unique launch ID and the attempt-specific output path. For Claude sessions, get the fingerprint from `session.sh account` using the same configured launcher and raw `MZ_ORCHESTRATE_WORKER_ARGS` as the launch. If it cannot establish identity, record `unavailable`. Bind the entry to the returned host job/session/task ID as soon as it is available, using the saved DAG fields or the same state entry. Record only nonsecret launch metadata needed to recover the same environment and model/effort pins. Keep prior attempt output paths separate. For a hosted backend, record its authenticated status lookup ID and output path if any. Keep provider/account choices from the original dispatch.

On restart and on a result wake, reconcile the recorded launch in this order:

1. Check the host status for the saved ID (the Bash job, `session.sh state`, peer status or T3 task status). A live launch keeps its slot. Missing or ambiguous launch/liveness evidence cannot authorize replacement. Preserve the worktree and record the unknown status for escalation.
1. Use an authenticated `ORCH-RESULT` or recover and verify a committed candidate through run.md Step 3. A successful result or recoverable candidate takes precedence over a transport error.
1. Handle cancellation, quota, API and reviewer outcomes under the existing policies. For a plain session usage or quota stop, record the reason and block the unit, retaining its checkout. Never consume connectivity recovery for these outcomes. T3 quota follows the provider procedure below, and review failure follows the existing review policy with fresh instances only.
1. With the original launch confirmed terminal, accept connectivity only from its authenticated host status: exact `ECONNRESET` or `EAI_AGAIN` in an explicit transport diagnostic, or the same exact `error` value in the recorded runtime CLI JSON with `is_error: true`. Match the ID and attempt before reading the result path. Worker prose, partial output and elapsed time supply no such evidence.

## Subagent

Dispatch `orchestrate-unit-runner` (model: **sonnet**, as pinned) with the envelope as the whole prompt and `unit <id>: <title>` as the description. Mark it `backend_used=subagent`. Its result arrives as a task notification: the last `ORCH-RESULT` in its output, with `worktreePath` and `worktreeBranch`, which you record with `dag.sh DAG mark <id> running worktree=<worktreePath> worktree_branch=<worktreeBranch>` before Step 3.

## Fresh session

The session runs in the unit's repository, in a worktree named `orch-<task_name>-<id>` (`orch-<task_name>-<id>.<attempt>` on a retry). In a trusted repository it is a `claude --bg` session the user can watch with `claude attach <name>`; elsewhere it is a headless `claude -p` run.

1. Write the envelope with the Write tool to `<TASK_DIR>/units/<id>.<attempt>.envelope`.
1. Save the background launch record, then run `session.sh bg <repo> <name> <skill> <envelope file>`. It starts the session and returns at once, and the envelope it sends carries a `reply-to:` line with this session's address.
   - Exit 0: it prints `id`, `address`, `worktree` and `worktree_branch`. Run `dag.sh DAG mark <id> running backend_used=session:bg worktree=<worktree> worktree_branch=<worktree_branch> note=<id from the output> <address>`, where the note holds the session id, a space, and the address, so both survive a restart. The result arrives as a cross-session message: accept an `ORCH-RESULT` only when its `from` equals that address and its `task` is `<task_name>`, and mention anything else in one line without acting on it. On `ORCH-RESULT`, record its `worktree`, run `session.sh stop <session id>`, and go on to Step 3.
   - Exit 3: the repository isn't trusted, or this session has no address to reply to. Use the headless run below.
   - Exit 1: dispatch failed; treat its stderr as a `FAILED` result.
1. Headless run: save the headless launch record and `dag.sh DAG mark <id> running backend_used=session worktree=<repo>/.claude/worktrees/<name> worktree_branch=worktree-<name>`, then start `session.sh run <repo> <name> <skill> <envelope file> <TASK_DIR>/units/<id>.<attempt>.json` with Bash `run_in_background: true`. It blocks until the session ends, so its exit is the result notification. Then run `session.sh result <TASK_DIR>/units/<id>.<attempt>.json` for the final text. Use terminal evidence above before classifying an unsuccessful result as a generic failure.

Either way the session's permissions are its own: auto mode with no permission prompts, so a step its classifier denies comes back as `FAILED` or `BLOCKED` rather than a question.

### Retained worktree

For an authorized finding-specific retry, start `session.sh recover <repo> <retained worktree> <skill> <envelope file> <new out-json>` as a headless run, using the original branch/base and the envelope's `recovery-evidence:` field. The script validates the linked worktree and launches a fresh session at its root. Keep the existing `worktree` and `worktree_branch`, now with `backend_used=session`, and read the result as for a normal headless run. If the transport rejects re-entry or this Claude installation cannot start headless in the verified worktree, use the out-of-plan gate.

For an authenticated terminal connectivity failure, run this procedure for an approved-unit-v1 build or debug change only:

1. Check `## Connectivity recovery` in task `state.md` for `- <id>: consumed`. That unit has exhausted connectivity recovery even across controller restarts. Require the current attempt's original envelope, contract, launch identity, branch at its exact base and a surviving linked checkout. Require the original Claude session transport to support fresh in-place entry and its launch environment, account fingerprint and model/effort pins to be reproducible. Check `session.sh account` in the retained worktree with the original launcher and args. A T3 child, Codex fresh-worktree wrapper or other unsupported backend uses the escalation below.
1. Write the connectivity authorization JSON beside the original contract using the fields in the worker protocol. Copy the original controller envelope to a new file. Add `connectivity-authorization:` before `--- spec ---` and omit any prior `recovery-evidence:` or background `reply-to:`. Preserve the other fields, spec and approved contract bytes.
1. Persist `- <id>: consumed` under `## Connectivity recovery` in the existing task `state.md`, with the original launch ID and authorization path available for diagnosis. Do this before invoking the launcher. Record the new launch ID and result path, keep the current worktree, branch and base, and refresh the deadline. Then run `session.sh recover <repo> <retained worktree> <skill> <recovery envelope> <new out-json>`. Match its result to the new launch. If the controller stops between consumption and launch, reconcile the new launch if known and keep the marker either way.

If any prerequisite or re-entry check fails, record the absolute retained checkout, branch and blocker (including missing host status or a checkout already removed by the host) in `state.md` and use run.md Step 5. Preserve the branch and all local bytes. This path cannot dispatch a fresh checkout or choose a different account. Independent work continues.

## Codex

Codex runs the unit's skill from the mozg plugins installed in Codex, which it reads from the same marketplace. It can't run `orchestrate-worker`, so `codex.sh` does that skill's work around it: it makes the worktree `<repo>/.claude/worktrees/<name>` on the unit's branch at `base-commit`, writes the brief, runs `codex exec` in Codex's `workspace-write` sandbox, then runs `verify`, commits only the `owns` paths and prints the `ORCH-RESULT`. A protected retry uses the coordinator-controlled `run-retry` path in run.md, Step 5. It commits first and reports success only after checking the clean committed tip. The worktree name is the fresh-session one, `orch-<task_name>-<id>` (`.<attempt>` on a retry).

1. Write the envelope with the Write tool to `<TASK_DIR>/units/<id>.<attempt>.envelope`.
1. `dag.sh DAG mark <id> running backend_used=codex worktree=<repo>/.claude/worktrees/<name> worktree_branch=<branch from the envelope>`.
1. Save the launch record and start `codex.sh <repo> <name> <envelope file> <TASK_DIR>/units/<id>.<attempt>.codex` with Bash `run_in_background: true`. It blocks until Codex ends, so its exit is the result notification. Its stdout is the `ORCH-RESULT`; go on to Step 3. Use the saved job and runtime diagnostics above to classify a terminal failure.

`REFUSED` with `skill not installed` means the unit's plugin isn't installed and enabled in Codex. Say so at the out-of-plan gate: the user can install it there, or Re-plan the unit onto another backend. The run's events, stderr and Codex's last message stay in the `.codex` folder for a unit that failed.

## Recovering a protected Retry reply

In the same coordinator thread that showed the binding, call `t3_thread_read` with its `T3CODE_THREAD_ID` and `view: "messages"`. Find the actual reply after the gate. Page with `beforePosition` if needed, or fetch the full item with `itemId` if the tool returned truncated text. The reply must have a nonempty `itemId` and `messageId`, `sourceThreadId` equal to the coordinator thread, `type: "user_message"`, `createdBy: "user"`, `creationSource` of `web` or `mobile`, `visibility: "local"`, `status: "completed"` and `textTruncated: false`. Its text must start with the exact requested `Retry <binding_digest>` line. Preserve any guidance after the blank line byte for byte.

Persist the host item in the private owner record keyed by `t3:<threadId>:<messageId>`. The coordinator must read the host item directly. Forwarded or server-generated messages, a worker's report and a selector response without a recoverable direct user message cannot be used. On restart in that thread, the same key locates the same user item. If T3 does not return the complete matching item, ask for a fresh reply in the coordinator thread.

## T3 child

Runs the unit as a child thread of this T3 session, on the orchestrator's provider or the one the unit names, on this machine or on the linked one named by `env`. Call `orchestrator_capabilities` once per run, as host-t3.md says, and resolve the target for each unit:

- `t3`, and `auto` under T3: the `## Providers` target from `<SKILL_DIR>/phases/providers.md`: `reviews` for a `kind: review` unit (when `reviews` lists multiple vendors, ship.md creates one explicit `t3:<providerInstanceId>/<model>` review unit per vendor; for an explicit `auto`/`t3` review unit with no pinned vendor, use the first `reviews` target), otherwise `workers.<skill>` when set, else `workers`. Without that section, `inheritedProviderInstanceId` and `inheritedModel`, or the CLAUDE.md `T3 worker:` target. A target that `.mz/t3-providers.md` holds as exhausted is replaced by its `fallback` line; with none, the unit waits, as providers.md, "Quota fallback", says.
- `t3:<providerInstanceId>/<model>`: that instance and model, when `orchestrator_capabilities` lists it with `canRunChildTask: true` and no `constraints`, and `.mz/t3-providers.md` doesn't hold it as exhausted. Otherwise follow providers.md, "Quota fallback".
- Read the target's `driverKind` from the same listing. It decides how the child is briefed.

Write the envelope to `<TASK_DIR>/units/<id>.<attempt>.envelope`, then call `delegate_task` with `role: "implementation"`, `isolation: "worktree"` (a fresh checkout prepared from the parent commit, with the project's setup script run, so the unit's base is set by the child, not by T3), `mode: "async"`, `title: "unit <id>: <title>"`, `target: {providerInstanceId, model, environmentId}` (`environmentId` only when the unit has `env`) and a `task` that depends on the driver:

- **Claude child** (`driverKind` is `claudeAgent`): `task` is a lead line followed by the envelope verbatim. The lead says: run this unit with the `mz-orchestrate:orchestrate-worker` skill, make the `ORCH-RESULT` the whole final message, and put the output of `pwd` in its `worktree:` line. The child has its own Agent tool, so the worker dispatches its subagents as usual.
- **Any other driver** (Codex, Antigravity, OpenCode, Pi): `task` is the output of `codex.sh brief <envelope file>`, which tells the child to check out the unit branch at its base, write the unit brief, run the unit's skill from the plugins installed there, leave its edits uncommitted and end with a `worktree:` line. The child can't run `orchestrate-worker`, so verify, commit and the result are done afterwards from the child's final message; see "Result" below. A unit with an `env` needs a Claude child: send any other to the out-of-plan gate with reason `linked machine needs a Claude child`.

For a Codex skill-backed child, append native subagent instructions to the brief. Explicitly request the skill's subagent steps through `spawn_agent`, subject to the user's standing authorization. Give the exact Codex model IDs for `opus`, `sonnet` and `haiku` from host-t3.md, "Model tiers across providers", so a direct marketplace install of a Claude skill uses its intended tiers on Codex. For an Antigravity skill-backed child (`driverKind` is `antigravity`), instruct it to invoke the skill's native plugin subagents via `invoke_subagent` with the Gemini model tiers from host-t3.md. If a required subagent cannot run, the child reports the missing step in its status.

Save the launch record before calling and bind the returned task ID at once: `dag.sh DAG mark <id> running backend_used=t3 task_id=<taskId> thread_id=<childThreadId> note=<providerInstanceId>/<model>`, plus `branch`, `base_commit` and `deadline` as for any backend. The unit's `env` is already in `dag.json`. The call returns without waiting; the child's completion wakes this session.

**Result.** On the wake, or when liveness reads a finished child, call `task_status {taskId}`. Its `summary` is the child's final message.

- Claude child: the last `ORCH-RESULT` in `summary`. Record its `worktree` with `dag.sh DAG mark <id> running worktree=<path>` and go on to Step 3.
- Other driver: write `summary` to `<TASK_DIR>/units/<id>.<attempt>.last.txt`, take the path from its `worktree:` line, record it as above, and run `codex.sh finish <worktree> <envelope file> <TASK_DIR>/units/<id>.<attempt>.codex <last.txt>`. Its stdout is the `ORCH-RESULT`; go on to Step 3. A non-zero exit, or a summary without a `worktree:` line, is a `FAILED` result with that note.
- With no `ORCH-RESULT`, reconcile terminal evidence as above before treating it as `FAILED` with note `no result from the worker`. When needed, use the checkout path returned by the host or a verified branch-to-worktree registration. Record missing checkout or host evidence explicitly.
- A child that ends on a usage, rate or quota limit follows host-t3.md: record the instance in `.mz/t3-providers.md`, call `integrate.sh cleanup` when its branch added no commits and requeue only after successful cleanup. On refusal, preserve the checkout and branch and escalate with the reason. Settle who takes requeued work as providers.md, "Quota fallback", says. Never move it to another instance unasked.

The worktree is under T3's own folder (`~/.t3/worktrees/<project>/t3-<hash>/` was observed), outside `<repo>/.claude/worktrees`. `integrate.sh` takes any worktree of the repository, so merge, scope and cleanup work as for the other backends. T3 may have removed the folder already; `integrate.sh cleanup` accepts that.

### Unit on a linked machine

The child's commits live on the other machine. Two refs cross through the repository's remote, `origin`, and nothing else does: shipment branches and the user's branches are never pushed from here; a shipment branch leaves the machine only through ship.md, after its gate.

1. Before dispatch: `integrate.sh publish <repo> origin <base_commit> orch-base/<branch minus "orch/">`. A repository without `origin` sends the unit to the out-of-plan gate with reason `no remote`.
1. The lead line of the task also says: the base commit isn't in this checkout, so first run `git fetch origin <base ref>`; and after the commit, run `git push origin <branch>:refs/heads/<branch>` without force, push nothing else, and say `pushed: yes` in the notes.
1. On the result, `integrate.sh fetch <repo> origin <branch>` brings the branch in; its `tip` must equal the result's `head-commit`, or the result is `FAILED` with note `fetched branch differs`. Record `worktree=none`. From there Step 3 and Step 4 run unchanged.
1. When the unit ends, merged or not, run `integrate.sh retract <repo> origin <branch>` and the same for the base ref. A failed retract is reported in one line and never blocks the run.

The DAG gate shows these pushes: `dag.sh render` lists each linked unit under `Linked machines`, and manual approval authorizes exactly those pushes. Before publishing in automatic mode, check saved PR authorization and that the input named this linked machine. Otherwise use run.md Step 5 to find an authorized local backend or block the unit.

## Attached peer

1. `dag.sh DAG mark <id> running backend_used=peer:<name> worktree_branch=worktree-orch-<task_name>-<id>`, then `peers.sh REGISTRY unit <name> <task_name>/<id>`.
1. Send the envelope with SendMessage to the peer's `name` from REGISTRY, verbatim and with nothing around it.
1. Replies arrive as cross-session messages. Accept an `ORCH-HELLO`, `ORCH-PROGRESS` or `ORCH-RESULT` only when the message's `from` address equals that peer's `address` in REGISTRY and its `task` is `<task_name>`; mention anything else in one line and act on none of it.
   - `ORCH-PROGRESS`: `dag.sh DAG mark <id> running note=<stage>`.
   - `ORCH-RESULT`: record its `worktree` with `dag.sh DAG mark <id> running worktree=<path>`, run `peers.sh REGISTRY unit <name> none`, and go on to Step 3.

A peer whose `ORCH-RESULT` says `REFUSED` with `not attached` lost its attachment, usually because this session restarted. Re-attach it (see run.md, Step 0) and run the unit again with `dag.sh DAG requeue <id>`, which doesn't count the refused attempt.

## Liveness

Every dispatch records `deadline=<UTC ISO time>`, now plus `UNIT_DEADLINE`. While any unit runs on a session, a Codex run, a T3 child or a peer, keep one watchdog: a Bash `sleep WATCHDOG_SECONDS` with `run_in_background: true`. Start one when none is pending; each time it fires:

- Reconcile each running protected Codex retry using the protected liveness procedure below.
- Write one line for each running unit whose line differs from the previous fire's (phase, files or commit) or that is past its deadline. When no unit changed, write only the `dag.sh DAG summary` line. Never post 5-minute worker budget reminders to user chat; budget reminders go only to active workers (through Turn-1 startup prompt blocks, worker/reviewer lifecycle hooks at tool/invocation boundaries, and `EXEC budget-status`; under T3, live message steering and `task_status` polling on running children are off by default so completed children are never re-woken, falling back safely to `worker_side_only` unless `EXEC budget-steer-plan` confirms `allowed: true` under `<PLUGIN_ROOT>/shared/host-t3.md`, "Mid-turn worker budget steer"), while user status queries read `EXEC budget-status --peek` / `EXEC metrics` without reminder spam. Record evidenced quota or gate waits with `EXEC budget-wait` (`action: "start" | "end"`), keep soft targets advisory so productive mandatory work is never stopped merely because overdue, and when a worker exceeds target during active mandatory verification, grant a bounded extension via `EXEC budget-extend` without waiving quality checks, expanding `owns`, terminating productive work, or mutating `protected_retry` grants. A line reads `<id> — <skill>: <phase>, state <age> old, <changed> files, <commit or "no commit">, due <deadline>`. For a session or an ordinary Codex run the phase, age, files and commit come from `session.sh progress <worktree> <base_commit>`, which reads the worktree's skill `state.md` (`worker_unit:` line) and `git status`. A peer's phase is its `note`. A subagent's or T3 child's worktree path is only known when it returns, so each gets the phase `unknown`. Close with the `dag.sh DAG summary` line, as run.md says. Don't regenerate `dag.html` here, and add nothing else unless a unit changed state: extended, gated or finished.
- For every other running unit past its `deadline`:
  - peer: if its `note` isn't `status-asked`, send `ORCH-STATUS` and `dag.sh DAG mark <id> running note=status-asked`; when it already is, the peer stayed silent: go to the out-of-plan gate with reason `silent past deadline`.
  - session or Codex run: look at the `progress` output just taken. The unit is still active when `state_age` is under 2 × WATCHDOG_SECONDS, or `changed` or `last_commit` differs from the previous fire's line. An active unit whose `extended` isn't `yes` gets half of `UNIT_DEADLINE` more, once: `dag.sh DAG mark <id> running deadline=<old deadline plus half of UNIT_DEADLINE> extended=yes` (not `note`, which holds a `--bg` session's id and address), and tell the user in one line. A stalled unit, or an active one already extended, goes to the out-of-plan gate with reason `past deadline`; the gate's text includes the progress lines (`phase`, `what_remains`, `state_age`). Stop a `--bg` session first with `session.sh stop`.
  - subagent: go to the out-of-plan gate with reason `past deadline`; there is no progress to read before it returns.
  - T3 child: call `task_status {taskId}`, the only time it is called for a running child. A finished child (`result_available`, or a terminal `status`) means its wake was lost: handle it as "Result" above. A child still `working` or `waiting_for_children` goes to the out-of-plan gate with reason `past deadline`; the child gives no progress before it ends. When the answer is Retry, Re-plan or Skip, call `task_cancel {taskId}` first; Abort lets it finish.
  - After a gate, the worker keeps running; its result, if one comes later, is handled as usual unless the gate's answer already re-dispatched or skipped the unit, in which case say so and drop it.
- For every unit running on a `--bg` session, run `session.sh state <session id>`. When `idle` or `gone` holds at two fires with no `ORCH-RESULT`, reconcile the candidate and terminal evidence above. With no usable evidence go to the out-of-plan gate with reason `session ended without a result`, and tell the user `claude logs <session id>` shows its output.
- Start the next watchdog if units are still running on a session, a Codex run, a T3 child or a peer.

### Protected Codex liveness

Use the current grant and its private launch record for every protected watchdog check and on restart. Look up the bound host job's authenticated status, then run `EXEC retry-status --unit <id> --launch <launch> --job-id <bound ID> --host-status <live|terminal|unknown>`. Omit the job ID if unavailable and use `unknown`. The helper returns the bound checkout, phase and, for candidate verification, the durable job ID and log when ready. Use that checkout for worker progress. During candidate verification show the check phase and its own deadline.

- `live` or `starting` keeps the same launch and worker slot. The worker has its reviewed estimate plus 30 minutes, with a 45-minute minimum and up to two minutes to recover missing startup status. The durable candidate job gets its full check timeout and up to two minutes for receipt settlement. Its lease supplies liveness even if the wrapper has ended. Keep the watchdog running and leave the ordinary deadline and extension fields alone.
- `terminal` means the bound host job ended and no active candidate check owns the checkout. Reconcile its authenticated result or use the retained-worktree recovery in run.md, Step 5.
- `overdue`, `lost`, `unknown` or an identity mismatch goes to the owner gate with the recorded phase and log. Keep the checkout and evidence. An overdue job may still hold its lease. Keep the integration tree fixed and dispatch nothing on the spent grant.
