---
name: workspace-query
description: 'Queries a multi-repo dependency graph for dependencies, consumers, and paths. Use when asked what uses a repo, what a repo depends on, or how two repos connect. To build or refresh the graph, use workspace-scan.'
argument-hint: 'deps REPO | consumers REPO | path FROM TO'
allowed-tools: Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py *)
---

# Workspace Query

## Overview

Look up cross-repository relationships and return the files that support the result.

## When to Use

Use this for dependency inspection, cross-repo impact analysis, or gathering repository candidates for a plan.

## Input

Pass repository IDs from `.mz/workspace.json`. Choose `deps` for dependencies, `consumers` for downstream users, or `path` for the shortest connection in dependency order.

## Core Process

1. Run the corresponding query, with the selected repository IDs in place of the examples.

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py" query deps web --json
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py" query consumers api --transitive --json
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py" query path web api --json
   ```

1. Use `--kind package`, `--kind api`, or `--kind deployment` to filter edges. Use `--require-fresh` when the result informs implementation scope or a release decision.

1. Present the matching IDs with the evidence paths. If the snapshot is missing or stale, use workspace-scan and retry once. Report incomplete coverage and its cause when the scan cannot establish a complete result.

## Verification

Check the result's status and freshness before drawing a conclusion. A successful empty result means the scanned graph contains no matching edge or path.
