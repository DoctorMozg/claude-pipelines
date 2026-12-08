# Phases 6 and 7: Gate 2 and Record

Every artifact is shown in full and signed off one by one, and nothing is written until all of them are approved, because the design doc is only true if every ADR it cites exists. There is no auto-approve on this gate.

## Inputs (from Phase 5)

- Every child's `draft.md` and its last verdict file, `design_draft.md`, the last `consistency_<N>.md` and `coverage_<N>/` folder.
- The `## Children` table with reserved numbers, `map.tsv` with the `E` lines, and any gaps carried to the gate.

## Step 6.1: Pre-read

This orchestrator presents the gate; no subagent does. Read every draft, the design draft and the verdict files with the Read tool, so the gate shows the bytes on disk rather than what you remember. Write `state.md` with `what_remains: [awaiting approval: Gate 2]`.

## Step 6.2: Surface 1, the plan message

One ordinary markdown chat message (on T3 Code, per `<PLUGIN_ROOT>/shared/approval-gate.md` and `host-t3.md`), with real contents in place of every marker:

```
## Program ready for sign-off: gov-program

<n> ADRs and 1 design doc · coverage: <supported>/<claims> claims, probe passed both ways · consistency <PASS | accepted with conflicts>
Nothing is recorded until every artifact below is approved.
Changes since Gate 1: <children the router moved to the minor table, weights the router changed (key: hint → weight), or none>

### <key>: <title> → docs/decisions/<NNNN>-<slug>.md (planned)

<artifact>, <weight> · verdict <PASS | unresolved after N iterations> · <open findings, or none>

<verbatim draft.md>

(one such section per child, in number order)

### Design doc → docs/design/<NNNN>-<slug>.md (planned)

<verbatim design_draft.md>

### Also changed on approval

- Existing records that get a `Part of` line: <E keys and paths, or none>

### Open gaps

<the gap report, or "none">

### Moves out of the design doc

<the ledger's moves-out items, for the build plan>
```

## Step 6.3: Surface 2, one question per artifact

AskUserQuestion with one question per artifact, at most 4 questions per call, in as many calls as it takes, ADRs first and the design doc last. Each question reads `Approve <key>: <title>?`, its header is the key (`D1`, `minor`, `Design`), and it has exactly two options: **Approve** (record this artifact) and **Reject** (send it back with a reason). A typed answer is feedback on that artifact, and counts as a reject with that reason.

Record each answer in the child's row: `approved`, or `rejected: <reason>`.

## Step 6.4: Handling the answers

- **All approved** → add `- Gate 2 approved: <keys>` under `## Decisions`, and go to Step 7.1.
- **Any rejected** → AskUserQuestion with one question, header `Gate 2`, and two options: **Revise** (the rejected artifacts and the children that depend on them go back to discussion with the reasons) and **Abort** (stop and record nothing).
  - Revise → for each rejected child, revise its draft against the reason and run one critic iteration as Step 3.4 describes, then Step 3.5. A rejected design doc goes back to the composer in regenerate mode with the reason. Then recompose and run coverage (Phase 5), and return to Step 6.1. Re-emit the whole plan message, and ask again only for the artifacts that changed, plus the design doc; approvals of unchanged artifacts stand.
  - Abort → `Status: aborted_by_user`, nothing written to `docs/`.
- **No answer**, to any call → `Status: blocked`, keep the `awaiting approval` entry, and stop. A missing answer is never approval.

## Step 7.1: Provenance per artifact

Dispatch `gov-provenance-recorder` (model: **haiku**) once per artifact, in waves of at most **MAX_WAVE** with a manifest and rollup. Each writes its artifact's `provenance.md`: `<TASK_DIR>/children/<key>/provenance.md` for an ADR and `<TASK_DIR>/provenance.md` for the design doc. Pass the authoring agent `gov-artifact-writer`, the model id, the ISO timestamp, the trigger, and `agdr-<reserved number>` as the id. When all are written, set `human_signoff: <user>@<ISO of the last approval>` in each.

## Step 7.2: Write the ADRs

Set each child draft's status from `proposed` to `accepted`. Dispatch `gov-artifact-writer` (model: **sonnet**) once per child, in waves of at most **MAX_WAVE**, using the prompt from `govern`'s Phase 5 Step 5.2 with these values:

- Task directory: the child's folder; approved draft and provenance from it.
- Type `adr`, target `docs/decisions/`, the template the router picked, `<PLUGIN_ROOT>/skills/govern/references/status-vocabularies.md`.
- Numbering: `Reserved number: <NNNN>`; the writer starts there and bumps only on a collision.

After each wave, write a `map.tsv` line per child from the path the writer reports, and set its row to `recorded` with the written number. A writer that returns `BLOCKED` stops the record phase: report what was written, so the user can finish by hand, and set `Status: failed`.

## Step 7.3: Write the design doc

Set the draft's status to `reviewed`. Dispatch `gov-artifact-writer` once, type `design`, target `docs/design/`, with `Reserved number: <NNNN>`, the design template and `<TASK_DIR>/provenance.md`. Add the `design` line to `map.tsv`.

## Step 7.4: Back links for existing records

For each `E` record, add `- Part of: {{gov:design}}` to its `## Links` section with Edit, creating the section at the end of the file when there is none. This is the only change the program makes to a record it didn't write, and Gate 2 listed it.

## Step 7.5: Resolve, stamp, verify

```bash
<SCRIPT> resolve <PROJECT_ROOT> <TASK_DIR>/map.tsv <every written ADR> <the design doc> <every E record>
<SCRIPT> stamp <PROJECT_ROOT>/<design doc>
<SCRIPT> check <PROJECT_ROOT>/<design doc>
```

`resolve` fails on a token with no map entry and leaves that file as it was. Show the token and add the missing line. `check` has to print `ok:`. Findings → `Status: failed`, with the findings in the final block.

## Step 7.6: Journal, state and report

Append one journal entry for the program:

```bash
mkdir -p "<PROJECT_ROOT>/.mz" && printf '### %s · gov-program · <task_name> · decision\n\n- design: <design doc>\n- adrs: <paths, comma-separated>\n- coverage: <supported>/<claims> claims\n- signed: <user>@<ISO>\n\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"<PROJECT_ROOT>/.mz/journal.md"
```

Add one line per artifact under `## Decisions`: `- <title> → <path> (signed <user>)`. Emit the final block:

```
Program recorded: <task_name>

Design doc:  <path> (<n> decisions indexed)
ADRs:        <path per line, with its title>
Coverage:    <supported>/<claims> claims · probe passed both ways
Check:       <the ok: line>
Sign-off:    <user>@<ISO>
Moves out:   <items for the build plan, or none>
Next:        /orchestrate-plan <design doc> or /build <design doc>; /gov-design-sync <design doc> after any ADR changes
```

Set `Status: complete`, `Phase: 7`, `phase_complete: true`, `what_remains: []`, and append every written path to `FilesWritten`.
