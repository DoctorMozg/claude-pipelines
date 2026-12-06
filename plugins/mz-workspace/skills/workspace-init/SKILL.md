---
name: workspace-init
description: 'Initializes a multi-repo workspace and adds graph guidance to its agent instructions. Use when setting up a folder of sibling Git repos or teaching agents how to find dependencies. To refresh an existing graph, use workspace-scan.'
argument-hint: '[workspace root]'
disable-model-invocation: true
allowed-tools: Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py *)
---

# Workspace Init

## Overview

Discover independent Git checkouts and add root instructions that tell agents to query the graph and maintain service memos as part of their work.

## When to Use

Use this once from the directory that contains the repositories. Run it again to repair or update the generated guidance.

## Input

Use the supplied workspace root. With no path, use the nearest existing workspace config or the current directory.

## Core Process

1. Run the initialization command with the chosen root. Omit `--root <path>` to use the current directory and its ancestors.

   ```sh
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/workspace.py" --root "<path>" init
   ```

1. Report the repository count and inventory at `.mz/workspace.json`. The root `AGENTS.md` gives agents the CLI command and triggers for automatic graph lookup and memo maintenance. Claude Code reads the same guidance through the `@AGENTS.md` import in `CLAUDE.md`. Existing inventory entries remain authoritative on rerun.

1. Run workspace-scan when the user requests the first snapshot.

## Verification

The command must report a repository count. The root `AGENTS.md` should contain one marked workspace section, and `CLAUDE.md` should import it. Rerunning with the same inputs should have no effect. Rerun init after upgrading or moving the plugin to refresh the CLI path written into the guidance.
