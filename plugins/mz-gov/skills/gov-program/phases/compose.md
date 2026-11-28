# Phases 4 and 5: Compose and Coverage

Write the design doc from the child drafts and givens alone, then prove that the drafts cover it. A gap found here is fixed in the ADRs or in the doc before anyone is asked to sign.

## Inputs (from Phase 3)

- Every child's `draft.md`, the `E` records, `ledger.md`, `brief.md`, the research files.
- The `## Children` table, every child `passed` or `unresolved`.

## Step 4.1: Compose

`gov-design-composer` (model: **opus**), single agent:

```
Compose a design doc from the decisions recorded in these ADR drafts.

Mode: compose
ADR files: <key=absolute path, one per line: each child's draft.md and each E record>
Givens and their sources: the ## Givens table of <TASK_DIR>/ledger.md; each source it names
Ledger: <TASK_DIR>/ledger.md
Template: <PLUGIN_ROOT>/skills/govern/references/design-doc-template.md
Citation form: {{gov:<key>}} tokens, such as {{gov:D3}}; the ADRs aren't recorded yet
Revision line: - <YYYY-MM-DD>: composed from <the keys, in order>
Output: <TASK_DIR>/design_draft.md

Leave the ledger's "moves out" items out of the doc. Fill the decision index with one row per key, a {{gov:<key>}} token in the ADR column, and `-` in the Status and Body hash cells.
```

`DONE` → Phase 5. `DONE_WITH_CONCERNS` → each unrecorded connection is an ADR-side finding for Step 5.2, and each removed sentence goes to the gate. `BLOCKED` (contradicting drafts) → back to Step 3.5 with the contradiction as a consistency finding.

Set the `design` row to `composed` and append `design_draft.md` to `FilesWritten`.

## Step 5.1: Run the coverage check

Read `<PLUGIN_ROOT>/skills/gov-design-sync/references/coverage-check.md` in full and run it with:

- Draft: `<TASK_DIR>/design_draft.md`.
- ADR files: the paths given to the composer.
- Given sources: `brief.md`, `research.md`, the topic files, and any code file the ledger's givens name.
- Consistency: skip it on the first pass, since Step 3.5 just ran it. Run it on a later pass when the fix loop changed or added a child.
- Iteration: `N`, writing under `<TASK_DIR>/coverage_<N>/`.

The doc's tokens don't resolve to files, so agents read ADRs by the paths in their dispatch, never by following a link in the draft.

## Step 5.2: Fix ADR-side findings

`coverage-check.md` sorts each finding into a doc fix or an ADR fix. Doc fixes go back to the composer as it describes. This skill fixes ADR-side findings in the drafts:

- **A child should say more**: the claim is the ledger's and belongs to that child. Add the statement to its draft. When the addition is a new choice, rather than a missing sentence about a choice it already makes, the child gets one more critic iteration.
- **No decision covers it**: a new child. Show a one-row Gate 1 with the same two surfaces as Phase 2: the new decision's title, the claims it backs, the options, and its research topics, with **Approve** and **Reject**. On approve, reserve one more number, add its row, and run Steps 3.1 to 3.5 for it alone: its topics count toward **MAX_PROGRAM_WEB_TOPICS**, and the consistency critic runs again over all the drafts. On reject, the doc's claim is cut instead, which makes it a doc fix.
- **An `E` record would have to change**: the program can't change a recorded decision. Carry the finding to Gate 2 as a gap, with a suggested `/govern` to supersede that record.

Then recompose: dispatch the composer again in regenerate mode, with the previous `design_draft.md` as the current doc and a change list naming each amended or added child. Run the coverage check again as iteration `N + 1`.

## Step 5.3: The cap

Coverage passes → set `Phase: 6`, write the counts under `## Coverage` in `state.md`, and read `phases/record.md`.

After **MAX_COVERAGE_ITERATIONS** without a pass, emit the gap report from `coverage-check.md`. Then ask with AskUserQuestion: **Show at Gate 2** (the gaps are listed for the sign-off, which shows them as open), **Guidance** (the user says how to fix them, and one more iteration runs), or **Abort**. Unattended, no AskUserQuestion, or the call denied → `Status: blocked` with every gap in `what_remains`, and stop.
