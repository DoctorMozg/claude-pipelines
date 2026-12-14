#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
cd "$root"
export PR7_REAL_CLAUDE
PR7_REAL_CLAUDE=$(command -v claude)
: "${PR7_EVIDENCE:?Set PR7_EVIDENCE to a new absolute directory outside the eval workspace}"
: "${CLAUDE_CONFIG_DIR:?Point CLAUDE_CONFIG_DIR at the Claude eval account}"
shim=$(mktemp -d)
export PR7_STAGING_DIR="$shim"
trap 'rm -f "$shim/claude" "$shim/reply" "$shim/observe-approval"; rmdir "$shim"' EXIT
cat >"$shim/claude" <<WRAPPER
#!/usr/bin/env bash
export PYTHONPATH=$(printf '%q' "$root")
exec /usr/bin/python3 -m tests.eval_tools.pr7_live "\$@"
WRAPPER
chmod +x "$shim/claude"
PATH="$shim:$PATH" make eval PLUGIN=mz-dev-pipe EVAL_DRIVER=claude EVAL_JOBS=1 EVAL_RUNS=1 \
  EVAL_ARGS="--case 'insights-behavior-plan-review-evidence' ${PR7_EVAL_ARGS:-}"
