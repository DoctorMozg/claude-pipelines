# Phase 2: Scan

Four checks that need a reader: conflicts between accepted ADRs, threads left open, choices the code makes that no record holds, and design docs whose statements their ADRs can't back. They run in waves of at most **MAX_WAVE** agents, and each wave gets a manifest before it starts and a rollup after it ends.

Read `<PLUGIN_ROOT>/shared/review-isolation.md` before isolated reviewer dispatches. Qualify consistency, thread and probe roles with only their explicit inputs, using fresh instances. Ordinary code research remains context-aware. If a review is unavailable, finish the independent checks, skip only its dependent work and list it under `## Checks not run`; never count it as a passing check or fabricate probe findings from missing answers. This report-only workflow may deliver an explicitly incomplete report.

## Inputs (from Phase 1)

- `<TASK_DIR>/facts.md`: the record list with statuses and dates, and the design docs.
- `CodeScan` from `state.md`.

## Step 2.1: Plan the dispatches

- **Consistency set**: every ADR whose status is `accepted`. Up to **MAX_CONSISTENCY_SET** → one dispatch. Above that → one dispatch per design doc, covering the accepted ADRs its index lists or that name it in `Part of:`, plus one dispatch for the ADRs no design doc claims, cut into groups of at most **MAX_CONSISTENCY_SET** in number order. Fewer than two accepted ADRs → skip it and note "fewer than two accepted ADRs" for the report.
- **Thread finder**: one dispatch over every record.
- **Code researcher**: one dispatch, unless `CodeScan: no`.
- **Probes**: one chain per design doc that cites at least one ADR, through its index or its links. Its ADR set is the ADRs it cites. Its folder is `<TASK_DIR>/probe_<doc file name without .md>/`.

## Step 2.2: Wave 1

Put the consistency dispatches, the thread finder, the code researcher and as many probers in ask mode as fit in **MAX_WAVE**. The probers that don't fit open wave 2. Emit the manifest, then dispatch in **one** message:

```
Dispatching validation wave 1 — <N> agents in parallel
Purpose: read the record set for conflicts, threads, unrecorded choices and probe questions
- gov-critic-consistency — <n> accepted ADRs<, cluster <design doc>>
- gov-thread-finder — <n> records
- pipeline-researcher — code against <n> records
- gov-coverage-prober — ask: <design doc>
```

`gov-critic-consistency` (model: **opus**):

```
Read these accepted ADRs as one system and find decisions that can't both hold.

ADRs: <label=absolute path, one per line>
Ledger: none: use each ADR's Links block and the design docs that cite it
Givens: none
Iteration: 1
Output: <TASK_DIR>/consistency.md (or consistency_<cluster slug>.md per cluster)
```

`gov-thread-finder` (model: **sonnet**):

```
List the open threads in a project's decision records.

Records: <absolute path | label | status | date, one per line>
Stale age: STALE_PROPOSED_DAYS days before <today, YYYY-MM-DD>
Output: <TASK_DIR>/threads.md
```

`pipeline-researcher` (model: **sonnet**):

```
Find the architectural choices this codebase makes that no decision record holds.

Repository: <PROJECT_ROOT>
Records: <label | title | the first sentence of its decision, one per line, for every record whose status is not superseded, rejected or deprecated>

A choice counts when someone picked it over a real alternative and changing it would take more than a small edit: a datastore, a queue or job system, an auth scheme, a framework, an API style, a deploy shape, a tenancy model, a major library. Skip formatting, naming and small helpers. For each choice give: what the code chose, the evidence (path and line, or the manifest entry), and the record that holds it, or `none`, or `partial: <label>` with what that record leaves out. Report only choices with evidence in the repository.
```

The researcher has no Write tool. Write its report verbatim to `<TASK_DIR>/code.md`.

`gov-coverage-prober` in ask mode (model: **opus**), per design doc:

```
Write the blind-probe questions for a design doc and its ADRs.

Mode: ask
Design doc: <absolute path>
ADR files: <the doc's ADR set, one absolute path per line>
Question cap: MAX_PROBE_QUESTIONS
Output: <probe folder>/questions_doc.md, <probe folder>/questions_adr.md, <probe folder>/answer_key.md
```

Rollup:

```
Wave complete (validation 1) — <returned>/<dispatched> agents returned
- gov-critic-consistency: <STATUS>, VERDICT <PASS | FAIL>, <n critical>
- gov-thread-finder: <STATUS>, <n> open
- pipeline-researcher: <STATUS>, <n> choices, <n> unrecorded
- gov-coverage-prober: <STATUS>, <design doc>, <n> + <n> questions
```

Check that each output file exists and each isolated review is qualified. A missing file may receive one fresh dispatch with corrected allowed inputs, then that check is recorded as not run. An unavailable isolation boundary is not retried unchanged.

## Step 2.3: Blind answers

For each design doc whose questions exist, two `gov-coverage-answerer` dispatches (model: **sonnet**). Pack them, and any probers left over from wave 1, into waves of at most **MAX_WAVE**, each with a manifest and a rollup. Use the answer prompt from `<PLUGIN_ROOT>/skills/gov-design-sync/references/coverage-check.md`, "Wave 2: blind answers", with the probe folder in place of `coverage_<N>/`:

- doc→ADR: `questions_doc.md`, with the doc's ADR set and the files its `## Givens` names as the only sources;
- ADR→doc: `questions_adr.md`, with the design doc as the only source.

Then run the quote check on both TSVs:

```bash
<SCRIPT> quotes <PROJECT_ROOT> <probe folder>/answers_doc.tsv
<SCRIPT> quotes <PROJECT_ROOT> <probe folder>/answers_adr.tsv
```

Save each output beside its TSV as `answers_doc.quotes.txt` and `answers_adr.quotes.txt`. An answer whose quote isn't found counts as unanswerable.

## Step 2.4: Grading

One `gov-coverage-prober` in grade mode (model: **opus**) per design doc, in waves of at most **MAX_WAVE**, using the grade prompt from `coverage-check.md`, "Wave 3: grading", with the probe folder's files. Output: `<probe folder>/probe.md`.

Each finding is sorted by its direction, using the probe's own words:

| Probe finding                         | Kind           | Severity | Next command                                   |
| ------------------------------------- | -------------- | -------- | ---------------------------------------------- |
| doc→ADR contradicting                 | `design-gap`   | Critical | `/govern <the decision>` or `/gov-design-sync` |
| doc→ADR unanswerable                  | `design-gap`   | Warning  | `/govern <the decision>, Part of <design doc>` |
| ADR→doc contradicting or unanswerable | `stale-design` | Critical | `/gov-design-sync <design doc>`                |

A contradiction goes to `/govern` when the ADR looks outdated, and to `/gov-design-sync` when the doc does. Say which one you picked and why.

## Step 2.5: Advance

Append every output file to `FilesWritten`. Update `state.md`: `Phase: 3`, `phase_complete: true` for Phase 2, `what_remains: ["report"]`, and a `## Checks not run` list for every check that was skipped or failed. Read `phases/report.md`.
