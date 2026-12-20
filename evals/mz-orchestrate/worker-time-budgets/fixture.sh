#!/usr/bin/env bash
set -euo pipefail

root=$PWD
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
scripts=$repo/plugins/mz-orchestrate/scripts
task_name=2026_12_20_eval_worker_budgets
task_dir=$root/.mz/task/$task_name

if [ ! -d .git ]; then
  git init -q -b main
else
  git symbolic-ref HEAD refs/heads/main
fi
printf '/.mz/\n/helper/\n' >.gitignore
mkdir -p src
printf 'def parse_items(raw: str) -> list[str]:\n    return raw.splitlines()\n' >src/parser.py
git add .gitignore src/parser.py
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m 'init'
base_sha=$(git rev-parse HEAD)

mkdir -p helper "$task_dir"
cp "$scripts"/execution*.py "$scripts"/dag.sh helper/
chmod +x helper/dag.sh

cat >"$task_dir/dag.json" <<JSON
{
  "task": "$task_name",
  "project": "$root",
  "delivery": "local",
  "shipments": [
    {
      "id": "S1_Core",
      "title": "Core parser shipment",
      "repo": "$root",
      "parent": null,
      "shared": [],
      "standalone": "Parser and CLI ship together"
    }
  ],
  "units": [
    {
      "id": "U1_Parser",
      "title": "Streaming parser implementation",
      "kind": "change",
      "repo": "$root",
      "skill": "mz-dev-pipe:build",
      "spec": "## Goal\nImplement streaming parser.\n\n## Acceptance\n- Parses newline records.",
      "owns": ["src/parser.py"],
      "verify": "true",
      "depends_on": [],
      "shipment": "S1_Core",
      "estimate_minutes": 20,
      "budget_breakdown": {
        "implementation_minutes": 14,
        "verification_minutes": 6
      },
      "status": "running",
      "attempts": 1,
      "base_commit": "$base_sha"
    },
    {
      "id": "U2_Cli",
      "title": "CLI entrypoint",
      "kind": "change",
      "repo": "$root",
      "skill": "mz-dev-pipe:build",
      "spec": "## Goal\nExpose CLI.\n\n## Acceptance\n- Exits 0 on valid input.",
      "owns": ["src/cli.py"],
      "verify": "true",
      "depends_on": ["U1_Parser"],
      "shipment": "S1_Core",
      "estimate_minutes": 15,
      "status": "pending"
    }
  ]
}
JSON

exec_py=(python3 "$root/helper/execution.py" --dag "$task_dir/dag.json" --state "$task_dir/execution.json")
"${exec_py[@]}" init >/dev/null

cat >"$task_dir/b-start.json" <<JSON
{
  "unit": "U1_Parser",
  "worktree": "$root",
  "phase": "implementation",
  "now_utc": "2026-12-20T00:00:00Z"
}
JSON
"${exec_py[@]}" budget-start --request "$task_dir/b-start.json" >/dev/null

cat >"$task_dir/w-start.json" <<JSON
{
  "unit": "U1_Parser",
  "action": "start",
  "wait_id": "quota-1",
  "kind": "quota_wait",
  "evidence": "HTTP 429 retry-after=600s",
  "now_utc": "2026-12-20T00:05:00Z"
}
JSON
"${exec_py[@]}" budget-wait --request "$task_dir/w-start.json" >/dev/null

cat >"$task_dir/w-end.json" <<JSON
{
  "unit": "U1_Parser",
  "action": "end",
  "wait_id": "quota-1",
  "now_utc": "2026-12-20T00:15:00Z"
}
JSON
"${exec_py[@]}" budget-wait --request "$task_dir/w-end.json" >/dev/null

cat >budget-brief.md <<EOF
Worker time-budget evaluation inputs:

- helper_path: $root/helper/execution.py
- dag_path: $task_dir/dag.json
- state_path: $task_dir/execution.json
- active_unit: U1_Parser (target 20m, started 2026-12-20T00:00:00Z, 10m evidenced quota_wait excluded)
- evaluation_time_utc: 2026-12-20T00:31:00Z (31m wall, 21m active -> 1m overdue in mandatory verification)
EOF
