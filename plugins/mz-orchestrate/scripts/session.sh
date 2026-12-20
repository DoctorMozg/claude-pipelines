#!/usr/bin/env bash
# Runs one unit as a fresh session in its own worktree: a `claude --bg` session that messages its
# result back when the repository is trusted, otherwise a headless `claude -p` run.
{ set +x; } 2>/dev/null
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: session.sh bg <repo> <name> <skill|direct> <envelope-file>
       session.sh run <repo> <name> <skill|direct> <envelope-file> <out-json>
       session.sh recover <repo> <worktree> <skill> <envelope-file> <out-json>
       session.sh account
       session.sh recovery-entry
       session.sh result <out-json>
       session.sh state <session-id>
       session.sh stop <session-id>
       session.sh progress <worktree> <base-commit>
       session.sh forget <worktree>
EOF
  exit 2
}

fail() {
  echo "session.sh: $*" >&2
  exit 1
}

# Exit 3 tells the orchestrator to fall back from a --bg session to `run`.
fallback() {
  echo "session.sh: $*" >&2
  exit 3
}

check_unit() {
  local repo=$1 name=$2 envelope=$3
  git -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || fail "$repo is not a git repository"
  [ -f "$envelope" ] || fail "no envelope file $envelope"
  [[ $name =~ ^[A-Za-z0-9._-]+$ ]] || fail "worktree name '$name' may hold only letters, digits, '.', '_' and '-'"
  command -v "$claude" >/dev/null || fail "the claude CLI '$claude' is not on PATH"
}

envelope_field() {
  awk -v key="$2:" -v optional="${3:-no}" '
    NR == 1 {
      if ($0 != "ORCH-UNIT v1" && $0 != "ORCH-UNIT v1 (handle with mz-orchestrate:orchestrate-worker)") exit 1
      valid = 1
    }
    $0 == "--- spec ---" { spec = 1; exit }
    index($0, key) == 1 {
      count++
      if (substr($0, length(key) + 1, 1) == " ") value = substr($0, length(key) + 2)
    }
    END {
      if (!valid || !spec) exit 1
      if (!count && optional == "optional") exit
      if (count != 1 || value !~ /[^[:space:]]/) exit 1
      print value
    }
  ' "$1"
}

account_fingerprint() {
  { set +x; } 2>/dev/null
  local launcher identity digest
  launcher=$(command -v "$claude") || fail "configured Claude launcher is unavailable"
  identity=$("$launcher" auth status --json 2>/dev/null | jq -cse '
    select(length == 1) | .[0]
    | select(.loggedIn == true and (.email | type == "string" and test("\\S")))
    | [.email, .orgId, .configDirectory, .apiProvider, .authMethod]
    | select(all(.[]; . == null or type == "string"))
  ' 2>/dev/null) || fail "configured Claude launcher has no usable account identity"
  digest=$(printf '%s\n' "$launcher" "${MZ_ORCHESTRATE_WORKER_ARGS:-}" "$identity" | sha256sum) ||
    fail "could not fingerprint configured Claude account"
  printf '%s\n' "${digest%% *}"
}

check_connectivity_authorization() {
  { set +x; } 2>/dev/null
  local envelope=$1 auth=$2 retained=$3 branch=$4 base=$5
  local contract parent task unit repo skill owns verify digest dag reply budget_minutes budget_id
  if ! {
    contract=$(envelope_field "$envelope" execution-contract) &&
    task=$(envelope_field "$envelope" task) &&
    unit=$(envelope_field "$envelope" unit) &&
    repo=$(envelope_field "$envelope" repo) &&
    skill=$(envelope_field "$envelope" skill) &&
    owns=$(envelope_field "$envelope" owns) &&
    verify=$(envelope_field "$envelope" verify) &&
    budget_minutes=$(envelope_field "$envelope" budget-minutes optional) &&
    budget_id=$(envelope_field "$envelope" budget-id optional)
  }; then
    fail "incomplete connectivity authorization envelope"
  fi
  [[ $auth == /* && $contract == /* && $auth != "$contract" &&
    ${auth%/*} == "${contract%/*}" && -f $auth && ! -L $auth &&
    -f $contract && ! -L $contract ]] || fail "connectivity authorization and contract must be separate files in the controller directory"
  parent=$(cd -P -- "${auth%/*}" && pwd) || fail "connectivity authorization directory is unavailable"
  [[ $auth == "$parent/${auth##*/}" && $parent != "$retained" && $parent != "$retained/"* ]] ||
    fail "connectivity authorization must resolve outside the retained worktree"
  reply=$(envelope_field "$envelope" reply-to optional) || fail "invalid connectivity authorization reply address"
  [ -z "$reply" ] || fail "connectivity authorization is for a headless launch without a reply address"
  digest=$(sha256sum <"$contract") || fail "could not hash the connectivity authorization contract"
  jq -es --arg task "$task" --arg unit "$unit" --arg repo "$repo" --arg worktree "$retained" \
    --arg branch "$branch" --arg base "$base" --arg skill "$skill" --arg digest "${digest%% *}" '
      select(length == 1) | .[0]
      | .kind == "connectivity-v1" and .task == $task and .unit == $unit
        and .repo == $repo and .worktree == $worktree and .branch == $branch
        and .base_commit == $base and .skill == $skill and .contract_sha256 == $digest
        and (.error_code == "ECONNRESET" or .error_code == "EAI_AGAIN")
        and (.launch_id | type == "string" and test("\\S"))
        and (.account_fingerprint | type == "string" and test("^[a-f0-9]{64}$"))
    ' "$auth" >/dev/null 2>&1 || fail "connectivity authorization does not match the retained unit"
  jq -es --arg task "$task" --arg unit "$unit" --arg repo "$repo" --arg base "$base" \
    --arg skill "$skill" --rawfile envelope "$envelope" --arg owns "$owns" --arg verify "$verify" \
    --arg bmin "$budget_minutes" --arg bid "$budget_id" '
      def absolute: type == "string" and startswith("/");
      def trim: sub("^\\s+"; "") | sub("\\s+$"; "");
      def nonempty_str: type == "string" and test("\\S");
      def valid_inv_item:
        type == "object"
        and (.id | nonempty_str)
        and (.category | IN("state", "recovery", "resource", "concurrency", "contract", "security", "data_integrity", "workflow"))
        and (.invariant | nonempty_str)
        and (.adjacent_case | nonempty_str)
        and (.control | nonempty_str)
        and ((has("test_target") | not) or .test_target == null or (.test_target | nonempty_str));
      def valid_assumption_item:
        type == "object"
        and (.id | nonempty_str)
        and (.dependency | nonempty_str)
        and (.subject | nonempty_str)
        and (.expected | nonempty_str)
        and ((has("kind") | not) or .kind == null or (.kind | IN("contract", "api", "interface", "symbol", "schema", "error_semantics", "storage", "registry", "file", "config", "behavior")))
        and (.evidence_paths | type == "array" and length > 0 and all(.[]; nonempty_str and (startswith("/") | not) and (test("(^|/)\\.\\.(/|$)") | not)));
      def valid_assumption_list($deps):
        (type == "array")
        and all(.[]; valid_assumption_item and (.dependency != $unit) and (.dependency | IN($deps[])))
        and (([.[].id] | length) == ([.[].id] | unique | length));
      def valid_risk_fields($u):
        ((has("risk_level") | not) or .risk_level == null or (.risk_level | IN("low", "moderate", "high")) or (.risk_level | type == "boolean"))
        and ((has("invariant_matrix") | not) or .invariant_matrix == null or ((.invariant_matrix | type == "array") and all(.invariant_matrix[]; valid_inv_item)))
        and ((has("time_budget") | not) or .time_budget == null or (
          (.time_budget | type == "object")
          and (.time_budget.target_minutes | (type == "number" and . > 0))
          and (if $bmin != "" then (($bmin | tonumber?) != null and ($bmin | tonumber) > 0 and .time_budget.target_minutes == ($bmin | tonumber)) else (.time_budget.target_minutes == $u.estimate_minutes) end)
          and ((.time_budget.budget_id // null) == null or ((.time_budget.budget_id | nonempty_str) and ($bid == "" or .time_budget.budget_id == $bid)))
          and (if .time_budget.target_minutes == $u.estimate_minutes then ((.time_budget.budget_breakdown // null) == ($u.budget_breakdown // null)) else ((.time_budget.budget_breakdown // null) == null or ((.time_budget.budget_breakdown | type == "object") and ((.time_budget.budget_breakdown.implementation_minutes // 0) + (.time_budget.budget_breakdown.verification_minutes // 0) == .time_budget.target_minutes))) end)
        ))
        and ((has("assumptions") | not) or (
          ((.assumptions // null) == ($u.assumptions // null))
          and (.assumptions == null or (.assumptions | valid_assumption_list($u.depends_on // [])))
        ));
      ($envelope | sub("(?s)^.*?\\n--- spec ---\\n"; "")
        | sub("\\nEND ORCH-UNIT[[:space:]]*$"; "") | sub("\\n+$"; "")) as $spec
      | ($owns | split(",") | map(trim)) as $paths
      | select(length == 1) | .[0]
      | .schema_version == 1 and .procedure_version == "v1" and .approved == true
        and .task == $task and .unit_id == $unit
        and ([.source_plan, .tooling, .helper_path, .dag_path] | all(.[]; absolute))
        and (.reading_list | type == "array" and length > 0
          and all(.[]; type == "string" and test("\\S")))
        and (.test_strategy | type == "string" and test("\\S"))
        and (.units | type == "array" and ([.[] | select(.id == $unit)] | length == 1))
        and (([.units[] | select(.id == $unit)][0]) as $sel |
          valid_risk_fields($sel)
          and ($sel | .id == $unit and .kind == "change" and .repo == $repo
            and .base_commit == $base and .skill == $skill and (.spec | sub("\\n+$"; "")) == $spec
            and .verify == $verify and .owns == $paths and (.depends_on | type == "array")
            and ((.assumptions == null) or (.assumptions | valid_assumption_list(.depends_on // [])))))
    ' "$contract" >/dev/null 2>&1 || fail "connectivity authorization requires the complete matching approved contract"
  dag=$(jq -r .dag_path "$contract")
  [[ $(jq -r .helper_path "$contract") -ef $script_dir/execution.py && -f $dag ]] ||
    fail "connectivity authorization contract does not identify the shipped helper and an existing DAG"
  jq -es --arg task "$task" --arg unit "$unit" --slurpfile contract "$contract" '
    def identity: {id, kind, repo, base_commit, skill, spec, verify, owns, depends_on, invariants: (.invariants // null), assumptions: (.assumptions // null)};
    ($contract[0].units[] | select(.id == $unit) | select((.planning_tier // "finalized") == "finalized") | identity) as $approved
    | select(length == 1) | .[0]
    | .task == $task and ([.units[] | select(.id == $unit) | select((.planning_tier // "finalized") == "finalized") | identity] == [$approved])
  ' "$dag" >/dev/null 2>&1 || fail "connectivity authorization contract does not match the current DAG unit"
}

check_recovery() {
  local repo_root=$1 retained=$2 skill=$3 envelope=$4 common git_dir listed=no entry
  local branch base evidence auth task_dir
  [ -f "$envelope" ] || fail "no envelope file $envelope"
  awk 'NF { last = $0 } END { exit (last != "END ORCH-UNIT") }' "$envelope" ||
    fail "recovery envelope has no closing marker"
  command -v "$claude" >/dev/null || fail "the claude CLI '$claude' is not on PATH"
  [[ ($skill == mz-dev-pipe:build || $skill == mz-dev-pipe:debug) &&
    $(envelope_field "$envelope" skill) == "$skill" &&
    $(envelope_field "$envelope" kind) == change &&
    $(envelope_field "$envelope" execution-profile) == approved-unit-v1 &&
    $(envelope_field "$envelope" repo) == "$repo_root" ]] ||
    fail "recovery requires an approved build or debug envelope for $repo_root"

  common=$(git -C "$repo_root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) ||
    fail "$repo_root is not a git repository"
  git_dir=$(git -C "$retained" rev-parse --absolute-git-dir 2>/dev/null) ||
    fail "$retained is not a git worktree"
  [[ $(git -C "$repo_root" rev-parse --show-toplevel) == "$repo_root" &&
    $retained != "$repo_root" && $git_dir != "$common" &&
    $(git -C "$retained" rev-parse --show-toplevel) == "$retained" &&
    $(git -C "$retained" rev-parse --path-format=absolute --git-common-dir) == "$common" ]] ||
    fail "recovery requires a separate linked worktree rooted at $retained"
  while IFS= read -r -d '' entry; do
    [[ $entry != "worktree $retained" ]] || listed=yes
  done < <(git -C "$repo_root" worktree list --porcelain -z)
  [ "$listed" = yes ] || fail "$retained is no longer a registered worktree"

  branch=$(envelope_field "$envelope" branch) || fail "missing or duplicate recovery branch"
  base=$(envelope_field "$envelope" base-commit) || fail "missing or duplicate recovery base"
  [[ $branch == orch/* && $(git -C "$retained" symbolic-ref -q HEAD) == "refs/heads/$branch" &&
    $(git -C "$retained" rev-parse HEAD) == "$base" ]] ||
    fail "recovery worktree branch or base no longer matches the envelope"

  auth=$(envelope_field "$envelope" connectivity-authorization optional) ||
    fail "invalid or duplicate connectivity authorization"
  evidence=$(envelope_field "$envelope" recovery-evidence optional) ||
    fail "invalid or duplicate recovery evidence"
  if [ -n "$auth" ]; then
    [ -z "$evidence" ] || fail "connectivity authorization cannot accompany finding recovery evidence"
    check_connectivity_authorization "$envelope" "$auth" "$retained" "$branch" "$base"
    printf '%s\n' "$branch"
    return
  fi

  [[ $evidence == "$retained"/.mz/task/*/test_review_followup.json &&
    -f $evidence && -s $evidence && ! -L $evidence ]] ||
    fail "recovery evidence must be an existing finding receipt in the retained worktree"
  task_dir=$(cd -P -- "${evidence%/*}" && pwd) || fail "recovery evidence directory is unavailable"
  [[ $evidence == "$task_dir/test_review_followup.json" && ${task_dir%/*} == "$retained/.mz/task" ]] ||
    fail "recovery evidence must resolve to the retained worktree task folder"
  printf '%s\n' "$branch"
}

# The harness addresses a session by the socket named after its process id.
address_of() {
  local sock
  sock="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cc-socks/$1.sock"
  [ -S "$sock" ] || return 1
  echo "uds:$sock"
}

session_field() {
  "$claude" agents --json 2>/dev/null | jq -r --arg k "$1" --arg v "$2" --arg f "$3" \
    'first(.[] | select(.[$k] == $v) | .[$f]) // empty'
}

# Seconds since a file changed; GNU stat takes -c, BSD stat takes -f (and GNU -f means something else).
age_of() {
  local mtime
  mtime=$(stat -c %Y "$1" 2>/dev/null || stat -f %m "$1")
  echo $(($(date +%s) - mtime))
}

# The unit's skill state is the newest state.md with a worker_unit line; the worker's own has none.
unit_state() {
  local file
  while IFS= read -r file; do
    if grep -q '^worker_unit:' "$file"; then
      echo "$file"
      return 0
    fi
  done < <(ls -t "$1"/.mz/task/*/state.md 2>/dev/null)
  return 1
}

# A YAML list under or after the key, flattened to one line.
what_remains_of() {
  local line items=() inside=0
  while IFS= read -r line; do
    if [ $inside -eq 0 ]; then
      [[ $line == what_remains:* ]] || continue
      inside=1
      line=${line#what_remains:}
      line=${line# }
      [ -z "$line" ] || [ "$line" = "[]" ] || items+=("$line")
    elif [[ $line =~ ^[[:space:]]*-[[:space:]]+(.*)$ ]]; then
      items+=("${BASH_REMATCH[1]}")
    else
      break
    fi
  done <"$1"
  [ ${#items[@]} -gt 0 ] || items=(none)
  local joined=${items[0]} item
  for item in "${items[@]:1}"; do joined+="; $item"; done
  echo "$joined"
}

# A wrapper that sets its account's env itself, such as gnai-claude, can stand in for claude.
claude=${MZ_ORCHESTRATE_CLAUDE:-claude}
script_dir=$(cd -P -- "$(dirname "${BASH_SOURCE[0]}")" && pwd)

[ $# -ge 1 ] || usage
cmd=$1
shift

case "$cmd" in
account)
  [ $# -eq 0 ] || usage
  account_fingerprint
  ;;
recovery-entry)
  [ $# -eq 0 ] || usage
  envelope=${MZ_ORCHESTRATE_RECOVERY_ENVELOPE:-}
  auth=${MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION:-}
  [[ $envelope == /* && $auth == /* && $auth == "$(envelope_field "$envelope" connectivity-authorization 2>/dev/null)" ]] ||
    fail "missing or mismatched connectivity authorization launch marker"
  worktree=$(pwd -P)
  repo=$(envelope_field "$envelope" repo)
  skill=$(envelope_field "$envelope" skill)
  check_recovery "$repo" "$worktree" "$skill" "$envelope" >/dev/null
  contract=$(envelope_field "$envelope" execution-contract)
  unit=$(envelope_field "$envelope" unit)
  dag=$(jq -r .dag_path "$contract")
  state=$worktree/.mz/orchestrate/execution.json
  [[ ! -L $worktree/.mz && ! -L $worktree/.mz/orchestrate && ! -L $state && ! -L $state.lock ]] ||
    fail "recovery phase evidence paths must stay in the retained worktree"
  for phase in test_author test_review red implementation local_verification verification; do
    if python3 "$script_dir/execution.py" --no-budget-consume --dag "$dag" --state "$state" \
      phase-resume --unit "$unit" --phase "$phase" --worktree "$worktree" >/dev/null; then
      continue
    else
      status=$?
      [ "$status" -eq 3 ] || exit "$status"
      printf 'phase=%s\n' "$phase"
      exit 0
    fi
  done
  printf 'phase=complete\n'
  ;;
bg)
  [ $# -eq 4 ] || usage
  repo=$1 name=$2 skill=$3 envelope=$4
  check_unit "$repo" "$name" "$envelope"
  self_pid=$(session_field sessionId "${CLAUDE_CODE_SESSION_ID:-}" pid)
  [ -n "$self_pid" ] || fallback "this session isn't listed by claude agents, so a --bg worker couldn't reply"
  reply_to=$(address_of "$self_pid") || fallback "no socket for this session (pid $self_pid)"
  allowed=("Skill(mz-orchestrate:orchestrate-worker)")
  [ "$skill" = direct ] || allowed+=("Skill($skill)")
  read -ra extra <<<"${MZ_ORCHESTRATE_WORKER_ARGS:-}"
  # The worker sends its ORCH-RESULT to reply-to; the field goes right under the envelope's first line.
  prompt=$(sed "1a\\
reply-to: $reply_to" "$envelope")
  # --allowedTools takes every word after it, so the prompt goes after --.
  out=$(cd "$repo" && "$claude" --bg --name "$name" --worktree "$name" --permission-mode auto \
    --permission-prompts none --settings '{"crossSessionInbound":"accept"}' \
    --allowedTools "${allowed[@]}" "${extra[@]}" -- "$prompt" 2>&1) || {
    case $out in *"not trusted"*) fallback "$repo is not a trusted workspace" ;; esac
    fail "claude --bg failed: $out"
  }
  id=$(sed -n 's/^backgrounded · \([^ ]*\) · .*/\1/p' <<<"$out")
  [ -n "$id" ] || fail "claude --bg printed no session id: $out"
  pid=
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    pid=$(session_field id "$id" pid)
    [ -z "$pid" ] || break
    sleep 1
  done
  [ -n "$pid" ] || fail "session $id never appeared in claude agents"
  address=$(address_of "$pid") || fail "no socket for session $id (pid $pid)"
  printf 'id=%s\naddress=%s\nreply_to=%s\nworktree=%s\nworktree_branch=%s\n' \
    "$id" "$address" "$reply_to" "$(cd "$repo" && pwd)/.claude/worktrees/$name" "worktree-$name"
  ;;
state)
  [ $# -eq 1 ] || usage
  status=$(session_field id "$1" status)
  echo "${status:-gone}"
  ;;
stop)
  [ $# -eq 1 ] || usage
  # Stopping a session that already ended fails harmlessly; one still busy is a real failure.
  if ! err=$("$claude" stop "$1" 2>&1) && [ "$(session_field id "$1" status)" = busy ]; then
    fail "could not stop session $1: $err"
  fi
  echo "stopped $1"
  ;;
run | recover)
  [ $# -eq 5 ] || usage
  repo=$1 skill=$3 envelope=$4 out=$5
  # Extra CLI arguments for development runs, such as --plugin-dir for unpublished plugins.
  read -ra extra <<<"${MZ_ORCHESTRATE_WORKER_ARGS:-}"
  worktree_args=()
  auth=''
  recovery_envelope=''
  if [ "$cmd" = run ]; then
    check_unit "$repo" "$2" "$envelope"
    worktree="$(cd "$repo" && pwd)/.claude/worktrees/$2"
    worktree_branch="worktree-$2"
    worktree_args=(-w "$2")
    launch_dir=$repo
  else
    repo=$(cd -P -- "$repo" && pwd) || fail "repository path is unavailable"
    worktree=$(cd -P -- "$2" && pwd) || fail "retained worktree path is unavailable"
    [[ $envelope == /* ]] || envelope=$PWD/$envelope
    [[ $out == /* ]] || out=$PWD/$out
    for arg in "${extra[@]}"; do
      case $arg in
        -w* | --worktree* | -r* | --resume* | -c* | --continue* | --fork-session* | --session-id* | --bg*)
          fail "worker arguments may not change the recovery checkout or session"
          ;;
      esac
    done
    worktree_branch=$(check_recovery "$repo" "$worktree" "$skill" "$envelope") || exit 1
    auth=$(envelope_field "$envelope" connectivity-authorization optional)
    if [ -n "$auth" ]; then
      account=$(cd "$worktree" && account_fingerprint) || exit 1
      [[ $account == "$(jq -r .account_fingerprint "$auth")" ]] ||
        fail "connectivity authorization account does not match the configured launcher"
      recovery_envelope=$envelope
    fi
    launch_dir=$worktree
  fi
  # Nobody answers a prompt in -p, so the skills the unit runs are approved up front.
  allowed=("Skill(mz-orchestrate:orchestrate-worker)")
  [ "$skill" = direct ] || allowed+=("Skill($skill)")
  status=0
  (cd "$launch_dir" &&
    CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=${CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS:-3600000} \
    MZ_ORCHESTRATE_CONNECTIVITY_AUTHORIZATION=$auth MZ_ORCHESTRATE_RECOVERY_ENVELOPE=$recovery_envelope \
      "$claude" -p "${worktree_args[@]}" --output-format json --permission-mode auto --permission-prompts none \
      --allowedTools "${allowed[@]}" "${extra[@]}" <"$envelope" >"$out") || status=$?
  [ ! -f "$out" ] || python3 "$script_dir/execution_redact.py" --in-place "$out"
  printf 'worktree=%s\nworktree_branch=%s\nexit=%s\n' "$worktree" "$worktree_branch" "$status"
  ;;
result)
  [ $# -eq 1 ] || usage
  [ -s "$1" ] || fail "no session output in $1"
  jq -e 'type == "object"' "$1" >/dev/null 2>&1 || fail "$1 is not the JSON a -p session prints"
  if ! jq -e '(.is_error | not) and (.result | type == "string")' "$1" >/dev/null; then
    err_summary=$(jq -r '"\(.subtype // "unknown"): \(.result // .error // "no text")"' "$1" |
      python3 "$script_dir/execution_redact.py")
    fail "the session ended without a result: $err_summary"
  fi
  jq -r '.result' "$1" | python3 "$script_dir/execution_redact.py"
  ;;
progress)
  [ $# -eq 2 ] || usage
  worktree=$1 base=$2
  [ -d "$worktree" ] || fail "no worktree at $worktree"
  if state=$(unit_state "$worktree"); then
    phase=$(sed -n '/^Phase: */{s///p;q}' "$state")
    phase_name=$(sed -n '/^PhaseName: */{s///p;q}' "$state")
    echo "state: $state"
    echo "phase: ${phase:-unknown}${phase_name:+ $phase_name}"
    echo "what_remains: $(what_remains_of "$state")"
    echo "state_age: $(age_of "$state")"
  else
    echo "state: none"
  fi
  echo "changed: $(git -C "$worktree" status --porcelain | wc -l | tr -d ' ')"
  head=$(git -C "$worktree" rev-parse HEAD) || fail "$worktree is not a git worktree"
  if [ "$head" = "$(git -C "$worktree" rev-parse "$base^{commit}")" ]; then
    echo "last_commit: none"
  else
    echo "last_commit: $(git -C "$worktree" log -1 --format='%h %s')"
  fi
  if [ -f "$worktree/.mz/orchestrate/budget-context.json" ]; then
    b_dag=$(jq -r '.dag_path // empty' "$worktree/.mz/orchestrate/budget-context.json" 2>/dev/null || true)
    b_st=$(jq -r '.state_path // empty' "$worktree/.mz/orchestrate/budget-context.json" 2>/dev/null || true)
    b_id=$(jq -r '.budget_id // empty' "$worktree/.mz/orchestrate/budget-context.json" 2>/dev/null || true)
    if [ -n "$b_dag" ] && [ -n "$b_st" ] && [ -n "$b_id" ] && [ -f "$b_dag" ] && [ -f "$b_st" ]; then
      if b_json=$(python3 "$script_dir/execution.py" --dag "$b_dag" --state "$b_st" \
        budget-status --budget-id "$b_id" --peek 2>/dev/null); then
        echo "budget: $(jq -r '"\(.durations.active_seconds)s/\(.effective_target_seconds)s (\(.status))"' <<<"$b_json" 2>/dev/null || echo unknown)"
      fi
    fi
  fi
  ;;
forget)
  [ $# -eq 1 ] || usage
  worktree=${1%/}
  # purge deletes every transcript of the path it gets, so only a worker's own worktree may be named.
  [[ ${worktree%/*} == */.claude/worktrees && ${worktree##*/} =~ ^orch-[A-Za-z0-9._-]+$ ]] ||
    fail "'$1' is not a worker worktree (<repo>/.claude/worktrees/orch-...)"
  # Each worktree is a project of its own to Claude Code, so its transcript would stay in /resume.
  if out=$("$claude" purge -y "$worktree" </dev/null 2>&1); then
    echo "forgot $worktree"
  elif [[ $out == *"No Claude Code project data found"* ]]; then
    echo "nothing to forget for $worktree"
  else
    fail "could not purge the sessions of $worktree: $out"
  fi
  ;;
*)
  usage
  ;;
esac
