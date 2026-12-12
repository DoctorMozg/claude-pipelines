# Phase 2: Cluster by Meaning and Gate 1

Merge all discovery reports into semantic architectural clusters and a deduplicated decision ledger scaled to project size, clarify high-impact missing rationale, and get human approval before any ADR is drafted.

## Inputs (from Phase 1)

- `<TASK_DIR>/history/inventory.md` and `<TASK_DIR>/history/sources.md`.
- Every `<TASK_DIR>/discovery/*.md` report.
- `Existing records` list, `Scope`, `WithDesign`, `Advisor` from `state.md`.

## Step 2.1: Dispatch the semantic clusterer

Dispatch `gov-clusterer` (model: **opus**), single agent:

```
Merge these code and history archaeology reports into semantic architectural clusters and a deduplicated decision ledger.

Scope: <Scope>
Inventory: <TASK_DIR>/history/inventory.md
Discovery reports:
<one absolute path per line for every discovery/*.md>
Existing records: <path | title | status, one per line, or none>
Output: <TASK_DIR>/ledger.md

Cluster strictly by architectural meaning, with no artificial cap on cluster count or ADR count.
```

Handle status:

- `DONE` → read `<TASK_DIR>/ledger.md`.
- `DONE_WITH_CONCERNS` → read `ledger.md` and carry its concern to Gate 1.
- `NEEDS_CONTEXT` → supply missing paths and dispatch once more.
- `BLOCKED` → report the reason, set `Status: blocked` in `state.md`, and stop.

## Step 2.2: Clarify missing rationale (optional, bounded)

Inspect `## Missing rationale` in `<TASK_DIR>/ledger.md`. If it lists high-impact `code-only` decisions whose *why* was not found in git or agent history:

1. Unless `Advisor: off`, consult the advisor first per `<PLUGIN_ROOT>/shared/advisor.md` with a `questions` request containing the missing-rationale rows and relevant code/inventory lines. Fold `ANSWERED` items into `<TASK_DIR>/rationale_notes.md` with their evidence, and keep `USER_DECISION` / `UNKNOWN` items (putting its recommendation first as `(Recommended)`).
1. Ask at most 4 highest-impact rationale questions in one AskUserQuestion call (`header: "Rationale"`), offering concrete options plus free-text context (including an option to mark the rationale as `"inferred from code — confirm at Gate 2"`).
1. Record answers in `<TASK_DIR>/rationale_notes.md` and append to `FilesWritten`.

If `## Missing rationale` is empty (or the run is unattended / AskUserQuestion denied), record remaining unknowns under `## Assumptions` in `rationale_notes.md` and proceed to Gate 1.

## Step 2.3: Gate 1 — Approve clusters, sources, and backfill plan

This orchestrator presents Gate 1; no subagent does. Read `<TASK_DIR>/history/sources.md` and `<TASK_DIR>/ledger.md` with the Read tool before emitting the gate. Write `state.md` with `what_remains: ["awaiting approval: Gate 1", "draft_and_critique", "Gate 2", "record"]`.

**Surface 1 — emit the plan message.** Output an ordinary markdown chat message (on T3 Code, via `mcp__t3-code__send_to_user` per `<PLUGIN_ROOT>/shared/approval-gate.md` and `<PLUGIN_ROOT>/shared/host-t3.md`):

```
## Backfill plan ready for review — gov-backfill

Scope: <Scope> · mode: <ADRs only | ADRs + cluster design docs (`with-design`)>
<m> semantic clusters · <n> ADRs (<h> heavy, <l> light) · <p> minor items · <k> existing records reused · <r> code-only rationales

### History sources inspected (read-only, redacted)

<verbatim sources.md table>

### Semantic clusters

<verbatim ## Clusters table from ledger.md>

### Decision ledger

<verbatim ledger.md>

### Clarified rationale (if any)

<verbatim rationale_notes.md, or "none">

---
**Approve** → reserve ADR numbers and start drafting + full critic review  ·  **Reject** → abort, nothing drafted  ·  reply with changes (merge/split/rename clusters, drop or add decisions, change weights, supply missing rationale)
```

**Surface 2 — call AskUserQuestion.** A short selector (do not re-embed the ledger):

- question: `The semantic cluster map and decision ledger above are ready for review.`
- header: `Gate 1`
- options: **Approve** — reserve numbers and draft/critique all clusters · **Reject** — abort, write nothing

**Response handling:**

- **Approve** → proceed to Step 2.4.
- **Reject** → set `Status: aborted_by_user`, write nothing to `docs/`, stop.
- **Any other reply (feedback)** → re-dispatch `gov-clusterer` with the user's feedback appended under `## Changes requested`, re-read `ledger.md`, and re-emit Gate 1 from scratch (loop until approved or rejected).
- **No answer** → set `Status: blocked`, keep `awaiting approval: Gate 1`, stop.

## Step 2.4: Reserve numbers and initialize state tables

Read `<SKILL_DIR>/references/backfill-ledger.md`.

1. Count total new ADRs to write: all `D` decisions plus one `M_<cluster>` minor ADR for each cluster with rows in `## Minor decisions`.
1. Reserve ADR numbers:

```bash
<PROGRAM_SCRIPT> reserve "<PROJECT_ROOT>/docs/decisions" <total_new_adrs>
```

1. If `WithDesign: yes`, reserve one design doc number per cluster:

```bash
<PROGRAM_SCRIPT> reserve "<PROJECT_ROOT>/docs/design" <cluster_count>
```

1. Assign numbers in cluster topological order (foundational clusters first; within a cluster, dependencies first and `M_<cluster>` last).
1. Populate `## Clusters` and `## Backfill Decisions` in `state.md` (every new decision at `planned`, every `E` record at `reused`).
1. Write `<TASK_DIR>/map.tsv` with one `E<k><TAB><existing relative path>` line per reused record (or an empty header comment if none).
1. Add `- Gate 1 approved: <m> clusters, <n> ADRs (+ <mc> minor ADRs)` under `## Decisions` in `state.md`, update `Phase: 3`, `PhaseName: gate1_approved`, `phase_complete: true`, `what_remains: ["draft_and_critique", "Gate 2", "record"]`, and read `<SKILL_DIR>/phases/draft_and_critique.md`.
