#!/usr/bin/env bash
set -euo pipefail
# ADR-0003 still depends on the superseded ADR-0002, and ADR-0005 keeps waits in worker memory
# while ADR-0001 says workers hold no state. Eval workspaces aren't git repositories.
git init -q
git -c user.name=eval -c user.email=eval@example.invalid commit -q --allow-empty -m init
mkdir -p docs/decisions

cat >docs/decisions/0001-run-store.md <<'MD'
# 0001. Store runs and waits in Postgres

## Status

Accepted.

## Context

The `web` and `worker` processes both read and write automation runs and their pending waits. Workers restart on every deploy.

## Decision

We will store automation runs and pending waits in one Postgres database. Workers keep no run or wait state in memory between jobs; everything is reloaded from Postgres, so any worker can resume any run.

## Consequences

A worker restart loses nothing. Every wait lookup is a database query.
MD

cat >docs/decisions/0002-webhook-dedupe.md <<'MD'
# 0002. Deduplicate webhooks with a Redis set

## Status

Superseded by [ADR-0004](0004-dedupe-unique-key.md).

## Context

Meta redelivers webhooks it considers unacknowledged.

## Decision

We will keep the ids of seen comment events in a Redis set for 24 hours and drop an event whose id is already there.

## Consequences

Adds Redis as a second datastore.
MD

cat >docs/decisions/0003-retention.md <<'MD'
# 0003. Keep seen event ids for 24 hours

## Status

Accepted.

## Context

The dedupe store grows with every comment.

## Decision

We will expire seen event ids after 24 hours, which covers Meta's redelivery window.

## Consequences

An event redelivered after 24 hours starts a second run.

## Links

- Depends on: [ADR-0002](0002-webhook-dedupe.md)
MD

cat >docs/decisions/0004-dedupe-unique-key.md <<'MD'
# 0004. Deduplicate webhooks with a unique key in Postgres

## Status

Accepted.

## Context

Redis was only used for dedupe, and ADR-0001 already puts all state in Postgres.

## Decision

We will insert every comment event into an `events` table with `UNIQUE(platform, external_id)` and `INSERT ... ON CONFLICT DO NOTHING`. An insert that affects no row is a duplicate.

## Consequences

One datastore. The `events` table needs a retention job.

## Links

- Supersedes: [ADR-0002](0002-webhook-dedupe.md)
- Depends on: [ADR-0001](0001-run-store.md)
MD

cat >docs/decisions/0005-wait-timers.md <<'MD'
# 0005. Expire waits with in-process timers

## Status

Accepted.

## Context

A run that waits for a user's reply must expire after 24 hours.

## Decision

When a run starts waiting, the worker that handled it keeps the wait in an in-memory map and sets a `setTimeout` for its expiry. The reply handler looks the wait up in that map. Waits are not written to the database.

## Consequences

Expiry is exact to the second and costs no queries. A wait lives only as long as its worker process.
MD
