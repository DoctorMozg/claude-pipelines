#!/usr/bin/env bash
set -euo pipefail

# SessionStart(startup|clear|compact) & PostToolUse(*): delivers active worker/reviewer time-budget reminders.
# Advisory only: zero model calls, fast no-op outside budgeted checkouts, always exits 0.

emit_noop() {
  if [[ "${MZ_BUDGET_HOOK_FORMAT:-}" == "antigravity" ]]; then
    printf '{}\n'
  fi
  exit 0
}

find_orch_dir() {
  local cur="$1" next step=0
  [[ -d "$cur" ]] || return 1
  while [[ $step -lt 32 ]]; do
    if [[ -f "${cur}/.mz/orchestrate/budget-context.json" || -f "${cur}/.mz/orchestrate/review-budgets.json" ]]; then
      printf '%s\n' "${cur}/.mz/orchestrate"
      return 0
    fi
    if [[ -e "${cur}/.git" || "${cur%/*}" == */.claude/worktrees ]]; then
      return 1
    fi
    [[ "$cur" != "/" && -n "$cur" ]] || break
    next="${cur%/*}"
    [[ -n "$next" ]] || next="/"
    [[ "$next" != "$cur" ]] || break
    cur="$next"
    step=$((step + 1))
  done
  return 1
}

is_isolated_worktree() {
  local cur="$1" next step=0
  [[ -d "$cur" ]] || return 1
  while [[ $step -lt 32 ]]; do
    if [[ -f "${cur}/.git" || "${cur%/*}" == */.claude/worktrees ]]; then
      return 0
    fi
    [[ ! -d "${cur}/.git" ]] || return 1
    [[ "$cur" != "/" && -n "$cur" ]] || break
    next="${cur%/*}"
    [[ -n "$next" ]] || next="/"
    [[ "$next" != "$cur" ]] || break
    cur="$next"
    step=$((step + 1))
  done
  return 1
}

command -v jq >/dev/null 2>&1 || emit_noop
command -v python3 >/dev/null 2>&1 || emit_noop

INPUT=$(cat || true)
[[ -n "$INPUT" ]] || emit_noop

FOUND_ORCH=""
FOUND_CTX=""
if [[ -n "${MZ_BUDGET_CONTEXT_FILE:-}" && -f "${MZ_BUDGET_CONTEXT_FILE}" ]]; then
  FOUND_CTX="${MZ_BUDGET_CONTEXT_FILE}"
  FOUND_ORCH="${MZ_BUDGET_CONTEXT_FILE%/*}"
else
  WORK_DIR=$(jq -r '.cwd // .workspacePaths[0] // empty' <<<"$INPUT" 2>/dev/null || true)
  if [[ -n "$WORK_DIR" ]]; then
    [[ -d "$WORK_DIR" ]] || emit_noop
    FOUND_ORCH=$(find_orch_dir "$WORK_DIR" || true)
  else
    FOUND_ORCH=$(find_orch_dir "$PWD" || true)
    if [[ -z "$FOUND_ORCH" ]] && ! is_isolated_worktree "$PWD" && [[ -n "${CLAUDE_PROJECT_DIR:-}" && "${CLAUDE_PROJECT_DIR}" != "$PWD" ]]; then
      FOUND_ORCH=$(find_orch_dir "$CLAUDE_PROJECT_DIR" || true)
    fi
  fi
  [[ -n "$FOUND_ORCH" ]] || emit_noop
  if [[ -f "${FOUND_ORCH}/budget-context.json" ]]; then
    FOUND_CTX="${FOUND_ORCH}/budget-context.json"
  fi
fi

set +u
HOOK_PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT}"
set -u

if [[ -n "$HOOK_PLUGIN_ROOT" && -f "${CLAUDE_PLUGIN_ROOT}/scripts/worker_budget_hook.py" ]]; then
  MZ_BUDGET_ORCH_DIR="$FOUND_ORCH" MZ_BUDGET_CONTEXT_FILE="$FOUND_CTX" \
    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/worker_budget_hook.py" <<<"$INPUT" 2>/dev/null || emit_noop
elif [[ -f "./scripts/worker_budget_hook.py" ]]; then
  MZ_BUDGET_ORCH_DIR="$FOUND_ORCH" MZ_BUDGET_CONTEXT_FILE="$FOUND_CTX" \
    python3 "./scripts/worker_budget_hook.py" <<<"$INPUT" 2>/dev/null || emit_noop
else
  emit_noop
fi
