# Phases 3-5: Test Writing (RED), Test Review, Verify RED

Full detail for the test-first phases of the build skill. Tests are written **before any production code exists**, reviewed for coverage and quality in parallel, then run against the empty implementation to confirm they fail (the RED bar). Implementation does not begin until RED is verified.

## Contents

- [Phase 3: Test Writing (RED)](#phase-3-test-writing-red)
- [Phase 4: Test Review](#phase-4-test-review)
  - Mechanical checks
  - 4.1 Parallel reviews (coverage + quality + code)
  - 4.2 Consolidate reviews
- [Phase 5: Verify RED](#phase-5-verify-red)
  - 5.1 Run the new tests
  - 5.2 Handle results
  - 5.3 Save RED snapshot

______________________________________________________________________

## Phase 3: Test Writing (RED)

**Goal**: Create behavior-driven tests for every work unit before production edits. Tests for new or corrected behavior must distinguish the baseline from the implementation. Checks for a contract that must be preserved can pass on both.

### 3.1 Write tests

Spawn a `pipeline-test-writer` agent (model: **opus**) with:

```
Write tests for an implementation that does not yet exist (TDD / RED phase).

## Task
<task description>

## Context
Read the plan at <PROJECT_ROOT>/.mz/task/<task_name>/plan.md (includes work units and the test strategy).
Read the research at <PROJECT_ROOT>/.mz/task/<task_name>/research.md for codebase conventions.

## TDD Mode — Read carefully
The production code described by the plan has not been written. You are in the RED phase of red-green-refactor. Your job:

1. Write tests that describe the BEHAVIOR each work unit must deliver, drawn from the plan's work units, test strategy, edge cases, and verification criteria.
2. Tests will reference functions, classes, or modules that do not exist yet. That is expected.
3. A missing production symbol is expected only when the plan explicitly introduces that symbol and the failure points to it. Keep checks for existing behavior runnable even when a planned symbol is still absent.
4. Do not write any implementation code or edit production files, except the approved, marked test region of an in-module test in a shared source file. Do not stub the production module just to make the import succeed. The coder phase will create the module.
5. Do not use mocks to fake the missing implementation into existence. A test that passes only because the production code is mocked out tests nothing.
6. Each test name must describe the behavior under test, not the function name being called.

## Instructions
1. Read existing test files to understand the project's test patterns, framework, fixtures, helpers, and naming conventions.
2. For each work unit in the plan, write tests covering:
   - Happy path
   - Boundary values and edge cases identified in the plan
   - Error handling paths
   - Integration with other work units (where applicable)
   - For changes to public contracts, persisted data or shared workflows, one adjacent case based on an independent requirement, invariant, trusted fixture or documented caller
3. Use the project's existing test infrastructure (fixtures, helpers, factories).
4. Each test must be independent and not rely on test execution order.
5. Group tests by feature / work unit in logical test classes or modules.
6. Do not modify any production code, except the approved, marked test region of an in-module test in a shared source file. Do not modify pre-existing tests unless the plan explicitly calls for it.

## Report
Map each test to its acceptance criterion and expected baseline result: a specified failure for new or corrected behavior, or a pass for behavior the plan requires preserving. Include the reason for any approved changes to existing tests, fixtures or check configuration and name the independent check that verifies the intended behavior.
```

Save test file list and behavior-coverage map to `<PROJECT_ROOT>/.mz/task/<task_name>/tests.md`.

______________________________________________________________________

## Phase 4: Test Review

**Goal**: Ensure tests are comprehensive, high-quality, and actually validate the behavior the plan promises — before the coder ever sees them.

Initialize `test_review_iteration` to 1 for round 1, once, and preserve it across Phase 5 rewrites. Every later review round, including one after a Phase 5 rewrite, increments it first.

Round 1 is a full review by both roles through 4.1 and 4.2. Every later round is a repair round from 4.2.

### Mechanical checks

Before the first pair and after each test-writer edit, resolve applicable lint, format, type and other mechanical checks from tooling.md. Scope them to the authored tests and their changed test inputs. Reuse Phase 8.2's scoped runner dispatch and validated separate path arguments, with a test-phase output path. Approved units execute through their check requests instead. Record hook applicability, exact commands, full log paths, exits and checked input identities. Run check-only tools where a fixer cannot be confined to the test writer's ownership.

Move a check to first GREEN only when every diagnostic it reports names a planned missing production symbol in an in-module test; send its other diagnostics to the test writer now. Validate syntax and other independent checks now. Document the exact test, symbol, check and diagnostic that justify deferral in tests.md. A syntax, tooling or fixture failure cannot justify deferral. Verify the missing-symbol failure on RED with the normal test command.

Send actual mechanical failures and unexpected fixer changes back to the test writer with the diagnostic and allowed test paths. Recheck the rewritten bytes before either reviewer is dispatched. Count writer re-dispatches per test phase against `MAX_MECHANICAL_REPAIRS`, independently of review and RED rounds, and write `mechanical_repair_count` to `state.md` after each re-dispatch. Block if a required check remains unavailable or still fails after the last allowed repair, and report the last diagnostic. Keep logs and repair notes outside the reviewers' allowed inputs.

### Mechanical checks

Before the first pair and after each test-writer edit, resolve applicable lint, format, type and other mechanical checks from tooling.md. Scope them to the authored tests and their changed test inputs. Reuse Phase 8.2's scoped runner dispatch and validated separate path arguments, with a test-phase output path. Approved units execute through their check requests instead. Record hook applicability, exact commands, full log paths, exits and checked input identities. Run check-only tools where a fixer cannot be confined to the test writer's ownership.

Move a check to first GREEN only when every diagnostic it reports names a planned missing production symbol in an in-module test; send its other diagnostics to the test writer now. Validate syntax and other independent checks now. Document the exact test, symbol, check and diagnostic that justify deferral in tests.md. A syntax, tooling or fixture failure cannot justify deferral. Verify the missing-symbol failure on RED with the normal test command.

Send actual mechanical failures and unexpected fixer changes back to the test writer with the diagnostic and allowed test paths. Recheck the rewritten bytes before either reviewer is dispatched. Count writer re-dispatches per test phase against `MAX_MECHANICAL_REPAIRS`, independently of review and RED rounds, and write `mechanical_repair_count` to `state.md` after each re-dispatch. Block if a required check remains unavailable or still fails after the last allowed repair, and report the last diagnostic. Keep logs and repair notes outside the reviewers' allowed inputs.

### 4.1 Parallel reviews

Read `<PLUGIN_ROOT>/shared/review-isolation.md` and qualify both reviewers for their explicit plan and test inputs before dispatch. Use fresh instances, never forks or resumes. Finish both independent reviews before reporting isolation failures; neither an unavailable reviewer nor an unqualified PASS satisfies this test gate.

Spawn TWO review agents **in parallel** (both model: **sonnet**). `pipeline-code-reviewer` is pinned to opus, but here it reads test code only; Phase 7 gives the production code its opus review.

Emit the pre-dispatch manifest before launching the pair, and pass each role label as the agent's `description`:

```
Dispatching test review — 2 agents in parallel
Purpose: check test coverage, quality and craftsmanship before implementation
- pipeline-test-reviewer — coverage and quality review
- pipeline-code-reviewer — test code craftsmanship review
```

**Agent A — Test Reviewer** (`pipeline-test-reviewer` — combined coverage + quality):

```
Review test COVERAGE and QUALITY for a TDD-mode implementation.

## Task: <task description>

Read the plan at <PROJECT_ROOT>/.mz/task/<task_name>/plan.md (focus on work units and test strategy).
Read the test file list at <PROJECT_ROOT>/.mz/task/<task_name>/tests.md.
Then read all test files.

The production code does not exist yet. Evaluate coverage against the PLAN, not against any implementation.

## Coverage axis (Critical findings here block verdict):
1. Does every work unit in the plan have at least one test?
2. Are the test strategy's listed scenarios all covered?
3. Are edge cases from the plan covered?
4. Are error paths explicitly tested (not just happy path)?
5. Is there an integration-level test for every cross-unit interaction the plan calls out?
6. Are there public behaviors in the plan that no test exercises?
7. Are expected baseline outcomes justified, including preserved behavior and applicable adjacent contracts? Is an independent check named for any proposed change to verification?

## Quality axis (Critical findings here block verdict):
1. Are tests asserting behavior (not implementation details that don't exist yet)?
2. Are assertions meaningful and specific (not "assert True", not just "no exception")?
3. Are test names descriptive of the behavior under test?
4. Is setup/teardown correct? Are tests independent and order-free?
5. Are mocks used only at boundaries (network, time, randomness)? Flag any test where the production-code-to-be is mocked out — that test cannot fail RED meaningfully.
6. Would these tests catch real regressions once the implementation exists?
7. Do any tests embed values that look like reverse-engineered implementation choices rather than required behavior?
8. Are waits bounded and driven by controlled time or scheduling? Do the assertions reject a plausible wrong implementation and prove the expected behavior beyond an empty `try_recv`?

Output the unified Test Review per the agent's Return Format (Coverage section + Quality section + single VERDICT line).
```

**Agent B — Test Code Reviewer** (`pipeline-code-reviewer`):

```
Review the TEST CODE itself for craftsmanship.

## Task: <task description>

Read the test file list at <PROJECT_ROOT>/.mz/task/<task_name>/tests.md, then read all test files.

Evaluate:
1. Code quality of the tests themselves (readability, structure, DRY where appropriate)
2. Proper use of the testing framework (parametrization, fixtures, markers)
3. No hardcoded values that should be constants/fixtures
4. No security issues in test code (leaked credentials, network calls to real services)
5. Tests follow project conventions
6. Bounded waits, controlled time or scheduling, and behavioral assertions that reject plausible wrong code. Wall-clock gaps and an empty `try_recv` alone provide no evidence.

Output:
- **VERDICT**: PASS or FAIL
- **Issues**: specific problems to fix
```

### 4.2 Consolidate reviews

Once both reviewers have reported, failed or been stopped, emit the post-wave rollup before consolidating:

```
Wave complete (test review) — <returned>/<dispatched> agents returned
- pipeline-test-reviewer: <VERDICT> — <summary, ≤8 words>
- pipeline-code-reviewer: <VERDICT> — <summary, ≤8 words>
```

A reviewer that returns no valid final `STATUS:` line is listed as `NO RETURN BLOCK` and counted as not returned.

Save both reviews to `<PROJECT_ROOT>/.mz/task/<task_name>/test_review_<iteration>.md`.

**If BOTH PASS with verified isolation**: proceed to Phase 5. Otherwise, after both independent checks finish, record incomplete required reviews and block advancement without a passing verdict.

**If either FAILs and test_review_iteration < 3**:

- Increment `test_review_iteration`
- Consolidate all failure feedback into a single fix list
- Spawn a `pipeline-test-writer` agent (model: **opus**) with the consolidated feedback to fix the tests. Reinforce: **still TDD mode — no production code, no mocking the missing implementation.** When a finding accepted and fixed here points to a mistake a later run should avoid, add a `- (review) WHEN <situation> → <what to do> — WHY <cause>` line under `## Lessons` in `state.md`.
- Run the mechanical checks above before the repair round dispatch.
- Read and apply `<PLUGIN_ROOT>/skills/build/references/test-review-repair.md` for this repair round: dispatch two fresh, independently qualified roles with the manifest above, then consolidate them here.
- Its recorded hashes are the test file identities and hashes in tests.md and the hashes binding mechanical check logs to the reviewed tests.
- When the procedure reopens full review, send the 4.1 prompts to fresh instances, each beginning with a `Full review reopened: <reason>` line outside the reviewed evidence.

**If any FAIL and test_review_iteration >= 3**:

- Use AskUserQuestion to escalate. When this step fails or hits its retry cap, add a `- (failure) WHEN <situation> → <what to do> — WHY <cause>` line under `## Lessons` in `state.md`.

Update state file phase to `test_review_passed`.

______________________________________________________________________

## Phase 5: Verify RED

**Goal**: Run the reviewed tests against the unfixed baseline. Confirm each new or corrected behavior fails for its expected reason and each preservation check matches its reviewed baseline expectation.

### 5.1 Detect tooling

Read `<PROJECT_ROOT>/.mz/task/<task_name>/tooling.md` (written during Phase 0 setup). If absent, dispatch `pipeline-tooling-detector` (model: **haiku**) with `project_root: <PROJECT_ROOT>` and `output_path: <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md`. Resolve the scoped command with paths or selectors from `tests.md` when available. Otherwise use the documented command and extract results for the named cases.

### 5.2 Run the new tests

Dispatch a `pipeline-test-runner` agent (model: **haiku**):

```
Run the reviewed tests on the unfixed baseline. Record commands, fixtures or setup, observed results and the exact reason for each failure in the output. Identify the baseline revision or working-tree state, including the reviewed test bytes.
test_command: <exact resolved baseline command from 5.1>
worktree: <PROJECT_ROOT>
expected_outcome: <planned baseline outcomes for named tests in tests.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/red_run.md
```

Read `<PROJECT_ROOT>/.mz/task/<task_name>/red_run.md`.

### 5.3 Handle results

Set `red_iteration = 0` on first entry only. The jump back from 5.2 after a rewrite keeps its value, or the cap never binds; record it in `state.md` after each increment. Max iterations: `MAX_RED_ITERATIONS`.

Classify each test in the run output:

| Result                                    | Interpretation                                                                       | Action                                                                      |
| ----------------------------------------- | ------------------------------------------------------------------------------------ | --------------------------------------------------------------------------- |
| **Expected behavioral failure**           | The assertion failed for the missing behavior or reported symptom.                   | Counts toward RED.                                                          |
| **Planned symbol missing**                | The failure identifies the exact new production symbol in the plan.                  | Counts toward RED where it prevents that specific check from running.       |
| **Unexpected failure or unavailable run** | Setup, tooling, permissions, fixture, flaky result or an unrelated failure.          | Diagnose it and report any unresolved blocker. It provides no RED evidence. |
| **Pass**                                  | A required preservation check passes or a test for new behavior passed unexpectedly. | Record the expected pass or return the unexpected pass to the test writer.  |

**If the entire run failed to execute** (e.g. `STATUS: BLOCKED`, exit 127, missing test runner): escalate via AskUserQuestion. Do not retry a permanently unavailable test command.

**If the reviewed expected outcomes are observed**: save snapshot (5.4) and proceed to Phase 6. A missing symbol that masks other tests is evidence only for the affected cases. Exercise independent cases separately wherever collection permits.

**If any tests unexpectedly passed AND `red_iteration < MAX_RED_ITERATIONS`**:

- Increment `red_iteration`.
- Re-dispatch `pipeline-test-writer` (model: **opus**) with the unexpected-pass list and the instruction:

```
The following tests passed against zero implementation, which means they assert nothing meaningful:

<unexpected-pass list with test names and file paths>

Rewrite each of these tests so they assert the actual behavior the plan promises. Do not stub the production code. Do not weaken assertions. Re-run will verify they now FAIL.
```

- If `test_review_iteration >= 3` when a rewrite is ready, run no fourth review round and don't rerun RED on the unreviewed rewrite: escalate via AskUserQuestion with the rewrite and the unexpected-pass list, as 4.2 does at its cap.
- Otherwise, after the rewrite, increment `test_review_iteration` and review it as a Phase 4 repair round under the `test-review-repair.md` procedure, within the same budget, then rerun 5.2 before any Phase 6 implementation. Carry forward the RED and review retry counters.

**If `red_iteration >= MAX_RED_ITERATIONS` and tests still unexpectedly pass**: escalate via AskUserQuestion with the unexpected-pass list and plan excerpts. Do not proceed to Phase 6 — silently broken tests defeat the entire pipeline.

### 5.4 Save RED snapshot

Append to `<PROJECT_ROOT>/.mz/task/<task_name>/tests.md`:

```markdown
## RED Snapshot

- **Run**: red_run.md
- **Baseline**: <starting revision or local state, command, test/fixture bytes and configuration covered>
- **Tests**: <count>
- **Failed (expected)**: <count>
- **Errored (expected — module/import missing)**: <count>
- **Passed (unexpected — must be zero to proceed)**: 0
- **Passed (preservation checks)**: <count>
- **Iteration**: <red_iteration>
```

Capture file identities or copies for reviewed tests, including task-owned fixtures and runner settings, so Phase 6.3 can check the actual bytes. Keep `red_run.md` with the expected failure for each test and the command and setup to repeat on GREEN. Update state file phase to `red_verified`.

For a shared source file, snapshot the exact test region separately from its production region. Bind any deferred check to that test region, the baseline command and the observed missing-symbol RED.

______________________________________________________________________

## Sub-agent status handling

Follow `<PLUGIN_ROOT>/shared/agent-status-protocol.md` for the standard 4-status protocol (DONE / DONE_WITH_CONCERNS / NEEDS_CONTEXT / BLOCKED). Skill-specific overrides are noted inline above where applicable.
