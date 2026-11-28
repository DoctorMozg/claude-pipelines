# Program Ledger: Keys, Tokens and the Child Table

## Keys

Every artifact a program records has a key, fixed at Gate 1 and used everywhere until Phase 7 replaces it with a real link:

| Key        | Artifact                                                              |
| ---------- | --------------------------------------------------------------------- |
| `D1`..`Dn` | one child ADR per decision in the ledger                              |
| `minor`    | the one ADR that groups the ledger's minor decisions, when it has any |
| `design`   | the design doc                                                        |
| `E1`..`En` | an accepted record that already exists and covers a decision          |

A decision the ledger marks with an existing record gets an `E` key instead of a `D` key, and no child is drafted for it.

## Link tokens

Drafts never contain real paths to unrecorded files, because numbers can still move. They use tokens:

- `{{gov:D3}}` wherever a draft or the design doc cites decision D3;
- `{{gov:design}}` in each child's `## Links` block, as `- Part of: {{gov:design}}`;
- `{{gov:E1}}` for an existing record. Its path is known, but the token keeps every citation in one form.

In Phase 7, `<SCRIPT> resolve <PROJECT_ROOT> <TASK_DIR>/map.tsv <files>` turns each token into a relative markdown link from the file it sits in, labeled `ADR-NNNN` or `Design NNNN`. A token with no map entry makes `resolve` fail, and the file is left as it was.

## map.tsv

One line per key, `KEY<TAB>path`, with the path relative to `PROJECT_ROOT`:

```
E1	docs/decisions/0002-webhook-dedupe.md
D1	docs/decisions/0007-wait-correlation.md
minor	docs/decisions/0010-minor-decisions.md
design	docs/design/0003-reply-service.md
```

Write the `E` lines at Gate 1. Write each `D`, `minor` and `design` line from the path the writer reports, never from the reserved number: a concurrent run can push a write to a higher number.

## The child table

`state.md` keeps one row per key under `## Children`:

```
| id | title | dir | artifact | weight | phase | verdict | number | existing |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| D1 | Wait correlation | children/D1 | adr-madr | heavy | discussing:2 | FAIL | 0007 | - |
| minor | Minor decisions | children/minor | adr-nygard | light | passed | PASS | 0010 | - |
| E1 | Webhook dedupe | - | adr | - | existing | - | 0002 | docs/decisions/0002-webhook-dedupe.md |
| design | Reply service | . | design | - | composed | - | 0003 | - |
```

`phase` moves through `planned`, `researched`, `routed`, `drafted`, `discussing:<N>`, `passed` or `unresolved`, `approved` and `recorded`. `existing` rows stay `existing`. `number` is the reserved number until Phase 7 and the written one after.

## A child's folder

`<TASK_DIR>/children/<key>/` holds, for that child:

- `research.md`: pointers to the program research and the topic files that belong to this decision;
- `routing.md`, `draft.md`, the critic files `discuss_<N>_*.md`, and `discussion_<N>.md` on the heavy path;
- `provenance.md`, written in Phase 7.

These names match the ones `govern`'s discuss phase reads and writes, so its prompts work with the child folder as their task directory.

## The minor-decisions ADR

Small, low-risk choices that need no ADR of their own (a formatter, a log library, a naming rule) share one Nygard ADR titled "Minor decisions". Its `## Decision` section is a table:

```
| Decision | Reason | Claims |
| --- | --- | --- |
| Pino for logs | structured JSON, already used by Fastify | C40 |
```

Each row is still a decision with its reason, so coverage holds. It takes the light critic path. A row that a critic or a coverage finding shows to be a real trade-off moves out of the table into a child of its own.
