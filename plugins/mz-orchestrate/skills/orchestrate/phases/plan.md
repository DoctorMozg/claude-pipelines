# Phase 1: Ingest, Compile, Review and the DAG Gate

Expand `<PROJECT_ROOT>`, `<SKILL_DIR>`, `<PLUGIN_ROOT>` and `<TASK_DIR>` to absolute paths before every Read, command and dispatch prompt.

## Step 1: Ingest the plan

The compiler can't see this conversation, so the plan it compiles is always a file in TASK_DIR.

- **Conversation.** Write `<TASK_DIR>/source_plan.md` with the Write tool: the plan as the user settled it, quoted verbatim where the thread holds its text, followed by a `## Decisions from the conversation` section listing every choice the user made about it. Don't add work, and don't smooth over a question that was left open: list it under `## Open questions`. Tell the user the path in one line, so they can correct it at the gate.
- **File.** Read it and write the same contents to `<TASK_DIR>/source_plan.md`. Record its original path and `sha256sum <path>` in state.
- **An `/orchestrate-plan` task.** Read its `state.md`. Copy the plan document (the `plan` key) to `<TASK_DIR>/source_plan.md` and its DAG to `<TASK_DIR>/dag.json`, preserving both files' bytes. Run `sha256sum` on both copied artifacts. Record `source` as the plan document and `source_kind: orchestrate-plan`. Set `plan_approved: yes` only when the hashes match the approved `plan_sha256` and `dag_sha256` in the source state. A missing or mismatched hash sets `plan_approved: no` and requires compile review and the DAG gate. Take `repos` from the source state. For automatic handoff, persist `source_task` and the original approval hashes so the planning task can identify this execution after interruption.

Then find the repositories. The project root is one. For every other repository the plan names, resolve the path against PROJECT_ROOT and run `git -C <path> rev-parse --show-toplevel`. Record the absolute top levels in state as `repos`.

When the plan links images or the conversation carries some, read `<PLUGIN_ROOT>/shared/reference-images.md`, collect them into `<TASK_DIR>/images/` and write its block to `<TASK_DIR>/images.md`. Don't add it to `source_plan.md`, whose bytes are hashed. An `/orchestrate-plan` task already names its images in the unit specs, so skip this for it.

## Step 2: Catalog the skills

Write `<TASK_DIR>/skills.md` from this session's own skill listing, so units go only to skills that are installed. One line per skill that is present: `<plugin:skill> — <its description>`, for these:

- `mz-dev-pipe:build`, `mz-dev-pipe:debug`, `mz-dev-pipe:polish`, `mz-dev-pipe:optimize`, `mz-creative:document`, `mz-creative:copywrite`, `mz-creative:naturalize`, `mz-research-pipe:translate`: change skills that accept a `unit:` brief.
- `mz-dev-git:review-branch`, `mz-dev-pipe:audit`: review skills.
- `mz-research-pipe:deep-research`, `mz-research-pipe:explain`: context skills, whose report goes into the specs of the units that depend on them.

Add `direct — the worker makes a small mechanical edit itself` as the last line. When none of the change skills is installed, say so: every change unit will be `direct`, and the user should install mz-dev-pipe first.

Set `Phase: compile` in state.

## Step 3: Compile

For an `/orchestrate-plan` task, lint the existing DAG with `<PLUGIN_ROOT>/scripts/dag.sh <TASK_DIR>/dag.json lint` (include REGISTRY when it exists). With `plan_approved: yes`, `lint: ok` and matching delivery, record the prior approval under `## Decisions` and proceed to Phase 2. On an automatic T3 run, resolve providers before dispatch as providers.md says. Otherwise report the approval, delivery or lint mismatch. Send the existing DAG to the compiler with the reason and the selected delivery, preserving valid units. Run the normal review and DAG gate.

Otherwise, dispatch `orchestrate-plan-compiler` (model: **opus**, as pinned) with this prompt:

```text
Compile the source plan into an orchestration DAG.

Schema: <SKILL_DIR>/references/dag-schema.md
Source plan: <TASK_DIR>/source_plan.md (kind: <source_kind>)
Skill catalog: <TASK_DIR>/skills.md
Reference images: <TASK_DIR>/images.md, or "none"
Peer registry: <REGISTRY, or "none">
Project: <PROJECT_ROOT>
Repositories: <repos, one per line>
Task: <task_name>
Delivery: <local when the run's `delivery` state value is `local`, otherwise pr>
dag.sh: <PLUGIN_ROOT>/scripts/dag.sh

Write the DAG to <TASK_DIR>/dag.json and your notes to <TASK_DIR>/compile_notes.md.
```

When it returns, check that `dag.json` exists, then run `<PLUGIN_ROOT>/scripts/dag.sh <TASK_DIR>/dag.json lint` (add the REGISTRY path when it exists) and quote its last line. A failing lint goes back to the compiler once, with the errors pasted into a SendMessage; a second failure ends the run as `BLOCKED` with the errors.

Handle the compiler's `STATUS:` as the Error Handling section in SKILL.md says. Keep its `DONE_WITH_CONCERNS` notes for the gate.

## Step 4: Review loop

Read `<PLUGIN_ROOT>/shared/review-isolation.md` before reviewer dispatch. Qualify a fresh reviewer instance for the schema, source plan, DAG, compiler notes, skill catalog and relevant repository evidence below. Do not inherit compiler reasoning or earlier reviewer history. An unavailable review cannot pass the DAG gate; retain the compiled plan and report the missing review after independent work finishes.

Set `Phase: review` and `review_round: 1`.

1. Dispatch `orchestrate-dag-reviewer` (model: **sonnet**, as pinned), recording its separate `5`-minute review budget (`EXEC budget-start` with `review_id: "dag-review-<n>"`, `role: "dag_review"`, `target_minutes: 5`):

   ```text
   Review the compiled DAG, round <n>.
   Time budget: 5m active (single warning at 4m, target 5m, then every 5 active minutes overdue; report exact reviewed vs unreviewed coverage).

   Schema: <SKILL_DIR>/references/dag-schema.md
   Source plan: <TASK_DIR>/source_plan.md
   DAG: <TASK_DIR>/dag.json
   Compiler notes: <TASK_DIR>/compile_notes.md
   Skill catalog: <TASK_DIR>/skills.md

   Write the review to <TASK_DIR>/review_<n>.md.
   ```

1. Check that the review is qualified and complete, then that its file exists and take its last `VERDICT:` line. A stale file from an unavailable attempt is not a result. Drop the findings that `<TASK_DIR>/settled.md` already closes, unless one brings a new concrete case (keep it, labeled `re-raised`). A FAIL whose `Critical:` findings are all dropped counts as PASS; record `settled: <n> dropped, <n> re-raised` in state and name the dropped findings, with their reasons, on the gate. The reviewer never sees the ledger.

1. `VERDICT: PASS`: go to Step 5.

1. `VERDICT: FAIL` with another permitted revision: resume the compiler with SendMessage, or dispatch it again with the Step 3 prompt plus `Revision round: fix the findings in <TASK_DIR>/review_<n>.md.` Run lint again as in Step 3, add 1 to `review_round`, and repeat from 1. The compiler may reject a finding with evidence. You judge it: if the evidence holds, append the entry to `<TASK_DIR>/settled.md` per `<PLUGIN_ROOT>/shared/settled-findings.md`; if not, send the finding back for a fix. Manual mode uses MAX_REVIEW_ROUNDS. Automatic mode continues while the mode reference's progress rule supports a credible new revision.

1. `VERDICT: FAIL` with no permitted revision: set `Status: blocked`, record the remaining Critical findings in `what_remains`, and show the review and exact blocker. Do not dispatch work on a failed DAG.

When a finding is accepted and fixed, add a `- (review) WHEN … → … — WHY …` line under `## Lessons` in state for findings a later compile should avoid, such as a shared file left out of `owns`.

In automatic mode, resolve material compiler questions and recurring review objections under the mode reference, with an advisor consult when needed. Put any decision that changes a unit into the candidate and lint and review that revision. Block when no reviewed implementation can satisfy the goal.

## Step 5: The DAG gate

**This orchestrator** (not a subagent) handles this gate. Present the selector only in manual interactive runs.

Run `dag.sh <TASK_DIR>/dag.json verification` to find exact commands shared by pending change units in the same repo, and run `python3 "<PLUGIN_ROOT>/scripts/execution.py" --dag "<TASK_DIR>/dag.json" --state "<TASK_DIR>/execution.json" budget-assess --require-justification` (plus `budget-calibrate --history <prior execution.json paths>` when comparable historical sidecars exist in the project) to check unit sizing bands (`10`–`25`m preferred, `>25`m split-assessed, `>40`m justified, `>60`m split recommended unless atomic or expensive mandatory verification) and distinguish historical median/p80 observed active durations from planned targets. Pass an available local execution sidecar as the optional next argument, including one from a previous run in the same repo. Label a matching duration as an observed runtime. Classify each pending change's verification from the source plan and repository tooling as targeted, full, or unknown, with the coverage or reason. Treat command repetition as a prompt to check scope. When a safe narrower command is supported, surface it as a proposed revision for approval and preserve every required check.

Under `host: t3`, read `<SKILL_DIR>/phases/providers.md` first and follow it: it settles which provider runs workers, reviews and merges, and adds its `Providers:` line to the gate.

Build `<TASK_DIR>/gate.md`:

```markdown
# DAG for <task_name>

Source: <source path> (<source_kind>)

Delivery: `<delivery>`. <for `pr`: each shipment is pushed and gets a pull request; for `local`: nothing is pushed and each shipment lands into the start branch in tree order>. Reply `local` or `pr` to switch.

<under host: t3, the Providers line, reply hint and any Codex authorization note from providers.md, Step 5>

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

## Compiler notes
<assumptions and open questions from compile_notes.md, or "none">

## Design decisions before dispatch
<Blocking choices from the compiler and DAG reviewer, with unit IDs, concrete options and testable consequences. Resolve choices available now and update/review the affected specs before approval. Only defer questions that need identified dependency evidence.>

## Unresolved review findings
<the Critical findings of the last review if it failed, or "none">

## Cost
<units per skill>. Each build, debug and polish unit runs that skill's full pipeline of agents; rough cost per unit on small units: build about $2.50, debug about $1, polish about $0.50, review about $1, direct about $0.20.
```

**View page.** Run `python3 <PLUGIN_ROOT>/scripts/dag_view.py --dag <TASK_DIR>/dag.json --out <TASK_DIR>/dag.html`. Under `host: t3` show it with `mcp__t3-code__html_preview` and then `mcp__t3-code__html_render`, as `<PLUGIN_ROOT>/shared/render-summary.md` says, and don't restate it. Either way the gate message gives the page's absolute path, so the user can open it in a browser before approving. A failed script or render skips the page, drops the `Page:` line and never blocks the gate.

**Pre-read**: Read `<TASK_DIR>/gate.md` and capture its full contents.
**State**: `Phase: gate`, `phase_complete: false`, and `awaiting approval: DAG gate` in `what_remains`.

**Surface 1: emit the plan message.** Output the contents verbatim as a chat message:

```text
## Plan for review: orchestrate

<verbatim contents of <TASK_DIR>/gate.md>

Page: <absolute path of <TASK_DIR>/dag.html>

---
**Approve** → the units start running  ·  **Reject** → stop, nothing runs  ·  reply with feedback to revise
```

Emit the full contents, never a path, summary or placeholder.

**Surface 2: call AskUserQuestion.** question: "The DAG above is ready for review." header: "DAG gate". Options: **Approve** — fix this DAG and its units · **Reject** — stop without running anything.

**Response handling**:

- **Approve** → add `- DAG approved: <TASK_DIR>/dag.json (<N> units), <UTC date>` under `## Decisions` in state, clear `awaiting approval`, set `phase_complete: true`, and go on to Phase 2 as SKILL.md says.
- **Reject** → set `Status: aborted_by_user` and stop.
- **`local` or `pr`** as the whole answer switches the delivery mode only. Set `delivery` in state, resume the compiler (or dispatch it again with the Step 3 prompt) with `Revision: set delivery to <mode> and change nothing else`, run lint, rebuild `gate.md` and `dag.html`, and return to Surface 1. No review round runs, since nothing else changed.
- **`<role> <family or instance/model>`** as the whole answer (`host: t3` only, a role from providers.md; for `reviews`, comma- or `+`-separated vendors combine multiple agent vendors into a review panel) changes that one line of `## Providers`, after the check providers.md Step 4 applies to a typed answer. Rerun the Codex authorization check in providers.md Step 5 for the revised targets. Rebuild `gate.md` and `dag.html` and return to Surface 1. Nothing is compiled or reviewed again.
- **Any other answer** is feedback. Resume the compiler with the feedback verbatim (or dispatch it again with the Step 3 prompt plus `Revision: apply this feedback from the user: <feedback>`), run lint, run the review loop from round 1, rebuild `gate.md`, and return to Surface 1 with the whole message. When the feedback corrects a mistake rather than a preference, add a `(correction)` line under `## Lessons`. Loop until Approve.
- **No answer** → set `Status: blocked` with `awaiting approval: DAG gate`, and stop. A missing answer is never approval.

**Unattended** (`unattended: true`): emit Surface 1, skip Surface 2, and log the auto-approval as `<PLUGIN_ROOT>/shared/approval-gate.md`, "Unattended mode", says.

**Automatic** (`mode: auto`): resolve material choices before the gate and rerun lint and qualified review after revisions. Show the reviewed artifact with the recorded delivery. Skip the selector and proceed as on Approve only while the passing review still covers this DAG. Log the decision under the mode reference. In automatic local mode, re-plan any linked unit onto an authorized local backend and review the revision before dispatch, or record the unit as blocked.

**Journal.** After the gate resolves, append the entry that `<PLUGIN_ROOT>/shared/approval-gate.md`, "Journal entry", describes to `<PROJECT_ROOT>/.mz/journal.md`, with `<PLUGIN_ROOT>/shared/journal-artifact.sh <TASK_DIR>/gate.md <PROJECT_ROOT>/.mz/journal.md` for the artifact.
