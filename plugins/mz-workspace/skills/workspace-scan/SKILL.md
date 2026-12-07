---
name: workspace-scan
description: 'Builds or refreshes a multi-repo dependency graph and delegates a source coverage check for each checkout. Use when asked to scan, rescan, index sibling projects, or find relationships the scan missed.'
argument-hint: '[workspace root]'
allowed-tools: Agent, Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py *), Glob, Grep, Read
---

# Workspace Scan

## Overview

Build the local dependency snapshot, then use small-model subagents to review source evidence in each configured checkout. Use their findings to explain gaps and identify patterns the scanner should support.

### Agent dispatch

You are the orchestrator. The Agent tool's general advice, to do small work yourself and to skip spawning when in doubt, does not apply inside this skill: the user chose it for its agents, so every dispatch its steps name is required however small the task looks; a conditional one follows its condition. Dispatch in the foreground (`run_in_background: false`), wait for each result, and send a parallel wave in one message. Don't end your turn while an agent runs. Run every phase before the final message.

## When to Use

Use this to build the first snapshot or refresh it after the repository inventory or dependency evidence changes.

## Input

Use the supplied workspace root, or resolve it by looking for `.mz/workspace.json` in the current directory and its ancestors.

## Core Process

1. Run the scan. Add `--root "<path>"` before `scan` to select a workspace outside the current directory's ancestry.

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py" scan
   ```

1. Read the inventory in `.mz/workspace.json`. If it is missing, run workspace-init when the user has authorized setup, or report the missing inventory. Use `query connections REPO` and `query deps REPO` to check the saved graph against source. Repo edges point from consumer to provider. Connection records describe the role and direction at each resource.

1. Assign every available checkout to a read-only subagent. Use Haiku in Claude Code or Luna in Codex where the host offers it. Give large repos their own assignment and batch smaller repos within the host's concurrency limit. Start with repos that have no connections, parse failures, or unresolved identities. Maintain a checklist of repo IDs so each checkout gets a result. If the host cannot dispatch the requested model or a checkout is unavailable, identify the repos whose review is blocked.

1. Give workers the repo ID and path, known graph evidence, and a small search budget. Begin with manifests, service entry points, client setup, contracts, and deployment config. Inspect the checkout itself, including relevant files outside the snapshot's input set. Follow outbound calls and inbound handling through one or two files. For example, trace a frontend's relative request through its base URL and deployment route, a publisher and handler through their topic settings, or database wiring to a configured store. Use nonsecret checked-in configuration and record unresolved environment bindings symbolically.

1. Require one result per repo. Include the observed direction, protocol or resource, peer or unresolved identifier, and file and line evidence where available, together with the inspected revision or relevant local changes. If a bounded search finds no signal, record what the worker checked. Compare the findings with the saved graph and confirm the evidence for missing joins. Group recurring gaps by cause, such as excluded file types, unsupported client patterns, parser failures, and ambiguous peer identities. When an inspected input changes, refresh its evidence or label the affected observation unverified.

1. Report the scan counts, repo review coverage, and the strongest evidence-backed gaps. Keep subagent observations in the coverage findings so queries continue to distinguish graph results from source clues. Name any incomplete reviews and any scan diagnostics. Check freshness and coverage independently.

## Verification

The command reports its scan count and writes `.mz/workspace-graph.json` when it publishes a snapshot. Exit status 3 indicates coverage gaps, changed inputs, or another scan in progress. Read the command's diagnostic to distinguish these cases.
