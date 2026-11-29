# Phases 3-6: Regression Test, Fix, Verify, and Report

## Phase 3: Regression Test (TDD)

**Goal**: Write a single test that captures the bug — it must FAIL against the current (buggy) code. The fix in Phase 4 will make it pass.

### 3.1 Dispatch test writer

Dispatch a `pipeline-test-writer` agent (model: **opus**):

```
Write a regression test for a confirmed bug. The test must FAIL against the current code.

## Bug
Read <PROJECT_ROOT>/.mz/task/<task_name>/diagnosis.md for root cause and proposed fix.
Read <PROJECT_ROOT>/.mz/task/<task_name>/reproduction.md for how the bug manifests.

## Instructions
1. Read existing tests to understand the project's test conventions (file naming, framework, fixtures, helpers, assertion style).
2. Write ONE focused test that:
   - Exercises the exact code path where the bug occurs
   - Asserts the CORRECT behavior (which doesn't exist yet — so the test will fail)
   - Has a clear name: `test_<bug_description>_regression` or equivalent for the project's naming convention
   - Includes a docstring: "Regression test: <one-line bug description>"
3. Place the test in the appropriate test file following project conventions. If no existing test file covers this module, create one following the project's test directory structure.
4. The test must be self-contained — no manual setup required beyond normal test fixtures.
5. Do not fix the bug. Only write the test.
6. Do not modify any non-test files.

## Scope constraint
<scope file list if scope parameter was set, otherwise "all project files eligible">

## Report
- Test file path and test name
- What the test asserts (expected correct behavior)
- Why it will fail against current code
- Any test fixtures or helpers you created
```

### 3.2 Verify test fails

Dispatch a `pipeline-test-runner` agent (model: **haiku**):

```
Run the new regression test to verify it fails against the current (buggy) code.
test_command: <test_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md>
specific_files: <regression test file from 3.1>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/regression_run_initial.md
```

Read `<PROJECT_ROOT>/.mz/task/<task_name>/regression_run_initial.md` and check each test result:

| Result                        | Action                                                                                                    |
| ----------------------------- | --------------------------------------------------------------------------------------------------------- |
| **Fails (expected)**          | The test correctly captures the bug. Save to `regression_test.md`, proceed to Phase 4.                    |
| **Passes (unexpected)**       | Bug may already be fixed, or test doesn't exercise the right path. Re-dispatch test writer with feedback. |
| **Error (import/syntax/etc)** | Test is broken. Re-dispatch test writer with the error output from the artifact.                          |

**Retry limit**: 2 re-dispatches. When this step fails or hits its retry cap, add a `- (failure) WHEN <situation> → <what to do> — WHY <cause>` line under `## Lessons` in `state.md`. If the test still doesn't fail correctly after 2 retries, escalate via AskUserQuestion:

```
The regression test could not be made to fail against the current code after <N> attempts.

Test: <test file:name>
Expected: test should FAIL (asserting correct behavior that doesn't exist)
Actual: <passes / errors>

This might mean:
1. The bug isn't reproducible via this test path
2. The bug was already fixed
3. The test doesn't exercise the right code path

How should I proceed?
```

### 3.3 Save regression test info

Write `<PROJECT_ROOT>/.mz/task/<task_name>/regression_test.md`:

```markdown
# Regression Test

## Test
- **File**: <path>
- **Name**: <test function name>
- **Asserts**: <what correct behavior it checks>

## Current Result
- **Status**: FAILS (as expected)
- **Output**: <failure output summary>

## Notes
<any test fixtures or helpers created>
```

Update state phase to `test_written`.

______________________________________________________________________

## Phase 4: Fix

**Goal**: Apply the minimal fix to make the regression test pass without breaking anything else.

### 4.1 Dispatch coder

Regardless of fix complexity, dispatch a `pipeline-coder` agent with the diagnosis context and a minimal-fix constraint. Do not apply fixes directly in the orchestrator — orchestrators only route, they never write code.

**Minimalism gate.** Before composing the dispatch, apply the minimalism ladder to the fix design: the smallest fix deletes code or leans on a standard-library / native / already-installed primitive rather than adding a new one, and never introduces a speculative abstraction the single bug doesn't require. Bug fixes that need validation, error handling, or a security guard are code health — keep them. See `<PLUGIN_ROOT>/shared/minimalism.md`.

### 4.2 Apply fix

Dispatch a `pipeline-coder` agent (model: **opus**):

```
Fix a diagnosed bug. A regression test already exists and must pass after your fix.

## Diagnosis
Read <PROJECT_ROOT>/.mz/task/<task_name>/diagnosis.md for root cause and proposed fix.
Read <PROJECT_ROOT>/.mz/task/<task_name>/regression_test.md for the test that must pass.

## Scope constraint
<scope file list if set, otherwise "all project files eligible">

## Instructions
1. Read the diagnosed root cause file(s) before making changes.
2. Apply the MINIMAL fix — fewest lines changed to resolve the root cause.
3. Do not refactor surrounding code, add features, or fix other bugs.
4. Do not modify the regression test.
5. Do not add new dependencies unless the diagnosis explicitly requires it.
6. The regression test must PASS after your fix.
7. Record your non-obvious choices in <PROJECT_ROOT>/.mz/task/<task_name>/decisions.md, as your Record Decisions step describes.

## Report
- Files modified with description of changes
- Why this fix addresses the root cause
- Any concerns about the change
```

### 4.3 Verify fix

Dispatch a `pipeline-test-runner` agent (model: **haiku**) to run the regression test:

```
Run the regression test to verify the fix.
test_command: <test_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md>
specific_files: <regression test file from regression_test.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/regression_run_after_fix.md
```

Read `regression_run_after_fix.md`:

- **All pass**: good. Run the full suite.
- **Any fail**: fix didn't work. Iterate (4.4).

Dispatch a second `pipeline-test-runner` for the full suite:

```
Run the full test suite to check for regressions.
test_command: <test_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/full_suite_after_fix.md
```

Read `full_suite_after_fix.md`:

- **STATUS: DONE**: no regressions. Proceed to Phase 5.
- **STATUS: DONE_WITH_CONCERNS**: fix introduced new failures. Iterate (4.4).

### 4.4 Fix iteration loop

Initialize `fix_iteration = 0` BEFORE the loop begins. Max iterations: `MAX_FIX_ITERATIONS = 3`.

On each iteration:

1. Increment `fix_iteration` at the START of the iteration (before dispatching the coder).
1. Analyze what went wrong: read failing test output, compare to diagnosis.
1. If regression test still fails: the fix is insufficient. Re-dispatch coder with the 4.2 prompt, the failure output and previous attempt context.
1. If regression test passes but other tests regress: the fix is too broad. Re-dispatch coder with regression details and instruction to narrow the change.
1. After the coder dispatch, check the coder's STATUS:
   - If `BLOCKED`: break the loop immediately. Do not run verification. Escalate via AskUserQuestion with the blocker message, the number of iterations consumed (`fix_iteration`), and the still-failing test output.
   - Only proceed to verification when STATUS is `DONE` or `DONE_WITH_CONCERNS`.
1. Re-run verification (4.3).

If `fix_iteration >= MAX_FIX_ITERATIONS` and still failing, escalate via AskUserQuestion:

```
The fix could not be stabilized after <N> iterations.

## Regression test
<status — passing or failing>

## Remaining failures
<test output>

## Attempts made
<summary of each iteration's approach>

Options:
1. Revert all fix changes and investigate manually
2. Accept partial fix (regression test passes but some tests regress)
3. Try a fundamentally different fix approach
```

Update state: increment `Fix iterations`, update phase to `fixed`.

______________________________________________________________________

## Phase 5: Verify & Review

**Goal**: Full verification pass, then independent code review of the fix and test.

### 5.1 Full verification

Emit the pre-dispatch manifest before launching, and pass each role label as the agent's `description`:

```
Dispatching final verification — 2 agents in parallel
Purpose: confirm tests and lint pass after the fix
- pipeline-test-runner — full test suite
- pipeline-lint-runner — lint and format checks
```

Dispatch `pipeline-test-runner` and `pipeline-lint-runner` in parallel (single message, two agent calls):

```
Run the full test suite for final verification.
test_command: <test_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/final_test_results.md
```

```
Run linters for final verification.
lint_command: <lint_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md, or "none detected">
format_command: <format_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md, or "none detected">
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/final_lint_results.md
```

When both agents have reported, emit the post-wave rollup:

```
Wave complete (final verification) — <returned>/<dispatched> agents returned
- pipeline-test-runner: <STATUS> — <summary, ≤8 words>
- pipeline-lint-runner: <STATUS> — <summary, ≤8 words>
```

An agent that returns no `STATUS:` line is listed as `NO RETURN BLOCK` and counted as not-returned.

Read both artifacts. All must pass (or match pre-existing failure state). If anything new fails, return to Phase 4 for another fix iteration.

### 5.2 Code review

Read `<PLUGIN_ROOT>/shared/review-isolation.md` before each isolated reviewer dispatch. Qualify the runtime and allowed evidence, and use a new instance, never a fork or resume. The code reviewer may receive diagnosis, reproduction and regression-test artifacts explicitly; the questioner keeps the narrower diff/bug-report boundary. Finish all independent reviews before reporting isolation failures; unavailable isolation or a missing mandatory reviewer blocks advancement without `VERDICT: PASS`, regardless of finding severity. Preserve valid findings and write the incomplete checks to state.

The reviewer goes out together with one question-review agent (5.2.5): the questioner on the first review pass, the answerer on a later pass that has open questions. Emit the pre-dispatch manifest before the pair, and pass each role label as the agent's `description`. With no open questions on a later pass, the reviewer goes alone and needs neither manifest nor rollup.

```
Dispatching code review — 2 agents in parallel
Purpose: review the fix and question its design choices
- pipeline-code-reviewer — review of fix and regression test
- pipeline-design-questioner — design questions on the diff
```

On a later pass, the second line of the manifest reads `- pipeline-design-answerer — re-answer open design questions`, and the rollup names the answerer too.

Dispatch a `pipeline-code-reviewer` agent (model: **opus**):

```
Review a bug fix and its regression test.

## Context
Read <PROJECT_ROOT>/.mz/task/<task_name>/diagnosis.md for the root cause.
Read <PROJECT_ROOT>/.mz/task/<task_name>/regression_test.md for the test.
Read <PROJECT_ROOT>/.mz/task/<task_name>/reproduction.md for the bug reproduction.

Run `git diff HEAD` to see all changes made.

## Review Criteria
1. **Root cause alignment**: Does the fix actually address the diagnosed root cause, not just the symptom?
2. **Minimality**: Is this the smallest change that fixes the bug? Flag any unnecessary modifications.
3. **Regression test quality**: Does the test genuinely capture the bug? Would it catch a reintroduction?
4. **Convention compliance**: Do the fix and test follow project coding conventions?
5. **Side effects**: Could this fix change behavior in unintended ways?
6. **Similar patterns**: Are there other locations with the same bug pattern? (Report but don't require fixing.)

## Verdict
PASS — fix is correct, minimal, and well-tested.
FAIL — with specific issues that must be addressed.
```

When both agents of the pair have reported, failed or been stopped, emit the post-wave rollup:

```
Wave complete (code review) — <returned>/<dispatched> agents returned
- pipeline-code-reviewer: <VERDICT> — <summary, ≤8 words>
- pipeline-design-questioner: <STATUS> — <questions asked, ≤8 words>
```

An agent that returns no `STATUS:` line is listed as `NO RETURN BLOCK` and counted as not-returned.

### 5.2.5 Question review

Read `<PLUGIN_ROOT>/shared/question_review.md` and build every prompt from its Step Q, A and G blocks; its dispatch invariants bind here. `<qr_dir>` is `<PROJECT_ROOT>/.mz/task/<task_name>/question_review/` (create it with `mkdir -p`), and the task dir is `<PROJECT_ROOT>/.mz/task/<task_name>`. A review pass `<n>` is `Review retries + 1`.

- **First pass.** Step Q runs in the 5.2 pair. Its diff is `git diff HEAD` plus `git diff --no-index /dev/null <file>` for each new file the fix or the regression test added, and its task or plan text is the bug report (still in its `<untrusted-content>` wrapper) and the contents of `diagnosis.md`. Give it nothing else from the task directory: no `decisions.md`, coder reports or review output. After the pair returns, dispatch `pipeline-design-answerer` (Step A; both question-review agents are registered by mz-base, so a prefix is `mz-base:`), with `decisions.md` as its source, then dispatch `pipeline-design-questioner` in grade mode (Step G).
- **Later passes.** Re-grade as the shared file's "Re-grading in review loops" describes: the answerer, given only the IDs in `qr_open`, runs in the 5.2 pair and writes `answers_r<n>.md`, then the grader writes `grades_r<n>.md`.
- **Outcome.** A failed step follows the shared file's "Partial completion". Record in `state.md`, beside `Review retries`, `question_review: <outcome>`, its telemetry line (`questions: N, sound: N, unclear: N, not_optimal: N`) and `qr_open: [<IDs whose latest grade is not sound>]`.

**Merge** the latest grade of each question into the review, applying the shared file's "Severity rule". A `not optimal` finding that names a better alternative, the cost of the current choice and a `file:line` is a must-fix issue, and turns the verdict to FAIL like any issue the reviewer raises. Every other `not optimal` finding, and every `unclear` one, is optional: it goes into the report like the reviewer's similar patterns and fails nothing. A finding that matches a reviewer issue (same `file:line`, an overlapping range, or the same behavior in the same file) is listed once, as the reviewer's issue, with `corroborated_by: question_review`. Save the review, with the merged findings tagged `Q<n>` under `## Question Review`, to `<PROJECT_ROOT>/.mz/task/<task_name>/code_review_<n>.md`.

### 5.3 Handle review verdict

Apply the PASS row only after every mandatory isolated review completed with verified isolation. Otherwise retain the report, set the task blocked and do not advance.

| Verdict  | Action                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **PASS** | Proceed to Phase 6.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| **FAIL** | Dispatch `pipeline-coder` (opus) with the merged review from `code_review_<n>.md`, the decisions file path, and the instruction to change the code or append a `Defended (question review Q<n>): <reason>` line to `decisions.md` for each question-review finding, optional ones included. Re-verify (5.1). Re-review. When a finding accepted and fixed here points to a mistake a later run should avoid, add a `- (review) WHEN <situation> → <what to do> — WHY <cause>` line under `## Lessons` in `state.md`. |

**Retry limit**: `MAX_REVIEW_RETRIES = 2`. If the review still fails after 2 retries, escalate via AskUserQuestion with the reviewer's feedback and ask the user how to proceed.

Update state phase to `reviewed`.

______________________________________________________________________

## Sub-agent status handling

Follow `<PLUGIN_ROOT>/shared/agent-status-protocol.md` for the standard 4-status protocol (DONE / DONE_WITH_CONCERNS / NEEDS_CONTEXT / BLOCKED). Skill-specific overrides are noted inline above where applicable.

______________________________________________________________________

## Phase 6: Report

**Goal**: Write a comprehensive debug report summarizing the investigation and fix.

### 6.1 Generate report

Write to `<PROJECT_ROOT>/.mz/reports/<YYYY_MM_DD>_debug_<bug_summary>.md`.

If a file with that name exists, append `_v2`, `_v3`, etc.

```markdown
# Debug Report: <bug summary>

**Date**: <YYYY-MM-DD>
**Status**: fixed

## Bug Report
<original bug description / issue content>

## Reproduction
- **Method**: <test name / command / static analysis>
- **Result**: <reproduced / static confirmation>
- **Output**: <key failure output>

## Root Cause
<file:line — what was wrong and why>

## External Context
<domain research findings — omit section if no external deps were involved>

## Regression Test
- **File**: <path>
- **Test**: <test function name>
- **Asserts**: <what correct behavior it verifies>

## Fix
- **Files modified**: <list with brief description of each change>
- **Approach**: <what was changed and why>
- **Risk**: <low / medium / high>

## Verification
- **Tests**: <pass count / total — any pre-existing failures noted>
- **Lint**: <clean / warnings count>
- **Type check**: <clean / errors count, if applicable>

## Similar Patterns
<other locations with the same bug pattern, noted by reviewer — not fixed>

## Design Questions
<the section `<PLUGIN_ROOT>/shared/question_review.md` describes under "Report section", from 5.2.5>

## Pipeline Stats
- **Fix iterations**: <N>
- **Review retries**: <N>
- **Question review**: <questions: N, sound: N, unclear: N, not_optimal: N, question_review: <outcome>>
- **Domain research**: <yes — topic / no>
```

### 6.2 Present to user

Summarize the report to the user directly (not via AskUserQuestion). Include:

- Root cause in one sentence
- What was fixed (files and approach)
- Regression test location
- Similar patterns found (if any) as follow-up suggestions
- Link to the full report file

Set `Status: complete`, `phase_complete: true`, `what_remains: []`.
