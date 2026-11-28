# Phases 1 and 2: Check and Regenerate

Find every ADR that moved since the design doc was composed, decide what each move means for the doc, and have the composer rewrite only what those ADRs touch. Nothing here writes to `docs/`.

## Inputs (from Phase 0)

- The design doc path, `DesignDoc` in `state.md`.
- `<TASK_DIR>/provenance.md`, at `human_signoff: pending`.

## Step 1.1: Run the check

```bash
<SCRIPT> check <PROJECT_ROOT>/<design doc>
```

Exit 0 prints `ok: <n> index rows, no findings`. Report "the design doc matches its <n> ADRs", set `Status: complete`, `what_remains: []`, and stop. Exit 3 prints one finding per line, `broken:` or `stale:`. Exit 1 or 2 → show the message and stop as `failed`.

## Step 1.2: Sort the findings

| Finding                                                   | Meaning                                             | Action                                                       |
| --------------------------------------------------------- | --------------------------------------------------- | ------------------------------------------------------------ |
| `stale: ADR-N is superseded by adr-M ...`                 | the decision was replaced                           | `superseded`: swap N for M                                   |
| `stale: ADR-N is rejected` or `is deprecated`             | the decision no longer holds and has no replacement | `withdrawn`: drop N and the sentences resting on it          |
| `stale: ADR-N is Part of this design doc but missing ...` | a new decision joined the doc                       | `added`                                                      |
| `stale: ADR-N changed since the design doc was composed`  | an indexed ADR's text changed                       | `changed`                                                    |
| `broken: ADR-N has no body hash`                          | the index was never stamped                         | `changed`, so the composer checks every sentence citing N    |
| `broken: ADR-N has no Part of: link back ...`             | an indexed ADR doesn't name the doc                 | `link`: add the line at record time, after sign-off          |
| `broken: index row links X, which doesn't exist`          | an ADR file was deleted or renamed                  | stop as `blocked`: ask the user where the record went        |
| `broken: unresolved link tokens` (doc or ADR)             | a `gov-program` run stopped between its writes      | stop as `blocked`: recommend resuming that `gov-program` run |
| `broken: no decision index ...`                           | a hand-written doc                                  | stop as `blocked`: nothing to sync until it has an index     |

For a `superseded` row, find the replacement: the ADR id in N's status line, then Glob `docs/decisions/<M>-*.md`. A replacement file that doesn't exist → `blocked`. A replacement that has no `Part of:` line for this doc gets a `link` row too.

## Step 1.3: Write the change list

Write `<TASK_DIR>/changes.md`:

```markdown
# Changes for <design doc>

| ADR | Change | Replacement | Path |
| --- | --- | --- | --- |
| ADR-0002 | superseded | ADR-0005 | docs/decisions/0002-webhook-dedupe.md |
| ADR-0005 | link | - | docs/decisions/0005-idempotency-keys.md |
```

Emit it as a visible block. Update `state.md`: `Phase: 2`, `phase_complete: true` for Phase 1, `what_remains` ("regenerate", "coverage", "sign-off", "rewrite in place").

## Step 2.1: Regenerate

Dispatch `gov-design-composer` (model: **opus**). Single agent, no manifest:

```
Regenerate a design doc after its ADRs changed.

Mode: regenerate
Current design doc: <PROJECT_ROOT>/<design doc>
Changes: <TASK_DIR>/changes.md
ADR files: <every ADR the new index will list, one absolute path per line: the unchanged ones, the replacements and the added ones>
Givens and their sources: the current doc's ## Givens section; re-read each source it names
Template: <PLUGIN_ROOT>/skills/govern/references/design-doc-template.md
Citation form: a relative markdown link from docs/design/ to each ADR, labeled with its id: ADR-0003 links to ../decisions/0003-wait-expiry.md
Revision line: - <YYYY-MM-DD>: rebuilt after <one clause per change, such as "ADR-0005 superseded ADR-0002">
Output: <TASK_DIR>/design_draft.md

Leave the Status and Body hash cells of every index row you add or touch as `-`; a script stamps them after sign-off.
```

Handle its status. `DONE` → go on. `DONE_WITH_CONCERNS` with unrecorded connections → each one is a gap for Phase 3's report, under `## Gaps` in `state.md`. With removed sentences → list them in `changes.md` under `## Removed`, so the gate shows them. `NEEDS_CONTEXT` → supply it once. `BLOCKED` (contradicting ADRs) → stop as `blocked` with the contradiction and recommend `/govern` to settle it.

Append `changes.md` and `design_draft.md` to `FilesWritten`. Set `Phase: 3` and read `<SKILL_DIR>/references/coverage-check.md`.

## Step 3: Coverage, as this skill runs it

Follow `coverage-check.md` with these inputs:

- Draft: `<TASK_DIR>/design_draft.md`. Its links are relative to `docs/design/`, so read ADR paths from its index rather than resolving links from the task dir.
- ADR files: the list passed to the composer.
- Given sources: the files the draft's `## Givens` names.
- Consistency critic: run it when `changes.md` has an `added` or `superseded` row; a pure `changed` or `withdrawn` sync skips it.
- Doc-side fixes go back to the composer in regenerate mode, with the findings file added to its dispatch. ADR-side findings are gaps: this skill never edits a decision.

When coverage passes, read `phases/signoff.md`. When gaps remain, set `Status: blocked`, list every gap in `what_remains` with its suggested `/govern` call, emit the gap report from `coverage-check.md`, and stop. The sign-off message is never shown while a gap is open.
