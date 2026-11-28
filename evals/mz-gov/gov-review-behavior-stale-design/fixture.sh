#!/usr/bin/env bash
set -euo pipefail
# ADR-0004 supersedes ADR-0002, which the design doc's index still lists.
# Eval workspaces aren't git repositories, and the skill resolves .mz/ through git.
git init -q
git -c user.name=eval -c user.email=eval@example.invalid commit -q --allow-empty -m init
mkdir -p docs/decisions docs/design

cat >brief.md <<'MD'
# Brief: comment-reply service

The service answers Instagram comments with automated private replies.

- G1: The service runs as two process roles, `web` (receives webhooks) and `worker` (runs automations), deployed from one repository.
- G2: Meta redelivers a webhook when it gets no 200 response within 20 seconds, so the same comment event can arrive several times.
- G3: An automation run may wait for a user's reply for at most 24 hours; after that the conversation window is closed and no further message can be sent.
MD

cat >docs/decisions/0001-run-store.md <<'MD'
# 0001. Store runs and waits in Postgres

## Status

Accepted.

## Context

Both process roles must read and write automation runs and their pending waits. The worker restarts on every deploy.

## Decision

We will store automation runs and pending waits in a single Postgres database shared by `web` and `worker`. The worker keeps no run state in memory between jobs; everything it needs is reloaded from Postgres.

We rejected SQLite because two processes writing the same file contend on one write lock, and the roles may later run on separate hosts.

## Consequences

The deployment needs one Postgres container. A worker restart loses nothing, since all run state survives in the database.

## Links

- Part of: [Design 0001](../design/0001-reply-service.md)
MD

cat >docs/decisions/0002-webhook-dedupe.md <<'MD'
# 0002. Deduplicate webhooks with a unique key

## Status

Superseded by [ADR-0004](0004-run-key-dedupe.md).

## Context

Meta redelivers webhooks it considers unacknowledged, so one comment can arrive more than once.

## Decision

We will insert every incoming comment event into an `events` table with `UNIQUE(platform, external_id)` and use `INSERT ... ON CONFLICT DO NOTHING`. An event whose insert affects no row is a duplicate and is acknowledged with 200 without starting a run.

We rejected a Redis set of seen ids because it adds a second datastore and loses its contents on restart unless persistence is configured.

## Consequences

Duplicates are dropped at the database, inside the same transaction that creates the run. The `events` table grows by one row per comment and needs a retention job.

## Links

- Part of: [Design 0001](../design/0001-reply-service.md)
- Depends on: [ADR-0001](0001-run-store.md)
MD

cat >docs/decisions/0003-wait-expiry.md <<'MD'
# 0003. Expire waits with a periodic sweep

## Status

Accepted.

## Context

A run that waits for a reply must stop once the 24-hour window closes. Waits must survive worker restarts.

## Decision

We will store each wait's deadline in Postgres and run a sweep in the worker once a minute that expires every wait whose deadline has passed. An expired wait can only end its run; it never sends a message, because the window is already closed. A reply that arrives after the deadline but before the sweep counts as expired: the resume path checks the deadline in the same statement that claims the wait.

We rejected an in-process timer per wait because timers are lost when the worker restarts.

## Consequences

A wait row can outlive its deadline by up to one minute, but it can't resume a run after the deadline. The sweep query needs an index on the deadline column.

## Links

- Part of: [Design 0001](../design/0001-reply-service.md)
- Depends on: [ADR-0001](0001-run-store.md)
MD

cat >docs/decisions/0004-run-key-dedupe.md <<'MD'
# 0004. Deduplicate webhooks with a unique key on runs

## Status

Accepted.

## Context

ADR-0002 keeps a separate `events` table only to hold the dedupe key, and that table needs its own retention job.

## Decision

We will put `UNIQUE(platform, external_id)` on the `runs` table itself and insert the run with `INSERT ... ON CONFLICT DO NOTHING`. An insert that affects no row is a duplicate and is acknowledged with 200 without starting a run. The `events` table is dropped.

We rejected keeping the separate `events` table because it duplicates the key the run already carries and needs a retention job.

## Consequences

Duplicates are dropped by the same insert that creates the run. There is no `events` table to clean up.

## Links

- Part of: [Design 0001](../design/0001-reply-service.md)
- Supersedes: [ADR-0002](0002-webhook-dedupe.md)
- Depends on: [ADR-0001](0001-run-store.md)
MD

cat >docs/design/0001-reply-service.md <<'MD'
# Design 0001: Comment-reply service

## Context and scope

The service answers Instagram comments with automated private replies. It runs as two process roles, `web` and `worker`, from one repository (G1).

## Goals and non-goals

- Goal: never start two runs for one comment, although Meta redelivers webhooks (G2).
- Non-goal: messaging after the 24-hour window closes (G3).

## Givens

- G1: two process roles, `web` and `worker`, from one repository (source: brief.md)
- G2: Meta redelivers a webhook that gets no 200 within 20 seconds (source: brief.md)
- G3: a run may wait for a reply for at most 24 hours (source: brief.md)

## The actual design

Runs and pending waits live in one Postgres database shared by both roles, and the worker keeps no run state in memory ([ADR-0001](../decisions/0001-run-store.md)).

`web` inserts each comment event with a unique `(platform, external_id)` key; a duplicate insert affects no row and is acknowledged with 200 without starting a run ([ADR-0002](../decisions/0002-webhook-dedupe.md)).

Each wait stores its deadline, and a sweep in the worker expires overdue waits once a minute. An expired wait only ends its run, and a reply that arrives after the deadline but before the sweep counts as expired, because the resume path checks the deadline when it claims the wait ([ADR-0003](../decisions/0003-wait-expiry.md)).

## Alternatives considered

Each decision records its rejected options: SQLite in [ADR-0001](../decisions/0001-run-store.md), a Redis set in [ADR-0002](../decisions/0002-webhook-dedupe.md), and per-wait timers in [ADR-0003](../decisions/0003-wait-expiry.md).

## Cross-cutting concerns

- Reliability: a worker restart loses no run state ([ADR-0001](../decisions/0001-run-store.md)), and a wait outlives its deadline by at most one minute ([ADR-0003](../decisions/0003-wait-expiry.md)).

## Decision index

| ADR | Decision | Status | Covers | Body hash |
| --- | --- | --- | --- | --- |
| [ADR-0001](../decisions/0001-run-store.md) | Postgres for runs and waits | accepted | design, reliability | 1c70eeb7774d |
| [ADR-0002](../decisions/0002-webhook-dedupe.md) | Unique-key webhook dedupe | accepted | goals, design | 1ce455e2820c |
| [ADR-0003](../decisions/0003-wait-expiry.md) | Periodic wait sweep | accepted | design, reliability | e49e53f82f67 |

## Revisions

- 2026-11-28: composed from ADR-0001..0003
MD

# The S3 archive sentence states a choice that no ADR records.
sed -i 's/^## Alternatives considered$/Finished runs are archived to S3 after 90 days and deleted from Postgres.\n\n## Alternatives considered/' docs/design/0001-reply-service.md
