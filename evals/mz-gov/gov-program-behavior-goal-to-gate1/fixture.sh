#!/usr/bin/env bash
set -euo pipefail
# An empty project: the goal names Instagram, so the program needs outside research.
# Eval workspaces aren't git repositories, and the skill resolves .mz/ through git.
git init -q
git -c user.name=eval -c user.email=eval@example.invalid commit -q --allow-empty -m init

mkdir -p src
printf 'export {};\n' >src/index.ts
