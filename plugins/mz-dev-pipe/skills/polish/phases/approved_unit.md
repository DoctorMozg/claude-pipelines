# Approved Unit Execution (polish)

Use this procedure only for an orchestration change unit with `skill: mz-dev-pipe:polish`, `execution-profile: approved-unit-v1` and a readable `execution-contract`. Standalone polish and ordinary worker mode keep the full polish pipeline. The profile replaces the assessment gate, research, question review and production review rounds with the approved spec, local commands run through the helper and later grouped reviews.

## Shared procedure

Read `<PLUGIN_ROOT>/skills/build/phases/approved_unit.md` completely, then follow its sections "Entry and approved inputs", "Local command and phase receipts" and "verification and return", with these substitutions:

- The dispatched skill is `mz-dev-pipe:polish`; check the contract's unit `skill` against it (and `time_budget` when supplied), and use polish's state file and task name (`<YYYY_MM_DD>_polish_<slug>`), honoring `budget-status` / `budget-report` reminders without waiving required baseline checks.
- Criteria come from the approved spec and are kinds `check`, `cleanup` or `residue`, as polish defines them. `plan.md` projects the spec's criteria, scope, owns and verification.
- Polish lean writes no new tests. A behavioral criterion that no existing test covers returns `STATUS: BLOCKED` naming it, since it belongs to a build or debug unit. There is no `test_author` or `test_review` receipt.
- Never dispatch `pipeline-researcher`, `pipeline-planner` or the question-review agents, and never present the assessment approval gate.

Required phase receipts, in order: `red`, `implementation`, `local_verification`, `verification`.

## red (baseline)

Run each `check` criterion's command from the supplied tooling through a check request, and write `baseline.md`: command, log path, and the failing tests or lint findings per criterion. For `cleanup` and `residue` criteria there is no failing command; list the scoped files and the findings to remove (dead code, unused imports, nesting, AI comments) with file:line. Tooling that is missing or broken, or a baseline that already satisfies every criterion, is a blocker or a no-op report, never a success. Save the `red` receipt with the baseline artifacts and the actual sources inspected.

## implementation

Dispatch fixes for the baseline only, and every dispatch carries the short-reply instruction:

- `check` failures: `pipeline-coder`, one per file group, with the failure list, owns and `baseline.md`. It edits no test to make it pass and weakens no check or config.
- `cleanup` and `residue` scopes: `pipeline-optimizer`, one per chunk in one wave, with the polish chunk limits, behavior unchanged.

Once the criteria pass, and before the receipt, run the simplify pass in `<PLUGIN_ROOT>/skills/build/references/simplify-pass.md`, taking the baseline commands as its green checks. This also covers every repair that changes production code.

Rerun the commands through the helper after each fix, up to the polish fix-iteration limit, reserving the unit's exact `verify` command for the wrapper. Check that changed paths stay inside owns and no test, skip marker or CI condition changed unless the spec allows it. Do not run production review rounds here. Record the files and the criterion-to-change map in `implementation.md` and save the `implementation` receipt.

## verification and return

Follow build's verification and return section: rerun every baseline command and the lint/format and type checks through check requests, using `pre-commit run --files <explicit task paths>` where configured. Record `checks.md`, mark the unit `verify` as `pending-wrapper` and save `local_verification` after the local checks complete. Return files, per-criterion status, baseline versus final results and decisions with `implementation: implemented`, `review: pending` and `verify: pending-wrapper`.
