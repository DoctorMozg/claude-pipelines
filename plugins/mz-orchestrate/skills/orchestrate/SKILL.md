---
name: orchestrate
description: 'Runs an approved plan as parallel units on workers in their own worktrees. Use when the user says "orchestrate this plan" or "split this across agents", or hands over a plan.md or design doc to execute. Not for making the plan (use orchestrate-plan).'
argument-hint: '[<plan file> | task:<task_name> | this plan | resume [<task_name>] | restack <task_name> | feedback <task_name> [<shipment>]] [mode:manual|mode:auto] [local|pr] [advisor:off]'
allowed-tools: Agent, Skill, SendMessage, ListAgents, ToolSearch, mcp__t3-code__orchestrator_capabilities, mcp__t3-code__delegate_task, mcp__t3-code__task_status, mcp__t3-code__task_cancel, mcp__t3-code__t3_background_wait, mcp__t3-code__send_to_user, mcp__t3-code__html_preview, mcp__t3-code__html_render, mcp__t3-code__pull_request_create, mcp__t3-code__pull_request_update, mcp__t3-code__pull_request_read, mcp__t3-code__pull_request_list, mcp__t3-code__link_pull_request, mcp__github__*, mcp__plugin_github_github__*, AskUserQuestion, EnterWorktree, Read, Write, Edit, Glob, Grep, Bash(${CLAUDE_PLUGIN_ROOT}/scripts/dag.sh *), Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/execution.py *), Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/dag_view.py *), Bash(${CLAUDE_PLUGIN_ROOT}/scripts/integrate.sh *), Bash(${CLAUDE_PLUGIN_ROOT}/scripts/session.sh *), Bash(${CLAUDE_PLUGIN_ROOT}/scripts/codex.sh *), Bash(${CLAUDE_PLUGIN_ROOT}/scripts/peers.sh *), Bash(sleep *), Bash(${CLAUDE_PLUGIN_ROOT}/shared/journal-artifact.sh *), Bash(git rev-parse *), Bash(git -C *), Bash(gh pr *), Bash(gh api graphql *), Bash(gh repo view *), Bash(sha256sum *), Bash(mkdir *), Bash(date *), Bash(printenv MZ_DEV_PIPE_AUTO_APPROVE)
---

# Orchestrate

## Overview

Turns a settled plan into a DAG of units with specs, owned paths, dependencies, skills and verification commands. A script lints it, an agent reviews it, and the saved mode controls the gates.

Units run in isolated worktrees through subagents, fresh sessions, peers, T3 children or a named Codex backend. Verified units merge into `orchestrate/<task>/<shipment>`. Each shipment gets integration checks and review before opening a PR or fast-forwarding the start branch. Shipments proceed independently except where stacked. A restarted run reconciles saved work.

Resume pointer: after compaction, read `<PROJECT_ROOT>/.mz/task/<task_name>/state.md`, then re-read the phase file named by its `Phase`.

### Agent dispatch

You are the orchestrator. The Agent tool's general advice, to do small work yourself and to skip spawning when in doubt, does not apply inside this skill: the user chose it for its agents, so every dispatch its steps name is required however small the task looks; a conditional one follows its condition. Run every phase before the final message.

## When to Use

- The user has a plan and wants it carried out by several workers in parallel.
- A build `plan.md`, an ADR, an RFD or a design doc should become running work without re-planning.

### When NOT to use

- No plan yet: `/orchestrate-plan` plans the goal and hands the plan back here; `/govern`, a design doc or the conversation work too.
- One small change: run `/build` or `/debug` directly; orchestration costs a compile, a review and a gate.
- Attaching or releasing worker sessions: `/orchestrate-attach`, `/orchestrate-detach`.

## Input

- `<plan file>`: any markdown file. Its shape decides `source.kind`: a `## Work Units` section with `### WU-N` headings is a `build-plan`; MADR frontmatter with `## Decision Outcome` is an `adr`; an RFD, or a doc with `## The actual design` or `## Milestones`, is a `design`; anything else is `markdown`.
- `task:<task_name>`: a task in `<PROJECT_ROOT>/.mz/task/<task_name>/`. One from `/orchestrate-plan`, whose `state.md` has `dag_sha256`, brings its approved `dag.json` and plan document, `source.kind: orchestrate-plan`; any other brings its `plan.md`, as a `build-plan`.
- Nothing, "this plan" or "the plan above": the plan in the current conversation, `source.kind: conversation`.
- `restack <task_name>`: bring open shipments up to date after a parent PR merged or moved (`phases/restack.md`). PR delivery only.
- `feedback <task_name> [<shipment>]`: turn a PR's unresolved review threads into new units, run them and update the PR (`phases/feedback.md`). Without a shipment, every open one. PR delivery only.
- `mode:manual` keeps the interactive gates. `mode:auto` resolves issues, revises scope when necessary and delivers verified shipments. Use either token at startup.
- `local` fast-forwards each shipment into the start branch. `pr` creates a PR. Manual mode defaults to PR and can switch at the DAG gate. Automatic mode defaults to local and requires explicit PR opt-in.
- `advisor:off` skips short advisor consults.
- `resume [<task_name>]`: continue an orchestration that stopped, such as after the session was closed. Without a name, the newest `<PROJECT_ROOT>/.mz/task/*_orchestrate_*` or `<PROJECT_ROOT>/.claude/worktrees/*/.mz/task/*_orchestrate_*`, where a `--bg` run keeps it, whose `Status` is `running` or `blocked`; TASK_DIR is wherever it was found. Saying `resume` answers the resume gate, so it isn't shown.

A missing path is a blocker in automatic mode. Manual mode asks for the path in plain prose.

## Constants

- **PROJECT_ROOT**: `${MZ_MEMORY_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}`, resolved once in setup.
- **SKILL_DIR**: `${CLAUDE_SKILL_DIR}`; **PLUGIN_ROOT**: `${CLAUDE_PLUGIN_ROOT}`. Expand both before reading a file, running a command or writing a dispatch prompt.
- **TASK_DIR**: `<PROJECT_ROOT>/.mz/task/<task_name>/`, holding `source_plan.md`, `skills.md`, `dag.json`, `dag.html`, `compile_notes.md`, `review_<n>.md`, `gate.md` and `ship/<shipment>/`.
- **DAG_VIEW**: `python3 <PLUGIN_ROOT>/scripts/dag_view.py --dag <TASK_DIR>/dag.json --execution <TASK_DIR>/execution.json --state <TASK_DIR>/state.md --out <TASK_DIR>/dag.html --unit-deadline <UNIT_DEADLINE in minutes> --workers <MAX_WORKERS>`, run wherever this skill shows state. Under `host: t3` show the page with `html_preview` then `html_render`, as `<PLUGIN_ROOT>/shared/render-summary.md` says; otherwise print its absolute path. A failure skips the page and never blocks.
- **DAG_SH**: `<PLUGIN_ROOT>/scripts/dag.sh`, the only writer of `dag.json` after the compiler. Never compute a ready set, lint result or status by hand.
- **EXECUTION**: `python3 <PLUGIN_ROOT>/scripts/execution.py --dag <TASK_DIR>/dag.json --state <TASK_DIR>/execution.json`; filters DAG readiness by passing review evidence and records cohorts, checks and recoverable phases. Use its `ready` result for dispatch; a merged dependency alone is insufficient.
- **REGISTRY**: `<PROJECT_ROOT>/.mz/orchestrate/peers.json`, present when sessions are attached.
- **MAX_REVIEW_ROUNDS**: 3 in manual mode. Automatic review follows the mode reference's progress rule.
- **INTEGRATE_SH**: `<PLUGIN_ROOT>/scripts/integrate.sh`, which owns shipment worktrees, merges, pushes and local landing. The execution helper owns group snapshots and review/check evidence.
- **MAX_WORKERS**: 5 units at once, T3 children included; a worker runs its agents mostly one at a time, so 5 stay under 20 subagents.
- **MAX_FINAL_ROUNDS**: 2, per shipment. A shipment's final review runs at most twice, so one round of fixes is checked before its gate.
- **CHECKPOINT_EVERY**: 3 merges into one shipment worktree between full-suite checkpoints, so a unit that breaks another unit's tests is found a few merges later, not at the end.
- **MAX_AUTO_RETRIES**: 1. A unit that fails is retried once with its failure in the spec; a second failure goes to the user.
- **MAX_REVIEW_REPAIRS**: 2 per unit after failed group reviews; the helper refuses a third until the user picks **Retry** at the out-of-plan gate.
- **Size limits**: the helper flags oversized merges in `size_alerts`; their groups need an over-engineering review (review_groups.md).
- **UNIT_DEADLINE**: 45 minutes, written into each envelope and into DAG.
- **WATCHDOG_SECONDS**: 600, how often a silent run is checked while units run on sessions or peers.

## Core Process

### Phase Overview

| Phase | Goal                              | Details                               | Loop                                        |
| ----- | --------------------------------- | ------------------------------------- | ------------------------------------------- |
| 0     | Setup                             | Inline below                          |                                             |
| 1     | Ingest and compile                | `phases/plan.md`                      | manual cap or automatic progress            |
| 1.5   | DAG gate                          | `phases/plan.md`                      | until approved                              |
| 2     | Run, merge, verify, checkpoint    | `phases/run.md`, `phases/backends.md` | until nothing is ready or running           |
| 3     | Ship: review, gate, PR or landing | `phases/ship.md`                      | per shipment, `MAX_FINAL_ROUNDS` fix rounds |
| 4     | Restack open PRs                  | `phases/restack.md`                   | on `restack <task_name>`                    |
| 5     | Address PR feedback               | `phases/feedback.md`                  | on `feedback <task_name>`                   |

### Phase 0: Setup

1. Resolve PROJECT_ROOT and keep the printed path.
1. Read the mode reference before parsing input or opening a gate. For a new run resolve `mode`, `delivery` and `unattended`; use `printenv MZ_DEV_PIPE_AUTO_APPROVE` for the existing environment fallback. On resume use the saved settings.
1. Detect the host as `<PLUGIN_ROOT>/shared/host-t3.md` says (the tool to look for is `mcp__t3-code__delegate_task`) and record `host: t3` or `host: plain` in `state.md` once it exists; a resumed run detects again. The `t3` backend needs `host: t3`.
1. Parse the input as above and record the source path and kind. For `resume`, read and validate that task's `state.md`. Before reconciling any side effects in automatic run or ship phases, compare DAG delivery with saved authorization as run.md Step 1 says. If `Phase: done`, report the saved result. Otherwise set `Status: running`, and go straight to the phase file its `Phase` names; for `Phase: run` or `Phase: ship`, start at run.md's Step 0, which resumes shipments mid-flow too. Skip the rest of setup. For `restack <task_name>` or `feedback <task_name> [<shipment>]`, skip ingest and compile: resolve TASK_DIR as `resume` does, read `state.md`, stop with a one-line reason when its `delivery` is `local` or it has no shipment with status `open`, set `Status: running` and `Phase: restack` or `Phase: feedback`, and read `phases/restack.md` or `phases/feedback.md`; skip the rest of setup. A `resume` whose `Phase` is `restack` or `feedback` goes to the same file.
1. Name the task `<YYYY_MM_DD>_orchestrate_<slug>`, where the slug is a snake_case summary of the plan, at most 20 characters. Follow `<PLUGIN_ROOT>/shared/resume-protocol.md` for an existing task of that name.
1. Write `state.md` with the Write tool, which creates TASK_DIR: `Phase: ingest`, `Status: running`, the source keys (including the source task and approval hashes for an automatic handoff), `mode`, `delivery`, `unattended`, `dag: <TASK_DIR>/dag.json`. In a `claude --bg` session this Write is refused until the session isolates: call EnterWorktree with `name: orchestrate-<slug>`, resolve PROJECT_ROOT again inside it, and write there. From then on, name this repository by the worktree path, because `git -C` into the checkout the session left is refused; `integrate.sh init` still finds the user's branch.
1. Read `<SKILL_DIR>/phases/plan.md` and follow it.

Under `host: t3`, every gate sends its Surface 1 message with `mcp__t3-code__send_to_user`, as `<PLUGIN_ROOT>/shared/approval-gate.md` says. Wave rollups, gates and the final report regenerate and show `dag.html` through DAG_VIEW. Watchdog fires and single results don't, since each render is another full-context turn. Under `host: plain` the page is written the same way and its path is printed.

After the DAG gate approves, set `Phase: run` and read `<SKILL_DIR>/phases/run.md`. Each shipment that finishes its units goes through `<SKILL_DIR>/phases/ship.md` at once, while the others keep running: it checks the shipment, holds its gate, then opens the PR or lands it. When every shipment is open, landed, skipped or blocked, ship.md writes the report.

## Common Rationalizations

| Rationalization                                                    | Rebuttal                                                                                                                                          |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| "The compiler said lint passed, so I'll skip running it."          | "An agent's claim is not evidence. Run `dag.sh lint` yourself and quote its last line."                                                           |
| "I can see which units are ready."                                 | "Ready sets, skips and statuses come from `dag.sh`. A hand-computed set drifts from `dag.json`, which is the one source of truth."                |
| "The change is tiny; I'll run the tests and read the diff myself." | "A shipment's suite runs through `EXEC check` and its review is a unit. Your own reading is not the independent check the shipment gate reports." |
| "The plan is clear, the gate can show a summary."                  | "The gate shows `gate.md` verbatim. The user approves what every worker will do; a summary hides the specs and owned paths."                      |

## Red Flags

- Editing `dag.json` by hand after compile instead of through the compiler or `dag.sh`.
- A gate message without the rendered table and graph.
- Starting compile with the conversation's plan held only in memory, not written to `source_plan.md`.
- Fixing a unit's code yourself after a worker failed, instead of the out-of-plan gate.
- A shipment gate whose suite or review didn't come from `EXEC check` and a review unit.
- Merging a unit whose verify was not run on the merged tree, or running `git` on a shipment branch by hand instead of through INTEGRATE_SH.
- Pushing anything but a shipment branch (`orchestrate/<task>/<shipment>`), or pushing with force. The start branch and unit branches never leave the machine.
- A PR title or body that did not go through `mz-creative:naturalize`, or any attribution line in it.
- Opening a child shipment's PR before its parent's PR exists, or pushing or landing in an unattended run.

## Verification

Compile is done when lint prints `lint: ok` and approval is recorded. Dispatch ends when the ready and running lists are empty and each unit is merged, skipped or has a recorded blocker. Quote merge verification results. Delivery ends with terminal shipment statuses and `<PROJECT_ROOT>/.mz/reports/<task_name>.md` on disk.

## References

- `${CLAUDE_SKILL_DIR}/references/automation.md`: mode selection, no-prompt decisions and reviewed scope changes. Read in setup and before automatic recovery.
- `${CLAUDE_SKILL_DIR}/references/dag-schema.md`: the `dag.json` fields and the rules for a good unit. Pass it to the compiler and the reviewer.
- `<PLUGIN_ROOT>/shared/host-t3.md`: detecting T3 Code, delegation, model tiers, quota and failure rules, and the PR tools.
- `${CLAUDE_SKILL_DIR}/phases/providers.md`: under T3, who runs workers, reviews and merges, and the quota fallback.
- `<PLUGIN_ROOT>/shared/approval-gate.md`: the two-surface gate, unattended mode and the journal entry.
- `<PLUGIN_ROOT>/shared/resume-protocol.md`: the resume gate for an existing task.
- `<PLUGIN_ROOT>/skills/orchestrate-worker/references/protocol.md`: the `ORCH-UNIT` and `ORCH-RESULT` envelopes the run builds and reads.

## Error Handling

- The plan file is missing or empty, the conversation holds no plan, or a named repository is invalid: record the failing input in `what_remains` and block in automatic mode. Manual mode asks for the missing input when a user can answer.
- The compiler returns `NEEDS_CONTEXT`: supply the missing path once and resume it with SendMessage; a second `NEEDS_CONTEXT` is `BLOCKED`.
- The compiler returns `BLOCKED`, or `dag.json` is missing after it returns: show its errors and stop with `Status: blocked`.
- `dag.sh` exits non-zero: show its stderr. It never leaves a half-written `dag.json`.
- Except for cleanup, `integrate.sh` exit 1 stops dispatch. Show its stderr.
- For unit cleanup refusal, this overrides `run.md` and `backends.md`. Record the kept path, branch and reason in state. Continue after a merge or review. Otherwise use Step 5. An authorized retry uses a fresh branch.
- Uncounted requeue requires successful cleanup or no allocated branch. On requeue refusal use Step 5. Keep terminal and account checks.
- A unit runner fails with an API error or a usage limit: mark the unit `failed` with the cause and go to the out-of-plan gate; re-dispatching doesn't fix an exhausted quota.

## State Management

> State persists to `.mz/task/<task_name>/state.md` under the project root, `${MZ_MEMORY_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}`, resolved once at the start of the run. Schema is **v2**: line 1 is `schema_version: 2`; line 2 is `Status:` with one of `pending`, `running`, `blocked`, `complete`, `aborted_by_user` or `failed`, lowercase and unquoted; then `Phase`, `Started`, `phase_complete` (boolean) and `what_remains` (YAML list of strings), with skill-specific keys below them. Milestones go in `Phase`; the reason for `blocked` or `failed` goes in `what_remains`. Set `phase_complete: false` on phase entry and `true` once the phase's artifacts are written and its gates pass. Refresh `what_remains` on every phase transition; it is `[]` when `Status` is `complete`. Write the file after every phase and before every gate, and re-read it after compaction. Record decisions worth recalling under a heading that reads exactly `## Decisions`, placed before `## Notes`; mz-memory harvests them only once `Status` is `complete`. Under a heading that reads exactly `## Lessons`, add one line whenever a review finding is accepted and fixed, a step fails, gate feedback corrects a mistake, or an approved approach is reversed, in the form `- (review|failure|correction|change) WHEN <situation> → <what to do> — WHY <cause>`, concrete and under about 40 words; mz-memory harvests lessons whatever the `Status`. Treat a legacy `completed` as `complete`. On reading a `schema_version: 1` or unversioned file, put `schema_version: 2` on line 1 and `Status` on line 2, add the missing keys, and log the upgrade. Leave a file with a higher `schema_version` untouched: ask whether to Restart (archive it), start New (`_v2`) or Abort, and stop if nobody can answer.

Skill keys: `host`, `mode`, `advisor`, `source` (original path, or `conversation`), `source_kind`, `source_sha256`, `plan_approved` (for an `/orchestrate-plan` task), `repos` (absolute paths), `dag`, `review_round`, `delivery` (`pr` or `local`; a mismatch blocks automatic runs), `unattended`, `integration` (a map keyed by shipment id: `repo`, `start_branch`, `start_checkout`, `integration_branch`, `worktree`, `tip`, `remote` for `pr`, default `origin`, `pr` with its number and URL once open, and `landed`: a commit, `user` or `no`), `final_round` (a map keyed by shipment id) and `abort`. `Phase` moves through `ingest`, `compile`, `review`, `gate`, `run`, `ship` and `done`, plus `restack` and `feedback` for a task with PRs; `ship` is set once nothing is left to dispatch and only shipment flows remain, and a shipment's fix round goes back to `run`. Unit statuses and shipment statuses live only in `dag.json`.

Gate markers in `what_remains`: `awaiting approval: out-of-plan gate <id>`, `findings gate <shipment> round <n>`, `shipment gate <shipment>`, and from the restack and feedback phases `restack failure <shipment>` and `feedback round <n>`, each after `awaiting approval: `.
