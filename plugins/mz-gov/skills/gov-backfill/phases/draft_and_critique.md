# Phase 3: Draft, Full Critic Panel, Consistency and Coverage

Turn every approved decision into a grounded ADR draft, run `govern`'s full weight-scaled critic panel on every decision (full 4-critic heavy panel on every `heavy` ADR), check cross-ADR consistency within and across clusters, verify codebase coverage, and (when `WithDesign: yes`) compose and verify one covering design doc per semantic cluster. Nothing here writes to `docs/`.

## Inputs (from Phase 2)

- `<TASK_DIR>/ledger.md`, `rationale_notes.md`, `history/sources.md`, `discovery/*.md`, `map.tsv`.
- `## Clusters` and `## Backfill Decisions` in `state.md`, `WithDesign`, `ReviewerFamily`.

## Step 3.1: Route every `D` decision

Each `M_<cluster>` minor ADR needs no routing: it is `adr-nygard`, `light`.
For every `D` decision still at `planned`, dispatch `gov-router` (model: **sonnet**) in waves of at most **MAX_WAVE** (6) agents.

Emit a manifest before each wave:

```
Dispatching routing wave <k> — <N> agents in parallel
Purpose: route backfilled decisions to ADR template and critic weight
- gov-router — <D id>: <short title>
```

Use the routing prompt from `<PLUGIN_ROOT>/skills/govern/phases/propose.md` Step 2.1 with:

- Task directory: `<TASK_DIR>/decisions/<D id>/`
- Change to route: the decision's block from `<TASK_DIR>/ledger.md`, verbatim
- Overrides: `artifact: adr`, and `rich: true` when three or more options are in play or `Weight: heavy`
- Brief and research: `<TASK_DIR>/rationale_notes.md` (or `ledger.md` if none) and the discovery reports named in `Discovery sources`
- Algorithm: `<PLUGIN_ROOT>/skills/govern/references/artifact-router.md`

After each wave, emit the rollup:

```
Wave complete (routing <k>) — <returned>/<N> agents returned
- gov-router: <STATUS> — <D id> (<artifact>, <weight>)
```

Update each decision's `artifact`, `weight`, and `phase: routed` in `state.md`. Preserve the ledger's `heavy` hint whenever the router returns `light` solely because the decision is already made in code — backfill uses the full four-critic panel on every `heavy` architectural choice to surface tech debt, unstated assumptions, and reversibility risk. If `gov-router` returns `ARTIFACT: none`, fold that item into its cluster's minor decisions table and note the move for Gate 2.

## Step 3.2: Draft every ADR in dependency order

Read the ADR templates in full (`<PLUGIN_ROOT>/skills/govern/references/adr-nygard-template.md` and `adr-madr-template.md`). Process clusters and decisions in dependency order, skipping rows already `drafted`, `passed`, or `unresolved`:

For each `D` decision, write `<TASK_DIR>/decisions/<D id>/draft.md` (and create a short `<TASK_DIR>/decisions/<D id>/brief.md` + `research.md` pointing at its ledger block, rationale notes, and discovery source excerpts so `govern`'s critics have the exact files they expect):

- Ground every fact in the observed code (`path:line`) and history citations (`(history: <digest>, "<session/commit>")`).
- Where rationale came only from code (`code-only`), state clearly what is observed vs inferred and flag any unconfirmed assumption for the critics and human sign-off.
- Apply software decision drafting criteria from `<PLUGIN_ROOT>/skills/govern/phases/propose.md` Step 2.4 (affected callers/contracts, migration/rollback constraints, verification checks).
- Cite sibling, reused, or cross-cluster records strictly by token: `{{gov:D2}}`, `{{gov:E1}}`, `{{gov:M_K1}}`.
- End with `## Links`:
  - `- Cluster: <K id> — <domain>`
  - `- Part of: {{gov:design_<K id>}}` (only when `WithDesign: yes`)
  - `- Depends on: {{gov:<id>}}` for each dependency (within or across clusters)
  - `- Supersedes: <existing path>` if Gate 1 approved superseding a drifted record
- Status: `proposed` (advances to `accepted` in Phase 5 after human sign-off). Leave out the provenance fence; `gov-artifact-writer` embeds it in Phase 5.

For each cluster with minor decisions, write `<TASK_DIR>/decisions/M_<K id>/draft.md` per `<SKILL_DIR>/references/backfill-ledger.md`. Set each drafted row to `drafted` in `state.md`.

## Step 3.3: Full weight-scaled critic panel

Read `<PLUGIN_ROOT>/skills/govern/phases/discuss.md` and `<PLUGIN_ROOT>/shared/review-isolation.md` in full. Qualify fresh isolated critic instances for every dispatch; an unavailable required critic cannot supply a PASS.

Run each decision through its weight's critic path with `<TASK_DIR>/decisions/<id>/` as its task directory:

- **`heavy` decisions**: all four opus critics (`gov-critic-alternatives`, `gov-critic-reversibility`, `gov-critic-blast-radius`, `gov-critic-assumptions`) in parallel, followed by `gov-discussion-synthesizer` (model: **sonnet**). Under T3 Code, also run the optional cross-family critic per `discuss.md` and `<PLUGIN_ROOT>/shared/host-t3.md` unless `ReviewerFamily: claude`.
- **`light` decisions** (and `M_<K id>`): `gov-critic-quick` (model: **sonnet**).

Because backfilled choices are already in code, add one context line to each critic prompt:
`Context note: this ADR documents an existing implemented choice (backfill). Flag missing evidence, unstated assumptions, unexamined alternatives, hidden blast radius, or undocumented tech debt as Critical/Nit; do not reject solely because the choice is already deployed.`

Pack dispatches across decisions into waves of at most **MAX_WAVE** (6) agents (a heavy decision's four critics go together in one wave, light critics fill remaining slots, synthesizers run in the next wave). Emit a manifest before each wave and a rollup after:

```
Dispatching critic wave <k> — <N> agents in parallel
Purpose: full critic panel for backfilled ADRs (<ids>)
- gov-critic-alternatives — <D id>
- gov-critic-reversibility — <D id>
- gov-critic-blast-radius — <D id>
- gov-critic-assumptions — <D id>
- gov-critic-quick — <D id>
```

```
Wave complete (critic <k>) — <returned>/<N> agents returned
- <agent>: <VERDICT> — <id> (<summary>)
```

Apply `discuss.md` Step R between iterations (this orchestrator edits each failed `draft.md` in place and writes `draft_<N>.diff`). Cap at `MAX_DISCUSS_ITERATIONS` (4) per decision. Decisions still failing at the cap wait until other decisions finish; then escalate all capped decisions via AskUserQuestion (`header: "Cap"`, up to 4 per call: **Accept with unresolved** / **Abort** / free-text guidance). Unattended → mark `unresolved` and carry open findings to Gate 2.

## Step 3.4: Within-cluster and cross-cluster consistency

Read `<PLUGIN_ROOT>/shared/review-isolation.md` and qualify fresh `gov-critic-consistency` (model: **opus**) instances:

- If total ADRs (new + reused `E`) ≤ `MAX_CONSISTENCY_SET` (40): run one system-wide consistency dispatch.
- If total ADRs > `MAX_CONSISTENCY_SET`: run one consistency dispatch per semantic cluster `K1..Km` (in waves ≤ `MAX_WAVE`), **plus** a cross-cluster boundary pass over all ADRs that have cross-cluster `Depends on:` links or shared components.

Emit manifest and rollup whenever dispatching >1 consistency critic in parallel:

```
Dispatching consistency wave <k> — <N> agents in parallel
Purpose: check backfilled ADRs for conflicts, overlaps, and hidden dependencies
- gov-critic-consistency — <cluster or cross-cluster boundary>
```

```
Wave complete (consistency <k>) — <returned>/<N> agents returned
- gov-critic-consistency: <STATUS>, VERDICT <PASS | FAIL> — <scope>
```

On `FAIL`, apply fixes to affected drafts (structural fixes re-run one critic iteration for that decision) and re-check up to `MAX_CONSISTENCY_ITERATIONS` (6). At the cap, escalate via AskUserQuestion (`header: "Cap"`) or carry conflicts to Gate 2.

## Step 3.5: Codebase coverage check

Verify the drafted ADR set fully covers the existing system. Dispatch `pipeline-researcher` (model: **sonnet**) — one dispatch for small/medium repos, or parallel dispatches by top-level area (waves ≤ `MAX_WAVE`, with manifest and rollup) for large repos:

```
Audit whether this drafted backfill ADR set leaves any significant architectural choice in the codebase unrecorded.

Repository: <PROJECT_ROOT>
Scope: <Scope or assigned area>
Drafted and reused ADRs: <id | cluster | title | first sentence of decision, one per line>

Report only genuinely material architectural choices with code evidence (`path:line`) that no listed ADR covers or that a listed ADR only partially covers. Write your report to chat; do not edit files.
```

Write the coverage report to `<TASK_DIR>/coverage_code.md`.

- Zero material gaps → mark codebase coverage `PASS`.
- Material uncovered choices found → either fold minor items into their cluster's `M_<K id>`, or present a concise AskUserQuestion (`header: "Coverage"`) offering to add the missing ADR(s) to their cluster (reserving numbers and running Steps 3.1–3.4 for them) or carry them as disclosed gaps to Gate 2.

## Step 3.6: Optional per-cluster design docs (`WithDesign: yes`)

Skip this step when `WithDesign: no`.

When `WithDesign: yes`:

1. For each semantic cluster `K1..Km`, dispatch `gov-design-composer` (model: **opus**) (waves ≤ `MAX_WAVE`, with manifest and rollup) to compose `<TASK_DIR>/clusters/<K id>/design_draft.md` from that cluster's ADR drafts, reused `E` records, and givens, using `{{gov:<key>}}` tokens and `<PLUGIN_ROOT>/skills/govern/references/design-doc-template.md`.
1. Run `<PLUGIN_ROOT>/skills/gov-design-sync/references/coverage-check.md` (claim audit + blind bidirectional probe, waves ≤ `MAX_WAVE`, max `MAX_COVERAGE_ITERATIONS` = 6) on each cluster's `design_draft.md` against that cluster's ADR drafts. Fix doc-side gaps via composer regeneration and ADR-side gaps by amending the cluster's ADR (re-running its critic if structural).

## Step 3.7: Advance

Update every row in `## Clusters` (`phase: ready`) and `## Backfill Decisions` in `state.md`. Set `Phase: 4`, `PhaseName: draft_and_critique_complete`, `phase_complete: true`, `what_remains: ["Gate 2", "record"]`. Emit a concise Phase 3 summary (ADRs passed/unresolved, consistency result, codebase coverage result, and design doc coverage if `WithDesign: yes`), then read `<SKILL_DIR>/phases/signoff_and_record.md`.
