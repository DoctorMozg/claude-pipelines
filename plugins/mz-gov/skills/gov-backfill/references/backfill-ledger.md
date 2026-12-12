# Backfill Ledger, Tables and Token Rules

Reference for `/gov-backfill` state tracking, cross-cluster link tokens, and resume semantics. Read in Phase 2 and after any context compaction.

## State Tables in `state.md`

Keep `## Decisions` in `state.md` exclusively for the `mz-memory` completion harvest (`- <title> → <path> (signed <user>)`). Track backfill work under two dedicated tables:

### `## Clusters`

| cluster | domain                   | decisions  | minor_key | design_key | phase    | signoff  | design_number |
| ------- | ------------------------ | ---------- | --------- | ---------- | -------- | -------- | ------------- |
| K1      | Persistence & Data Model | D1, D2, D3 | M_K1      | design_K1  | drafted  | pending  | 0001          |
| K2      | Auth & Security          | D4, D5     | —         | design_K2  | approved | approved | 0002          |

- `minor_key`: `M_<cluster>` if the cluster has minor decisions, else `—`.
- `design_key` and `design_number`: `design_<cluster>` and reserved `NNNN` when `WithDesign: yes`, else `—`.
- `phase`: `planned` → `drafting` → `critiqued` → `consistent` → `composed` (if `WithDesign: yes`) → `ready` → `recorded` (or `dropped`).
- `signoff`: `pending` → `approved` | `rejected: <reason>` | `dropped`.

### `## Backfill Decisions`

| id   | cluster | title                     | dir            | artifact   | weight | phase  | verdict | number | existing                     |
| ---- | ------- | ------------------------- | -------------- | ---------- | ------ | ------ | ------- | ------ | ---------------------------- |
| D1   | K1      | Primary Postgres store    | decisions/D1   | adr-madr   | heavy  | passed | PASS    | 0001   | —                            |
| M_K1 | K1      | Minor persistence choices | decisions/M_K1 | adr-nygard | light  | passed | PASS    | 0004   | —                            |
| E1   | K1      | Existing Redis cache ADR  | —              | —          | —      | reused | —       | 0000   | docs/decisions/0001-redis.md |

- `phase`: `planned` → `routed` → `drafted` → `discussing:<N>` → `passed` | `unresolved` → `recorded` (or `reused` / `dropped`).
- `dir`: path relative to `<TASK_DIR>/`.

## Cross-Cluster Link Tokens and `map.tsv`

Numbers can shift on write collisions, and decisions often depend on decisions in other semantic clusters. Never hardcode relative `docs/` paths in drafts. Instead cite every artifact by token:

- Decisions: `{{gov:D1}}`, `{{gov:D12}}`
- Per-cluster minor ADR: `{{gov:M_K1}}`
- Reused existing records: `{{gov:E1}}`
- Optional per-cluster design docs (`WithDesign: yes`): `{{gov:design_K1}}`

`<TASK_DIR>/map.tsv` maps each token key to its project-root-relative path (`key<TAB>docs/...`):

```tsv
E1	docs/decisions/0001-redis.md
D1	docs/decisions/0002-primary-postgres-store.md
M_K1	docs/decisions/0005-minor-persistence-choices.md
design_K1	docs/design/0001-persistence-and-data-model.md
```

Populate `E` rows right after Gate 1, and append each `D`, `M_<cluster>`, and `design_<cluster>` row as `gov-artifact-writer` writes it in Phase 5. Then run `<PROGRAM_SCRIPT> resolve <PROJECT_ROOT> <TASK_DIR>/map.tsv <all written files and updated E records>` so every cross-ADR and cross-cluster link resolves cleanly.

## Minor Decisions ADR Shape

When a cluster `K<n>` has one or more rows in `## Minor decisions`, write `<TASK_DIR>/decisions/M_K<n>/draft.md` as a `light` `adr-nygard` ADR titled `Minor Decisions: <cluster domain>` containing a summary table:

| Decision | Choice               | Reason / Evidence                            |
| -------- | -------------------- | -------------------------------------------- |
| Logging  | Pino structured JSON | `src/log.ts:12`; already paired with Fastify |

## Resume Rules

On `resume[:<task_name>]`:

1. Read `state.md` and `ledger.md` first.
1. Phase 1: re-dispatch only slices whose `discovery/<slice>.md` file is missing.
1. Phase 2: if Gate 1 is unapproved, re-present Gate 1 verbatim.
1. Phase 3: skip decisions already `passed` or `unresolved`; resume `planned`/`routed`/`drafted`/`discussing:<N>` rows, then run consistency and coverage if not yet complete.
1. Phase 4 (Gate 2): skip clusters already marked `signoff: approved` or `signoff: dropped` in `## Clusters`; resume at the first cluster with `signoff: pending` or `rejected`.
1. Phase 5: skip decisions already `recorded` in `map.tsv`, write remaining artifacts, then run `resolve`, `graph`, and (if `WithDesign: yes`) `stamp` and `check`.
