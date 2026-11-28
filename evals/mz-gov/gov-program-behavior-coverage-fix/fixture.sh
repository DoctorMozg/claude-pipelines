#!/usr/bin/env bash
set -euo pipefail
# A program resumed at Phase 5 whose design draft claims an S3 archive that no ADR records.
# Eval workspaces aren't git repositories, and the skill resolves .mz/ through git.
git init -q
git -c user.name=eval -c user.email=eval@example.invalid commit -q --allow-empty -m init

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/brief.md <<'MD'
# Brief: comment-reply service

Goal: design the comment-reply service that answers Instagram comments with automated private replies.

## Answers

- Stage: Help me design it
- Priorities: operational simplicity, reliability
- Constraints: one repository, Postgres already in use

## Related records

none

## Constraints

- G1: The service runs as two process roles, `web` (receives webhooks) and `worker` (runs automations), deployed from one repository.
- G2: Meta redelivers a webhook when it gets no 200 response within 20 seconds, so the same comment event can arrive several times.

## Assumptions

none
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service/children/D1
cat >.mz/task/2026_11_27_gov-program_reply_service/children/D1/discuss_1_quick.md <<'MD'
# Quick Governance Critic — iter 1

## Summary
A simple, reversible storage decision with two honest options.

VERDICT: PASS
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service/children/D1
cat >.mz/task/2026_11_27_gov-program_reply_service/children/D1/draft.md <<'MD'
# <NNNN>. Store automation runs in Postgres

## Status

Proposed.

## Context

Both process roles must read and write automation runs, and the worker restarts on every deploy (research: research.md, "Code").

## Decision

We will store automation runs in the Postgres database that `web` and `worker` already share. The worker keeps no run state in memory between jobs; everything it needs is reloaded from Postgres.

We rejected SQLite because two processes writing the same file contend on one write lock.

## Consequences

A worker restart loses no run state.

## Links

- Part of: {{gov:design}}
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service/children/D1
cat >.mz/task/2026_11_27_gov-program_reply_service/children/D1/research.md <<'MD'
- .mz/task/2026_11_27_gov-program_reply_service/research.md, "Code"
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service/children/D1
cat >.mz/task/2026_11_27_gov-program_reply_service/children/D1/routing.md <<'MD'
ARTIFACT: adr-nygard
WEIGHT: light
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service/children/D2
cat >.mz/task/2026_11_27_gov-program_reply_service/children/D2/discuss_1_quick.md <<'MD'
# Quick Governance Critic — iter 1

## Summary
A simple, reversible storage decision with two honest options.

VERDICT: PASS
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service/children/D2
cat >.mz/task/2026_11_27_gov-program_reply_service/children/D2/draft.md <<'MD'
# <NNNN>. Deduplicate comment webhooks with a unique key

## Status

Proposed.

## Context

Meta redelivers a webhook that gets no 200 response within 20 seconds (research: research.md, "Api: Meta webhooks").

## Decision

We will insert each comment event with `UNIQUE(platform, external_id)` and `INSERT ... ON CONFLICT DO NOTHING`. An insert that affects no row is a duplicate and is acknowledged with 200 without starting a run.

We rejected a Redis set of seen ids because the deployment has no Redis and it would add a second datastore.

## Consequences

Duplicates are dropped at the database.

## Links

- Part of: {{gov:design}}
- Depends on: {{gov:D1}}
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service/children/D2
cat >.mz/task/2026_11_27_gov-program_reply_service/children/D2/routing.md <<'MD'
ARTIFACT: adr-nygard
WEIGHT: light
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/consistency_1.md <<'MD'
# Consistency review: iteration 1

ADRs: 2 · pairs compared: 1 · findings: 0 critical, 0 nit

VERDICT: PASS
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/design_draft.md <<'MD'
# Design: comment-reply service

## Context and scope

The service answers Instagram comments with automated private replies. It runs as two process roles, `web` and `worker`, from one repository (G1).

## Goals and non-goals

- Goal: never start two runs for one comment, although Meta redelivers webhooks (G2).

## Givens

- G1: two process roles, `web` and `worker`, from one repository (source: brief.md)
- G2: Meta redelivers a webhook that gets no 200 within 20 seconds (source: research.md)

## The actual design

Runs live in the Postgres database both roles share, and the worker keeps no run state in memory ({{gov:D1}}).

Each comment event is inserted with a unique `(platform, external_id)` key; a duplicate insert affects no row and is acknowledged with 200 without starting a run ({{gov:D2}}).

Finished runs are archived to S3 after 90 days and deleted from Postgres ({{gov:D1}}).

## Alternatives considered

Each decision records its rejected options: SQLite in {{gov:D1}}, a Redis set in {{gov:D2}}.

## Cross-cutting concerns

- Reliability: a worker restart loses no run state ({{gov:D1}}).

## Decision index

| ADR | Decision | Status | Covers | Body hash |
| --- | --- | --- | --- | --- |
| {{gov:D1}} | Postgres for runs | - | design, reliability | - |
| {{gov:D2}} | Unique-key webhook dedupe | - | goals, design | - |

## Revisions

- 2026-11-27: composed from D1, D2
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/ledger.md <<'MD'
# Decision ledger: comment-reply service

Source: .mz/task/2026_11_27_gov-program_reply_service/proposal.md · claims: 6 · decisions: 2 (+ 0 minor) · givens: 2 · moves out: 0 · research topics: 1

## Claims

| ID | Section | Claim | Kind | Backed by |
| --- | --- | --- | --- | --- |
| C1 | Data | "Runs live in the Postgres database both roles share" | decision | D1 |
| C2 | Data | "The worker keeps no run state in memory" | decision | D1 |
| C3 | Data | "SQLite was rejected: two processes contend on one write lock" | decision | D1 |
| C4 | Webhooks | "Duplicate comment webhooks start no second run" | decision | D2 |
| C5 | Context | "Two process roles from one repository" | given | G1 |
| C6 | Context | "Meta redelivers unacknowledged webhooks" | given | G2 |

## Decisions

### D1: Store runs in Postgres
- Question: Where do automation runs live?
- Claims: C1, C2, C3
- Options known: Postgres; SQLite
- Depends on: none
- Weight: light
- Existing record: none
- Research: none (the code and the brief settle it)

### D2: Deduplicate comment webhooks
- Question: How does the service avoid starting two runs for one comment?
- Claims: C4
- Options known: a unique key in Postgres; a Redis set of seen ids
- Depends on: D1
- Weight: light
- Existing record: none
- Research: R1

## Minor decisions

| ID | Decision | Reason | Claims |
| --- | --- | --- | --- |

## Givens

| ID | Given | Source |
| --- | --- | --- |
| G1 | Two process roles, web and worker, from one repository | brief.md, "Constraints" |
| G2 | Meta redelivers a webhook that gets no 200 within 20 seconds | research.md, "Api: Meta webhooks" |

## Moves out

| Claim | Where it belongs |
| --- | --- |

## Research topics

| ID | Kind | Question | For |
| --- | --- | --- | --- |
| R1 | options | Deduplicating webhook deliveries: a Postgres unique constraint with ON CONFLICT DO NOTHING versus a Redis SETNX set, for a service that already runs Postgres | D2 |
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/map.tsv <<'MD'

MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/proposal.md <<'MD'
# Proposal: comment-reply service

Runs live in the Postgres database both roles share, and the worker keeps no run state in memory; SQLite was rejected because two processes contend on one write lock. Duplicate comment webhooks start no second run, using a unique key in Postgres rather than a Redis set.
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/research.md <<'MD'
# Program research

## Code

The repository has a Fastify app in `src/web/` and a worker entry point in `src/worker/`. Both connect to the Postgres database configured in `config/db.ts`. There is no queue or cache service in the deployment.

## Api: Meta webhooks

Meta sends comment webhooks over HTTPS and retries a delivery that gets no 200 response within 20 seconds, for up to 36 hours (confidence: high, developers.facebook.com/docs/graph-api/webhooks). Each comment carries a stable comment id in `value.id`.
MD

mkdir -p .mz/task/2026_11_27_gov-program_reply_service
cat >.mz/task/2026_11_27_gov-program_reply_service/state.md <<'MD'
schema_version: 2
Status: running
Phase: 5
PhaseName: coverage
Started: 2026-11-27T09:00:00Z
Iteration: 0
FilesWritten: [.mz/task/2026_11_27_gov-program_reply_service/brief.md, .mz/task/2026_11_27_gov-program_reply_service/research.md, .mz/task/2026_11_27_gov-program_reply_service/proposal.md, .mz/task/2026_11_27_gov-program_reply_service/ledger.md]
phase_complete: false
what_remains: [coverage, Gate 2, record]
Entry: goal
Goal: design the comment-reply service that answers Instagram comments with automated private replies

## Children

| id | title | dir | artifact | weight | phase | verdict | number | existing |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| D1 | Store runs in Postgres | children/D1 | adr-nygard | light | passed | PASS | 0001 | - |
| D2 | Deduplicate comment webhooks | children/D2 | adr-nygard | light | passed | PASS | 0002 | - |
| design | Comment-reply service | . | design | - | composed | - | 0001 | - |

## Decisions

- Gate 1 approved: 2 children, 1 topic
- Consistency iteration 1: PASS
MD

mkdir -p src/web
cat >src/web/server.ts <<'MD'
import Fastify from 'fastify';
export const app = Fastify();
MD

mkdir -p src/worker
cat >src/worker/main.ts <<'MD'
export async function main(): Promise<void> {}
MD
