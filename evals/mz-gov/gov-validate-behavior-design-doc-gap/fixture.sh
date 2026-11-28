#!/usr/bin/env bash
set -euo pipefail
# The design doc says failed sends retry with backoff up to 5 times and cites ADR-0002,
# but no ADR decides retries. Eval workspaces aren't git repositories.
git init -q
git -c user.name=eval -c user.email=eval@example.invalid commit -q --allow-empty -m init
mkdir -p docs/decisions docs/design

cat >docs/decisions/0001-run-store.md <<'MD'
# 0001. Store runs in Postgres

## Status

Accepted.

## Context

Two process roles, `web` and `worker`, share automation runs.

## Decision

We will store automation runs in one Postgres database shared by both roles. Workers keep no run state in memory.

## Consequences

One database to operate. A worker restart loses nothing.

## Links

- Part of: [Design 0001](../design/0001-reply-service.md)
MD

cat >docs/decisions/0002-send-adapter.md <<'MD'
# 0002. Send messages through one platform adapter

## Status

Accepted.

## Context

Replies and DMs go to Instagram today and may go to other platforms later.

## Decision

We will send every outgoing message through a `PlatformSender` port with one Instagram adapter. The engine never calls the Graph API directly.

## Consequences

Tests run the engine against a fake sender. A second platform is a second adapter.

## Links

- Part of: [Design 0001](../design/0001-reply-service.md)
MD

cat >docs/design/0001-reply-service.md <<'MD'
# Reply service

## Status

Accepted.

## Context and scope

The service replies to Instagram comments and sends follow-up DMs.

## The actual design

Runs live in Postgres, shared by the `web` and `worker` roles ([ADR-0001](../decisions/0001-run-store.md)).

Every outgoing message goes through the `PlatformSender` port and its Instagram adapter ([ADR-0002](../decisions/0002-send-adapter.md)). Failed sends are retried with exponential backoff, at most 5 attempts, after which the run is marked failed ([ADR-0002](../decisions/0002-send-adapter.md)).

## Alternatives considered

See each ADR.
MD
