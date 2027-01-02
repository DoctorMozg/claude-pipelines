---
name: build
description: 'Builds a new feature, module or component test-first, with code review. Use when the user wants something new built or implemented ("build X", "implement Y", "add feature"). Not for bug fixes (use debug) or bringing code up to criteria (use polish).'
argument-hint: <task description> [reviewer-family:claude] [advisor:off]
allowed-tools: Agent, Bash(git branch --show-current *), Bash(git rev-parse *), Bash(git symbolic-ref *), Bash(git merge-base *), Bash(git diff *), Bash(git ls-files *), Bash(git status *), Bash(mkdir *), Bash(date *), Bash(printenv MZ_DEV_PIPE_AUTO_APPROVE *), Bash(mv *), Bash(printf *), Bash(${CLAUDE_PLUGIN_ROOT}/shared/journal-artifact.sh *), Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/plan_slice.py *), Read, Write, Edit, Glob, Grep, TaskCreate, TaskUpdate, TaskGet, TaskList, TaskStop, AskUserQuestion, WebFetch, WebSearch, mcp__t3-code__send_to_user, mcp__t3-code__delegate_task, mcp__t3-code__task_status, mcp__t3-code__task_cancel, mcp__t3-code__orchestrator_capabilities, mcp__t3-code__t3_background_wait, ToolSearch, mcp__t3-code__html_preview, mcp__t3-code__html_render
---

# Autonomous Development Pipeline (TDD)

## Overview

Orchestrates a full test-driven development lifecycle — research, plan, write failing tests (RED), implement to pass them (GREEN), review, refactor, and verify — using specialized sub-agents. Takes a task description and produces reviewed, tested, green code with explicit user approval at the plan gate.

The pipeline enforces red-green-refactor: tests are written and verified failing **before** any implementation code is allowed. Coders make tests pass without modifying them; refactor happens only after the green bar is restored.

### Agent dispatch

You are the orchestrator. The Agent tool's general advice, to do small work yourself and to skip spawning when in doubt, does not apply inside this skill: the user chose it for its agents, so every dispatch its steps name is required however small the task looks; a conditional one follows its condition. Dispatch in the foreground (`run_in_background: false`) and send a parallel wave in one message. Wait for the whole wave unless the first production review permits an earlier dispatch (7.1). Don't end your turn while an agent runs. Run every phase before the final message.

## When to Use

Creating a new feature, module or component that spans multiple files and benefits from a plan, review and test loop.

### When NOT to use

- Fixing a known bug — use `debug`.
- Making existing code meet quality criteria — use `polish`.
- Read-only analysis or impact mapping — use `audit` (or `audit depth:deep` for blast-radius-driven impact analysis).
- One-line edits or trivial tweaks — just edit directly.

## Input

- `$ARGUMENTS` — The task description. If empty, ask the user what they want built. A `reviewer-family:claude` token is not part of the description: under T3 Code it skips the plan review by the other model family (`<PLUGIN_ROOT>/shared/host-t3.md`). `advisor:off` is not part of it either: it skips the advisor consult (`<PLUGIN_ROOT>/shared/advisor.md`).
- Images, as paths or attached: in Phase 0, read `<PLUGIN_ROOT>/shared/reference-images.md` and add its `Reference images` block to the task description every dispatch carries.
- `unit:<path>` — worker mode, set by mz-orchestrate. The task description is the brief's `## Spec`, and `<PLUGIN_ROOT>/shared/worker-mode.md` overrides every question and gate in this skill and its phase files. On the full profile, a fix for a Phase 9 review finding changes code the over-engineering lens never saw: run `<PLUGIN_ROOT>/skills/build/references/simplify-pass.md` after that fix.

When the brief declares `execution-profile: approved-unit-v1` and an `execution-contract` path, read `<PLUGIN_ROOT>/skills/build/phases/approved_unit.md` before Phase 0 and follow that execution profile instead of the full phases below. Validate its approved contract first; a malformed or incomplete selected profile is a blocker. Worker mode without that profile and standalone `/build` retain the full pipeline. This selection never changes initial orchestration planning. That profile's test review repair rounds follow `${CLAUDE_SKILL_DIR}/references/test-review-repair.md`.

## Scope Parameter

See `<PLUGIN_ROOT>/shared/scope-parameter.md` for the canonical scope modes (`branch`, `global`, `working`) and their git commands. Document any skill-specific overrides or restrictions below this line.

- **Default**: `global`.
- Scope constrains **edits only**; researchers and verification commands may read the full project.

## Constants

- **PROJECT_ROOT**: resolved once in setup with `echo "${MZ_MEMORY_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"`; expand `<PROJECT_ROOT>` to it in every command and agent prompt.
- **MAX_REVIEW_ITERATIONS**: 3 | **MAX_RED_ITERATIONS**: 2 | **MAX_GREEN_ITERATIONS**: 3 | **MAX_MECHANICAL_REPAIRS**: 3 | **TASK_DIR**: `<PROJECT_ROOT>/.mz/task/`
- **PLUGIN_ROOT**: `${CLAUDE_PLUGIN_ROOT}`. Skill and phase files write `<PLUGIN_ROOT>/...` because files opened with Read get no variable substitution; expand it to this absolute path before reading a file, running a command, or passing a path to an agent.

## Core Process

### Phase Overview

| #   | Phase                                  | Reference                             | Loop?               |
| --- | -------------------------------------- | ------------------------------------- | ------------------- |
| 0   | Setup                                  | inline below                          | —                   |
| 1   | Research                               | `phases/research_and_planning.md`     | —                   |
| 2   | Planning + User Approval               | `phases/research_and_planning.md`     | plan review (max 3) |
| 3   | Test Writing (RED)                     | `phases/testing.md`                   | —                   |
| 4   | Test Review (2 parallel reviewers)     | `phases/testing.md`                   | max 3               |
| 5   | Verify RED                             | `phases/testing.md`                   | max 2               |
| 6   | Implementation (GREEN, parallel waves) | `phases/implementation_and_review.md` | —                   |
| 7   | Code Review                            | `phases/implementation_and_review.md` | max 3               |
| 8   | Lint, Format, and Verify GREEN         | `phases/implementation_and_review.md` | —                   |
| 9   | Final Code Review                      | `phases/finalization.md`              | max 2               |
| 10  | Refactor (Optimization)                | `phases/finalization.md`              | max 2               |
| 11  | Completeness Check                     | `phases/finalization.md`              | restart-from-phase  |

### Phase 0: Setup

Resolve `PROJECT_ROOT` with the command in Constants, before any `cd` or worktree switch, and use it for every `.mz/` path below.

Identify applicable repository guidance and any existing working-tree changes before writing. Include path-scoped guidance in each unit's reading list. Record assumptions that affect implementation and clarify materially different interpretations before the plan gate. Preserve the user's changes and use a task-owned checkout or a check-only command if a fixer could rewrite them.

Derive task name as `<YYYY_MM_DD>_build_<slug>` where `<YYYY_MM_DD>` is today's date (underscores) and slug is a snake_case summary (max 20 chars) of the description; on same-day collision append `_v2`, `_v3`.

**Resume check** (before creating the task directory): follow `<PLUGIN_ROOT>/shared/resume-protocol.md`, "On entry". A `complete`, `completed` or `aborted_by_user` file starts a `_vN`. A `pending`, `running`, `blocked` or `failed` file gets the resume gate. When the run is unattended or nobody can answer, report the path, `Status` and `what_remains`, and stop.

**Fresh-task setup**: run `mkdir -p "<PROJECT_ROOT>/.mz/task/<task_name>"`. Write `state.md` per the v2 schema in `<PLUGIN_ROOT>/shared/state-schema.md` — first line must be `schema_version: 2`, followed by `Status`, `Phase`, `PhaseName`, `Started`, `Iteration`, `FilesWritten`, and the progress-ledger keys `phase_complete: false` and `what_remains: []` (`last_verified` is omitted until the first gate passes). Also record `Branch:` (`git branch --show-current`, or `detached` when it prints nothing) and `StartCommit:` (`git rev-parse HEAD`) below the schema keys, so a later `/review-branch` can find this task's `decisions.md`. Use TaskCreate for per-phase tracking. Run `printenv MZ_DEV_PIPE_AUTO_APPROVE` once and record `unattended: true` or `unattended: false` in `state.md`. In worker mode, follow `worker-mode.md`, "Setup", instead of the resume gate and the `printenv` check.

Then dispatch `pipeline-tooling-detector` to detect the project's test, lint, format and type-check commands. Pass `project_root: <PROJECT_ROOT>` and `output_path: <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md`. If it returns `DONE_WITH_CONCERNS` with the test or lint command set to "none detected", note `tooling: not_detected` in `state.md` and proceed. If it returns `BLOCKED` (it couldn't write `tooling.md`), record the reason in `state.md` and proceed the same way. Tooling gaps are non-fatal at setup time.

### Phase 1: Research

Gather codebase context, assess feasibility, compare 2-3 approaches in parallel. See `phases/research_and_planning.md` → Phase 1. Set `Phase: research_complete`.

### Phase 2: Planning

Generate detailed plan, run plan-review loop, get user approval. See `phases/research_and_planning.md` → Phase 2.

#### 2.3 User approval gate

**This orchestrator** (not a subagent) presents this gate. This step is interactive and must not be delegated.

See `<PLUGIN_ROOT>/shared/approval-gate.md` for the canonical two-surface pattern, the `MZ_DEV_PIPE_AUTO_APPROVE` unattended-mode bypass, and the cost-preview format used below.

**Pre-read**: Read `<PROJECT_ROOT>/.mz/task/<task_name>/plan.md` with the Read tool. Capture the full plan body (work units, test strategy, risks, verification criteria) into context. The plan must already have passed automated review before this gate fires.

**State**: write `state.md` with the artifact path and `what_remains: [awaiting approval: plan gate]`; `Status` stays `running`.

**Compute the cost preview** before emitting the Surface 1 message:

- Count `N` from the plan: `N = 1 (test-writer) + 2 (test-reviewers) + W (parallel coder waves from plan.md work units) + 1 (code-reviewer) + 3 (question review: questioner, answerer, grader) + 1 (final-reviewer) + 1 (optimizer) + 1 (completeness-checker)` where `W` is the number of work units in `plan.md`.
- Default per-agent budget: ~20k tokens (mixed Sonnet + Opus). For a typical 5-work-unit plan, `N ≈ 15`, total ≈ 300k tokens.
- Use the formula in `<PLUGIN_ROOT>/shared/approval-gate.md` to convert to a dollar estimate at the active price.

**Surface 1 — emit the plan message.** Output the plan verbatim as a normal markdown chat message (on T3 Code, per `<PLUGIN_ROOT>/shared/approval-gate.md` and `host-t3.md`). Emit the full verbatim contents of `<PROJECT_ROOT>/.mz/task/<task_name>/plan.md` — do not substitute a path, summary, or placeholder. Structure:

```
## Plan ready for review — build

<verbatim contents of plan.md>

---
**Approve** → proceed to Phase 3 (Test Writing — TDD/RED)  ·  **Reject** → task marked aborted, no files written  ·  reply with feedback to revise

Approve cost (estimated): <N> agents × ~20k tokens ≈ ~$<Y.YY> on mixed Sonnet+Opus
```

**Surface 2 — call AskUserQuestion.** A short selector — do not re-embed the plan in the question body:

- question: `The plan above is ready for review. Approve to proceed, or Reject to abort — reply with feedback to revise.`
- header: `Plan`
- options: **Approve** — proceed to Phase 3 (Test Writing — TDD/RED) · **Reject** — abort, no files written

**Response handling**:

- **Approve** → add `- plan approved: .mz/task/<task_name>/plan.md` under `## Decisions` in `state.md`, remove the `awaiting approval` entry, set `Phase: plan_approved`, and proceed to Phase 3.
- **Reject** → update state to `aborted_by_user` and stop. Do not proceed.
- **Any other reply (feedback)** → spawn `pipeline-planner` with feedback and overwrite `plan.md`. If acceptance, scope, or verification changed, run Phase 2.2 on the new plan before returning to Surface 1. Re-read and emit the full current plan. Continue only after approval of that plan.
- **Unattended** (`unattended: true` in `state.md`) → `<PLUGIN_ROOT>/shared/approval-gate.md`, "Unattended mode": emit Surface 1, skip Surface 2, continue as on Approve, and log the gate in chat, under `## Auto-approvals`, in the journal and in the final report.
- **Worker** (`unattended: worker` in `state.md`) → `<PLUGIN_ROOT>/shared/worker-mode.md`, "Gates": emit Surface 1, skip Surface 2, continue as on Approve, and log the gate as `auto-approved (worker)`.
- **No answer** → set `Status: blocked`, keep `awaiting approval: plan gate`, stop. A missing answer is never approval.

### Phase 3: Test Writing (RED)

Before changing production code, prepare any planned benchmark harness and capture the baseline where comparable. Use the plan's workload and record the command, setup, and result in `<PROJECT_ROOT>/.mz/task/<task_name>/benchmarks.md`. Record a concrete reason when a baseline is unavailable.

Create tests **before any implementation** with `pipeline-test-writer` (model: opus). Tests assert the correct behavior the plan requires; since no production code exists yet, they will fail. See `phases/testing.md` → Phase 3.

### Phase 4: Test Review

Spawn TWO review agents in parallel (model: sonnet, since this pass reads only test code and Phase 7 reviews production code on opus): the unified `pipeline-test-reviewer` (covers gaps + quality in one pass) and `pipeline-code-reviewer` (test-code craftsmanship). The reviewers verify the tests cover every work unit from the plan and that they would catch real regressions. See `phases/testing.md` → Phase 4. Set `Phase: test_review_passed`.

### Phase 5: Verify RED

Run the new tests on the unfixed baseline and confirm they fail for the expected behavior or an explicitly planned missing production symbol. Review repaired tests again before rerunning RED. See `phases/testing.md` → Phase 5. Set `Phase: red_verified`.

### Phase 6: Implementation (GREEN)

Parse work units into execution waves and dispatch parallel `pipeline-coder` agents (model: opus). Each coder is told the relevant failing tests and instructed to make them pass **without modifying any test file**. After each wave, update state with `current_wave: N`, per-coder STATUS, and cumulative files modified — required for safe resumption if context compacts. See `phases/implementation_and_review.md` → Phase 6. Set `Phase: implementation_complete`.

### Phase 7: Code Review

Review with `pipeline-code-reviewer` (model: opus), with question review on the first pass (`<PLUGIN_ROOT>/shared/question_review.md`), iterate fixes up to 3 times. See `phases/implementation_and_review.md` → Phase 7. Set `Phase: code_review_passed`.

### Phase 8: Lint, Format, and Verify GREEN

Run configured lint, format and type checks, then verify GREEN against the same behavioral tests and the full suite. Use the state that will go to final review. See `phases/implementation_and_review.md` → Phase 8. Set `Phase: tests_passing`.

### Phase 9: Final Code Review

Final pass: `pipeline-code-reviewer`, plus the architecture lens (`<PLUGIN_ROOT>/skills/build/references/architecture-pass.md`). See `phases/finalization.md` → Phase 9. Set `Phase: final_review_passed`.

### Phase 10: Refactor (Optimization)

Clean up dead code, debug artifacts, unused imports — the refactor leg of red-green-refactor. Tests must remain green; no behavior change. Re-verify then review. See `phases/finalization.md` → Phase 10. Set `Phase: optimized`.

### Phase 11: Completeness Check

Final gate: `pipeline-completeness-checker` (model: sonnet) decides if the task is done. See `phases/finalization.md` → Phase 11. Max 2 iterations.

## Common Rationalizations

| Rationalization                                 | Rebuttal                                                                                                    |
| ----------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| "plan is fine without review"                   | "plan review catches integration gaps that become 3 review cycles downstream"                               |
| "tests can wait until after first ship"         | "missing tests on Day 1 become 'why is this flaky?' in Week 2"                                              |
| "one big commit is easier"                      | "atomic commits are the only way to bisect a regression cheaply"                                            |
| "I'll write code first, tests are easier after" | "tests written after the code mirror the implementation; tests written first describe the behavior"         |
| "skip the RED check, of course they fail"       | "tests that pass against missing code are silently broken — Phase 5 catches mock-only or import-only tests" |

## Red Flags

- You dispatched coders without user approval of the plan.
- Plan review was skipped or truncated to save time.
- A coder agent was dispatched before tests were written and verified RED.
- A coder modified or deleted a test to make it pass.
- Phase 5 was skipped on the assumption that tests "must" fail without implementation.

## Verification

Output the final state block with the task directory, phase status, review iteration counts, question-review telemetry (`questions: N, sound: N, unclear: N, not_optimal: N, question_review: <outcome>`), changed files, and test status. Include the observed Definition of Done outcomes and benchmark evidence or the reason a benchmark was inapplicable or unavailable. If any required outcome is still unverified, report the specific blocker.

In worker mode, end as `<PLUGIN_ROOT>/shared/worker-mode.md`, "Final message", describes, with the `STATUS:` line last.

## Error Handling

**Exception.** If the first production review reaches Block (7.1), drain pending work and stop. Do not retry, resume agents or launch new work for that attempt.

An agent returns nothing usable → `<PLUGIN_ROOT>/shared/retry-policy.md`: re-dispatch once with a clarified prompt, and don't retry API errors or usage limits. No test framework → ask how to proceed. No linter → note in summary, don't block. Always save state before spawning agents.

## State Management

After each phase and before a handoff or context reset, update `state.md` with current phase, iteration counts, changed paths or revision, outstanding acceptance criteria, last observed check result and next check. On resume, inspect the current diff and rerun checks or reviews invalidated by changes to their inputs.

Maintain the progress ledger on every phase transition: set `phase_complete: false` on entering a phase and `true` only once its artifacts are written and its gates pass; refresh `what_remains` (outstanding work as plain strings) — it must be `[]` when `Status: complete`. Stamp `last_verified` whenever a lint/test/review gate passes clean. Reading a `schema_version: 1` or unversioned `state.md` upgrades it in place: add the ledger keys, set `schema_version: 2`, and log the upgrade. Under a heading that reads exactly `## Lessons`, add one line whenever a review finding is accepted and fixed, a step fails, gate feedback corrects a mistake, or an approved approach is reversed, in the form `- (review|failure|correction|change) WHEN <situation> → <what to do> — WHY <cause>`, concrete and under about 40 words; mz-memory harvests lessons whatever the `Status`.
