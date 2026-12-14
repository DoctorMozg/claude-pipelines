# Phases 5-6: Final Verification, Review, and Report

## Phase 5: Verify & Review

**Goal**: Full verification pass, then independent code review of the fix and test.

### 5.1 Full verification

Use task-owned paths for mutating checks. With pre-commit configured, use `pre-commit run --files <explicit task paths>` once for its configured lint and format checks. If a fixer could touch user work, use the project's check-only command or an isolated checkout. Keep type checking separate when the combined command does not include it. Finish any write-producing checks before running tests. Reuse Phase 4 test evidence only when its inputs are unchanged.

When both checks need dispatch and neither can change the inputs of the other, run them in parallel and emit the pre-dispatch manifest:

```
Dispatching final verification — 2 agents in parallel
Purpose: confirm tests and lint pass after the fix
- pipeline-test-runner — full test suite
- pipeline-lint-runner — lint, format and type checks
```

For checks still needed, dispatch with:

```
Run the full test suite for final verification.
test_command: <test_command from <PROJECT_ROOT>/.mz/task/<task_name>/tooling.md>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/final_test_results.md
```

```
Run configured checks for final verification.
lint_command: <project lint or combined pre-commit command>
format_command: <project format command unless covered by pre-commit>
type_check_command: <configured type check unless covered>
changed_files: <actual task paths>
output_path: <PROJECT_ROOT>/.mz/task/<task_name>/final_lint_results.md
```

After a parallel dispatch, emit the post-wave rollup:

```
Wave complete (final verification) — <returned>/<dispatched> agents returned
- pipeline-test-runner: <STATUS> — <summary, ≤8 words>
- pipeline-lint-runner: <STATUS> — <summary, ≤8 words>
```

An agent that returns no `STATUS:` line is listed as `NO RETURN BLOCK` and counted as not-returned.

Read the artifacts, including actual commands, observed results and checked state. Preserve verified pre-existing failures and report absent tooling separately. If a fixer changed test inputs, repeat the affected checks, including the focused comparison. A task-introduced failure returns to 4.4 with evidence. An unavailable required check leaves verification blocked.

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

**Settled filter.** Before the verdict, read `<PLUGIN_ROOT>/shared/settled-findings.md` and drop from the merged review every code finding that `<task dir>/settled.md` already closes, unless it brings a new concrete failing case (keep it, labeled `re-raised`). A fixed finding that returns is a regression and stays. Record `settled: <n> dropped, <n> re-raised` in `state.md` beside `Review retries`. Reviewers never see the ledger.

### 5.3 Handle review verdict

Apply the PASS row only after every mandatory isolated review completed with verified isolation. Otherwise retain the report, set the task blocked and do not advance.

| Verdict  | Action                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **PASS** | Proceed to 5.4.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| **FAIL** | Dispatch `pipeline-coder` (opus) with the merged review from `code_review_<n>.md`, the decisions file path, and the instruction to change the code or append a `Defended (question review Q<n>): <reason>` line to `decisions.md` for each question-review finding, optional ones included. Re-verify (5.1). Re-review. When a finding accepted and fixed here points to a mistake a later run should avoid, add a `- (review) WHEN <situation> → <what to do> — WHY <cause>` line under `## Lessons` in `state.md`. |

A fixer may answer a code finding with a defense instead of a change. You judge it, and if it holds you append the entry to `<task dir>/settled.md`. Question-review defenses stay in `decisions.md`.

**Retry limit**: `MAX_REVIEW_RETRIES = 2`. If the review still fails after 2 retries, escalate via AskUserQuestion with the reviewer's feedback and ask the user how to proceed.

**Worker mode.** Once the review and any fix it caused are done, and before 5.4, run `<PLUGIN_ROOT>/skills/build/references/simplify-pass.md`.

### 5.4 Exercise the Definition of Done

Run the fixed system through its normal entry point and carry out the user scenarios in `diagnosis.md` end to end when feasible. Reproduce the original steps with the fix in place and compare the observed results. For a public contract, persisted data or shared workflow, exercise an adjacent case using an independent expectation. Tie steps, outcomes and review evidence to the current revision or working state and rerun any affected checks if a relevant input changes. Confirm required CI ran on the revision being accepted when delivery depends on CI.

Run any planned benchmark on the final revision using conditions comparable to the baseline. Record the results and any limits on the comparison.

If a workflow or performance criterion fails, read `phases/fix_and_verify.md` and return to 4.4 with the reproduction steps and observed failure from `state.md`. Rerun Phase 5 on the resulting revision. If a required scenario or benchmark cannot safely run after attempting a practical local or test-environment path, record the reason and exact check still needed. Keep that item in `what_remains`, set `Status: blocked`, and report it as unverified. When the task has no applicable runtime workflow or benchmark, record why and use the strongest relevant evidence.

After the required checks pass, update state phase to `reviewed` and proceed to Phase 6.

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
- **Definition of Done**: <real workflow, steps or commands, observed results, any inapplicable checks with reasons>
- **Tests**: <pass count / total — any pre-existing failures noted>
- **Lint**: <clean / warnings count>
- **Type check**: <clean / errors count, if applicable>
- **Benchmark**: <command, workload and comparison, or why inapplicable or infeasible>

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

Under T3 Code (detect it as `<PLUGIN_ROOT>/shared/host-t3.md` says), render a summary page of the report per `<PLUGIN_ROOT>/shared/render-summary.md` before the final reply; otherwise skip this step. Skip it in worker mode too.
