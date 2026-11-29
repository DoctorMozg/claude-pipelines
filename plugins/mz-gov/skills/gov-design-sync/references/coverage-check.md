# Coverage Check

Before each reviewer dispatch, read `<PLUGIN_ROOT>/shared/review-isolation.md`, qualify its runtime and permitted inputs, and use a new instance. Apply each mode's source boundary below; never share the private key with an answerer. If isolation is unavailable, finish the other independent checks, record that review as unavailable, and skip its dependent checks. Do not interpret missing evidence as a coverage gap or a clean result.

## Contents

- What it proves
- Inputs the caller supplies
- Wave 1: claim audit, questions, consistency
- Quote check on the audit
- Wave 2: blind answers
- Wave 3: grading
- The gate
- Sorting findings: doc fixes and gaps
- The gap report

## What it proves

A design doc built from ADRs passes when every statement in it is backed by an ADR or a given, and when the doc and its ADRs answer the same questions the same way. Two checks run together, because each misses what the other catches:

- The **claim audit** (`gov-coverage-auditor`) splits the doc into atomic claims and quotes the source for each. A script then checks that every quote really is in its file, so an agent can't fill a gap from what it knows.
- The **blind probe** (`gov-coverage-prober` and `gov-coverage-answerer`) asks questions in both directions. Questions the doc answers go to an answerer who sees only the ADRs and givens, and questions the ADRs answer go to one who sees only the doc. The first direction catches a statement no decision records. The second catches a decision the doc leaves out or contradicts.

`gov-critic-consistency` adds a third check when the set of ADRs changed: it reads the ADRs together and finds decisions that can't both hold.

## Inputs the caller supplies

- **Draft**: the design doc to check, in the task dir.
- **ADR files**: absolute paths of every ADR the draft's index lists.
- **Given sources**: the files the draft's `## Givens` section names.
- **Consistency**: whether to run `gov-critic-consistency`, and the ledger path if there is one.
- **Iteration**: `1` on the first pass, `2` after a round of doc fixes. Each pass writes under `<TASK_DIR>/coverage_<N>/`.
- **How ADR-side findings are handled**, which differs by caller: `gov-design-sync` reports them as gaps, while `gov-program` amends the ADR drafts.

## Wave 1: claim audit, questions, consistency

Emit the manifest, then dispatch in **one** message:

```
Dispatching coverage wave 1 — <2 or 3> agents in parallel
Purpose: claim audit, probe questions<, consistency>
- gov-coverage-auditor: claims of <draft>
- gov-coverage-prober: ask mode
- gov-critic-consistency: <n> ADRs together (when the caller asked for it)
```

`gov-coverage-auditor` (model: **opus**):

```
Check that the design doc says nothing its ADRs and givens don't support.

Design doc: <draft>
ADR files: <one absolute path per line>
Given sources: <one absolute path per line>
Project root: <PROJECT_ROOT> (write each source path in the TSV relative to it)
Output: <TASK_DIR>/coverage_<N>/coverage.md and <TASK_DIR>/coverage_<N>/coverage.tsv
```

`gov-coverage-prober` (model: **opus**):

```
Write the blind-probe questions for a design doc and its ADRs.

Mode: ask
Design doc: <draft>
ADR files: <one absolute path per line>
Question cap: <MAX_PROBE_QUESTIONS>
Output: <TASK_DIR>/coverage_<N>/questions_doc.md, <TASK_DIR>/coverage_<N>/questions_adr.md, <TASK_DIR>/coverage_<N>/answer_key.md
```

`gov-critic-consistency` (model: **opus**), when asked for:

```
Read these ADRs as one system and find decisions that can't both hold.

ADR drafts: <key=absolute path, one per line>
Ledger: <path | none: use each ADR's Links block and the design doc for the dependencies>
Givens: <the given sources>
Iteration: <N>
Output: <TASK_DIR>/coverage_<N>/consistency.md
```

When all have returned, emit the rollup:

```
Wave complete (coverage 1) — <returned>/<dispatched> agents returned
- gov-coverage-auditor: <STATUS>, VERDICT <PASS | FAIL>, <supported>/<claims> supported
- gov-coverage-prober: <STATUS>, <n> + <n> questions
- gov-critic-consistency: <STATUS>, VERDICT <PASS | FAIL>
```

Check that each output file exists before going on. A missing file counts as `BLOCKED` for that agent.

## Quote check on the audit

```bash
<SCRIPT> quotes <PROJECT_ROOT> <TASK_DIR>/coverage_<N>/coverage.tsv
```

Exit 3 lists `missing:` and `nofile:` rows. Each of those claims counts as `absent`, whatever the auditor said, and becomes a `Critical:` finding. Save the output to `<TASK_DIR>/coverage_<N>/coverage.quotes.txt`.

## Wave 2: blind answers

Two `gov-coverage-answerer` dispatches (model: **sonnet**) in one message, with a manifest and a rollup like wave 1's. Each gets only its own sources. The doc→ADR answerer never sees the draft, and the ADR→doc answerer never sees an ADR:

```
Answer these questions from the listed sources alone.

Questions: <TASK_DIR>/coverage_<N>/questions_doc.md
Sources (read only these): <the ADR files and the given sources, one absolute path per line>
Project root: <PROJECT_ROOT>
Output: <TASK_DIR>/coverage_<N>/answers_doc.md and <TASK_DIR>/coverage_<N>/answers_doc.tsv
```

The second dispatch takes `questions_adr.md`, the draft as its only source, and writes `answers_adr.md` and `answers_adr.tsv`.

Then run the quote check on both TSVs, saving `answers_doc.quotes.txt` and `answers_adr.quotes.txt` next to them.

## Wave 3: grading

`gov-coverage-prober` (model: **opus**), single agent:

```
Grade the blind answers against your answer key.

Mode: grade
Answer key: <TASK_DIR>/coverage_<N>/answer_key.md
Answers doc→ADR: answers_doc.md, answers_doc.tsv, quote check answers_doc.quotes.txt (all in <TASK_DIR>/coverage_<N>/)
Answers ADR→doc: answers_adr.md, answers_adr.tsv, quote check answers_adr.quotes.txt
Output: <TASK_DIR>/coverage_<N>/probe.md
```

## The gate

Coverage passes when all of these hold:

- every required review is qualified and complete under the isolation contract;
- the audit has zero `contradicted` or `absent` claims after the quote check;
- `probe.md` reads `VERDICT: PASS`;
- `consistency.md` reads `VERDICT: PASS`, when it ran.

Write the counts to `state.md` under `## Coverage` and emit them as a block: claims supported out of total, probe results per direction, the consistency verdict.

## Sorting findings: doc fixes and gaps

Every `Critical:` finding is fixed on one of two sides:

| Finding                                                                | Side   | Fix                                                                 |
| ---------------------------------------------------------------------- | ------ | ------------------------------------------------------------------- |
| An absent claim that no ADR should make (a stray detail, an overreach) | doc    | the composer cuts or rewords the sentence                           |
| An absent claim a listed given supports                                | doc    | the composer cites the given                                        |
| A claim cited to the wrong ADR                                         | doc    | the composer fixes the citation                                     |
| An ADR→doc question the doc can't answer                               | doc    | the composer adds the decision to the section it belongs in         |
| An absent claim the design needs, which no ADR records                 | ADR    | a decision is missing: a new ADR, or an addition to the closest ADR |
| A doc→ADR question no ADR answers, about something the doc must keep   | ADR    | the same                                                            |
| A contradicted claim                                                   | either | doc when the doc is wrong; ADR when the ADR is outdated             |
| A consistency finding                                                  | ADR    | the ADRs it names change                                            |

Write the doc-side findings to `<TASK_DIR>/coverage_<N>/fixes.md` and send them to the composer with the draft, in the mode the caller uses. Then run the whole check again as iteration `N + 1`. After **MAX_COVERAGE_ITERATIONS** rounds, any remaining finding escalates as a gap, whichever side it is on.

ADR-side findings go to the caller's handler, given under Inputs.

## The gap report

When gaps remain, emit this block, and never the sign-off message:

```
## Coverage gaps: <design doc>

Iteration <N> · claims <supported>/<total> · probe doc→ADR <n> gaps, ADR→doc <n> gaps · consistency <PASS | FAIL | not run>

| # | Finding | Side | Suggested fix |
| --- | --- | --- | --- |
| 1 | "<the doc's claim or the question>" | ADR | /govern <the decision to record> (Part of <design doc>) |
```

Each row quotes the finding's text and gives a fix the user can run. For an ADR-side gap that is a call to `/govern`, naming the design doc so the new ADR gets its `Part of:` line.
