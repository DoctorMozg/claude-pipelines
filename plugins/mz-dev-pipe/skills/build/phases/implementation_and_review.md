# Phases 6-8: Implementation (GREEN), Code Review, and Verify GREEN

Coders work against reviewed tests and their verified baseline outcomes. Finish this phase with configured lint, format and type checks and the full test suite on the same working state.

## Contents

- [Phase 6: Implementation (GREEN)](#phase-6-implementation-green)
  - 6.1 Parse work units
  - 6.2 Execute waves
  - 6.3 Collect results
- [Phase 7: Code Review](#phase-7-code-review)
  - 7.1 Review code
  - 7.1.5 Question review
  - 7.2 Handle verdict
- [Phase 8: Lint, Format, and Verify GREEN](#phase-8-lint-format-and-verify-green)
  - 8.1 Detect project tooling
  - 8.2 Run linters and formatters
  - 8.3 Run the full test suite
  - 8.4 Re-run linters after fixes

______________________________________________________________________

## Phase 6: Implementation (GREEN)

**Goal**: Make the Phase 3 tests pass without modifying any test file. Implement the plan using parallel coders where possible.

**Precondition**: Phase 5 must have completed with `red_verified`. Do not enter Phase 6 if any tests unexpectedly passed in Phase 5 — that means the test suite has gaps that no amount of implementation can close.

### 6.1 Parse work units

From the approved plan, extract all work units. Group them into execution waves:

- **Wave 1**: All units marked PARALLEL with no dependencies
- **Wave 2**: Units that depend on Wave 1 outputs
- **Wave N**: Continue until all units scheduled

For each work unit, identify the failing tests written in Phase 3 that target that unit (read `<PROJECT_ROOT>/.mz/task/<task_name>/tests.md` for the work-unit-to-test mapping).

### 6.2 Execute waves

For each wave, spawn **one agent per work unit** in parallel.

Use `pipeline-coder` agent type for all work units. Model: **opus** for all coders.

Before dispatching a wave, run `python3 <PLUGIN_ROOT>/scripts/plan_slice.py <PROJECT_ROOT>/.mz/task/<task_name>/plan.md <unit ID>` once for each unit in it, with the unit ID as its plan heading writes it (`WU-3`). Its stdout, verbatim and untrimmed, is that unit's plan slice. When it exits nonzero, the plan slice is the line `Read the full plan at <PROJECT_ROOT>/.mz/task/<task_name>/plan.md for context; your work unit is <unit ID and name>.` instead, and add the line `- plan slice fallback <unit ID>: <first stderr line>` under `## Notes` in state.md.

Before each wave with two or more work units, emit the pre-dispatch manifest with one line per coder, and pass each role label as the agent's `description`. A wave with a single work unit is a single dispatch and needs neither manifest nor rollup.

```
Dispatching implementation wave <W> — <N> agents in parallel
Purpose: make the failing tests of the wave <W> work units pass
- pipeline-coder — <work unit, ≤6 words>
- pipeline-coder — <work unit, ≤6 words>
```

Each coder agent prompt:

```
You are implementing one work unit of a larger task. Tests for this work unit ALREADY EXIST and are currently failing — your job is to make them pass.

## Overall Task
<task description>

## Your Plan Slice
<plan slice for this unit, from 6.2>

This slice is your plan. If it leaves a question that the code and tests can't answer, read <PROJECT_ROOT>/.mz/task/<task_name>/plan.md.

## Your Failing Tests (the GREEN target)
<list of test files and test names that target this work unit, copied from <PROJECT_ROOT>/.mz/task/<task_name>/tests.md>

Read <PROJECT_ROOT>/.mz/task/<task_name>/red_run.md for the current failure output of these tests — that is the contract you must satisfy.

## TDD Mode — Read carefully
1. The failing tests describe the exact behavior your implementation must deliver. Make them pass.
2. **Do not modify any test file or fixture.** In an approved shared source file, edit production code only and preserve test regions verbatim; do not redefine, shadow or move test-region names or markers. If a test seems wrong, leave it intact and return STATUS: NEEDS_CONTEXT with the specific concern.
3. **Do not delete tests** to make them pass.
4. **Do not weaken assertions** by stubbing the function under test to return whatever the test expects without doing the real work — implement the actual behavior.
5. Write only the production code needed to satisfy the listed tests plus any plan requirements not yet covered by a test. Do not add features beyond the plan.
6. If a test in your list passes for the wrong reason (e.g. you discover the assertion would pass with an empty function), flag it in your report — the test reviewer in the next pipeline run will need to know.

## Instructions
1. Read all files you need to modify BEFORE making changes.
2. Implement exactly what the plan specifies for this work unit.
3. Follow applicable project instructions and language conventions. Keep source files focused and aim for under 300 lines where responsibilities split cleanly. Keep changes within owned paths. If an unapproved dependency upgrade or external compatibility change is needed, report it before editing.
4. Add appropriate logging at decision points.
5. Do not write new tests — that phase is complete.
6. Do not run linters — that's a separate phase.
7. After implementation, list all files you created or modified and which tests you confirmed pass locally (if you ran any).
8. Record your non-obvious choices in <PROJECT_ROOT>/.mz/task/<task_name>/decisions.md, as your Record Decisions step describes.

Be precise. Don't add features not in the plan. Don't refactor unrelated code.
```

When every coder of the wave has reported, failed or been stopped, emit the post-wave rollup before updating state:

```
Wave complete (implementation wave <W>) — <returned>/<dispatched> agents returned
- pipeline-coder: <STATUS> — <work unit and outcome, ≤8 words>
```

A coder that returns no valid final `STATUS:` line is listed as `NO RETURN BLOCK` and counted as not returned.

**After each wave completes (all coders in the wave return), update `<PROJECT_ROOT>/.mz/task/<task_name>/state.md` with:**

- `current_wave: N`
- Per-coder results: STATUS (`DONE` / `DONE_WITH_CONCERNS` / `BLOCKED` / `NEEDS_CONTEXT`) for each work unit
- Cumulative list of files modified (from `implementation.md` or each coder's artifact)

This state update is mandatory — it enables safe resumption if context is compacted between waves.

After each wave, independently run the affected RED targets with pending mechanical checks. At their first GREEN, run the deferred checks using the Phase 4 scoped runner before accepting the wave's GREEN evidence. Use check-only commands on shared production/test files. Compare the exact reviewed test regions separately from approved production edits. For test diagnostics, use the Phase 4 writer-only repair loop and renew affected review and RED evidence on the original production baseline in an isolated copy, then recheck GREEN on the candidate. Keep existing review and RED limits. Record outcomes and log paths before proceeding to production review.

### 6.3 Collect results

After all waves complete, collect the list of all files modified/created across all coders.
Save implementation summary to `<PROJECT_ROOT>/.mz/task/<task_name>/implementation.md`.
Update state file phase to `implementation_complete`.

**Verification integrity**: compare test and fixture bytes and runner configuration with the Phase 5 snapshot. Check the task diff for unauthorized changes to assertions, test selection, skips, lint suppressions, and CI conditions. An unavoidable change requires explicit approval, an independent behavior check, and redoing affected test review and baseline checks before proceeding. Compare against the starting tree so unrelated user edits stay out of the task diff.

______________________________________________________________________

## Phase 7: Code Review

**Goal**: Catch bugs, architecture issues, and missed requirements.

Set `code_review_iteration = 0`.

**Loop start:**

### 7.1 Review code

Read `<PLUGIN_ROOT>/shared/review-isolation.md` before each isolated review dispatch, including question ask/answer/grade steps. Qualify each role separately and pass only its listed inputs; the code reviewer may read the explicit plan, implementation file list and tests, while the questioner keeps its stricter evidence boundary. Use new instances, never forks or resumes. Finish independent reviews before reporting unavailable isolation. A missing required review blocks advancement without `VERDICT: PASS`, even when no code finding was raised.

**First pass only.** Before dispatch, take a Snapshot of HEAD, the exact diff from 7.1.5 including new files, reviewed source and test paths and contents, `plan.md`, task description, `tests.md`, `implementation.md` and any `decisions.md`. Exclude `state.md` and review outputs. Set aside prior outputs so only fresh files count.

Launch code review (C) and questioning (Q) in one foreground message. Use Independent only if the host provides individual completion signals and permits dispatch while the other agent runs. On blocking or unknown hosts, defer A until Pair (both returned). Run each action once as soon as its requirements hold.

| Action  | Requires                            |
| ------- | ----------------------------------- |
| C and Q | Snapshot                            |
| A       | Questions and (Independent or Pair) |
| G       | A                                   |
| Zero    | No questions                        |
| Join    | C and (G or Zero)                   |
| Block   | Failure or Drift                    |

At each step require successful terminal status (`DONE` or `DONE_WITH_CONCERNS`), verified isolation and complete outputs for this attempt. C requires a structured report and verdict. Missing or invalid C evidence is Failure. A valid C FAIL waits for Join. Hold C separately until then.

Check the shared file contracts as results arrive. Match question, rubric, answer and grade IDs one-to-one at each step. Accept Q as Questions with a matching rubric or exactly `No questions.` without a rubric. Zero skips A and G. Recheck the Snapshot and all accepted evidence bytes before every dependent launch and Join. Any change is Drift.

Missing, malformed or stale evidence from any role is Failure. On Failure record C unavailable, Q unavailable, A unanswered or G ungraded as applicable. **Block overrides Join.** On Block, stop new launches, drain pending work, retain independent results and report the incomplete review with its rollup and telemetry. No consolidation, fixes or advancement.

The reviewer goes out together with one question-review agent (7.1.5): the questioner on the first pass (`code_review_iteration = 0`), the answerer on a later pass that has open questions. Emit the pre-dispatch manifest before the pair, and pass each role label as the agent's `description`. With no open questions on a later pass, the reviewer goes alone and needs neither manifest nor rollup.

```
Dispatching code review — 2 agents in parallel
Purpose: review the implementation and question its design choices
- pipeline-code-reviewer — review of modified production files
- pipeline-design-questioner — design questions on the diff
```

On a later pass, the second line of the manifest reads `- pipeline-design-answerer — re-answer open design questions`, and the rollup names the answerer too.

Spawn a `pipeline-code-reviewer` agent (model: **opus**) with:

```
Review the implementation of this task:
<task description>

Read the plan at <PROJECT_ROOT>/.mz/task/<task_name>/plan.md.
Read the file list at <PROJECT_ROOT>/.mz/task/<task_name>/implementation.md.
Read the test list at <PROJECT_ROOT>/.mz/task/<task_name>/tests.md (these tests existed before the implementation — the implementation was written to satisfy them).

Review each modified production file for:
1. **Correctness** — Does it match the plan? Logic bugs? Off-by-one errors?
2. **Security** — OWASP top 10, input validation, injection risks
3. **Error handling** — Are errors caught and handled properly?
4. **Code quality** — Naming, structure, DRY, SOLID principles
5. **Completeness** — Is anything from the plan missing? Is anything in the plan untested?
6. **Integration** — Will changes work together? Any conflicts between work units?
7. **Tests-as-spec** — Does the implementation deliver real behavior, or did it satisfy tests by hardcoding the expected return values? Spot-check at least 3 tests against their target functions.

Read every production file that was modified. Do not skip any. Do not review test files in this pass — the test review already happened in Phase 4.

Output a structured review:
- **VERDICT**: PASS or FAIL
- **Critical Issues** (must fix): numbered list
- **Minor Issues** (should fix): numbered list
- **Notes**: observations that don't need changes
```

Save review to `<PROJECT_ROOT>/.mz/task/<task_name>/code_review_<iteration>.md`.

When both agents of the pair have reported, failed or been stopped, emit the post-wave rollup:

```
Wave complete (code review) — <returned>/<dispatched> agents returned
- pipeline-code-reviewer: <VERDICT> — <summary, ≤8 words>
- pipeline-design-questioner: <STATUS> — <questions asked, ≤8 words>
```

An agent that returns no valid final `STATUS:` line is listed as `NO RETURN BLOCK` and counted as not returned.

### 7.1.5 Question review

Read `<PLUGIN_ROOT>/shared/question_review.md` and build every prompt from its Step Q, A and G blocks; its dispatch invariants bind here. `<qr_dir>` is `<PROJECT_ROOT>/.mz/task/<task_name>/question_review/` (create it with `mkdir -p`), and the task dir is `<PROJECT_ROOT>/.mz/task/<task_name>`.

- **First pass.** Step Q runs in the 7.1 pair. Its diff is `git diff HEAD` plus `git diff --no-index /dev/null <file>` for each new file listed in `implementation.md`, and its task or plan text is the task description and the contents of `plan.md`. Give it nothing else from the task directory: no `decisions.md`, `implementation.md`, coder reports or `code_review_*.md`. When A is ready under 7.1, dispatch `pipeline-design-answerer` (Step A; both question-review agents are registered by mz-base, so a prefix is `mz-base:`). Give A the available `decisions.md` and `implementation.md` as sources. Withhold the rubric. When G is ready, dispatch a fresh `pipeline-design-questioner` in grade mode (Step G).
- **Later passes.** Re-grade as the shared file's "Re-grading in review loops" describes: the answerer, given only the IDs in `qr_open`, runs in the 7.1 pair and writes `answers_r<n>.md`, then the grader writes `grades_r<n>.md`, where `<n>` is `code_review_iteration + 1`.
- **Outcome.** A failed step follows the shared file's "Partial completion". Record in `state.md`, beside the review iteration count, `question_review: <outcome>`, its telemetry line (`questions: N, sound: N, unclear: N, not_optimal: N`) and `qr_open: [<IDs whose latest grade is not sound>]`.

On the first pass, consolidate only after Join.

**Merge** the latest grade of each question into the review, applying the shared file's "Severity rule". A `not optimal` finding that names a better alternative, the cost of the current choice and a `file:line` is a Critical issue, and turns the verdict to FAIL like any reviewer Critical. Every other `not optimal` finding, and every `unclear` one, is a Minor issue. A finding that matches a reviewer issue (same `file:line`, an overlapping range, or the same behavior in the same file) is listed once, as the reviewer's issue, with `corroborated_by: question_review`. Append the merged findings, each tagged with its `Q<n>`, to `code_review_<iteration>.md` under `## Question Review`.

**Settled filter.** Before the verdict, read `<PLUGIN_ROOT>/shared/settled-findings.md` and drop from the merged review every code finding that `<task dir>/settled.md` already closes, unless it brings a new concrete failing case (keep it, labeled `re-raised`). A fixed finding that returns is a regression and stays. Record `settled: <n> dropped, <n> re-raised` in `state.md` beside the iteration count. Reviewers never see the ledger. Question-review findings keep their own `Defended (question review Q<n>)` lines in `decisions.md`; the ledger covers code findings.

### 7.2 Handle verdict

On the first pass, enter 7.2 only after Join. The verdict is the merged one from 7.1.5.

**If PASS and every mandatory isolated review completed with verified isolation**: proceed to Phase 8. Otherwise retain findings, record unavailable or missing checks and block advancement without a passing verdict.

**If FAIL and code_review_iteration < 3**:

- Increment `code_review_iteration`
- Group critical issues by file/work-unit
- Spawn `pipeline-coder` agents in parallel to fix issues, giving each agent the specific issues for its files. When a finding accepted and fixed here points to a mistake a later run should avoid, add a `- (review) WHEN <situation> → <what to do> — WHY <cause>` line under `## Lessons` in `state.md`.
- With two or more fix agents, emit the pre-dispatch manifest right before launching them, in the form of Phase 6.2 with the label `review fixes` and one `pipeline-coder — <file group, ≤6 words>` line per agent, and pass each role label as the agent's `description`. Once every fix agent has reported, failed or been stopped, emit the post-wave rollup in the same form as Phase 6.2, labeled `review fixes`, before checking STATUS. A single fix agent needs neither.
- Each fix agent gets: the review feedback for its files, the plan slice of the work units whose `**Files**` lists in plan.md name any of its files, made as in 6.2 but once with all their unit IDs (`plan.md WU-1 WU-3`) and given verbatim (when one of its files is in no unit's list, or the slice run exits nonzero, give `Read the full plan at <PROJECT_ROOT>/.mz/task/<task_name>/plan.md for context.` instead), the failing-test list, and the instruction to fix only the flagged issues. Restate the no-test-modification rule. It also gets the decisions file path and the question-review findings anchored in its files, Minor ones included, with the instruction to change the code or append a `Defended (question review Q<n>): <reason>` line to `decisions.md` for each. A fix agent may also answer a code finding with a defense instead of a change. You judge it. If it holds, append the entry to `<task dir>/settled.md`; if not, send the finding back for a fix.
- **After each coder dispatch, check the coder's STATUS.** If the coder returns `BLOCKED`: break the review loop immediately. Escalate via AskUserQuestion with: the coder's blocker message, the review iteration count consumed, and the current review failure details. Do not continue iterating. When this step fails or hits its retry cap, add a `- (failure) WHEN <situation> → <what to do> — WHY <cause>` line under `## Lessons` in `state.md`.
- Only proceed with the review loop on `DONE` or `DONE_WITH_CONCERNS`.
- **Go to Loop start**

**If FAIL and code_review_iteration >= 3**:

- Use AskUserQuestion to escalate with unresolved issues.

Update state file phase to `code_review_passed`.

______________________________________________________________________

## Phase 8: Lint, Format, and Verify GREEN

**Goal**: Run the project's configured checks and verify the new and pre-existing behavior on the candidate.

### 8.1 Detect project tooling

Read `<PROJECT_ROOT>/.mz/task/<task_name>/tooling.md` (written during Phase 0 setup). If the file is absent (tooling was not detected at setup), dispatch `pipeline-tooling-detector` (model: **haiku**) now as a fallback:

```
Detect project tooling and write the result to:
project_root: <PROJECT_ROOT>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md
```

If the fallback dispatch still fails (e.g., `pipeline-tooling-detector` returns `BLOCKED`), escalate via AskUserQuestion before proceeding to 8.2.

### 8.2 Run linters and formatters

When the project uses pre-commit, run its configured hooks once through `pre-commit run --files <explicit task paths>` and omit direct formatter/linter commands. For all tooling, mutating commands may only touch task-owned changes. Use the project's check-only command or an isolated checkout if a fixer could touch user edits. Run a separate configured type check after fixers unless the planned hook run already covers it.
Resolve the checkout and concrete task-owned files. Include new files and omit task-deleted or renamed-away paths. Quote each path as a separate literal argument, prefix leading-dash filenames with `./`, and pass the corresponding inventory paths to the runner.

Dispatch a `pipeline-lint-runner` agent (model: **haiku**):

```
Run linters and formatters for the project.
lint_command: <configured lint or combined pre-commit command>
format_command: <configured scoped format command, or omit if covered by pre-commit>
type_check_command: <configured type check, or omit when covered by the combined command>
worktree: <resolved checkout>
changed_files: <concrete task-owned paths>
test_evidence: <earlier test artifacts and input paths that a fixer could affect, if any>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/lint_results.md
```

Read `<PROJECT_ROOT>/.mz/task/<task_name>/lint_results.md`. On scope rejection (`NEEDS_CONTEXT`), rebuild the argv with one literal argument per valid owned path, update `changed_files` to match and redispatch once. If the retry still yields no valid result, treat the check as unverified.
Return any stale test evidence to its check owner for a rerun and renew affected review before using changed reviewed inputs.

For task-introduced failures, route a scoped fix through the existing retry policy and rerun affected checks. Distinguish an absent checker, an already-covered check, a pre-existing issue verified on the baseline, and an unavailable required check. Report pre-existing issues rather than masking them. A required check with no valid result blocks advancement.

### 8.3 Run the full test suite

Dispatch `pipeline-test-runner` (model: **haiku**) once per distinct required invocation:

```
Repeat the same focused RED invocation and inputs against the candidate and confirm that the reviewed outcomes pass. Run the full suite for regressions, reusing that execution when it proves the same cases and setup. Record commands, observed outcomes and the candidate state.
test_command: <exact resolved RED command or full test command from tooling.md>
worktree: <PROJECT_ROOT>
expected_outcome: <candidate outcomes for the focused cases, if applicable>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/<green_run.md or test_results.md>
```

Read the corresponding fresh run artifacts before accepting GREEN.

**If all required test outcomes pass**: apply 8.4 before advancing to Phase 9.

**If a run is unavailable**: preserve its diagnostic and block advancement. Use the existing error path for a missing runner.

**If a run reports failures**: count fix attempts in `state.md` up to `MAX_GREEN_ITERATIONS`.

- Extract the failed tests from the corresponding artifact. Classify each:
  - **TDD test (from `<PROJECT_ROOT>/.mz/task/<task_name>/tests.md`) failing** — implementation does not yet satisfy that test. Coder must finish the work; do not delete or weaken the test.
  - **Existing test failing** — compare with the unfixed base when needed. Fix a regression in the implementation and disclose verified pre-existing failures. Never weaken checks to obtain a pass.
- If only verified pre-existing issues remain, surface them for the project or user to resolve or accept. Keep required unresolved checks explicit.
- Increment `green_iteration`.
- After two unsuccessful fixes, re-read the affected paths and explain the failed assumption before another approach.
- Dispatch a `pipeline-coder` agent (model: **opus**) with the classified failure list and the decisions file path. Reinforce: **no test modifications**.
- **Check coder STATUS.** If `BLOCKED`: break the loop, escalate via AskUserQuestion with the blocker details and the failing test list. Do not continue iterating.
- Re-dispatch `pipeline-test-runner` to re-run.
- **Check test-runner STATUS.** If `BLOCKED` (e.g., command not found, exit 127): break the loop, escalate via AskUserQuestion. Do not retry a permanently unavailable test command.
- Repeat up to `MAX_GREEN_ITERATIONS` iterations. If still failing after `MAX_GREEN_ITERATIONS` attempts, escalate via AskUserQuestion.

### 8.4 Re-run linters after fixes

Rerun the checks from 8.2 whose inputs changed during test fixes. If a fixer then changes inputs to a test or review, rerun the affected check or review. Recheck verification integrity after any fix. Record each check's revision or working state and result in its report. Set `tests_passing` only when required evidence covers the candidate going into Phase 9.

______________________________________________________________________

## Sub-agent status handling

Follow `<PLUGIN_ROOT>/shared/agent-status-protocol.md` for the standard 4-status protocol (DONE / DONE_WITH_CONCERNS / NEEDS_CONTEXT / BLOCKED). Skill-specific overrides are noted inline above where applicable.
