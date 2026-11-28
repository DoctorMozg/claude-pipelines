#!/usr/bin/env bash
set -euo pipefail
# The code queues jobs on Redis with BullMQ, which no record mentions; ADR-0001 leaves job
# retries open and no later record closes it; ADR-0002 has been proposed since January.
git init -q
git -c user.name=eval -c user.email=eval@example.invalid commit -q --allow-empty -m init
mkdir -p docs/decisions src

cat >package.json <<'JSON'
{
  "name": "reply-service",
  "private": true,
  "type": "module",
  "dependencies": {
    "bullmq": "^5.34.0",
    "fastify": "^5.2.0",
    "ioredis": "^5.4.2",
    "pg": "^8.13.1"
  }
}
JSON

cat >src/queue.ts <<'TS'
import { Queue, Worker } from "bullmq";
import IORedis from "ioredis";

const connection = new IORedis(process.env.REDIS_URL ?? "redis://localhost:6379", {
  maxRetriesPerRequest: null,
});

export const replies = new Queue("replies", { connection });

export function startWorker(handle: (data: unknown) => Promise<void>): Worker {
  return new Worker("replies", async (job) => handle(job.data), { connection, concurrency: 8 });
}
TS

cat >src/db.ts <<'TS'
import pg from "pg";

export const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
TS

cat >docs/decisions/0001-run-store.md <<'MD'
# 0001. Store runs in Postgres

## Status

Accepted.

## Context

The `web` and `worker` processes share automation runs.

## Decision

We will store automation runs in one Postgres database through `pg`. Workers keep no run state in memory.

## Consequences

One database for run state. A worker restart loses nothing.

## Open questions

- How failed reply jobs are retried, and how many times, is left for a later decision.
MD

cat >docs/decisions/0002-api-framework.md <<'MD'
---
status: "proposed"
date: 2026-01-10
---

# Use Fastify for the HTTP API

## Context and Problem Statement

The service needs an HTTP server for webhooks and the management API.

## Considered Options

- Fastify
- Express

## Decision Outcome

Chosen option: "Fastify", because it validates request schemas and is faster under load.
MD
