# Phases 3-4: Regression Test and Fix

## Phase 3: Regression Test (TDD)

**Goal**: Write a single test that captures the bug — it must FAIL against the current (buggy) code. The fix in Phase 4 will make it pass.

Before changing the code, run any benchmark planned in `diagnosis.md`. Reuse the project harness or write a focused benchmark when feasible. Record the command, workload, environment and baseline results in `state.md`. Explain an unavailable baseline, including when the broken behavior makes comparison invalid.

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
   - Asserts observable business behavior using expected outcomes from the diagnosis. Include relevant edge cases or user scenarios that expose the bug, using parameters when appropriate. Keep the assertion independent of the production logic.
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

Choose the documented regression command, expanding the scoped template with the test's selection when supported. Otherwise use the documented command and inspect the named outcome. Dispatch a `pipeline-test-runner` agent (model: **haiku**):

```
Run the new regression test to verify it fails against the current (buggy) code.
test_command: <exact resolved regression command>
worktree: <PROJECT_ROOT>
expected_outcome: <observed failure matching the reported symptom from reproduction.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/regression_run_initial.md
```

Read `<PROJECT_ROOT>/.mz/task/<task_name>/regression_run_initial.md` and check each test result:

| Result                             | Action                                                                                                                                                                           |
| ---------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Fails for the reported symptom** | Save the actual failure in `regression_test.md`, then proceed to Phase 4.                                                                                                        |
| **Passes (unexpected)**            | Bug may already be fixed, or test doesn't exercise the right path. Re-dispatch test writer with feedback.                                                                        |
| **Error or inconclusive**          | Report setup, collection, unavailable baseline or intermittent behavior separately. Repair a broken test within scope or resolve the blocker before accepting baseline evidence. |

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
- **Baseline**: <starting revision or local state, exact command, fixture and runtime inputs>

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
1. Read the applicable repository rules and diagnosed files. For cross-boundary changes, trace the normal entry point through affected callers and check the behavior they rely on.
2. Apply the MINIMAL fix — fewest lines changed to resolve the root cause.
3. Avoid refactoring surrounding code, adding features, or fixing other bugs. Aim for source files under 300 lines and use natural responsibility boundaries when the fix needs a split.
4. Preserve the regression test, fixtures and check configuration. Report any necessary verification change for approval and prove the intended behavior independently.
5. Surface any new dependency, upgrade or external compatibility decision before editing unless expressly approved in the diagnosis.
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
Repeat the recorded baseline command and fixture/runtime inputs on the candidate. Confirm the regression test itself is unchanged.
test_command: <exact resolved command from regression_run_initial.md>
worktree: <PROJECT_ROOT>
expected_outcome: <passing observed behavior from regression_test.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/regression_run_after_fix.md
```

Read `regression_run_after_fix.md`:

- **All pass**: good. Run the affected tests.
- **Any fail**: fix didn't work. Iterate (4.4).

Dispatch a second `pipeline-test-runner` for the affected tests: the existing test files that cover the files the fix changed and their callers. The full suite runs once per verification pass, in 5.1 after lint, not after every fix attempt. When no other test covers the change, or the test command can't be scoped, skip this dispatch, record why in `state.md` and treat it as `DONE`.

```
Run the tests affected by the fix to check for regressions.
test_command: <test_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md, narrowed to the affected test files in the runner's own syntax>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/affected_tests_after_fix.md
```

Read `affected_tests_after_fix.md`:

- **STATUS: DONE**: no regressions in the affected tests. Set the phase in state to `fixed`, read `phases/final_verification.md`, and proceed to Phase 5.
- **STATUS: DONE_WITH_CONCERNS**: compare with baseline evidence. Iterate (4.4) for introduced failures. Preserve and report failures verified to predate the task.

### 4.4 Fix iteration loop

Read `fix_iteration` from `Fix iterations` in `state.md` before starting or resuming the loop. Max iterations: `MAX_FIX_ITERATIONS = 3`.

After two unsuccessful fixes, re-read the affected path and baseline evidence and explain the incorrect assumption before another in-scope approach.

On each iteration:

1. Increment and save `fix_iteration` at the START of the iteration (before dispatching the coder).
1. Read the failure evidence and compare it to the diagnosis.
1. If regression test still fails: the fix is insufficient. Re-dispatch coder with the 4.2 prompt, the failure output and previous attempt context.
1. If regression test passes but other tests regress: the fix is too broad. Re-dispatch coder with regression details and instruction to narrow the change.
1. If a final verification criterion failed, re-dispatch the coder with the reproduction steps and observed failure from Phase 5.
1. After the coder dispatch, check the coder's STATUS:
   - If `BLOCKED`: break the loop immediately. Do not run verification. Escalate via AskUserQuestion with the blocker message, the number of iterations consumed (`fix_iteration`), and the still-failing test output.
   - Only proceed to verification when STATUS is `DONE` or `DONE_WITH_CONCERNS`.
1. Re-run verification (4.3).

If `fix_iteration >= MAX_FIX_ITERATIONS` and still failing, first consult the advisor with a `guidance` request (the diagnosis, the attempts and the still-failing output, per `<PLUGIN_ROOT>/shared/advisor.md`) and put its recommendation first in the options. Then escalate via AskUserQuestion:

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
