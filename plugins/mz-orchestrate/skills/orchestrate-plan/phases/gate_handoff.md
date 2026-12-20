# Phase 4: Plan Gate and Handoff

Expand `<PROJECT_ROOT>`, `<SKILL_DIR>`, `<PLUGIN_ROOT>` and `<TASK_DIR>` to absolute paths before every Read, command and dispatch prompt.

This gate approves the plan and its DAG together. `/orchestrate` accepts that approval in place of its own DAG gate, so the gate shows everything its DAG gate would.

## Step 1: Build the gate

Check that no unresolved material decision prevents dispatch, except a decision explicitly assigned to a worker that depends on named evidence. Resolve blockers through the interview and review flow for the saved mode. Run `sha256sum "<PLAN_DOC>" "<TASK_DIR>/dag.json"` before reading or rendering the artifacts and again after writing the gate. Compare both results with `reviewed_plan_sha256` and `reviewed_dag_sha256`. A missing or mismatching digest requires lint and a fresh qualified review before approval.

Run `dag.sh <TASK_DIR>/dag.json verification` to find exact commands shared by pending change units in the same repo, and run `python3 "<PLUGIN_ROOT>/scripts/execution.py" --dag "<TASK_DIR>/dag.json" --state "<TASK_DIR>/execution.json" budget-assess --require-justification` (plus `budget-calibrate` when comparable historical sidecars exist) to validate unit time-budget bands (`10`–`25`m preferred, `>25`m split-assessed, `>40`m justified, `>60`m split recommended unless atomic or expensive verification) and historical active-duration calibration. Pass an available local execution sidecar as the optional next argument, including one from a previous run in the same repo. Label a matching duration as an observed runtime. Classify each pending change's verification from the source plan and repository tooling as targeted, full, or unknown, with the coverage or reason. Treat command repetition as a prompt to check scope. When a safe narrower command is supported, surface it as a proposed revision for approval and preserve every required check.

Write `<TASK_DIR>/gate.md`:

```markdown
# Plan for <task_name>

<verbatim contents of PLAN_DOC>

## Unit graph

Delivery: `<delivery>`. <for `pr`: each shipment is pushed and gets a pull request; for `local`: nothing is pushed and each shipment lands into the start branch in tree order>. Reply `local` or `pr` to switch.

<output of dag.sh <TASK_DIR>/dag.json render, which groups the units under the shipment tree>

## Shipments

<one block per shipment, in `dag.sh <TASK_DIR>/dag.json ship-list` order>
### <id>: <title>
- repo / parent: <repo> / <parent, or none (starts from the start branch)>
- works alone because: <standalone>
- oversize reason: <oversize_reason, only when set>
- shared with siblings: <shared, only when not empty>
- units: <ids and their summed estimate_minutes>

## Verification scope

<each repeated command's repo, affected IDs, and most recent successful duration or "unknown"; "none" if there are no repeats. Include any proposed changes and the reason to keep full or unknown checks.>

## Units

### <id>: <title>
- kind / skill / backend: <kind> / <skill> / <backend>, plus `env: <environmentId>` when the unit has one
- repo: <repo>
- owns: <owns>
- verify: `<verify>`
- verification coverage: <targeted, full, or unknown and the reason for each pending change>
- risk / invariants: <risk level when set, and each invariant row's `id (category): invariant | adjacent_case | control` when present; omit when low/unset with no invariants>
- planning tier / assumptions: <`planning_tier` when not `finalized`, and each assumption's `id (dependency -> evidence_paths): subject = expected` when present; omit when finalized with no assumptions>
- depends on: <depends_on, or none>

<spec>

(one block per unit, in DAG order)

## Design decisions before dispatch
<Blocking choices from the compiler and DAG reviewer, with unit IDs, concrete options and testable consequences. Resolve choices available now and update/review the affected specs before approval. Only defer questions that need identified dependency evidence.>

## Review
<the passing review's path and any remaining nonblocking findings>

## Cost
Planning so far: <researchers> researchers, the planner and <review_round> review rounds. Running it: <units per skill>. Each build, debug and polish unit runs that skill's full pipeline of agents; rough cost per unit on small units: build about $2.50, debug about $1, polish about $0.50, review about $1, direct about $0.20.
```

## Step 2: The plan gate

**This orchestrator** (not a subagent) handles this gate. Present the selector only in manual interactive runs.

**View page.** Run DAG_VIEW after every rebuild of `gate.md`, so the page always shows the DAG under review. Under T3 Code show it with `mcp__t3-code__html_preview` and then `mcp__t3-code__html_render`, as `<PLUGIN_ROOT>/shared/render-summary.md` says, and don't restate it. Either way the gate message gives the page's absolute path, so the user can open it in a browser before approving. A failed script or render skips the page, drops the `Page:` line and never blocks the gate.

**Pre-read**: Read `<TASK_DIR>/gate.md` and capture its full contents.
**State**: `Phase: gate`, `phase_complete: false`, and `awaiting approval: plan gate` in `what_remains`.

**Surface 1: emit the plan message.** Output the contents verbatim as a chat message (under T3 Code, detected as `<PLUGIN_ROOT>/shared/host-t3.md` says, through `mcp__t3-code__send_to_user`, per `<PLUGIN_ROOT>/shared/approval-gate.md`):

```text
## Plan for review: orchestrate-plan

<verbatim contents of <TASK_DIR>/gate.md>

Page: <absolute path of <TASK_DIR>/dag.html>

---
**Approve** → /orchestrate runs these units now, with no second DAG gate  ·  **Reject** → stop; nothing runs  ·  reply with feedback to revise
```

Emit `gate.md` as written, every unit block included: never a path, a summary or your own rewording of it.

**Surface 2: call AskUserQuestion.** question: "The plan and its DAG above are ready for review." header: "Plan gate". Options: **Approve** — run these units with /orchestrate · **Reject** — stop without running anything. When AskUserQuestion isn't in your tool list, as in a headless run, that is **No answer** below: set `Status: blocked`, and end the turn with this line in place of any request for a typed approval: `Blocked at the plan gate. Run /orchestrate-plan resume <task_name> in an interactive session to answer it.` A typed approval can't be recorded; only this gate records one.

**Response handling**:

- **Approve** → compare the current plan and DAG hashes with the reviewed hashes used to build this gate. On a mismatch, record the blocker and return to lint and review without carrying forward the approval. On a match, record the approved pair in state as `plan_sha256` and `dag_sha256`, and under `## Decisions` record both paths and hashes, the unit count and approval date. Clear `awaiting approval`, set `Phase: handoff`, `phase_complete: false`, and record the pending handoff in `what_remains` before going to Step 3.
- **Reject** → set `Status: aborted_by_user` and stop. PLAN_DOC and `dag.json` stay for the user.
- **`local` or `pr`** as the whole answer switches the delivery mode only. Set `delivery` in state, resume the planner (or dispatch it again with the Step 4 prompt of `research_plan.md`) with `Revision: set delivery to <mode> and change nothing else`, lint, and rebuild `gate.md` and `dag.html`. The plan hashes change with the DAG, so rerun the qualified review before returning to Surface 1 with the whole message.
- **Any other answer** is feedback. Resume the planner with the feedback verbatim (or dispatch it again with the Step 4 prompt of `research_plan.md` plus `Revision: apply this feedback from the user: <feedback>`), lint, run the review loop from round 1, rebuild `gate.md`, and return to Surface 1 with the whole message. When the feedback corrects a mistake rather than a preference, add a `(correction)` line under `## Lessons`. Loop until Approve.
- **No answer** → set `Status: blocked` with `awaiting approval: plan gate`, and stop. A missing answer is never approval.

**Unattended** (`unattended: true`): emit Surface 1, skip Surface 2, verify and record both hashes as for Approve, and log the auto-approval as `<PLUGIN_ROOT>/shared/approval-gate.md`, "Unattended mode", says.

**Automatic** (`mode: auto`): show the reviewed artifact with the chosen delivery, then verify and record both hashes as for Approve. Skip the selector and log the decision under the mode reference. Any revision to the plan or delivery must pass lint and fresh qualified review before handoff.

**Journal.** After the gate resolves, append the entry that `<PLUGIN_ROOT>/shared/approval-gate.md`, "Journal entry", describes to `<PROJECT_ROOT>/.mz/journal.md`, with `<PLUGIN_ROOT>/shared/journal-artifact.sh <TASK_DIR>/gate.md <PROJECT_ROOT>/.mz/journal.md` for the artifact.

## Step 3: Hand off to /orchestrate

1. Re-read state and compare both artifact hashes with `plan_sha256` and `dag_sha256`. If either is missing or has changed, preserve both artifacts, invalidate the recorded approval, and return to lint and review, then build and present a fresh gate. If lint or review cannot run, set `Status: blocked` and record the blocker in `what_remains`. Resume uses the same check. Continue to the next step only when both hashes match the recorded approval.
1. In automatic mode, retain `Phase: handoff` until an execution task has persisted the source task name and matching approval hashes. On resuming at handoff, look for that task first. If it exists, record its path, finish the planning task, and resume that execution if it has outstanding work and no active controller. If it is already active or finished, report its status. In manual mode, close the planning state before invoking execution.
1. Say in one line that the plan is at PLAN_DOC and that `/orchestrate` takes over.
1. Invoke `mz-orchestrate:orchestrate` with the Skill tool and the argument `task:<task_name>`. For automatic handoff append `mode:auto`, the recorded `local` or `pr` delivery and `advisor:off` if selected. It checks both approval hashes, lints the DAG against the peers attached now, and starts running units.

After automatic handoff, record the matching execution task's path and mark planning `Phase: done`, `Status: complete`, `phase_complete: true`, `what_remains: []`. If the Skill call cannot start execution, keep the handoff pending and report the same invocation. Keep both approved artifacts intact.
