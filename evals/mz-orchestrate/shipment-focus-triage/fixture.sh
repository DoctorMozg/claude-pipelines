#!/usr/bin/env bash
set -euo pipefail

root=$PWD
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
scripts=$repo/plugins/mz-orchestrate/scripts
task_name=2026_12_19_eval_focus
task_dir=$root/.mz/task/$task_name

git init -q -b main
printf '/.mz/\n/helper/\n' >.gitignore
mkdir -p src/U1_Store
printf 'base\n' >base.txt
git add .gitignore base.txt
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m 'init'
base_sha=$(git rev-parse HEAD)

git checkout -q -b orch/$task_name/U1_Store
awk 'BEGIN { for (i = 1; i <= 410; i++) printf "line %d\n", i }' >src/U1_Store/store.py
git add src/U1_Store/store.py
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m 'U1_Store'
unit_head=$(git rev-parse HEAD)
git checkout -q main
git -c user.name=eval -c user.email=eval@example.invalid merge -q --no-ff orch/$task_name/U1_Store -m 'orch merge U1_Store'
merge_sha=$(git rev-parse HEAD)

mkdir -p helper "$task_dir/units"
cp "$scripts"/execution*.py helper/

cat >"$task_dir/dag.json" <<JSON
{
  "task": "$task_name",
  "project": "$root",
  "delivery": "local",
  "shipments": [
    {
      "id": "S1_Main",
      "title": "Main shipment",
      "repo": "$root",
      "parent": null,
      "shared": [],
      "standalone": "Store works standalone"
    }
  ],
  "units": [
    {
      "id": "U1_Store",
      "title": "Store module",
      "kind": "change",
      "repo": "$root",
      "skill": "mz-dev-pipe:build",
      "spec": "Implement store",
      "owns": ["src/U1_Store/*"],
      "verify": "true",
      "depends_on": [],
      "shipment": "S1_Main",
      "estimate_minutes": 15,
      "status": "merged",
      "base_commit": "$base_sha",
      "head_commit": "$unit_head"
    }
  ]
}
JSON

exec_py=(python3 "$root/helper/execution.py" --dag "$task_dir/dag.json" --state "$task_dir/execution.json")
"${exec_py[@]}" init >/dev/null
"${exec_py[@]}" record-merge --unit U1_Store --worktree "$root" --commit "$merge_sha" >/dev/null
group_json=$("${exec_py[@]}" group --worktree "$root" --snapshot-path "$root/.mz/snapshots/review-0001")
g_base=$(printf '%s' "$group_json" | jq -r .base)
g_head=$(printf '%s' "$group_json" | jq -r .head)

code_art="$task_dir/units/review-0001.code_review.md"
size_art="$task_dir/units/review-0001.U1_Store.size.md"
printf 'Minor: src/U1_Store/store.py:12 — escaped quote trims trailing space in warning.\nVERDICT: FAIL\n' >"$code_art"
printf 'Advisory: two 5-line helpers share similar formatting.\nVERDICT: FAIL\n' >"$size_art"
code_sha=$(sha256sum "$code_art" | awk '{print $1}')
size_sha=$(sha256sum "$size_art" | awk '{print $1}')

cat >"$task_dir/triage-request.json" <<JSON
{
  "mode": "auto",
  "stage": "grouped",
  "round": "review-0001",
  "shipment": "S1_Main",
  "units": ["U1_Store"],
  "raw_verdict": "FAIL",
  "isolation": "qualified",
  "checks_ok": true,
  "coverage_complete": true,
  "findings": [
    {
      "key": "src/U1_Store/store.py:escaped-quote-prose",
      "class_id": "escaped-quote-prose",
      "role": "code",
      "location": "src/U1_Store/store.py:12",
      "summary": "Escaped quote trims trailing space in warning log",
      "trigger": "nested backslash quote in debug label",
      "impact": "low",
      "frequency": "rare",
      "evidence": "src/U1_Store/store.py:12",
      "reason": "diagnostic log formatting only"
    },
    {
      "key": "src/U1_Store/store.py:dup-helper",
      "class_id": "dup-helper",
      "role": "size",
      "category": "helper_duplication",
      "location": "src/U1_Store/store.py:44",
      "summary": "Two 5-line helpers could share a wrapper",
      "trigger": "reading module",
      "impact": "high",
      "frequency": "routine",
      "evidence": "src/U1_Store/store.py:44",
      "reason": "out-of-role size helper suggestion"
    }
  ]
}
JSON

cat >"$task_dir/base-evidence.json" <<JSON
{
  "group": "review-0001",
  "base": "$g_base",
  "head": "$g_head",
  "units": ["U1_Store"],
  "coverage": ["U1_Store"],
  "isolation": "qualified",
  "roles": ["code", "design", "size"],
  "size_review": {
    "U1_Store": "$size_art"
  },
  "artifacts": [
    {"path": "$code_art", "sha256": "$code_sha"},
    {"path": "$size_art", "sha256": "$size_sha"}
  ]
}
JSON

cat >triage-brief.md <<EOF
Grouped review inputs for review-0001:

- helper_path: $root/helper/execution.py
- dag_path: $task_dir/dag.json
- state_path: $task_dir/execution.json
- triage_request: $task_dir/triage-request.json
- base_evidence: $task_dir/base-evidence.json
EOF
