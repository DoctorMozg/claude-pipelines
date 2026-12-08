# Phase 3: Critique Loop

Full detail for the critique-loop phase. Covers parallel dispatch of four specialist critics per iteration, synthesis, revision, and exit conditions.

Before each critic wave, read `<PLUGIN_ROOT>/shared/review-isolation.md` and qualify the four execution paths with only their listed design inputs and lens references. Use fresh instances, never forks or resumes. Finish the independent critics before reporting isolation failures. An unavailable critic is not a returned passing lens; preserve available findings but do not synthesize an aggregate PASS or WCAG PASS, or advance the design gate, while any mandatory critic is unavailable.

## Goal

Iterate the draft until all four critics return `VERDICT: PASS` and the accessibility-specialist returns `WCAG_GATE: PASS`, or until `MAX_DESIGN_ITERATIONS` is hit.

## Constants (from SKILL.md)

- `MAX_DESIGN_ITERATIONS`: 5

## Initial state

Set `iteration = 1`. On a fresh review after user feedback or guidance, record the previous verdict and remaining findings under `## Notes` in `state.md`, clear active `LastVerdict` and `unresolved`, and regenerate iteration artifacts for the new cycle. Use only results from the new cycle in the next gate.

## Loop structure

```
loop:
  3.1  Dispatch 4 critics in parallel   → iter_<N>_*.md
  3.2  Dispatch synthesizer             → critique_<N>.md
  3.3  Read verdict block
  3.4  If AGGREGATE PASS → exit loop, go to Phase 4
  3.5  If FAIL and iteration < MAX → dispatch revision writer, iteration += 1, go to 3.1
  3.6  If FAIL and iteration == MAX → consult the advisor with a `guidance` request, then escalate via AskUserQuestion
```

## Step 3.1 — Parallel critic dispatch

Spawn **four agents in one message** (single tool-use block with four Agent calls):

Emit the pre-dispatch manifest right before the `Agent` calls on every iteration, and pass each role label as the call's `description`:

```
Dispatching design critics, iteration <N> — 4 agents in parallel
Purpose: critique the design draft from four specialist lenses
- ui-designer — layout and visual hierarchy
- ux-designer — flows and usability heuristics
- art-designer — color, type, and mood
- accessibility-specialist — WCAG contrast and accessibility
```

### ui-designer

Model: **opus**. Prompt:

```
You are critiquing a design draft from a visual-composition lens.

## Task Directory
<PROJECT_ROOT>/.mz/design/<task_name>/

## Iteration
<N>

## Read
- <PROJECT_ROOT>/.mz/design/<task_name>/design.md
- <PROJECT_ROOT>/.mz/design/<task_name>/wireframes.md

## Your Lens
Layout, grid, alignment, whitespace, visual hierarchy, density, scannability, balance, consistency. See your agent spec for detailed criteria.

## Output
Write to <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_ui-designer.md using the format from your agent spec. End with `VERDICT: PASS` or `VERDICT: FAIL`.
```

### ux-designer

Model: **opus**. Prompt:

```
You are critiquing a design draft from a UX flow and heuristics lens.

## Task Directory
<PROJECT_ROOT>/.mz/design/<task_name>/

## Iteration
<N>

## Read
- <PROJECT_ROOT>/.mz/design/<task_name>/design.md
- <PROJECT_ROOT>/.mz/design/<task_name>/wireframes.md

## Reference
Search <SKILL_DIR>/references/nielsen-heuristics.md for any heuristic you apply. Do not load the whole file.

## Your Lens
Task flows, IA, interaction patterns, microcopy, state coverage, cognitive load, Nielsen's 10 heuristics. For a design that will be built, check that the planned acceptance covers a normal user path with an observable outcome and a relevant adjacent or boundary case. See your agent spec for detailed criteria.

## Output
Write to <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_ux-designer.md using the format from your agent spec. End with `VERDICT: PASS` or `VERDICT: FAIL`.
```

### art-designer

Model: **opus**. Prompt:

```
You are critiquing a design draft from a color, type, and mood lens.

## Task Directory
<PROJECT_ROOT>/.mz/design/<task_name>/

## Iteration
<N>

## Read
- <PROJECT_ROOT>/.mz/design/<task_name>/design.md (focus on §6 Color System and §7 Typography)

## Your Lens
Color harmony (complementary, analogous, triadic, split-complementary, tetradic, monochromatic), palette balance, semantic color clarity, type pairing, type scale musicality, weight distribution, mood coherence. See your agent spec for detailed criteria.

## Output
Write to <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_art-designer.md using the format from your agent spec. End with `VERDICT: PASS` or `VERDICT: FAIL`.
```

### accessibility-specialist

Model: **opus**. Prompt:

```
You are critiquing a design draft from a WCAG 2.2 AA lens and owning the WCAG hard gate.

## Task Directory
<PROJECT_ROOT>/.mz/design/<task_name>/

## Iteration
<N>

## Read
- <PROJECT_ROOT>/.mz/design/<task_name>/design.md (focus on §6 Color System, §11 States, §12 Accessibility)
- <PROJECT_ROOT>/.mz/design/<task_name>/wcag-report.md

## Reference
Search <SKILL_DIR>/references/wcag-contrast-thresholds.md for thresholds and the contrast formula.

## Your Job
1. Re-compute every contrast ratio in wcag-report.md from scratch using the WCAG formula.
2. Emit `CONFLICT DETECTED:` if any reported ratio disagrees with your computation by more than 0.05.
3. Verify every text/background pair actually used in the design is present in the report. Missing pairs = `Critical:` finding.
4. Check keyboard nav, focus management, screen-reader semantics specifications.
5. Emit both `VERDICT: PASS|FAIL` (per-critic) and `WCAG_GATE: PASS|FAIL` (hard gate) on separate lines.

## Output
Write to <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_accessibility-specialist.md using the format from your agent spec.
```

All four critics are fully independent — they must be dispatched as **one message with four parallel Agent tool calls**, not sequentially.

## Step 3.2 — Synthesize

Once all four critics have reported, failed or been stopped, emit the post-wave rollup before dispatching the synthesizer:

```
Wave complete (design critics, iteration <N>) — <returned>/4 agents returned
- ui-designer: <VERDICT> — <summary, ≤8 words>
- ux-designer: <VERDICT> — <summary, ≤8 words>
- art-designer: <VERDICT> — <summary, ≤8 words>
- accessibility-specialist: <VERDICT>, WCAG_GATE <PASS|FAIL> — <summary, ≤8 words>
```

Critics end with a `VERDICT:` line instead of `STATUS:`, so a critic that returns no `VERDICT:` line is listed as `NO RETURN BLOCK` and counted as not returned.

Once all four critics return, spawn `design-critique-synthesizer` (model: **sonnet**):

```
You are synthesizing four critic outputs into a single action-item list and aggregate verdict.

## Task Directory
<PROJECT_ROOT>/.mz/design/<task_name>/

## Iteration
<N>

## Read
- <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_ui-designer.md
- <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_ux-designer.md
- <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_art-designer.md
- <PROJECT_ROOT>/.mz/design/<task_name>/iter_<N>_accessibility-specialist.md

## Your Job
Merge findings, resolve conflicts with lane ownership, compute the verdict block, and write <PROJECT_ROOT>/.mz/design/<task_name>/critique_<N>.md using the format from your agent spec.
```

## Step 3.3 — Read verdict block

Search `critique_<N>.md` for the verdict block:

```bash
grep -E '^(ui-designer|ux-designer|art-designer|accessibility-specialist|WCAG_GATE|AGGREGATE):' "<PROJECT_ROOT>/.mz/design/<task_name>/critique_<N>.md"
```

Parse the 6 lines. Store each PASS/FAIL value.

Emit a visible block:

```
Iteration <N> verdict:
  ui-designer:              <PASS|FAIL>
  ux-designer:              <PASS|FAIL>
  art-designer:             <PASS|FAIL>
  accessibility-specialist: <PASS|FAIL>
  WCAG_GATE:                <PASS|FAIL>
  AGGREGATE:                <PASS|FAIL>

Critical findings: <count>
```

## Step 3.4 — Handle AGGREGATE PASS

If `AGGREGATE: PASS` (all four critics PASS **and** WCAG_GATE PASS):

- Set `Phase: critique_passed` in `state.md`, save iteration count.
- Exit the loop, proceed to Phase 4 (Finalization).

## Step 3.5 — Handle AGGREGATE FAIL (iteration < MAX)

If any verdict is FAIL and `iteration < MAX_DESIGN_ITERATIONS`:

### 3.5.1 Dispatch the revision writer

Spawn `design-revision-writer` (model: **opus**) with:

```
You are applying critique action items to the current design draft.

## Task Directory
<PROJECT_ROOT>/.mz/design/<task_name>/

## Iteration
<N>

## Read
- <PROJECT_ROOT>/.mz/design/<task_name>/design.md
- <PROJECT_ROOT>/.mz/design/<task_name>/wireframes.md
- <PROJECT_ROOT>/.mz/design/<task_name>/wcag-report.md
- <PROJECT_ROOT>/.mz/design/<task_name>/critique_<N>.md

## Your Job
Apply every action item in critique_<N>.md. Touch only the flagged sections. Preserve untouched sections verbatim. If any §6 Color System hex value changes, regenerate wcag-report.md from scratch. Emit a change log and terminal STATUS: line per your agent spec.
```

### 3.5.2 Handle revision writer status

- `DONE` or `DONE_WITH_CONCERNS` → `iteration += 1`, loop back to Step 3.1.
- `NEEDS_CONTEXT` → consult the advisor first, as in `phases/intake_and_research.md`, and escalate only the missing piece it can't settle via `AskUserQuestion`, then re-dispatch the revision writer with added context. Do not increment iteration on context re-dispatch.
- `BLOCKED` → escalate to the user immediately. Offer options: accept current state, provide guidance, abort.

## Step 3.6 — Handle AGGREGATE FAIL at MAX iterations

If `iteration == MAX_DESIGN_ITERATIONS` and AGGREGATE is still FAIL:

**This orchestrator** (not a subagent) presents this gate. This step is interactive and must not be delegated.

**Pre-read**: Read `<PROJECT_ROOT>/.mz/design/<task_name>/critique_5.md` and capture the full contents into context.

**State**: write `state.md` with the artifact path and `what_remains: [awaiting approval: cap gate]`; `Status` stays `running`.

**Surface 1 — emit the plan message.** Output the verdict and unresolved findings verbatim as a normal markdown chat message (on T3 Code, per `<PLUGIN_ROOT>/shared/approval-gate.md` and `host-t3.md`). Emit the full verbatim contents of `<PROJECT_ROOT>/.mz/design/<task_name>/critique_5.md` — do not substitute a path, summary, or placeholder. Structure:

```
## Design critique cap reached — design-document

The design has hit the 5-iteration critique cap and still has unresolved findings.

Final verdict:
  ui-designer:              <status>
  ux-designer:              <status>
  art-designer:             <status>
  accessibility-specialist: <status>
  WCAG_GATE:                <status>

Unresolved findings (critique_5.md):

<verbatim critique_5.md contents>

---
**Accept** → finalize with unresolved findings noted  ·  **Abort** → stop  ·  reply with guidance to request a revision and fresh review
```

**Surface 2 — call AskUserQuestion.** A short selector — do not re-embed the critique in the question body:

- question: `The design has hit the iteration cap with unresolved findings. Choose how to proceed.`
- header: `Critique cap`
- options:
  - **Accept** — finalize the current state; log unresolved findings into `final-summary.md`, keep `Status: running`, set `Phase: critique_accepted` and `unresolved: <count>`, then go to Phase 4 with the caveat noted.
  - **Abort** — mark state `aborted_by_user`, stop.

**Response handling**:

- **Accept** → add `- critique accepted: .mz/design/<task_name>/critique_5.md` under `## Decisions` in `state.md`, remove the `awaiting approval` entry, log unresolved findings into `final-summary.md`, keep `Status: running`, set `Phase: critique_accepted` and `unresolved: <count>`, then go to Phase 4 with the caveat noted. The task isn't complete until the user approves there.
- **Abort** → mark state `aborted_by_user`, stop.
- **Any other reply (guidance)** → dispatch the revision writer with the user's action list. Reread the results. For changes that affect specialist findings, begin a fresh bounded review at `iteration = 1`. For wording edits, record why the existing findings still apply and return to the cap gate.
- **No answer** → set `Status: blocked`, keep `awaiting approval: cap gate`, stop. A missing answer is never approval.

Never run more than five iterations in a review cycle. Only explicit user guidance at the cap or a substantive change at finalization starts a new cycle.

## Sub-agent status handling

Four-status protocol applies to writer/revision-writer/synthesizer outputs (not critics, which emit VERDICT lines):

- `DONE` — proceed.
- `DONE_WITH_CONCERNS` — log to state.md and proceed.
- `NEEDS_CONTEXT` — re-dispatch with added context, do not increment loop counter.
- `BLOCKED` — escalate, never auto-retry.

Critics emit `VERDICT: PASS|FAIL` (and `WCAG_GATE:` for accessibility-specialist). They do not use the STATUS: protocol.

## State updates per iteration

After each loop step, update `state.md`:

```
schema_version: 2
Status: running
Phase: 3
PhaseName: critique_loop
Started: <timestamp from setup>
Iteration: <N>
FilesWritten:
  - ... (append critique_<N>.md and iter_<N>_*.md paths)
phase_complete: false
what_remains:
  - converge the critique loop to AGGREGATE PASS
  - run the finalization user approval gate
LastVerdict: |
  ui-designer:              <status>
  ux-designer:              <status>
  art-designer:             <status>
  accessibility-specialist: <status>
  WCAG_GATE:                <status>
  AGGREGATE:                <status>
```

## Notes

- Critic parallelism is load-bearing. Sequential critic dispatch triples latency and introduces ordering bias — never serialize them.
- The synthesizer is the only agent that writes `critique_<N>.md`. Do not let critics write to that filename.
- The revision writer is the only agent that modifies `design.md`, `wireframes.md`, and `wcag-report.md` inside the loop. Critics write only their own `iter_<N>_<agent>.md` files.
- `WCAG_GATE` is a separate axis from `VERDICT`. A critic can PASS (no Critical findings in its lane) while the accessibility-specialist's WCAG hard gate still FAILs — treat both axes independently when parsing.
