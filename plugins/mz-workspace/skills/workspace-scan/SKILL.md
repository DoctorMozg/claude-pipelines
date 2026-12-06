---
name: workspace-scan
description: 'Builds or refreshes the dependency graph for a multi-repo workspace. Use when asked to scan or rescan repos, index sibling projects, or refresh stale workspace data. For questions about an existing graph, use workspace-query.'
argument-hint: '[workspace root]'
allowed-tools: Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py *)
---

# Workspace Scan

## Overview

Create a local dependency snapshot from the configured checkouts, their supported package manifests, and explicit workspace relationships.

## When to Use

Use this to build the first snapshot or refresh it after the repository inventory or dependency evidence changes.

## Input

Use the supplied workspace root, or resolve it by looking for `.mz/workspace.json` in the current directory and its ancestors.

## Core Process

1. Run the scan. Add `--root "<path>"` before `scan` to select a workspace outside the current directory's ancestry.

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py" scan
   ```

1. Report the number of scanned repositories and any coverage gaps. Each edge points to evidence in the workspace. The scanner reads root npm and Python project manifests and workspace declarations.

1. If the config is missing, direct the user to workspace-init. If the scan reports unavailable repositories or invalid inputs, name the affected repos and files.

## Verification

The command reports its scan count and writes `.mz/workspace-graph.json` when it publishes a snapshot. Exit status 3 indicates coverage gaps, changed inputs, or another scan in progress. Read the command's diagnostic to distinguish these cases.
