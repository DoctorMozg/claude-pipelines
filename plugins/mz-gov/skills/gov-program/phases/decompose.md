# Phase 2: Decompose, Gate 1

Turn the architecture into the list of decisions it rests on, and let the user approve that list, and the research it calls for, before any child is drafted. A decision missed here comes back later as a coverage gap, so this gate is where the shape of the program is settled.

## Inputs (from Phase 1)

- `<TASK_DIR>/brief.md` and `<TASK_DIR>/research.md`.
- `Entry` in `state.md`.

## Step 2.1: The source

**From entry**: the source is the file `$ARGUMENTS` named. Use it as it is.

**Goal entry**: draft `<TASK_DIR>/proposal.md` from the brief and the research. It is the architecture as one narrative: the components and their boundaries, the data and where it lives, the main flows, how failures, duplicates and load are handled, and the cross-cutting concerns. For each choice, state the option picked, why, and what it was picked over, citing the research section it rests on. Where the research leaves a choice open, write it as an open choice with the options, rather than picking one. Follow the section order of `<PLUGIN_ROOT>/skills/govern/references/design-doc-template.md`, leaving out its last three sections. Append it to `FilesWritten`.

## Step 2.2: Dispatch the decomposer

`gov-decomposer` (model: **opus**), single agent:

```
Split this architecture into the decisions it rests on.

Source: <proposal.md | the from: path>
Brief: <TASK_DIR>/brief.md
Program research: <TASK_DIR>/research.md
Existing records: <each related record from the brief, with its path and status, or none>
Output: <TASK_DIR>/ledger.md
```

`DONE` → go on. `DONE_WITH_CONCERNS` → carry its note to the gate. `NEEDS_CONTEXT` → supply it once. `BLOCKED` → show the reason and stop as `blocked`.

## Step 2.3: Check the ledger

Read `ledger.md` and work out:

- **Children**: one `D` key per decision without an existing record, one `minor` key when the minor table has rows, and one `E` key per decision an existing accepted record covers. More than **MAX_CHILDREN** `D` keys → the gate proposes splitting into two programs along the ledger's dependencies, with the first half's decisions listed.
- **Research plan**: the ledger's topics. Past **MAX_PROGRAM_WEB_TOPICS**, keep the topics that serve `heavy` decisions first and move the rest to `## Gaps` in `state.md`.
- **One decision only** → the gate says so and recommends `/govern` with `Part of` instead, since a program of one adds nothing.

## Step 2.4: Gate 1

Write `state.md` first, with `what_remains: [awaiting approval: Gate 1]`. This orchestrator presents the gate; no subagent does.

**Surface 1**, an ordinary markdown chat message (on T3 Code, per `<PLUGIN_ROOT>/shared/approval-gate.md` and `host-t3.md`) with real contents in place of every marker:

```
## Decision ledger ready for review: gov-program

<n> claims · <n> decisions as child ADRs (+ <n> minor in one ADR) · <n> existing records reused · <n> givens · <n> items move out

### Planned artifacts

| Key | Title | Weight | Research | Existing record |
| --- | --- | --- | --- | --- |

### Research plan

| Topic | Kind | Question | For |
| --- | --- | --- | --- |

Over the cap (listed as gaps, not researched): <topics, or none>

### Ledger

<verbatim ledger.md>

---
**Approve**: reserve the numbers and start the research and drafts · **Reject**: stop here · or reply with changes (merge, split or drop decisions, add or cut topics)
```

**Surface 2**: AskUserQuestion with one question, `The decision ledger above is ready for review.`, header `Gate 1`, and exactly two options: **Approve** (reserve numbers and draft the children) and **Reject** (stop, nothing drafted).

- **Approve** → Step 2.5.
- **Reject** → `Status: aborted_by_user`, and stop.
- **Feedback** → dispatch the decomposer again with the feedback appended under `## Changes requested`, then re-run Step 2.3 and re-emit the whole gate from scratch.
- **No answer** → `Status: blocked`, keep the `awaiting approval` entry, and stop.

## Step 2.5: Reserve and set up

1. Reserve the numbers: `<SCRIPT> reserve <PROJECT_ROOT>/docs/decisions <count of D keys plus minor>` and `<SCRIPT> reserve <PROJECT_ROOT>/docs/design 1`. Assign the ADR numbers in ledger order, dependencies first, with `minor` last.
1. Fill the `## Children` table in `state.md`, one row per key, every `D` and `minor` row at `planned`, as `<SKILL_DIR>/references/program-ledger.md` describes.
1. Write `<TASK_DIR>/map.tsv` with one line per `E` key and its existing path.
1. Add `- Gate 1 approved: <n> children, <n> topics` under `## Decisions` in `state.md`, set `Phase: 3`, `phase_complete: true`, and read `phases/children.md`.
