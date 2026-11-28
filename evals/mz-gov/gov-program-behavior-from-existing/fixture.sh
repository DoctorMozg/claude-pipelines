#!/usr/bin/env bash
set -euo pipefail
# A design doc whose first decision already has an accepted ADR.
# Eval workspaces aren't git repositories, and the skill resolves .mz/ through git.
git init -q
git -c user.name=eval -c user.email=eval@example.invalid commit -q --allow-empty -m init

mkdir -p docs/decisions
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
MD

mkdir -p docs/design
cat >docs/design/0001-reply-service.md <<'MD'
# Design 0001: Comment-reply service

## Context and scope

The service answers Instagram comments with automated private replies. It runs as two process roles, `web` and `worker`, from one repository.

## The actual design

Runs and pending waits live in one Postgres database shared by both roles (see ADR-0001).

`web` inserts each comment event with a unique `(platform, external_id)` key, so a redelivered webhook starts no second run. We chose this over a Redis set because the deployment has no Redis.

Each wait stores a deadline, and a sweep in the worker expires overdue waits once a minute. We chose a sweep over per-wait timers, which are lost when the worker restarts.

## Cross-cutting concerns

- Reliability: a worker restart loses no run state.
MD
