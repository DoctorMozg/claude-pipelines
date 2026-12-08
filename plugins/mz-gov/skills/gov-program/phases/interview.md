# Phase 1: Interview and Program Research

Find out what the user wants from the architecture, then learn what the code already does, how existing products solve the same problem, and how the outside platforms behave, before anything is proposed. Nothing here writes to `docs/`.

## Inputs (from Phase 0)

- `Entry` and the goal text or source path, from `state.md`.

## Step 1.1: Read before asking

Read enough to ask good questions, and never ask what these answer:

- `CLAUDE.md` and the README at `PROJECT_ROOT`.
- The existing records: Glob `docs/decisions/*.md` and `docs/design/*.md`, and Grep each for its title and status. Note the ones on the goal's subject, and any design doc with a `## Decision index` that already covers it.
- The code the goal names: modules, libraries, config, and what exists today.
- From entry: the source in full. Note its sections and any decision it states without a reason.

## Step 1.2: Ask

List what the program needs and the goal or source leaves open, and consult the advisor first per `<PLUGIN_ROOT>/shared/advisor.md` with a `questions` request: the goal, the open points and the key lines of the records and code found so far. Settle ANSWERED points into the brief yourself, and ask only USER_DECISION and UNKNOWN ones with its recommendation first as "(Recommended)"; skip the consult under `advisor:off`. Ask what remains in **one** AskUserQuestion call of at most **MAX_QUESTIONS** questions. This is an input collector, not a gate: no plan message, no Approve or Reject. Each question offers two to four concrete options, the most likely first.

| Header        | Ask when                                   | Options                                                                                                                                                                                                                                                |
| ------------- | ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Stage`       | Always, unless the text settles it         | Goal entry: **Help me design it**: options weighed per decision · **Mostly decided**: record the choices, with critics · From entry: **Record it as written**: critics may flag, not replace · **Rework it**: a better option may replace the source's |
| `Priorities`  | Unless the text states the criteria        | Two to four criteria that fit, such as operating cost, latency, team familiarity or reversibility; `multiSelect: true`                                                                                                                                 |
| `Constraints` | The code or the text hints at fixed limits | The limits found, such as "stay on Postgres", "one deployable", "no new paid service"; `multiSelect: true`                                                                                                                                             |
| `Related`     | Step 1.1 found records on the subject      | **Reuse `<records>`**: they cover their decisions · **Supersede them** · **Unrelated**                                                                                                                                                                 |

Nothing open → skip the call and say so in one line. Unattended, no AskUserQuestion, or the call denied → put every open point under `## Assumptions` with the most likely answer (the advisor's ANSWERED items count as answers, its USER_DECISION recommendations are not applied); Gate 1 still needs a person, so the run stops there.

## Step 1.3: Write the brief

Write `<TASK_DIR>/brief.md`: the goal or source path, `## Answers` (each question and answer, plus `Stage`), `## Related records` with paths and statuses, `## Constraints`, and `## Assumptions`. Append it to `FilesWritten`.

## Step 1.4: Program research

Pick the outside questions the whole architecture depends on, each tagged with a kind:

- `prior-art`: how existing products or open-source projects solve this problem, such as "how comment-to-DM tools correlate a DM reply with the flow waiting for it";
- `api`: how an outside API or platform the goal names actually behaves, such as "Meta Send API rate limits, idempotency and messaging windows".

At most **MAX_PROGRAM_RESEARCHERS**. `options` questions come later, per decision, once the ledger exists. A goal that touches no outside product or platform needs none; say so. With no web tools in the session, dispatch only the code researcher and list each outside question under `## Gaps` in `research.md`.

Emit the manifest, then dispatch in **one** message:

```
Dispatching program research — <N> agents in parallel
Purpose: facts behind the architecture in brief.md
- pipeline-researcher — the code the goal touches
- pipeline-web-researcher — <kind>: <topic, ≤6 words>
```

`pipeline-researcher`:

```
Research the code behind an architecture that is about to be designed as a set of decisions.

Goal and the user's answers: <TASK_DIR>/brief.md
Repository: <PROJECT_ROOT>

Report: what exists today for this goal, with paths; the modules, data and interfaces a design would touch; constraints the code sets (versions, formats, tests that pin behavior); and earlier decisions visible in code or docs. Cover only what the brief makes relevant.
```

Each `pipeline-web-researcher`:

```
Research one question an architecture depends on, against primary sources.

Goal and the user's answers: <TASK_DIR>/brief.md
Kind: <prior-art | api>
Question: <the question, as a researcher would search it>

For prior-art, name the products or projects and how each solves it, with links. For api, report documented behavior, limits and failure modes, with links to the provider's docs. Give a confidence level per finding and mark what you could not confirm.
```

When all have returned, emit the rollup:

```
Wave complete (program research) — <returned>/<dispatched> agents returned
- pipeline-researcher: <STATUS> — code
- pipeline-web-researcher: <STATUS> — <kind>: <topic>
```

Write `<TASK_DIR>/research.md`: `## Code`, then one `## <Kind>: <topic>` section per web researcher, each report verbatim. A researcher that returns nothing usable is dispatched once more; if it fails again, add a `## Gaps` line and a `## Lessons` line in `state.md`, and go on. Never fill a gap from memory. Append `research.md` to `FilesWritten`.

## Step 1.5: Questions the research raises

When the research turns up something only the user can settle, such as a platform limit that rules out what the goal assumed, consult the advisor on it first, then ask the rest in **one** more AskUserQuestion call of at most **MAX_QUESTIONS**, and add the answers to `brief.md`. Unattended → record each under `## Assumptions` with your default.

## Step 1.6: Advance

Update `state.md`: `Phase: 2`, `phase_complete: true` for Phase 1, `what_remains` ("decompose", "Gate 1", "children", "compose", "coverage", "Gate 2", "record"). Emit a short block with the stage and the research sections written, then read `phases/decompose.md`.
