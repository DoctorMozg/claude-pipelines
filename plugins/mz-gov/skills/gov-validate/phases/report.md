# Phase 3: Report

Merge every finding from the scripts and the agents into one ranked report. The report is the run's only deliverable, and it never edits a record.

## Inputs (from Phases 1 and 2)

- `<TASK_DIR>/facts.md`, `consistency*.md`, `threads.md`, `code.md`, each `probe_*/probe.md`, and the `## Checks not run` list in `state.md`.

## Step 3.1: Normalize the findings

Turn every finding into one row with a kind, a severity, the records it names, the evidence and one next command:

| Kind                                             | From                                        | Severity                        | Next command                                                                                                       |
| ------------------------------------------------ | ------------------------------------------- | ------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `conflict`                                       | consistency, `conflicts-with` and `overlap` | as the critic labeled it        | `/govern supersede <ADR> to settle <the question>`                                                                 |
| `hidden-dependency`                              | consistency                                 | as the critic labeled it        | add the `Depends on:` line it names, by hand or through `/govern`                                                  |
| `contradicts-given`                              | consistency                                 | as the critic labeled it        | `/govern supersede <ADR>`                                                                                          |
| `dangling`, `cites-closed`, `one-sided`, `cycle` | graph                                       | as the script printed it        | fix the link or status by hand; for `cites-closed`, `/govern` to supersede the dependent record onto the successor |
| `stale-design`                                   | check, ADR→doc probe                        | Critical                        | `/gov-design-sync <design doc>`                                                                                    |
| `design-gap`                                     | doc→ADR probe                               | as Phase 2 sorted it            | `/govern <the decision>, Part of <design doc>`                                                                     |
| `unrecorded`                                     | code scan, `none`                           | Warning                         | `/govern record <the choice> (already in code: <evidence>)`                                                        |
| `partial`                                        | code scan, `partial`                        | Nit                             | `/govern supersede <record> to add <what it leaves out>`                                                           |
| `open-thread`                                    | threads                                     | as the thread finder labeled it | the `/govern` call it names                                                                                        |

When five or more `unrecorded` or `design-gap` findings share one area, add one row of kind `area` for it, recommending `/gov-program <the area>` instead of one `/govern` each.

Merge duplicates: the graph and the design doc check often report the same superseded ADR. Keep one row and list both sources.

## Step 3.2: Write the report

Write `<REPORT_DIR><task_name>.md`, creating `REPORT_DIR` if needed:

```markdown
# Decision record validation: <DocsDir>

<YYYY-MM-DD> · records: <n ADRs>, <n RFDs>, <n design docs> · findings: <n critical>, <n warning>, <n nit>

## Summary

| Kind | Critical | Warning | Nit |
| --- | --- | --- | --- |

## Findings

### 1. `Critical:` <kind>: <one line>
- **Records**: <labels with paths>
- **Evidence**: "<quote>" (<path>, <section>) <and the second side for a conflict>
- **Source**: <graph | check | consistency | probe <design doc> | code scan | threads>
- **Next**: <command>

(Critical first, then Warning, then Nit; inside a severity, in record order)

## Checks not run

<each skipped or failed check with its reason, or "none">

## Working files

<TASK_DIR>
```

A clean set still gets a report: the counts, "no findings", and the checks that ran.

## Step 3.3: Finish

Append the report to `FilesWritten`. Update `state.md`: `Status: complete`, `Phase: complete`, `phase_complete: true`, `what_remains: []`. Emit the final block from the Verification section of `SKILL.md`: the report path, the counts and the checks not run. Then name the three findings to act on first, with their next commands. Don't paste the whole report into chat.
