# Phases 4 and 5: Per-Cluster Sign-Off and Record

Present Gate 2 **one semantic cluster at a time**, persisting each cluster's sign-off in `state.md` so large backfills can pause and resume without re-approving earlier clusters. Nothing is written to `docs/` until every active cluster is approved (or explicitly dropped by the user), so cross-cluster links resolve cleanly in one verified pass. There is no auto-approve on this gate.

## Inputs (from Phase 3)

- `## Clusters` and `## Backfill Decisions` tables in `state.md`.
- Every `<TASK_DIR>/decisions/<id>/draft.md` and last verdict file.
- `<TASK_DIR>/consistency*.md`, `<TASK_DIR>/coverage_code.md`, `<TASK_DIR>/map.tsv`.
- If `WithDesign: yes`: every `<TASK_DIR>/clusters/<K id>/design_draft.md` and coverage folder.

## Step 4.1: Per-cluster Gate 2 loop

Iterate through `## Clusters` in topological order. Skip any cluster whose `signoff` column is already `approved` or `dropped` (for `resume`).

For the next cluster `K<n>`:

1. **Pre-read**: this orchestrator reads every `draft.md` and verdict file for `K<n>` (plus `clusters/<K id>/design_draft.md` when `WithDesign: yes`) with the Read tool so the gate shows the exact bytes on disk. Write `state.md` with `what_remains: ["awaiting approval: Gate 2 cluster <K id>", "record"]`.
1. **Surface 1 — emit the cluster sign-off message.** Output one ordinary markdown chat message (on T3 Code, via `mcp__t3-code__send_to_user` per `<PLUGIN_ROOT>/shared/approval-gate.md` and `<PLUGIN_ROOT>/shared/host-t3.md`):

```
## Cluster ready for sign-off (<idx>/<total>) — gov-backfill

Cluster: <K id> — <domain>
ADRs in cluster: <count> (+ <minor if any>) · design doc: <yes (planned docs/design/<NNNN>-<slug>.md) | no>
Consistency: <PASS | accepted with conflicts> · Codebase coverage: <PASS | gaps listed>
Already approved clusters: <list or none> · Remaining after this: <list or none>
Nothing is written to docs/ until all active clusters are signed off.

### <D id>: <title> → docs/decisions/<NNNN>-<slug>.md (planned)

<artifact>, <weight> · verdict <PASS | unresolved after N iterations> · <open findings or none>

<verbatim draft.md>

(one section per ADR in cluster K<n>, in number order)

### Cluster Design Doc (only when WithDesign: yes) → docs/design/<NNNN>-<slug>.md (planned)

<verbatim design_draft.md>

### Open caveats / coverage notes for <K id>

<any unresolved findings, code-only rationales, or coverage notes for this cluster, or "none">

---
**Approve** → sign off cluster <K id> and move to the next cluster  ·  **Reject** → revise named ADRs, drop cluster <K id>, or abort  ·  reply with feedback naming specific ADRs (e.g. "D2: change rollback section; drop D5") to revise only those ADRs
```

1. **Surface 2 — call AskUserQuestion.** Short selector (never embed drafts in the question):

   - question: `Cluster <K id> (<domain>) above is ready for sign-off.`
   - header: `Cluster <K id>`
   - options: **Approve** — sign off all artifacts in `<K id>` · **Reject** — open revise / drop / abort options

1. **Handle the response:**

   - **Approve** → mark cluster `<K id>` as `signoff: approved` with timestamp and approver in `state.md`, add `- Gate 2 approved cluster <K id>: <decision ids>` under `## Decisions`, and advance to the next pending cluster.
   - **Typed feedback naming changes** (e.g. revisions or drops for specific ADRs in `<K id>`) → revise only the named ADRs (re-running one critic iteration per revised ADR, plus consistency if structural, and recomposing `<K id>`'s design doc if `WithDesign: yes`), mark any dropped ADR `dropped` (updating cross-references in sibling drafts), and re-present Gate 2 for `<K id>` from scratch. Already-approved clusters stay approved.
   - **Reject** → call AskUserQuestion (`header: "Revise"`) with three options: **Revise** — supply feedback to revise specific ADRs in `<K id>` · **Drop cluster** — mark `<K id>` `dropped` (and remove/update any incoming `{{gov:...}}` references in other clusters) and continue · **Abort** — set `Status: aborted_by_user`, write nothing to `docs/`, and stop.
   - **No answer** → set `Status: blocked`, keep `awaiting approval: Gate 2 cluster <K id>` (preserving earlier cluster approvals in `state.md` for `resume`), and stop.

Once all clusters are either `approved` or `dropped` (with at least one `approved`), proceed to Phase 5. If every cluster was dropped, set `Status: aborted_by_user` and stop without writing to `docs/`.

## Step 5.1: Provenance per approved artifact

Dispatch `gov-provenance-recorder` (model: **haiku**) once per approved ADR (and per approved cluster design doc when `WithDesign: yes`) in waves of at most **MAX_WAVE** (6) agents.

Emit a manifest before each wave and a rollup after:

```
Dispatching provenance wave <k> — <N> agents in parallel
Purpose: format AgDR provenance blocks for approved backfill artifacts
- gov-provenance-recorder — <id> (agdr-<reserved number>)
```

```
Wave complete (provenance <k>) — <returned>/<N> agents returned
- gov-provenance-recorder: <STATUS> — <id>
```

Pass the authoring agent `gov-artifact-writer`, the exact model id, the current ISO timestamp, trigger `user-prompt`, and `agdr-<reserved number>`. Write `<TASK_DIR>/decisions/<id>/provenance.md` (and `<TASK_DIR>/clusters/<K id>/provenance.md` for design docs). Stamp `human_signoff: <user>@<ISO of cluster approval>` in each provenance file before Step 5.2.

## Step 5.2: Write all approved ADRs

Skip decisions already marked `recorded` in `state.md` (for `resume`). Set each approved ADR draft's status from `proposed` to `accepted` (these choices are implemented in code and now human-verified).

Dispatch `gov-artifact-writer` (model: **sonnet**) once per ADR in waves of at most **MAX_WAVE** (6) agents (manifest + rollup per wave), using the prompt from `<PLUGIN_ROOT>/skills/govern/phases/record.md` Step 5.2 with:

- Task directory: `<TASK_DIR>/decisions/<id>/`
- Type: `adr`, target: `docs/decisions/`, template chosen by router, `<PLUGIN_ROOT>/skills/govern/references/status-vocabularies.md`
- Numbering: `Reserved number: <NNNN>` (bumps only on a concurrent collision)

```
Dispatching writer wave <k> — <N> agents in parallel
Purpose: write human-signed backfill ADRs to docs/decisions/
- gov-artifact-writer — <id> → docs/decisions/<NNNN>-*
```

```
Wave complete (writer <k>) — <returned>/<N> agents returned
- gov-artifact-writer: <STATUS> — <id> (<written path>)
```

After each wave, append `<id><TAB><relative written path>` to `<TASK_DIR>/map.tsv` and update the row in `state.md` to `phase: recorded` with the final number. If a writer returns `BLOCKED`, stop and report what was written so the user can resume or finish safely; set `Status: failed`.

## Step 5.3: Write optional cluster design docs (`WithDesign: yes`)

Skip when `WithDesign: no`.

Set each approved cluster `design_draft.md` status to `reviewed`. Dispatch `gov-artifact-writer` (model: **sonnet**) in waves of at most **MAX_WAVE** (6) agents (type `design`, target `docs/design/`, `Reserved number: <NNNN>`, `<TASK_DIR>/clusters/<K id>/provenance.md`). Append `design_<K id><TAB><relative path>` to `<TASK_DIR>/map.tsv`.

For any reused `E` record belonging to a cluster with a new design doc, add `- Part of: {{gov:design_<K id>}}` to its `## Links` section with Edit (creating `## Links` at the end if absent).

## Step 5.4: Resolve cross-links and verify the whole set

Run link resolution and graph verification:

```bash
<PROGRAM_SCRIPT> resolve "<PROJECT_ROOT>" "<TASK_DIR>/map.tsv" <every written ADR> <every written design doc> <every updated E record>
<PROGRAM_SCRIPT> graph "<PROJECT_ROOT>/docs"
```

When `WithDesign: yes`, stamp and verify each written cluster design doc:

```bash
<PROGRAM_SCRIPT> stamp "<PROJECT_ROOT>/<design doc>"
<PROGRAM_SCRIPT> check "<PROJECT_ROOT>/<design doc>"
```

- `resolve` fails on an unmapped token → report the token, fix `map.tsv`, and re-run.
- `graph` or `check` exits non-zero → report findings in the closing block and set `Status: failed` (do not claim a clean verification).

## Step 5.5: Journal, state and closing summary

Append one journal entry:

```bash
mkdir -p "<PROJECT_ROOT>/.mz" && printf '### %s · gov-backfill · <task_name> · decision\n\n- scope: <Scope>\n- clusters: <m>\n- adrs: <count written>\n- design_docs: <count written>\n- signed: <user>@<ISO>\n\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"<PROJECT_ROOT>/.mz/journal.md"
```

Add one bullet per written artifact under `## Decisions` in `state.md`: `- <title> → <path> (signed <user>)`. Update `state.md`: `Status: complete`, `Phase: 5`, `PhaseName: complete`, `phase_complete: true`, `what_remains: []`, and append every written path to `FilesWritten`.

Emit the closing verification block:

```
Backfill recorded: <task_name>

Scope:       <Scope>
Clusters:    <m> approved (<dropped if any>)
ADRs:        <count> written to docs/decisions/ (grouped by cluster below)
  <K1> (<domain>):
    - <path> — <title>
Design docs: <paths, or "none (pass with-design to generate)">
Reused:      <E paths, or none>
Coverage:    codebase scan <PASS | gaps noted>
Graph check: <ok: line from gov-program.sh graph>
Design check:<ok: lines from gov-program.sh check, or n/a>
Sign-off:    <user>@<ISO>
Next:        /gov-init project (to govern future changes automatically); /gov-validate (to re-audit the full record set)
```
