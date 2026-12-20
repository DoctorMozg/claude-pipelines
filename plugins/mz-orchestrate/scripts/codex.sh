#!/usr/bin/env bash
# Runs one unit on Codex: builds the unit's worktree and brief, runs its skill with `codex exec`,
# then runs verify, commits the owned paths and prints the ORCH-RESULT itself.
{ set +x; } 2>/dev/null
set -euo pipefail

usage() {
  echo "usage: codex.sh <repo> <name> <envelope-file> <out-dir>" >&2
  echo "       codex.sh brief <envelope-file>" >&2
  echo "       codex.sh finish <worktree> <envelope-file> <out-dir> <last-message-file>" >&2
  echo "       codex.sh run-retry <repo> <name> <envelope-file> <out-dir> <dag> <state>" >&2
  echo "       codex.sh finish-retry <worktree> <envelope-file> <out-dir> <last-message-file> <dag> <state>" >&2
  exit 2
}

fail() {
  echo "codex.sh: $*" >&2
  exit 1
}

# brief and finish serve a Codex child that T3 starts in its own worktree: brief prints the task
# text for it, finish takes its final message and does what is left: verify, commit, ORCH-RESULT.
mode=run
retry_dag='' retry_state=''
case ${1:-} in
run-retry | finish-retry)
  [ "$#" -eq 7 ] || usage
  mode=${1%-retry}
  retry_dag=$6 retry_state=$7
  set -- "$2" "$3" "$4" "$5"
  ;;
esac
case ${1:-} in
brief | finish)
  mode=$1
  shift
  ;;
esac
case $mode in
brief) [ $# -eq 1 ] || usage ;;
*) [ $# -eq 4 ] || usage ;;
esac
if [ "$mode" = brief ]; then
  envelope=$1
elif [ "$mode" = finish ]; then
  wt=$1 envelope=$2 out=$3 last_message=$4
  [ -d "$wt" ] || fail "no worktree $wt"
  [ -f "$last_message" ] || fail "no last-message file $last_message"
else
  repo=$1 name=$2 envelope=$3 out=$4
fi
[ -f "$envelope" ] || fail "no envelope file $envelope"

field() { sed -n "/^--- spec ---$/q; /^$1: /{s///p;q;}" "$envelope"; }
if [ "$mode" != run ]; then
  repo=$(field repo)
else
  [[ $name =~ ^[A-Za-z0-9._-]+$ ]] || fail "worktree name '$name' may hold only letters, digits, '.', '_' and '-'"
  command -v codex >/dev/null || fail "the codex CLI is not on PATH"
fi
git -C "$repo" rev-parse --git-dir >/dev/null 2>&1 || fail "$repo is not a git repository"

task=$(field task) unit=$(field unit) title=$(field title) kind=$(field kind) skill=$(field skill)
base=$(field base-commit) branch=$(field branch) owns=$(field owns) verify=$(field verify)
verify_json=$(field verify-json) retry_launch=$(field retry-launch)
if [ -n "$verify_json" ]; then
  [ -z "$verify" ] || fail "use either verify or verify-json"
  # The sentinel prevents command substitution from dropping the command's trailing newlines.
  verify=$(jq -erj 'select(type == "string" and index("\u0000") == null) + "\u001f"' <<<"$verify_json") ||
    fail "invalid verify-json in $envelope"
  verify=${verify%$'\x1f'}
fi
profile=$(field execution-profile) contract=$(field execution-contract)
budget_minutes=$(field budget-minutes) budget_breakdown=$(field budget-breakdown)
budget_id=$(field budget-id) budget_dag=$(field budget-dag)
budget_controller_state=$(field budget-controller-state)
profile=${profile:-full}
contract=${contract:-none}
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [ -n "$verify_json" ]; then
  spec=$(sed -n '1,/^--- spec ---$/d; /^END ORCH-UNIT$/q; p' "$envelope"; printf '\x1f')
  spec=${spec%$'\x1f'}
  spec=${spec%$'\n'}
else
  spec=$(sed -n '/^--- spec ---$/,/^END ORCH-UNIT$/{/^--- spec ---$/d;/^END ORCH-UNIT$/d;p;}' "$envelope")
fi
for key in task unit kind skill base branch; do
  [ -n "${!key}" ] || fail "the envelope in $envelope has no ${key/base/base-commit} line"
done

unit_md() {
  printf '# Unit %s: %s\n\n- task: %s\n- kind: %s\n- skill: %s\n- owns: %s\n- verify: %s\n' \
    "$unit" "$title" "$task" "$kind" "$skill" "$owns" "$verify"
  [ -z "$budget_minutes" ] || printf -- '- budget-minutes: %s\n' "$budget_minutes"
  [ -z "$budget_breakdown" ] || printf -- '- budget-breakdown: %s\n' "$budget_breakdown"
  [ -z "$budget_id" ] || printf -- '- budget-id: %s\n' "$budget_id"
  printf -- '- execution-profile: %s\n- execution-contract: %s\n\n## Spec\n\n%s\n' \
    "$profile" "$contract" "$spec"
}

budget_notice=""
if [ -n "$budget_minutes" ]; then
  budget_notice="Time budget: ${budget_minutes}m active${budget_breakdown:+ ($budget_breakdown)}${budget_id:+ [$budget_id]} (advisory soft target, separate from the 45m watchdog; reminders at 80%, 95%, target with ETA request, and every 5 active minutes overdue; continue productive mandatory work and never waive required checks or expand owns)."
fi

if [ "$skill" = direct ] && [ -n "$retry_launch" ]; then
  prompt="Carry out the unit in .mz/orchestrate/unit.md. Edit only its owned paths and run local checks.${budget_notice:+ $budget_notice} The wrapper commits and runs the exact verify command, so leave your edits uncommitted. End with STATUS: DONE, STATUS: DONE_WITH_CONCERNS or STATUS: BLOCKED on its own line."
elif [ "$skill" = direct ]; then
  prompt="Carry out the unit in .mz/orchestrate/unit.md yourself.${budget_notice:+ $budget_notice} Edit only files matching its owns globs, except a fix of a few lines to an existing file the work truly needs, which you name with its reason under ## Concerns. Run its verify command, and don't commit, ask questions or create worktrees. End with a short summary of what changed, any concern under ## Concerns or blocker under ## Blocker, and, as the very last line, STATUS: DONE, STATUS: DONE_WITH_CONCERNS or STATUS: BLOCKED."
else
  prompt="Use the $skill skill with the argument unit:.mz/orchestrate/unit.md.${budget_notice:+ $budget_notice} Worker mode decides every gate, so never ask a question. Edit only files matching the unit's owns globs, except a fix of a few lines to an existing file the work truly needs, which you name with its reason under ## Concerns, and don't commit. End with the skill's final message, whose very last line is its STATUS line."
fi

if [ "$mode" = brief ]; then
  # The child gets only this text. T3 prepared its checkout from the orchestrator's commit, not the unit's base.
  printf 'You run one orchestration unit in the checkout you start in. Do these steps in order.\n\n'
  printf '1. Run: git checkout -B %s %s\n' "$branch" "$base"
  printf '2. Create .mz/orchestrate/unit.md with exactly the text between the BEGIN and END lines.\n\nBEGIN unit.md\n'
  unit_md
  printf 'END unit.md\n\n'
  [ -z "$budget_notice" ] || printf '   %s\n\n' "$budget_notice"
  if [ -n "$budget_dag" ] && [ -r "$budget_dag" ]; then
    bstart_base=$(jq -nc --arg unit "$unit" --arg bid "$budget_id" \
      --arg bmin "$budget_minutes" --arg ctrl "$budget_controller_state" \
      '{unit:$unit,phase:"setup"}
       + (if $bid != "" then {budget_id:$bid} else {} end)
       + (if $bmin != "" then {target_minutes:($bmin | tonumber)} else {} end)
       + (if $ctrl != "" then {controller_state:$ctrl} else {} end)')
    bstart_escaped=${bstart_base//\'/\'\\\'\'}
    # shellcheck disable=SC2016
    printf '   Initialize local worker budget state by running: mkdir -p .mz/orchestrate && jq -nc --arg wt "$(pwd)" '\''%s + {worktree:$wt}'\'' > .mz/orchestrate/budget-start.json && python3 "%s/execution.py" --dag "%s" --state ".mz/orchestrate/execution.json" budget-start --request .mz/orchestrate/budget-start.json && rm -f .mz/orchestrate/budget-start.json\n\n' \
      "$bstart_escaped" "$script_dir" "$budget_dag"
  elif [ -n "$budget_minutes" ]; then
    env_dag_json=$(jq -nc --arg task "$task" --arg repo "$repo" --arg unit "$unit" --arg title "$title" \
      --arg kind "$kind" --arg skill "$skill" --arg spec "$spec" --arg verify "$verify" \
      --arg owns "$owns" --argjson est "$budget_minutes" \
      '{task:$task,project:$repo,delivery:"local",
        shipments:[{id:"S1_Envelope",title:"Envelope",repo:$repo,parent:null,shared:[],standalone:"worker"}],
        units:[{id:$unit,title:$title,kind:$kind,repo:$repo,skill:$skill,spec:$spec,
          owns:($owns | split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0))),
          verify:$verify,depends_on:[],shipment:"S1_Envelope",estimate_minutes:$est,status:"running",attempts:1}]}')
    env_dag_escaped=${env_dag_json//\'/\'\\\'\'}
    bstart_base=$(jq -nc --arg unit "$unit" --arg bid "$budget_id" \
      --arg bmin "$budget_minutes" --arg ctrl "$budget_controller_state" \
      '{unit:$unit,phase:"setup"}
       + (if $bid != "" then {budget_id:$bid} else {} end)
       + (if $bmin != "" then {target_minutes:($bmin | tonumber)} else {} end)
       + (if $ctrl != "" then {controller_state:$ctrl} else {} end)')
    bstart_escaped=${bstart_base//\'/\'\\\'\'}
    # shellcheck disable=SC2016
    printf '   Initialize local worker budget state by running: mkdir -p .mz/orchestrate && printf '\''%%s\\n'\'' '\''%s'\'' > .mz/orchestrate/envelope-dag.json && jq -nc --arg wt "$(pwd)" '\''%s + {worktree:$wt}'\'' > .mz/orchestrate/budget-start.json && python3 "%s/execution.py" --dag ".mz/orchestrate/envelope-dag.json" --state ".mz/orchestrate/execution.json" budget-start --request .mz/orchestrate/budget-start.json && rm -f .mz/orchestrate/budget-start.json\n\n' \
      "$env_dag_escaped" "$bstart_escaped" "$script_dir"
  fi
  printf '3. %s\n' "$prompt"
  printf '4. Do not commit or push. Your message must also hold one line of its own, worktree: followed by the output of pwd.\n'
  exit 0
fi

repo=$(cd "$repo" && git rev-parse --show-toplevel)
[ "$mode" = finish ] || wt=$repo/.claude/worktrees/$name
mkdir -p "$out"

report_path=none report_text=none decisions_text=none

redact_stream() {
  python3 "$script_dir/execution_redact.py"
}

redact_files() {
  python3 "$script_dir/execution_redact.py" --in-place "$@"
}

# status verify head-commit files notes; the worktree is reported only once it exists.
result() {
  { set +x; } 2>/dev/null
  local where=none
  if [ -d "$wt" ]; then
    where=$wt
    if [ -f "$wt/.mz/orchestrate/execution.json" ]; then
      cp "$wt/.mz/orchestrate/execution.json" "$out/worker-execution.json"
      redact_files "$out/worker-execution.json"
    fi
  fi
  {
    printf 'ORCH-RESULT v1 (handle with mz-orchestrate:orchestrate)\n'
    printf 'task: %s\nunit: %s\nstatus: %s\nrepo: %s\nworktree: %s\nbranch: %s\n' \
      "$task" "$unit" "$1" "$repo" "$where" "$branch"
    printf 'head-commit: %s\nverify: %s\nfiles: %s\nreport: %s\n' "$3" "$2" "$4" "$report_path"
    printf -- '--- notes ---\n%s\n--- report ---\n%s\n' "${5:-none}" "$report_text"
    printf -- '--- decisions ---\n%s\nEND ORCH-RESULT\n' "$decisions_text"
  } | redact_stream | tee "$out/result.txt"
  exit 0
}

sandbox=()
if [ -n "$retry_launch" ] || [ -n "$retry_dag" ]; then
  if [[ -z $retry_launch || -z $retry_dag || -z $retry_state ]]; then
    result REFUSED not-run none "" "protected retry needs its coordinator DAG, state and launch"
  fi
  if [[ -z $verify_json || ( $profile != approved-unit-v1 && $skill != direct ) ]]; then
    result REFUSED not-run none "" "protected retry needs verify-json and the approved change profile"
  fi
  retry_exec=(python3 "$script_dir/execution.py" --dag "$retry_dag" --state "$retry_state")
  "${retry_exec[@]}" retry-worker --unit "$unit" --launch "$retry_launch" --worktree "$wt" >"$out/retry-worker.json" ||
    result REFUSED not-run none "" "protected retry claim is missing or stale"
  if ! jq -e --arg task "$task" --arg repo "$repo" --arg branch "$branch" --arg base "$base" \
    --arg kind "$kind" --arg skill "$skill" --arg spec "$spec" --arg verify "$verify" --arg owns "$owns" \
    '.repo == $repo and .branch == $branch and .base_commit == $base and .kind == $kind
     and .skill == $skill and .spec == $spec and .verify == $verify and .retry_task == $task
     and .owns == ($owns | split(",") | map(gsub("^\\s+|\\s+$"; "")))' "$out/retry-worker.json" >/dev/null; then
    result REFUSED not-run none "" "protected retry envelope differs from the claimed unit"
  fi
  if [ "$mode" = finish ] && ! jq -e '.worker_worktree != null' "$out/retry-worker.json" >/dev/null; then
    result REFUSED not-run none "" "protected retry has no recorded worker start"
  fi
  coordinator=$(jq -er .coordinator_directory "$out/retry-worker.json")
  sandbox=(bwrap --bind / / --unshare-pid --die-with-parent --new-session --proc /proc --dev /dev
    --tmpfs "$coordinator" --)
fi

if [ "$mode" = run ] && [ "$skill" != direct ]; then
  plugin=${skill%%:*}
  codex plugin list 2>/dev/null | grep -Eq "^${plugin}@[^ ]+ +installed, enabled" ||
    result REFUSED not-run none "" "skill not installed: $plugin is not installed and enabled in Codex"
fi

case $profile in
full) ;;
approved-unit-v1)
  case $skill in
  mz-dev-pipe:build | mz-dev-pipe:debug) lean_phases="test_author test_review red implementation local_verification" ;;
  mz-dev-pipe:polish) lean_phases="red implementation local_verification" ;;
  *) lean_phases="" ;;
  esac
  if [ "$kind" != change ] || [ -z "$lean_phases" ] || [ ! -r "$contract" ]; then
    result REFUSED not-run none "" "invalid approved-unit-v1 contract or skill"
  fi
  if ! jq -e --arg unit "$unit" --arg repo "$repo" --arg base "$base" \
    --arg spec "$spec" --arg verify "$verify" --arg owns "$owns" --arg skill "$skill" \
    --arg helper "$script_dir/execution.py" --arg bmin "$budget_minutes" --arg bid "$budget_id" \
    'def nonempty_str: type == "string" and test("\\S");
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
     .schema_version == 1 and .procedure_version == "v1" and .approved == true
     and .unit_id == $unit and .helper_path == $helper
     and (.source_plan | type == "string" and length > 0)
     and (.tooling | type == "string" and length > 0)
     and (.dag_path | type == "string" and length > 0)
     and (.reading_list | type == "array")
     and (.test_strategy | type == "string" and length > 0)
     and ([.units[] | select(.id == $unit)] | length == 1)
     and (([.units[] | select(.id == $unit)][0]) as $sel |
       valid_risk_fields($sel)
       and ($sel |
         .repo == $repo and .base_commit == $base and .spec == $spec
         and .verify == $verify and (.verify | length > 0)
         and .skill == $skill and .kind == "change"
         and ((.assumptions == null) or (.assumptions | valid_assumption_list(.depends_on // [])))
         and (.owns | type == "array" and length > 0)
         and (.owns == ($owns | split(",") | map(gsub("^\\s+|\\s+$"; ""))))))' "$contract" >/dev/null; then
    result REFUSED not-run none "" "approved execution identity does not match envelope"
  fi
  dag_path=$(jq -r .dag_path "$contract")
  for input in "$dag_path" "$(jq -r .source_plan "$contract")" "$(jq -r .tooling "$contract")"; do
    [ -r "$input" ] || result REFUSED not-run none "" "missing approved input: $input"
  done
  if ! jq -e --arg unit "$unit" --slurpfile dag "$dag_path" \
    'def binding: {id,kind,repo,skill,spec,owns,verify,depends_on,base_commit,invariants:(.invariants // null),assumptions:(.assumptions // null)};
     [.units[] | select(.id == $unit) | select((.planning_tier // "finalized") == "finalized") | binding] as $cb
     | ($cb | length == 1) and ($cb ==
     [$dag[0].units[] | select(.id == $unit) | select((.planning_tier // "finalized") == "finalized") | binding])' "$contract" >/dev/null; then
    result REFUSED not-run none "" "execution contract is stale against current DAG"
  fi
  ;;
*) result REFUSED not-run none "" "unknown execution-profile: $profile" ;;
esac

if [ "$mode" = finish ]; then
  # T3 made the worktree and the child switched it to the unit branch; refuse one that drifted.
  [ "$(git -C "$wt" symbolic-ref -q --short HEAD)" = "$branch" ] ||
    result FAILED not-run none "" "worktree $wt is not on branch $branch"
  git -C "$wt" merge-base --is-ancestor "$base" HEAD ||
    result FAILED not-run none "" "branch $branch does not contain base-commit $base"
  code=0
  cp "$last_message" "$out/last.txt"
  redact_files "$out/last.txt"
  : >"$out/stderr.log"
  if [ -f "$wt/.mz/orchestrate/execution.json" ]; then
    cp "$wt/.mz/orchestrate/execution.json" "$out/worker-execution.json"
    redact_files "$out/worker-execution.json"
  fi
else
  if [ -n "$retry_launch" ]; then
    "${retry_exec[@]}" retry-worker --unit "$unit" --launch "$retry_launch" --worktree "$wt" --start \
      >"$out/retry-start.json" ||
      result REFUSED not-run none "" "protected retry worker start was already used"
  fi
  if ! "${sandbox[@]}" git -C "$repo" worktree add -q --detach "$wt" "$base" >"$out/git.log" 2>&1 ||
    ! "${sandbox[@]}" git -C "$wt" checkout -q -B "$branch" >>"$out/git.log" 2>&1; then
    redact_files "$out/git.log"
    result FAILED not-run none "" "worktree: $(cat "$out/git.log")"
  fi
  redact_files "$out/git.log"

  mkdir -p "$wt/.mz/orchestrate"
  unit_md >"$wt/.mz/orchestrate/unit.md"

  src_budget_dag=${dag_path:-$budget_dag}
  if [ -z "$src_budget_dag" ] && [ -n "$retry_dag" ] && { [ -n "$budget_minutes" ] || [ -n "$budget_id" ]; }; then
    src_budget_dag=$retry_dag
  fi
  if [ -z "$src_budget_dag" ] && [ -n "$budget_minutes" ]; then
    src_budget_dag=$wt/.mz/orchestrate/envelope-dag.json
    jq -n --arg task "$task" --arg repo "$repo" --arg unit "$unit" --arg title "$title" \
      --arg kind "$kind" --arg skill "$skill" --arg spec "$spec" --arg verify "$verify" \
      --arg owns "$owns" --argjson est "$budget_minutes" \
      '{task:$task,project:$repo,delivery:"local",
        shipments:[{id:"S1_Envelope",title:"Envelope",repo:$repo,parent:null,shared:[],standalone:"worker"}],
        units:[{id:$unit,title:$title,kind:$kind,repo:$repo,skill:$skill,spec:$spec,
          owns:($owns | split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0))),
          verify:$verify,depends_on:[],shipment:"S1_Envelope",estimate_minutes:$est,status:"running",attempts:1}]}' \
      >"$src_budget_dag" 2>/dev/null || src_budget_dag=''
  fi
  if [ -n "$src_budget_dag" ] && [ -r "$src_budget_dag" ]; then
    eff_ctrl_state=${budget_controller_state:-$retry_state}
    jq -n --arg unit "$unit" --arg wt "$wt" --arg bid "$budget_id" \
      --arg bmin "$budget_minutes" --arg ctrl "$eff_ctrl_state" \
      '{unit:$unit,worktree:$wt,phase:"setup"}
       + (if $bid != "" then {budget_id:$bid} else {} end)
       + (if $bmin != "" then {target_minutes:($bmin | tonumber)} else {} end)
       + (if $ctrl != "" then {controller_state:$ctrl} else {} end)' \
      >"$wt/.mz/orchestrate/budget-start.json"
    python3 "$script_dir/execution.py" --dag "$src_budget_dag" \
      --state "$wt/.mz/orchestrate/execution.json" \
      budget-start --request "$wt/.mz/orchestrate/budget-start.json" \
      >"$out/budget-start.json" 2>/dev/null || true
  fi

  # Extra CLI arguments, such as -m <model>, from the environment.
  read -ra extra <<<"${MZ_ORCHESTRATE_CODEX_ARGS:-}"
  # --ephemeral is left out on purpose: Codex subagents load their context from the session file.
  code=0
  "${sandbox[@]}" codex exec -C "$wt" -s workspace-write --json -o "$out/last.txt" "${extra[@]}" "$prompt" \
    </dev/null >"$out/events.jsonl" 2>"$out/stderr.log" || code=$?
  redact_files "$out/last.txt" "$out/events.jsonl" "$out/stderr.log"
  if [ -f "$wt/.mz/orchestrate/execution.json" ]; then
    cp "$wt/.mz/orchestrate/execution.json" "$out/worker-execution.json"
    redact_files "$out/worker-execution.json"
  fi
fi

final=$(cat "$out/last.txt" 2>/dev/null || true)
status=$(grep -o '^STATUS: [A-Z_]*' <<<"$final" | tail -n 1 | cut -d' ' -f2 || true)
notes=$(grep -v '^STATUS: ' <<<"$final" || true)
case $status in
DONE | DONE_WITH_CONCERNS | BLOCKED) ;;
*) result FAILED not-run none "" "codex exited $code without a STATUS line: $(tail -n 5 "$out/stderr.log")" ;;
esac

if [ "$status" = BLOCKED ]; then
  result BLOCKED not-run none "" "$notes"
fi

if [ "$kind" != change ]; then
  # A review or context skill names its report under `## Report`; the text goes back whole,
  # because a context unit's dependents read it after this worktree is gone.
  path=$(sed -n '/^## Report$/,${/^## Report$/d;/^[[:space:]]*$/d;p;q;}' <<<"$final" | tr -d '`')
  [ -z "$path" ] || [[ $path == /* ]] || path=$wt/$path
  if [ -n "$path" ] && [ -f "$path" ]; then
    report_path=$path
    report_text=$(cat "$path")
  fi
  result "$status" not-run none "" "$notes"
fi

commit_owned() {
  local glob
  local -a globs excluded=()
  IFS=, read -ra globs <<<"$owns"
  for glob in "${globs[@]}"; do
    glob=${glob#"${glob%%[![:space:]]*}"}
    glob=${glob%"${glob##*[![:space:]]}"}
    # A glob with no file behind it is normal for a unit that left it alone.
    "${sandbox[@]}" git -C "$wt" add -A -- ":(glob)$glob" 2>/dev/null || true
    excluded+=(":(exclude,glob)$glob")
  done
  if [ -n "$retry_launch" ] && ! git -C "$wt" diff --cached --quiet -- . "${excluded[@]}"; then
    result FAILED not-run none "" "candidate index includes changes outside the approved scope"
  fi
  # A small fix to a tracked file outside owns ships with the unit; the orchestrator decides whether it stands.
  # New files outside owns are caches or build output and stay behind. A protected retry keeps its approved scope.
  [ -n "$retry_launch" ] || "${sandbox[@]}" git -C "$wt" add -u
  if git -C "$wt" diff --cached --quiet; then
    if [ -z "$retry_launch" ]; then
      [ "$status" = DONE ] && status=DONE_WITH_CONCERNS
      notes=$(printf 'no changes\n%s' "$notes")
    fi
  elif ! "${sandbox[@]}" git -C "$wt" commit -q -m "orch $unit: $title" >"$out/commit.log" 2>&1; then
    redact_files "$out/commit.log"
    result FAILED "$verified" none "" "commit: $(cat "$out/commit.log")"
  fi
  [ ! -f "$out/commit.log" ] || redact_files "$out/commit.log"
}

verified=not-run
if [ "$profile" = approved-unit-v1 ]; then
  local_state=$wt/.mz/orchestrate/execution.json
  for phase in $lean_phases; do
    if ! python3 "$script_dir/execution.py" --no-budget-consume --dag "$dag_path" --state "$local_state" \
      phase-resume --unit "$unit" --phase "$phase" --worktree "$wt" >"$out/phase-$phase.json"; then
      result BLOCKED not-run none "" "missing or stale $phase evidence; see $out/phase-$phase.json"
    fi
  done
fi
if [ -n "$retry_launch" ]; then
  commit_owned
  jq -n --arg id "retry-$retry_launch-candidate" --arg worktree "$wt" --arg command "$verify" \
    --arg unit "$unit" --arg launch "$retry_launch" \
    '{id:$id,worktree:$worktree,command:$command,cache_context:null,
      retry_unit:$unit,retry_launch:$launch,retry_stage:"candidate"}' >"$out/candidate-request.json"
  "${retry_exec[@]}" --no-budget-consume check --request "$out/candidate-request.json" >"$out/verify-receipt.json" ||
    result FAILED fail none "" "candidate verification failed; see $out/verify-receipt.json"
  verified=pass
elif [ -n "$verify" ]; then
  verified=fail
  if [ "$profile" = approved-unit-v1 ]; then
    request=$wt/.mz/orchestrate/verify-request.json
    jq -n --arg id "unit-verify-$unit" --arg worktree "$wt" --arg command "$verify" \
      '{id:$id,worktree:$worktree,command:$command,timeout_seconds:600,cache_context:null}' >"$request"
    python3 "$script_dir/execution.py" --no-budget-consume --dag "$dag_path" --state "$local_state" \
      check --request "$request" >"$out/verify-receipt.json" && verified=pass
    [ "$verified" = pass ] || result FAILED fail none "" "verify failed; see $out/verify-receipt.json"
  else
    verify_code=0
    (cd "$wt" && bash -c "$verify") 2>&1 | redact_stream >"$out/verify.log" || verify_code=$?
    [ "$verify_code" -eq 0 ] && verified=pass
  fi
fi
if [ "$profile" = approved-unit-v1 ]; then
    if ! python3 "$script_dir/execution.py" --no-budget-consume --dag "$dag_path" --state "$local_state" \
      phase-resume --unit "$unit" --phase local_verification --worktree "$wt" >"$out/phase-local_verification.json"; then
      result BLOCKED fail none "" "local_verification evidence became stale during verify; see $out/phase-local_verification.json"
    fi
    # The wrapper records its own stage only after the build's required artifacts validate.
    inputs=$(git -C "$wt" ls-files --cached --others --exclude-standard -z | jq -Rs 'split("\u0000")[:-1]')
    jq -n --arg unit "$unit" --arg wt "$wt" --arg receipt "$out/verify-receipt.json" \
      --arg local_receipt "$out/phase-local_verification.json" \
      --arg brief "$wt/.mz/orchestrate/unit.md" --argjson inputs "$inputs" \
      --slurpfile implementation "$out/phase-implementation.json" \
      '{unit:$unit,phase:"verification",worktree:$wt,status:"complete",procedure_version:"v1",
        dependency_identity:$implementation[0].dependency_identity,
        inputs:([$brief] + ($inputs | map($wt + "/" + .))),artifacts:[$local_receipt,$receipt]}' \
      >"$wt/.mz/orchestrate/verification-phase.json"
    python3 "$script_dir/execution.py" --no-budget-consume --dag "$dag_path" --state "$local_state" \
      phase-save --request "$wt/.mz/orchestrate/verification-phase.json" >"$out/verification-phase.json" ||
      result BLOCKED pass none "" "verification evidence unavailable; see $out/verification-phase.json"
    notes=$(printf 'implementation: implemented\nreview: pending\nevidence: %s\n%s' "$local_state" "$notes")
fi

[ -n "$retry_launch" ] || commit_owned

# The worktree is fresh and .mz/ is never committed, so any decisions.md under it is this unit's.
for f in "$wt"/.mz/task/*/decisions.md; do
  [ -f "$f" ] || continue
  if [ "$decisions_text" = none ]; then decisions_text=$(cat "$f"); else decisions_text+=$'\n'$(cat "$f"); fi
done

result "$status" "$verified" "$(git -C "$wt" rev-parse HEAD)" \
  "$(git -C "$wt" diff --name-only "$base"..HEAD | paste -sd, -)" "$notes"
