# Approved Unit Execution (debug)

Use this procedure only for an orchestration change unit with `skill: mz-dev-pipe:debug`, `execution-profile: approved-unit-v1` and a readable `execution-contract`. Standalone debug, `certainty:low` and ordinary worker mode keep the full debug pipeline. The profile replaces reproduction research, the diagnosis panel, question review and production code review with the approved spec, a local regression test and later grouped reviews.

## Shared procedure

Read `<PLUGIN_ROOT>/skills/build/phases/approved_unit.md` completely, then follow its sections "Entry and approved inputs", "Local command and phase receipts", "test_review" (including the finding-specific confirmation), "red", "First GREEN mechanics" and "verification and return", with these substitutions:

- The dispatched skill is `mz-dev-pipe:debug`; check the contract's unit `skill` against it (and `time_budget` when supplied), and use debug's state file and task name (`<YYYY_MM_DD>_debug_<slug>`), honoring `budget-status` / `budget-report` reminders without skipping regression tests or checks.
- `plan.md` is the execution projection of the approved bug spec: observed symptom, expected behavior, reproduction hints, owns, test strategy and verification.
- Never write `research.md`, `diagnosis.md` or a hypothesis report, and never dispatch `pipeline-researcher`, `pipeline-planner` or a diagnosis panel.
- A bug the spec cannot turn into a failing test, or a spec that gives no observable symptom, returns `STATUS: BLOCKED` with the missing facts. This is the "can't reproduce" blocker; do not guess a diagnosis.

Required phase receipts, in order: `test_author`, `test_review`, `red`, `implementation`, `local_verification`, `verification`.

## test_author

Dispatch `pipeline-test-writer` with `effort: medium` on the Agent call, in TDD/RED mode, because the approved contract already carries the test strategy. Supply `plan.md`, `context.md`, the test strategy, any supplied `invariant_matrix` / `invariants` rows (pairing each `invariant` with its neighboring `adjacent_case` and valid preservation `control` when useful; omitted on low-risk fixes), owns constraints and the named existing tests and fixtures. Ask for one focused regression test that exercises the exact code path of the reported symptom and asserts the expected behavior from the spec, independent of the production logic, plus the adjacent cases and preservation controls the spec or matrix names. It may edit only owned test paths and never production code, except the approved, marked test region of an in-module test in a shared source file. Tell it to write its report to a named file and reply with `STATUS`, the path and at most 10 lines.

Write `tests.md` mapping each acceptance criterion to test files and test names. Re-read the test files. Save the `test_author` receipt. Verify: the symptom has an executable test target and production code outside approved test regions is untouched.

## test_review, red

Run both fresh qualified test reviews and the RED check exactly as build defines them, with every dispatch carrying the short-reply instruction. RED must fail for the reported symptom: a pass means the test misses the path or the bug is already fixed, and goes back to the test writer within the build RED limit. Save the `test_review` and `red` receipts.

## implementation

After validated RED only, dispatch one `pipeline-coder` for the minimal fix. Supply `plan.md`, `context.md`, owns, the failing test names and `red_run.md`. It traces the root cause from the failing test and the spec's symptom, fixes it minimally, edits no tests and records the root cause with file:line plus any non-obvious choice in `decisions.md`. Run GREEN checks through the helper, up to 3 fix-verify cycles, reserving the unit's exact `verify` command for the wrapper. Do not dispatch the optimizer, question review or production code reviewers. Record the production files and the symptom-to-fix map in `implementation.md` and save the `implementation` receipt.

Apply build's "First GREEN mechanics" before saving `implementation`, including when a planned missing symbol prevented the named regression test from running on RED.

Once GREEN, and before the receipt, run the simplify pass in `<PLUGIN_ROOT>/skills/build/references/simplify-pass.md`, taking green checks through the helper. This also covers every repair that changes production code.

## verification and return

Follow build's verification and return section: repeat RED on the candidate, run regression, lint/format and type checks through check requests from the supplied tooling, record `checks.md`, mark the unit `verify` as `pending-wrapper` and save `local_verification` after the local checks complete. Return files, root cause, regression test name, RED evidence, checks and decisions with `implementation: implemented`, `review: pending` and `verify: pending-wrapper`. The orchestrator owns grouped production reviews and question review.
