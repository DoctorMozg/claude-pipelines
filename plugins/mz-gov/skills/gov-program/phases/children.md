# Phase 3: Children

Each decision in the approved ledger becomes a child ADR draft: researched, routed, drafted and put through `govern`'s critics. The children are then read together for conflicts. Nothing here writes to `docs/`.

## Inputs (from Phase 2)

- `<TASK_DIR>/ledger.md`, `brief.md`, `research.md`, `map.tsv`.
- The `## Children` table in `state.md`, every `D` and `minor` row at `planned`.

## Step 3.1: Per-decision research

The Gate 1 research plan lists topics `R1..Rn`, each with a kind (`options`, `prior-art` or `api`) and the decisions it serves. Dispatch one `pipeline-web-researcher` per topic, at most **MAX_WAVE** per message, the next wave only after the previous one has returned. Each wave gets a manifest and a rollup:

```
Dispatching decision research wave <k> — <N> agents in parallel
Purpose: the per-decision topics approved at Gate 1
- pipeline-web-researcher — R<n> <kind>: <topic, ≤6 words> (for D<n>, D<m>)
```

Each dispatch:

```
Research one question a design decision depends on, against primary sources.

Decision context: <TASK_DIR>/ledger.md, decisions <keys>
Goal and the user's answers: <TASK_DIR>/brief.md
Kind: <options | prior-art | api>
Question: <the topic's question>

For options, name the current choices and compare them on the brief's priorities, with versions and dates. For prior-art, name the products or projects and how each solves it. For api, report documented behavior, limits and failure modes. Link every source, give a confidence level per finding, and mark what you could not confirm.
```

```
Wave complete (decision research <k>) — <returned>/<dispatched> agents returned
- pipeline-web-researcher: <STATUS> — R<n>
```

Write each report verbatim to `<TASK_DIR>/research/R<n>-<slug>.md`. A failed topic is dispatched once more; if it fails again it goes under `## Gaps`, and the decisions it served carry that gap into their drafts as `<unconfirmed: R<n>>`. Never fill it from memory.

Then write each child's `<TASK_DIR>/children/<key>/research.md`: the program research sections it relies on and its topic files, as paths. Set those rows to `researched`.

## Step 3.2: Route each child

`minor` needs no routing: it is `adr-nygard`, `light`. For each `D` child, dispatch `gov-router` (model: **sonnet**), in waves of at most **MAX_WAVE** with a manifest and rollup, using the prompt from `govern`'s Phase 2 Step 2.1 with these values:

- Task directory: `<TASK_DIR>/children/<key>/`.
- Change to route: the ledger's decision block for this key, verbatim.
- Overrides: `artifact: adr`, since every child is an ADR, and `rich: true` when the decision lists three or more options.
- Brief and research: `<TASK_DIR>/brief.md` and the child's `research.md`.
- Algorithm: `<PLUGIN_ROOT>/skills/govern/references/artifact-router.md`.

Record `artifact` and `weight` in each row and set it to `routed`. The router's weight replaces the ledger's hint, since it runs govern's selection rules on the full decision; list each change from the weight shown at Gate 1 for Gate 2. A router that answers `ARTIFACT: none` is saying the decision has one sensible option: move it into the minor table, and show the move at Gate 2.

## Step 3.3: Draft each child

Draft the children in dependency order, so each one can rest on drafts it depends on. For each, read the template the router picked in full, and write `<TASK_DIR>/children/<key>/draft.md`:

- Fill every section from the ledger's decision, the brief, the program research and the child's topic files. The options are the ones the ledger and the research name.
- Apply the software decision drafting criteria in `<PLUGIN_ROOT>/skills/govern/phases/propose.md` Step 2.4 so the child preserves affected contracts, acceptance checks, and any material benchmark or migration constraints.
- State every claim the ledger says this decision backs. The design doc will cite this ADR for them, and coverage fails on any it can't find here.
- Cite research as `(research: <file>, "<section>")` where a fact comes from it.
- Cite a sibling or an existing record only by token: `{{gov:D2}}`, `{{gov:E1}}`.
- End with `## Links`: `- Part of: {{gov:design}}`, a `- Depends on:` line per decision it depends on, and a `- Supersedes:` line when the brief says it replaces an existing record.
- Status `proposed`. Leave out the provenance fence; the writer adds it in Phase 7.

Before writing a child, reread the titles and decision sentences of its siblings from the ledger, and the drafts it depends on, so it doesn't decide again what a sibling decides. For `minor`, write the table `program-ledger.md` describes, one row per minor decision. Set each row to `drafted`.

## Step 3.4: Critics

Read `<PLUGIN_ROOT>/skills/govern/phases/discuss.md` in full. Each child runs the path its weight picks there: the light path's `gov-critic-quick`, or the heavy path's four critics followed by `gov-discussion-synthesizer`, each on the model its definition pins. Use its prompts with the child's folder as the task directory, so every file it names lands in `<TASK_DIR>/children/<key>/`.

Pack the children's critics into waves of at most **MAX_WAVE** agents. A heavy child's four critics go in one wave together, and its synthesizer goes in the next wave. Light children fill the remaining slots. Each wave's manifest and rollup name the child next to each agent:

```
Dispatching critic wave <k> — <N> agents in parallel
Purpose: discussion iteration for <keys>
- gov-critic-quick — D3
- gov-critic-alternatives — D1
```

After each wave, apply `discuss.md`'s rules per child. A heavy child's verdict and revision come from its `discussion_<N>.md`, so it is revised only after its synthesizer has returned, never from the four critic files alone. A pass sets the row to `passed`, and a fail revises that child's `draft.md` and queues its next iteration for a later wave, as `discussing:<N>`.

Revise as `discuss.md` Step R describes: this orchestrator edits each failed child's `draft.md` itself and writes its `draft_<N>.diff`. Edits for several children can go in one message. Never hand a revision to a `fork` or any other subagent that inherits this conversation, because each copy re-reads the whole run's context. A child at **MAX_DISCUSS_ITERATIONS** without a pass waits. When no other child has work left, ask once for all the waiting children with the escalation options in `discuss.md`, one question per child, in calls of at most 4 questions. Unattended, no AskUserQuestion, or the call denied → don't ask in chat and stop: mark them `unresolved` and carry their open findings to Gate 2, which still needs a person.

## Step 3.5: Consistency across the children

Read `<PLUGIN_ROOT>/shared/review-isolation.md` and qualify a new consistency reviewer for the listed drafts, records, ledger and givens. If unavailable, finish other independent child work and report the missing check without a consistency PASS; do not advance to composition as though it succeeded. Earlier child critics use the same contract through govern's discussion phase.

When every child is `passed` or `unresolved`, dispatch `gov-critic-consistency` (model: **opus**), single agent:

```
Read these ADR drafts as one system and find decisions that can't both hold.

ADR drafts: <key=absolute path of each child's draft.md, plus each E record's path>
Ledger: <TASK_DIR>/ledger.md
Givens: <TASK_DIR>/brief.md, <TASK_DIR>/research.md and the topic files
Iteration: <N>
Output: <TASK_DIR>/consistency_<N>.md
```

`VERDICT: PASS` → Step 3.6. `FAIL` → apply each fix it names to the drafts it names. A fix that changes what a child decides is structural: that child gets one more critic iteration in a wave of its own. Wording and link fixes are not. Then dispatch the critic again as iteration `N + 1`, up to **MAX_CONSISTENCY_ITERATIONS**. At the cap, escalate with AskUserQuestion: accept the conflicts and carry them to Gate 2, give guidance, or abort. Unattended, no AskUserQuestion, or the call denied → carry the conflicts to Gate 2 as open findings, since nothing is recorded before it.

A fix that needs an `E` record to change can't be made here: it is a gap, carried to Gate 2 with a suggested `/govern` to supersede that record.

## Step 3.6: Advance

Update `state.md`: every child's row, `Phase: 4`, `phase_complete: true` for Phase 3, `what_remains`. Emit a block with each child's key, artifact, weight, iterations and verdict, then read `phases/compose.md`.
