# Phases 4 and 5: Sign-off and Record

Coverage passed. A human now approves the rebuilt doc before it replaces the one in `docs/design/`. There is no auto-approve on this gate: a passing coverage check is the agents agreeing among themselves, not a person's sign-off.

## Inputs (from Phase 3)

- `<TASK_DIR>/design_draft.md`, which passed coverage.
- `<TASK_DIR>/changes.md`, the `## Coverage` counts in `state.md`, and the last `coverage_<N>/` folder.
- `<TASK_DIR>/provenance.md`, at `human_signoff: pending`.

## Step 4.1: Delegation guard and pre-read

This orchestrator presents the gate; no subagent does. Read, with the Read tool, the draft, `changes.md` and `provenance.md`, and produce the diff:

```bash
diff -u <PROJECT_ROOT>/<design doc> <TASK_DIR>/design_draft.md
```

`diff` exits 1 when the files differ, which is the expected case here. Write `state.md` with `what_remains: [awaiting approval: sign-off gate]`.

## Step 4.2: Surface 1, the plan message

Emit as an ordinary markdown chat message (on T3 Code, per `<PLUGIN_ROOT>/shared/approval-gate.md` and `host-t3.md`), with the real contents in place of every marker:

````
## Design doc ready for sign-off: gov-design-sync

`<design doc>` will be rewritten in place. Coverage: <supported>/<claims> claims supported, probe passed both ways, consistency <PASS | not run>.

### What changed

<verbatim changes.md, including ## Removed when present>

### Diff

```diff
<verbatim diff output>
```

### Full new doc

<verbatim design_draft.md>

### AI-provenance

<verbatim provenance.md, still human_signoff: pending>

---
**Approve**: rewrite the doc in place and stamp the index · **Reject**: write nothing · or reply with feedback
````

Show the full doc as well as the diff: a reviewer who sees only changed lines can't tell whether the rest still reads right.

## Step 4.3: Surface 2, the selector

AskUserQuestion with one question, `The rebuilt design doc above is ready for your sign-off.`, header `Sign-off`, and exactly two options: **Approve** (rewrite the doc in place and stamp its index) and **Reject** (abort and write nothing to `docs/`).

## Step 4.4: Response handling

- **Approve** → set `human_signoff: <user>@<ISO>` in `provenance.md`. Append `, signed <user>` to the revision line the composer added to the draft. Add `- design doc rebuilt: <design doc> (<changes, one clause each>)` under `## Decisions` in `state.md`, then go to Step 5.1.
- **Reject** → `Status: aborted_by_user`. Write nothing to `docs/`, and leave the task files for the user.
- **Feedback** → send it to the composer in regenerate mode with the draft as the current doc, run the coverage check again from iteration 1, and re-emit the whole plan message from scratch.
- **No answer** → `Status: blocked`, keep `awaiting approval: sign-off gate`, and stop. A missing answer is never approval.

## Step 5.1: Rewrite in place

Dispatch `gov-artifact-writer` (model: **sonnet**):

```
Rewrite an approved design doc in place.

Mode: rewrite
Target: <PROJECT_ROOT>/<design doc> (it exists; keep its path and number)
Approved draft: <TASK_DIR>/design_draft.md
Provenance: <TASK_DIR>/provenance.md (human_signoff is a real signature; verify it)
Status set: <PLUGIN_ROOT>/skills/govern/references/status-vocabularies.md (keep the doc's current status unless it isn't in the design set)

Report the path and the status, then STATUS:.
```

`BLOCKED` or `NEEDS_CONTEXT` → fix what it names once; then escalate.

## Step 5.2: Add the missing back links

For each `link` row in `changes.md`, add a `- Part of:` line to that ADR's `## Links` section, linking `Design <NNNN>` to `../design/<file>`, with Edit, creating the section at the end of the file when there is none. This is the one change the skill makes to an ADR. It records where the decision is used and leaves the decision itself alone. The gate listed it under "What changed".

## Step 5.3: Stamp and verify

```bash
<SCRIPT> stamp <PROJECT_ROOT>/<design doc>
<SCRIPT> check <PROJECT_ROOT>/<design doc>
```

`check` has to print `ok:`. Findings → `Status: failed`, with the findings in `what_remains` and in the final block.

## Step 5.4: Journal, state and report

Append the journal entry:

```bash
mkdir -p "<PROJECT_ROOT>/.mz" && printf '### %s · gov-design-sync · <task_name> · decision\n\n- artifact: <design doc> (rewritten in place)\n- changes: <one clause each>\n- signed: <user>@<ISO>\n\n' \
  "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >>"<PROJECT_ROOT>/.mz/journal.md"
```

Emit the final block:

```
Design doc synced: <task_name>

Doc:       <design doc>
Changes:   <one clause each>
Coverage:  <supported>/<claims> claims · probe passed · consistency <PASS | not run>
Check:     <the ok: line>
Sign-off:  <user>@<ISO>
Next:      review and commit the doc<, plus the ADRs that got a Part of line>
```

Set `Status: complete`, `Phase: 5`, `phase_complete: true`, `what_remains: []`, and append the doc and any edited ADRs to `FilesWritten`.
