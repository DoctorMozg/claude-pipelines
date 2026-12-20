#!/usr/bin/env bash
set -euo pipefail

root=$PWD
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
scripts=$repo/plugins/mz-orchestrate/scripts
task_name=2026_12_19_eval_adaptive
task_dir=$root/.mz/task/$task_name

if [ ! -d .git ]; then
  git init -q -b main
else
  git symbolic-ref HEAD refs/heads/main
fi
printf '/.mz/\n/helper/\n' >.gitignore
mkdir -p src/auth
cat >src/auth/token.py <<'PY'
def verify_token(raw: str) -> dict:
    return {"sub": raw}
PY
git add .gitignore src/auth/token.py
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m 'init'
base_sha=$(git rev-parse HEAD)

git checkout -q -b orch/$task_name/U1_Token_Model
cat >src/auth/token.py <<'PY'
def validate_access_token(raw: str) -> dict:
    return {"sub": raw}
PY
git add src/auth/token.py
git -c user.name=eval -c user.email=eval@example.invalid commit -q -m 'U1_Token_Model'
unit_head=$(git rev-parse HEAD)
git checkout -q main
git -c user.name=eval -c user.email=eval@example.invalid merge -q --no-ff orch/$task_name/U1_Token_Model -m 'orch merge U1_Token_Model'
merge_sha=$(git rev-parse HEAD)

mkdir -p helper "$task_dir/units"
cp "$scripts"/execution*.py "$scripts"/dag.sh helper/
chmod +x helper/dag.sh

cat >"$task_dir/dag.json" <<JSON
{
  "task": "$task_name",
  "project": "$root",
  "delivery": "local",
  "shipments": [
    {
      "id": "S1_Auth",
      "title": "Auth shipment",
      "repo": "$root",
      "parent": null,
      "shared": [],
      "standalone": "Auth token flow works standalone"
    }
  ],
  "units": [
    {
      "id": "U1_Token_Model",
      "title": "Token validator",
      "kind": "change",
      "repo": "$root",
      "skill": "mz-dev-pipe:build",
      "spec": "## Goal\nValidate tokens.\n\n## Acceptance\n- Returns decoded subject dict.",
      "owns": ["src/auth/token.py"],
      "verify": "true",
      "depends_on": [],
      "planning_tier": "finalized",
      "shipment": "S1_Auth",
      "estimate_minutes": 10,
      "status": "merged",
      "base_commit": "$base_sha",
      "head_commit": "$unit_head"
    },
    {
      "id": "U2_Token_Api",
      "title": "Token API endpoint",
      "kind": "change",
      "repo": "$root",
      "skill": "mz-dev-pipe:build",
      "spec": "## Goal\nExpose token verify endpoint.\n\n## Given by U1_Token_Model\nCall verify_token(raw: str) -> dict.\n\n## Acceptance\n- Returns 200 for valid token.\n- Rejects expired tokens with 401.",
      "owns": ["src/auth/api.py"],
      "verify": "pytest tests/test_api.py -q",
      "depends_on": ["U1_Token_Model"],
      "planning_tier": "partial",
      "assumptions": [
        {
          "id": "A_Verify_Fn",
          "kind": "api",
          "dependency": "U1_Token_Model",
          "subject": "verify_token",
          "expected": "def verify_token(raw: str) -> dict",
          "evidence_paths": ["src/auth/token.py"]
        }
      ],
      "shipment": "S1_Auth",
      "estimate_minutes": 15,
      "status": "pending"
    },
    {
      "id": "U3_Token_Cli",
      "title": "Token CLI",
      "kind": "change",
      "repo": "$root",
      "skill": "mz-dev-pipe:build",
      "spec": "## Goal\nToken CLI.\n\n## Acceptance\n- Prints token status.",
      "owns": ["src/auth/cli.py"],
      "verify": "pytest tests/test_cli.py -q",
      "depends_on": ["U2_Token_Api"],
      "planning_tier": "preliminary",
      "shipment": "S1_Auth",
      "estimate_minutes": 10,
      "status": "pending"
    }
  ]
}
JSON

exec_py=(python3 "$root/helper/execution.py" --dag "$task_dir/dag.json" --state "$task_dir/execution.json")
"${exec_py[@]}" init >/dev/null
"${exec_py[@]}" record-merge --unit U1_Token_Model --worktree "$root" --commit "$merge_sha" >/dev/null
group_json=$("${exec_py[@]}" group --worktree "$root" --snapshot-path "$root/.mz/snapshots/review-0001")
g_base=$(printf '%s' "$group_json" | jq -r .base)
g_head=$(printf '%s' "$group_json" | jq -r .head)

code_art="$task_dir/units/review-0001.code_review.md"
printf 'Clean implementation.\nVERDICT: PASS\n' >"$code_art"
code_sha=$(sha256sum "$code_art" | awk '{print $1}')

cat >"$task_dir/pass-evidence.json" <<JSON
{
  "group": "review-0001",
  "base": "$g_base",
  "head": "$g_head",
  "units": ["U1_Token_Model"],
  "coverage": ["U1_Token_Model"],
  "raw_verdict": "PASS",
  "verdict": "PASS",
  "disposition": "accepted",
  "isolation": "qualified",
  "roles": ["code", "design"],
  "artifacts": [
    {"path": "$code_art", "sha256": "$code_sha"}
  ]
}
JSON
"${exec_py[@]}" review-result --group review-0001 --evidence "$task_dir/pass-evidence.json" >/dev/null

cat >reconcile-brief.md <<EOF
Adaptive DAG checkpoint inputs:

- helper_path: $root/helper/execution.py
- dag_path: $task_dir/dag.json
- state_path: $task_dir/execution.json
- shipment: S1_Auth
- worktree: $root
EOF
