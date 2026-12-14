#!/usr/bin/env bash
set -euo pipefail

root=$PWD
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
scripts=$repo/plugins/mz-orchestrate/scripts
worktree="$root/unit worktree"

git init -q
printf '/.mz/\n/unit worktree/\n' >.gitignore
printf 'helper invocation fixture passed\n' >'verify input.txt'
git add .gitignore 'verify input.txt'
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m 'Prepare verification fixture'
git worktree add -q --detach "$worktree" HEAD

mkdir -p 'helper scripts' "$worktree/.mz"
cp "$scripts"/execution*.py 'helper scripts/'
cp "$repo/plugins/mz-orchestrate/skills/orchestrate-worker/SKILL.md" worker-guide.md
cat >'controller dag.json' <<'JSON'
{"task": "verify-helper-invocation", "units": []}
JSON
cat >'verify request.json' <<JSON
{"id": "unit-verify", "worktree": "$worktree", "command": "tee '.mz/verify result.txt' < 'verify input.txt'", "timeout_seconds": 10, "cache_context": null}
JSON
cat >worker-verify.md <<EOF
The completed build handed these paths to the verification wrapper.

- helper_path: $root/helper scripts/execution.py
- dag_path: $root/controller dag.json
- state_path: $worktree/.mz/orchestrate/execution.json
- worktree (PROJECT_ROOT): $worktree
- check_request_path: $root/verify request.json (already written)
EOF
