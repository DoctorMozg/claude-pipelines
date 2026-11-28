# Phase 1: Facts

Collect what scripts can establish before any agent reads a record: which records exist, their status and age, the defects in the links between them, and which design docs no longer match their ADRs.

## Inputs (from Phase 0)

- `DocsDir` and `CodeScan` from `state.md`.

## Step 1.1: List the records

Glob `<DocsDir>/decisions/[0-9][0-9][0-9][0-9]-*.md`, `<DocsDir>/rfcs/[0-9][0-9][0-9][0-9]-*.md` and `<DocsDir>/design/[0-9][0-9][0-9][0-9]-*.md`. No records at all → write the report from `phases/report.md` with "no decision records under `<DocsDir>`", set `Status: complete`, and stop.

For each record, read its title and status: MADR front matter `status`, RFD front matter `state`, the `## Status` section, or the `status:` line in the provenance fence, in that order. Take its date from the header or front matter. With none, use `git log -1 --format=%cs -- <path>`, or `unknown` outside git. Note whether a design doc has a `## Decision index`.

## Step 1.2: The link graph

```bash
<SCRIPT> graph <DocsDir>
```

Exit 0 prints `ok: <n> records, no findings`. Exit 3 prints one finding per line, `kind<TAB>severity<TAB>path<TAB>detail`, then a count line:

| Kind           | Meaning                                                                                          |
| -------------- | ------------------------------------------------------------------------------------------------ |
| `dangling`     | a link, or a `superseded by` status, names a record that doesn't exist                           |
| `cites-closed` | an open record's `Depends on` or `Part of` points at a superseded, rejected or deprecated record |
| `one-sided`    | a supersede that only one of the two records shows                                               |
| `cycle`        | records that supersede each other                                                                |

Exit 1 or 2 → keep the message for the report's `## Checks not run`.

## Step 1.3: Design doc checks

For each design doc with a `## Decision index`:

```bash
<SCRIPT> check <path>
```

Exit 0 → in step. Exit 3 → each `stale:` and `broken:` line is a finding of kind `stale-design`, Critical, and the doc's next command is `/gov-design-sync <path>`. A design doc without an index gets no check here. The probe in Phase 2 still runs on it when it cites ADRs.

## Step 1.4: Write facts.md

Write `<TASK_DIR>/facts.md`:

```markdown
# Facts

## Records

| Path | Label | Kind | Status | Date | Index |
| --- | --- | --- | --- | --- | --- |

## Graph (gov-program.sh graph)

<the script's output verbatim>

## Design docs (gov-program.sh check)

### <path>

<the script's output verbatim>
```

Append it to `FilesWritten`. Update `state.md`: `Phase: 2`, `phase_complete: true` for Phase 1, `what_remains: ["scan", "report"]`. Emit a block with the record counts by kind and status, the graph and check finding counts, then read `phases/scan.md`.
