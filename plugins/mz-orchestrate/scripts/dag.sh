#!/usr/bin/env bash
# The $names inside single-quoted jq programs are jq variables, not shell ones.
# shellcheck disable=SC2016
# Every deterministic step on an orchestration DAG (dag.json), so the model never computes it by hand.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: dag.sh <dag.json> lint [peers.json]
       dag.sh <dag.json> ready
       dag.sh <dag.json> list <status>
       dag.sh <dag.json> fits <unit> <peers.json>
       dag.sh <dag.json> strays <unit> < scope-output
       dag.sh <dag.json> add <unit.json> [peers.json]
       dag.sh <dag.json> refresh-unit <unit> <patch.json> [peers.json]
       dag.sh <dag.json> snapshot <new-path>
       dag.sh <dag.json> apply-replan <candidate.json> <reviewed-sha256> <baseline.json> <editable.json> [peers.json]
       dag.sh <dag.json> mark <unit> <status> [key=value ...]
       dag.sh <dag.json> skip <unit>
       dag.sh <dag.json> requeue <unit>
       dag.sh <dag.json> ship-mark <shipment> <status> [key=value ...]
       dag.sh <dag.json> ship-list [status]
       dag.sh <dag.json> render
       dag.sh <dag.json> verification [execution.json]
       dag.sh <dag.json> summary <unit-deadline-minutes> <max-workers> [execution.json [state.md]]
EOF
  exit 2
}

[ $# -ge 2 ] || usage
dag=$1
cmd=$2
shift 2

command -v jq >/dev/null || {
  echo "dag.sh: jq is required" >&2
  exit 1
}
if [ "$dag" != - ] || [ "$cmd" != ready ]; then
  [ -f "$dag" ] || {
    echo "dag.sh: $dag does not exist" >&2
    exit 1
  }
  jq -e 'type == "object" and (.units | type == "array")' "$dag" >/dev/null 2>&1 || {
    echo "dag.sh: $dag is not a DAG (an object with a units array)" >&2
    exit 1
  }
fi

statuses='pending running done merged blocked failed skipped'
mark_keys='base_commit branch head_commit worktree worktree_branch backend_used task_id thread_id launch_id deadline extended result note'
ship_statuses='pending running done verified open landed merged skipped blocked'
ship_keys='branch base_branch pr_number pr_url landed diff_lines note'
# How far a unit may edit outside its owns without the owner's approval.
STRAY_MAX_FILES=2
STRAY_MAX_LINES=20
# Test, fixture and snapshot files outside owns skip those caps. Keep both patterns equal to the ones in
# execution_gates.py; a test compares them.
STRAY_TEST_PATHS='(^|/)(tests?|__tests__|fixtures?|testdata|golden|snapshots|__snapshots__)/|(^|/)test_[^/]*$|_test\.[^/]*$|\.(test|spec)\.[^/]*$|\.(snap|golden)$|(^|/)conftest\.py$'
STRAY_PROTECTED_PATHS='(^|/)(migrations?|alembic)/|(^|/)([^/]+\.lock|package-lock\.json|pnpm-lock\.yaml|go\.sum)$'

# Shared jq definitions. A glob's literal prefix is everything before its first wildcard; two
# globs may overlap when one prefix starts with the other, which errs toward reporting a clash.
lib='
def deps: reduce .units[] as $u ({}; .[$u.id] = ($u.depends_on // []));
def closure($d; $id):
  {front: ($d[$id] // []), seen: []}
  | until(.front | length == 0; .seen += .front | .front = (([.front[] | $d[.][]?] | unique) - .seen))
  | .seen;
def prefix: sub("[*?\\[{].*$"; "");
def overlaps($a; $b): ($a | prefix) as $p | ($b | prefix) as $q | ($p | startswith($q)) or ($q | startswith($p));
def under($g; $role): ($g | prefix) as $p | any($role[]; . as $r | $p | startswith($r | prefix));
def t3_backend: (. // "auto") | . == "t3" or test("^t3:[^/[:space:]]+/[^/[:space:]]+$");
def owns_list: if (.owns | type) == "array" then .owns else [] end;
# Shipment parents as an id -> parent map; the walk stops at a root, an unknown parent or a cycle.
def parents:
  reduce ((.shipments | if type == "array" then .[] else empty end) | select(type == "object" and (.id | type) == "string")) as $s
    ({}; .[$s.id] = $s.parent);
def ancestors($p; $id):
  {cur: $p[$id], seen: []}
  | until(. as $x | ($x.cur | type) != "string" or ($x.seen | index($x.cur)) != null or ($p | has($x.cur) | not);
          .seen += [.cur] | .cur = $p[.cur])
  | .seen;
def related($p; $a; $b): $a == $b or ($b | IN(ancestors($p; $a)[])) or ($a | IN(ancestors($p; $b)[]));
def shared_of($sby; $id): ($sby[$id].shared // []) | if type == "array" then . else [] end;
# Shipments in tree order: each parent before its children, siblings by array position.
def ship_walk($all; $p; $d):
  $all[] | select((.parent // null) == $p) | (.id as $id | {s: ., depth: $d}, ship_walk($all; $id; $d + 1));
def satisfied: (.status // "pending") as $s | $s == "merged" or ($s == "done" and .kind != "change");
def role_misses($r):
  . as $u
  | (if ($r.kinds // "any") == "any" or ($u.kind | IN($r.kinds[])) then empty
     else "kind \($u.kind) is outside the role" end),
    (if ($r.repos // "any") == "any" or ($u.repo | IN($r.repos[])) then empty
     else "repo \($u.repo) is outside the role" end),
    (if ($r.skills // "any") == "any" or ($u.skill | IN($r.skills[])) then empty
     else "skill \($u.skill) is outside the role" end),
    (if ($r.paths // "any") == "any" then empty
     else ($u | owns_list)[] | select(under(.; $r.paths) | not) | "owns \(.), outside the paths" end);
'

# Writes through a temp file in the same directory so a crash never leaves half a DAG.
update() {
  local tmp
  tmp=$(mktemp "${dag}.XXXXXX")
  jq "$@" "$dag" >"$tmp"
  mv "$tmp" "$dag"
}

require_unit() {
  jq -e --arg id "$1" 'any(.units[]; .id == $id)' "$dag" >/dev/null || {
    echo "dag.sh: no unit '$1' in $dag" >&2
    exit 1
  }
}

require_ship() {
  jq -e --arg id "$1" 'any((.shipments // [])[]; .id == $id)' "$dag" >/dev/null || {
    echo "dag.sh: no shipment '$1' in $dag" >&2
    exit 1
  }
}

lint() {
  local peers=${1:-}
  local peers_json='{"peers":[]}'
  if [ -n "$peers" ]; then
    [ -f "$peers" ] || {
      echo "dag.sh: peer registry $peers does not exist" >&2
      exit 1
    }
    peers_json=$(cat "$peers")
  fi
  local errors
  errors=$(jq -r --argjson reg "$peers_json" "$lib"'
    deps as $d
    | .units as $root_units
    | [.units[].id] as $ids
    | parents as $par
    | [(.shipments | if type == "array" then .[] else empty end) | select(type == "object")] as $ships
    | ([$ships[] | select((.id | type) == "string") | .id]) as $sids
    | (reduce $ships[] as $s ({}; if ($s.id | type) == "string" then .[$s.id] = $s else . end)) as $sby
    | (reduce .units[] as $u ({}; .[$u.id | tostring] = $u)) as $by
    | (if (.task // "") == "" then "dag: missing task" else empty end),
      (if (.delivery // "") | IN("pr", "local") then empty else "dag: delivery must be pr or local" end),
      (if (.shipments | type) == "array" and (.shipments | length) > 0 then empty
       else "dag: shipments must be an array with at least one shipment" end),
      ($ships | to_entries[] | .key as $i | .value as $s
        | if ($s.id | type) != "string" then "shipments[\($i)]: missing id"
          else $s.id as $sid
            | (if ($sid | test("^[A-Za-z0-9-]+(_[A-Za-z0-9]+)+$") and length <= 32) then empty
               else "\($sid): shipment id must be a plan reference and a name, like S1_Auth_Model: letters, digits and - then _Words, at most 32 characters" end),
              (if ($sid | IN($ids[])) then "\($sid): shipment id collides with a unit id" else empty end),
              (if (($s.title | type) == "string" and $s.title != "") then empty else "\($sid): missing title" end),
              (if (($s.repo | type) == "string" and ($s.repo | startswith("/"))) then empty else "\($sid): repo must be an absolute path" end),
              (if ($s.standalone | type) == "string" and ($s.standalone | gsub("\\s"; "")) != "" then empty
               else "\($sid): standalone must say why the shipment works merged alone" end),
              (if ($s | has("oversize_reason")) and ($s.oversize_reason | type) != "string" then "\($sid): oversize_reason must be a string" else empty end),
              (if ($s.parent // null) == null then empty
               elif ($s.parent | type) != "string" then "\($sid): parent must be null or a shipment id"
               elif ($s.parent | IN($sids[]) | not) then "\($sid): parent \($s.parent) is not a shipment"
               elif $sby[$s.parent].repo != $s.repo then "\($sid): parent \($s.parent) is in another repo"
               else empty end),
              (($s.shared // []) as $sh
                | if ($sh | type) != "array" then "\($sid): shared must be an array of paths"
                  else (if ($sh | length) > 3 then "\($sid): shared lists \($sh | length) paths, at most 3" else empty end),
                    ($sh[] | select((type == "string" and . != "" and (startswith("/") | not) and (test("[*?\\[]") | not)) | not)
                      | "\($sid): shared entry \(tojson) must be a literal relative path, with no *, ? or [")
                  end)
          end),
      ($sids | group_by(.) | map(select(length > 1) | .[0]) | .[] | "\(.): duplicate shipment id"),
      ([$sids[] | . as $sid | select($sid | IN(ancestors($par; $sid)[]))] | select(length > 0)
        | "shipment parents form a cycle through: \(join(", "))"),
      ($ships[] | select((.id | type) == "string") | .id as $sid
        | [$root_units[] | select(.shipment == $sid)] as $mine
        | (if ($mine | length) == 0 then "\($sid): shipment has no units" else empty end),
          (([$mine[] | select(.kind == "change")] | length) as $n
            | if $n > 5 and (((.oversize_reason // "") | type) != "string" or ((.oversize_reason // "") | gsub("\\s"; "")) == "")
              then "\($sid): \($n) change units, more than 5, and no oversize_reason" else empty end)),
      (if ((.project // "") | startswith("/")) then empty else "dag: project must be an absolute path" end),
      ($ids | group_by(.) | map(select(length > 1) | .[0]) | .[] | "\(.): duplicate id"),
      # The id names branches, worktrees and every status line, so it has to say what the unit is.
      ($ids[] | strings | select(test("^[A-Za-z0-9-]+(_[A-Za-z0-9]+)+$") and length <= 32 | not)
        | "\(.): id must be a plan reference and a name, like Q3a_Vector_Lookup: letters, digits and - then _Words, at most 32 characters"),
      (.units[] | . as $u | .id as $id
        | ((["id", "title", "repo", "skill", "spec"][] | select(($u[.] // "") == "") | "\($id): missing \(.)"),
           (if ($u.kind | IN("change", "review", "context")) then empty else "\($id): kind must be change, review or context" end),
           (if (($u.repo // "") | startswith("/")) or ($u.repo // "") == "" then empty else "\($id): repo must be an absolute path" end),
           (if $u.kind == "change" and ($u | owns_list | length) == 0 then "\($id): a change unit needs owns globs" else empty end),
           (if $u.kind == "change" and ($u.verify // "") == "" then "\($id): a change unit needs a verify command" else empty end),
           (if ($u | has("protected_retry")) and
               (($u.protected_retry | if type == "string" then test("^[a-f0-9]{64}$") else false end | not)
                or $u.kind != "change" or $u.exclusive != true or $u.backend != "codex" or $u.env != null)
             then "\($id): a protected retry needs a retained receipt hash and an exclusive local Codex change" else empty end),
           (if $u.kind == "context" and ($u | owns_list | length) > 0 then "\($id): a context unit owns nothing" else empty end),
           (if $u.kind == "context" and ([$root_units[] | select(any(.depends_on[]?; . == $id))] | length) == 0
             then "\($id): no unit depends on this context unit, so nobody reads its report" else empty end),
           # A benchmark shares the machine with every unit running beside it.
           (if $u.skill == "mz-dev-pipe:optimize" and $u.exclusive != true
             then "\($id): an optimize unit needs exclusive: true" else empty end),
           (if ($u.shipment | type) != "string" or $u.shipment == "" then "\($id): missing shipment"
            elif ($sby | has($u.shipment) | not) then "\($id): unknown shipment \($u.shipment)"
            elif $sby[$u.shipment].repo != $u.repo then "\($id): repo \($u.repo) differs from the repo of shipment \($u.shipment), \($sby[$u.shipment].repo)"
            else empty end),
           (if ($u.estimate_minutes | type) == "number" and $u.estimate_minutes > 0 then empty
            else "\($id): estimate_minutes must be a positive number" end),
           (if ($u | has("estimate_justification")) and $u.estimate_justification != null
               and ((($u.estimate_justification | type) != "string") or (($u.estimate_justification | test("\\S")) | not))
            then "\($id): estimate_justification must be a non-empty string" else empty end),
           (if ($u | has("budget_breakdown")) and $u.budget_breakdown != null then
              (if ($u.budget_breakdown | type) != "object"
               then "\($id): budget_breakdown must be an object"
               elif (($u.budget_breakdown | keys) - ["implementation_minutes", "verification_minutes"] | length) > 0
               then "\($id): budget_breakdown may only contain implementation_minutes and verification_minutes"
               else
                 (if (($u.budget_breakdown.implementation_minutes | type) == "number" and $u.budget_breakdown.implementation_minutes > 0) then empty
                  else "\($id): budget_breakdown.implementation_minutes must be a positive number" end),
                 (if (($u.budget_breakdown.verification_minutes | type) == "number" and $u.budget_breakdown.verification_minutes >= 0) then empty
                  else "\($id): budget_breakdown.verification_minutes must be a non-negative number" end),
                 (if (($u.estimate_minutes | type) == "number")
                     and (($u.budget_breakdown.implementation_minutes | type) == "number")
                     and (($u.budget_breakdown.verification_minutes | type) == "number")
                     and (((($u.budget_breakdown.implementation_minutes + $u.budget_breakdown.verification_minutes) - $u.estimate_minutes) | fabs) > 0.000001)
                  then "\($id): budget_breakdown sum must equal estimate_minutes" else empty end)
               end)
            else empty end),
           (if ($u | has("risk")) and $u.risk != null and (($u.risk | type) != "boolean") and (($u.risk | IN("low", "moderate", "high")) | not)
            then "\($id): risk must be low, moderate, high or a boolean" else empty end),
           (if ($u | has("invariants")) and $u.invariants != null then
              (if ($u.invariants | type) != "array" then "\($id): invariants must be an array"
               elif $u.kind != "change" and ($u.invariants | length) > 0 then "\($id): invariants are only for change units"
               else
                 ($u.invariants | to_entries[] | .key as $k | .value as $inv
                  | if ($inv | type) != "object" then "\($id): invariants[\($k)] must be an object"
                    else
                      (if (($inv.id | type) == "string" and ($inv.id | test("\\S"))) then empty else "\($id): invariants[\($k)] needs a non-empty id" end),
                      (if ($inv.category | IN("state", "recovery", "resource", "concurrency", "contract", "security", "data_integrity", "workflow")) then empty
                       else "\($id): invariants[\($k)] category must be state, recovery, resource, concurrency, contract, security, data_integrity or workflow" end),
                      (if (($inv.invariant | type) == "string" and ($inv.invariant | test("\\S"))) then empty else "\($id): invariants[\($k)] needs a non-empty invariant" end),
                      (if (($inv.adjacent_case | type) == "string" and ($inv.adjacent_case | test("\\S"))) then empty else "\($id): invariants[\($k)] needs a non-empty adjacent_case" end),
                      (if (($inv.control | type) == "string" and ($inv.control | test("\\S"))) then empty else "\($id): invariants[\($k)] needs a non-empty control" end),
                      (if ($inv | has("test_target")) and $inv.test_target != null and ((($inv.test_target | type) != "string") or (($inv.test_target | test("\\S")) | not))
                       then "\($id): invariants[\($k)] test_target must be a non-empty string" else empty end)
                    end),
                 ([$u.invariants[] | select(type == "object" and (.id | type) == "string") | .id]
                  | group_by(.) | map(select(length > 1) | .[0]) | .[] | "\($id): duplicate invariants id \(.)")
               end)
            else empty end),
           (if ($u | has("planning_tier")) and $u.planning_tier != null and (($u.planning_tier | IN("finalized", "partial", "preliminary")) | not)
            then "\($id): planning_tier must be finalized, partial or preliminary" else empty end),
           (if ($u | has("assumptions")) and $u.assumptions != null then
              (if ($u.assumptions | type) != "array" then "\($id): assumptions must be an array"
               else
                 ($u.assumptions | to_entries[] | .key as $k | .value as $asm
                  | if ($asm | type) != "object" then "\($id): assumptions[\($k)] must be an object"
                    else
                      (if (($asm.id | type) == "string" and ($asm.id | test("\\S"))) then empty else "\($id): assumptions[\($k)] needs a non-empty id" end),
                      (if (($asm.dependency | type) != "string") or (($asm.dependency | test("\\S")) | not)
                       then "\($id): assumptions[\($k)] needs a non-empty dependency"
                       elif $asm.dependency == $id then "\($id): assumptions[\($k)] cannot depend on itself"
                       elif ($asm.dependency | IN($ids[]) | not) then "\($id): assumptions[\($k)] depends on unknown unit \($asm.dependency)"
                       elif ($asm.dependency | IN(($u.depends_on // [])[]) | not) then "\($id): assumptions[\($k)] dependency \($asm.dependency) must be listed in depends_on"
                       else empty end),
                      (if (($asm.subject | type) == "string" and ($asm.subject | test("\\S"))) then empty else "\($id): assumptions[\($k)] needs a non-empty subject" end),
                      (if (($asm.expected | type) == "string" and ($asm.expected | test("\\S"))) then empty else "\($id): assumptions[\($k)] needs a non-empty expected" end),
                      (if ($asm | has("kind")) and $asm.kind != null and (($asm.kind | IN("contract", "api", "interface", "symbol", "schema", "error_semantics", "storage", "registry", "file", "config", "behavior")) | not)
                       then "\($id): assumptions[\($k)] kind must be a supported assumption kind" else empty end),
                      (if ($asm.evidence_paths | type) != "array" or ($asm.evidence_paths | length) == 0
                       then "\($id): assumptions[\($k)] evidence_paths must be a non-empty array of relative paths"
                       else
                         ($asm.evidence_paths[] | select((type == "string" and test("\\S") and (startswith("/") | not) and (test("(^|/)\\.\\.(/|$)") | not)) | not)
                          | "\($id): assumptions[\($k)] evidence_paths entry \(tojson) must be a non-empty relative path without ..")
                       end)
                    end),
                 ([$u.assumptions[] | select(type == "object" and (.id | type) == "string") | .id]
                  | group_by(.) | map(select(length > 1) | .[0]) | .[] | "\($id): duplicate assumptions id \(.)")
               end)
            else empty end),
           (($u.depends_on // [])[] | select(IN($ids[]) | not) | "\($id): depends on unknown unit \(.)"),
           (($u.depends_on // [])[] | select(. == $id) | "\($id): depends on itself"),
           (($u.backend // "auto") as $b
             | if ($b | IN("auto", "subagent", "session", "codex")) or ($b | startswith("peer:")) or ($b | t3_backend) then empty
               else "\($id): unknown backend \($b)" end),
           (if ($u.backend // "") == "subagent" and $u.repo != $root.project
             then "\($id): a subagent can only work in the project repo" else empty end),
           # A T3 child starts in the checkout of the orchestrating project; delegate_task has no way to name another.
           (if (($u.backend | t3_backend) and ($u.backend // "") != "") or ($u | has("env"))
             then (if $u.repo != $root.project then "\($id): a T3 child can only work in the project repo" else empty end)
             else empty end),
           (if $u | has("env") then
              (if ($u.env | type) != "string" or $u.env == "" then "\($id): env must be a non-empty string"
               elif ($u.backend // "auto") | IN("auto") or t3_backend | not then "\($id): env needs backend auto, t3 or t3:<provider>/<model>"
               elif $u.kind != "change" then "\($id): env needs a change unit, since only its pushed branch comes back"
               else empty end)
            else empty end))),
      ( # Kahn: peel units whose deps are all peeled; whatever is left sits on a cycle.
        def peel($left; $done):
          [$left[] | select(. as $i | all($d[$i][]; . as $x | ($x | IN($done[])) or ($d | has($x) | not)))] as $free
          | if ($free | length) == 0 then $left else peel($left - $free; $done + $free) end;
        peel($ids; []) | select(length > 0) | "cycle through: \(join(", "))"),
      # Sibling shipments merge separately, so the order of their units settles nothing: only a literal
      # path both list in shared may overlap. Units of one stack keep the parallel-overlap rule.
      ( [.units[] | select(.kind == "change")] as $c
        | range(0; $c | length) as $i | range($i + 1; $c | length) as $j
        | $c[$i] as $a | $c[$j] as $b
        | select($a.repo == $b.repo)
        | (($a.shipment | type) == "string" and ($b.shipment | type) == "string"
           and ($sby | has($a.shipment)) and ($sby | has($b.shipment))
           and (related($par; $a.shipment; $b.shipment) | not)) as $siblings
        | if $siblings then
            [($a | owns_list)[] as $g | ($b | owns_list)[] as $h | select(overlaps($g; $h))
             | select(($g == $h and ($g | prefix) == $g
                       and (shared_of($sby; $a.shipment) | index($g)) != null
                       and (shared_of($sby; $b.shipment) | index($g)) != null) | not)
             | "\($g) ~ \($h)"]
            | select(length > 0)
            | "\($a.id), \($b.id): in sibling shipments \($a.shipment) and \($b.shipment) but both own \(join("; ")); only a literal path listed in the shared field of both shipments may overlap"
          else
            select((any(closure($d; $a.id)[]; . == $b.id) or any(closure($d; $b.id)[]; . == $a.id)) | not)
            | [($a | owns_list)[] as $g | ($b | owns_list)[] as $h | select(overlaps($g; $h)) | "\($g) ~ \($h)"]
            | select(length > 0)
            | "\($a.id), \($b.id): can run in parallel but both own \(join("; ")); add a depends_on or split the paths"
          end),
      ( .units[] | . as $a | select(($a.shipment | type) == "string") | ($a.depends_on // [])[] | strings
        | $by[.] as $b | select($b != null and $b.kind == "change" and ($b.shipment | type) == "string")
        | select($b.shipment != $a.shipment and ($b.shipment | IN(ancestors($par; $a.shipment)[]) | not))
        | "\($a.id): depends on \($b.id) of shipment \($b.shipment), which is neither \($a.shipment) nor one of its ancestors"),
      ( .units[] | . as $u | select(($u.backend // "") | startswith("peer:"))
        | ($u.backend | ltrimstr("peer:")) as $name
        | ($reg.peers | map(select(.name == $name)) | first) as $p
        | if $p == null then "\($u.id): backend names peer \($name), which is not attached"
          else $u | role_misses($p.role) | "\($u.id): \(.) of \($name)" end)
  ' --argjson root "$(jq '{project}' "$dag")" "$dag")
  if [ -n "$errors" ]; then
    printf 'dag.sh: lint: %s\n' "${errors//$'\n'/$'\n'dag.sh: lint: }" >&2
    exit 1
  fi
  echo "lint: ok ($(jq '.units | length' "$dag") units)"
}

case "$cmd" in
lint)
  [ $# -le 1 ] || usage
  lint "${1:-}"
  ;;
ready)
  [ $# -eq 0 ] || usage
  # An exclusive unit runs alone: once one is ready, the rest wait until it has run.
  jq -r "$lib"'
    (reduce .units[] as $u ({}; .[$u.id] = ($u | satisfied))) as $ok
    | parents as $parents
    | [(.shipments // [])[] | select(.status == "blocked") | .id] as $blocked
    | [.units[] | select((.status // "pending") == "running")] as $running
    | [.units[] | select((.status // "pending") == "pending")
       | select((.planning_tier // "finalized") == "finalized")
       | select((.shipment | IN($blocked[])) or
           any(ancestors($parents; .shipment)[]; IN($blocked[])) | not)
       | select(all((.depends_on // [])[]; $ok[.] == true))] as $ready
    | [$ready[] | select(.exclusive == true)] as $excl
    | if any($running[]; .exclusive == true) then empty
      elif ($excl | length) > 0 then (if ($running | length) == 0 then $excl[0].id else empty end)
      else $ready[].id end' "$dag"
  ;;
list)
  [ $# -eq 1 ] || usage
  case " $statuses " in *" $1 "*) ;; *)
    echo "dag.sh: unknown status '$1' (one of: $statuses)" >&2
    exit 2
    ;;
  esac
  jq -r --arg s "$1" '.units[] | select((.status // "pending") == $s) | .id' "$dag"
  ;;
fits)
  # Attached peers whose role covers the unit and that run no unit of this DAG now.
  [ $# -eq 2 ] || usage
  require_unit "$1"
  [ -f "$2" ] || {
    echo "dag.sh: peer registry $2 does not exist" >&2
    exit 1
  }
  jq -r --arg id "$1" --slurpfile reg "$2" "$lib"'
    ([.units[] | select((.status // "pending") == "running") | .backend_used // ""]) as $busy
    | (.units[] | select(.id == $id)) as $u
    # A unit bound to a T3 child or a linked machine never goes to a peer.
    | select(($u | has("env") or (.backend // "" | t3_backend and . != "")) | not)
    | $reg[0].peers[]
    | select(.status == "attached" and ("peer:\(.name)" | IN($busy[]) | not))
    | select(.role as $r | [$u | role_misses($r)] | length == 0)
    | .name' "$dag"
  ;;
strays)
  # Reads integrate.sh scope output on stdin and decides whether a unit's edits outside its owns stand.
  # A small edit is accepted, and test, fixture and snapshot files outside the caps too; exit 3 with one
  # "gate: <reason>" line each sends the unit to the owner gate.
  [ $# -eq 1 ] || usage
  require_unit "$1"
  out=$(jq -nrR --arg id "$1" --argjson max_files "$STRAY_MAX_FILES" --argjson max_lines "$STRAY_MAX_LINES" \
    --slurpfile d "$dag" --arg test_paths "$STRAY_TEST_PATHS" --arg protected_paths "$STRAY_PROTECTED_PATHS" "$lib"'
    [inputs | select(length > 0) | capture("^(?<n>[0-9]+|-)\t(?<file>.+)$") // error("bad scope line: \(.)")] as $s
    | $d[0] as $g
    | ($g.units | map({key: .id, value: .}) | from_entries) as $by
    | ($g | deps) as $dd
    | $by[$id] as $u
    | ([$s[] | select(.file | test($test_paths) | not)]) as $capped
    # A unit that runs before or after this one is ordered with it; any other change unit may run in parallel.
    | ([$g.units[] | select(.kind == "change" and .id != $id and .repo == $u.repo and (.status // "pending") != "skipped")
        | .id as $o | select(($o | IN(closure($dd; $id)[])) or ($id | IN(closure($dd; $o)[])) | not)]) as $parallel
    | ([$s[] | select(.n == "-") | "\(.file) is binary"]
       + (if ($capped | length) > $max_files then ["\($capped | length) files outside owns, more than \($max_files)"] else [] end)
       + ([$capped[] | select(.n != "-") | .n | tonumber] | add // 0
          | if . > $max_lines then ["\(.) changed lines outside owns, more than \($max_lines)"] else [] end)
       + [$s[] | .file | select(test($protected_paths))
          | "\(.) is a lockfile or migration"]
       + [$s[] | .file as $f | $parallel[] | .id as $o | owns_list[] | select(overlaps($f; .))
          | "\($f) is owned by \($o), which can run in parallel"]) as $why
    | if ($why | length) > 0 then $why[] | "gate: \(.)" else $s[] | "accepted\t\(.n)\t\(.file)" end')
  [ -z "$out" ] || printf '%s\n' "$out"
  case $out in gate:*) exit 3 ;; esac
  ;;
add)
  # The DAG with the new unit has to pass lint before it replaces the old one.
  case $# in 1 | 2) ;; *) usage ;; esac
  jq -e 'type == "object"' "$1" >/dev/null 2>&1 || {
    echo "dag.sh: $1 is not a unit (a JSON object)" >&2
    exit 1
  }
  final=$dag
  dag=$(mktemp "${final}.XXXXXX")
  trap 'rm -f "$dag"' EXIT
  jq --slurpfile u "$1" '.units += [$u[0] | .status = "pending" | .attempts = 0]' "$final" >"$dag"
  lint "${2:-}"
  mv "$dag" "$final"
  ;;
refresh-unit)
  case $# in 2 | 3) ;; *) usage ;; esac
  unit_id=$1
  patch_file=$2
  require_unit "$unit_id"
  jq -e 'type == "object" and (keys - ["spec", "assumptions", "planning_tier", "owns", "depends_on"] | length == 0)' "$patch_file" >/dev/null 2>&1 || {
    echo "dag.sh: refresh-unit patch may only update spec, assumptions, planning_tier, owns or depends_on" >&2
    exit 1
  }
  jq -e --arg id "$unit_id" '
    all(.units[]; (has("protected_retry") and .protected_retry != null and ((.status // "pending") | IN("merged", "skipped") | not)) | not)
    and ((.units[] | select(.id == $id)) as $u
      | (($u.status // "pending") | IN("merged", "running") | not)
        and (($u | has("protected_retry") and $u.protected_retry != null) | not))
  ' "$dag" >/dev/null || {
    echo "dag.sh: refresh-unit cannot modify running, merged or protected_retry DAG/unit '$unit_id'" >&2
    exit 1
  }
  final=$dag
  dag=$(mktemp "${final}.XXXXXX")
  peers_stub=""
  trap 'rm -f "$dag" ${peers_stub:+"$peers_stub"}' EXIT
  jq --arg id "$unit_id" --slurpfile p "$patch_file" '
    .units |= map(if .id == $id then . + $p[0] else . end)
  ' "$final" >"$dag"
  peers_arg=${3:-}
  if [ -z "$peers_arg" ]; then
    proj_root=$(jq -r '.project // empty' "$final")
    if [ -n "$proj_root" ] && [ -f "$proj_root/.mz/orchestrate/peers.json" ]; then
      peers_arg="$proj_root/.mz/orchestrate/peers.json"
    elif jq -e 'any(.units[]; (.backend // "") | startswith("peer:"))' "$final" >/dev/null 2>&1; then
      peers_stub=$(mktemp "${final}.peers.XXXXXX")
      jq --slurpfile new_dag "$dag" '
        ($new_dag[0].units | INDEX(.[]; .id)) as $nby
        | {peers: [
            .units[]
            | select((.backend // "") | startswith("peer:"))
            | select(.id as $i | ($nby[$i].backend == .backend) and ($nby[$i].owns == .owns))
            | (.backend | ltrimstr("peer:"))
          ] | unique | map({name: ., role: {kinds: "any", repos: "any", skills: "any", paths: "any"}})}
      ' "$final" >"$peers_stub"
      peers_arg="$peers_stub"
    fi
  fi
  lint "$peers_arg"
  mv "$dag" "$final"
  ;;
snapshot)
  [ $# -eq 1 ] || usage
  (set -o noclobber; cat "$dag" >"$1")
  ;;
apply-replan)
  case $# in 4 | 5) ;; *) usage ;; esac
  final=$dag
  candidate=$1
  reviewed_sha256=$2
  baseline=$3
  editable=$4
  dag=$(mktemp "${final}.XXXXXX")
  trap 'rm -f "$dag"' EXIT
  cp "$candidate" "$dag"
  digest=$(sha256sum "$dag")
  if [ "${digest%% *}" != "$reviewed_sha256" ]; then
    echo "dag.sh: replan candidate differs from reviewed bytes" >&2
    exit 1
  fi
  lint "${5:-}"
  if ! jq -e --slurpfile baseline "$baseline" --slurpfile editable "$editable" \
    --arg runtime "$mark_keys started_at ended_at attempts" '
    def by_id: INDEX(.[]; .id);
    def runtime($keys): with_entries(select(.key | IN($keys[])));
    def header: del(.units) | .shipments |= map(del(.oversize_reason));
    ($runtime | split(" ")) as $keys
    | $baseline[0] as $old | $editable[0] as $ids
    | (.units | by_id) as $new_units | ($old.units | by_id) as $old_units
    | (.shipments | by_id) as $ships
    | ($ids | type == "array") and (header == ($old | header))
      and all($ids[]; . as $id | ($old_units[$id].status // "pending") as $status
        | ($old_units | has($id)) and ($status | IN("pending", "failed", "blocked")))
      and all($old.units[]; . as $unit | $new_units[$unit.id] as $new
        | if ($unit.id | IN($ids[])) then
            $new != null and ($new | [.kind, .repo, .shipment]) == [$unit.kind, $unit.repo, $unit.shipment]
            and ($new | runtime($keys)) == ($unit | runtime($keys))
            and (($new.status // "pending") | IN("pending", $unit.status))
          else $new == $unit end)
      and all(.units[]; . as $new
        | ($old_units | has($new.id)) or
          (($new.status // "pending") == "pending"
            and ($new.attempts // 0) == 0
            and ($new | runtime($keys) | del(.attempts) | length) == 0
            and (($ships[$new.shipment].status // "pending") | IN("pending", "running", "done"))))
  ' "$dag" >/dev/null; then
    echo "dag.sh: replan changes protected DAG data" >&2
    exit 1
  fi
  if ! cmp -s "$baseline" "$final"; then
    echo "dag.sh: live DAG changed after the replan baseline" >&2
    exit 1
  fi
  mv "$dag" "$final"
  ;;
mark)
  [ $# -ge 2 ] || usage
  id=$1
  status=$2
  shift 2
  case " $statuses " in *" $status "*) ;; *)
    echo "dag.sh: unknown status '$status' (one of: $statuses)" >&2
    exit 2
    ;;
  esac
  require_unit "$id"
  if [ "$status" = "running" ] && jq -e --arg id "$id" 'any(.units[]; .id == $id and (.planning_tier // "finalized") != "finalized")' "$dag" >/dev/null; then
    echo "dag.sh: cannot mark unfinalized unit '$id' running (planning_tier must be finalized)" >&2
    exit 1
  fi
  fields='{}'
  for pair in "$@"; do
    key=${pair%%=*}
    [ "$key" != "$pair" ] || usage
    case " $mark_keys " in *" $key "*) ;; *)
      echo "dag.sh: mark cannot set '$key' (one of: $mark_keys)" >&2
      exit 2
      ;;
    esac
    fields=$(jq -c --arg k "$key" --arg v "${pair#*=}" '.[$k] = $v' <<<"$fields")
  done
  update --arg id "$id" --arg s "$status" --argjson f "$fields" '
    .units |= map(if .id == $id
      then (if $s == "running" and .status != "running"
          then .attempts = ((.attempts // 0) + 1) | .started_at = (now | floor) | del(.ended_at) else . end)
        | (if .status == "running" and $s != "running" then .ended_at = (now | floor) else . end)
        | . + $f | .status = $s
      else . end)'
  ;;
requeue)
  # An attempt cut short by a restart or a lost attachment doesn't count toward the retry limit.
  [ $# -eq 1 ] || usage
  require_unit "$1"
  unit=$(jq -c --arg id "$1" '.units[] | select(.id == $id)' "$dag")
  branch=$(jq -r '.branch // empty' <<<"$unit")
  if [ -n "$branch" ]; then
    repo=$(jq -r '.repo' <<<"$unit")
    if ! worktrees=$(git -C "$repo" worktree list --porcelain); then
      echo "dag.sh: could not check worktrees in $repo before requeue of $1" >&2
      exit 1
    fi
    if grep -Fxq -- "branch refs/heads/$branch" <<<"$worktrees"; then
      echo "dag.sh: cannot requeue $1 while $branch is checked out in $repo" >&2
      exit 1
    fi
  fi
  update --arg id "$1" '.units |= map(if .id == $id
    then .status = "pending" | .attempts = ([(.attempts // 0) - 1, 0] | max) else . end)'
  ;;
skip)
  [ $# -eq 1 ] || usage
  require_unit "$1"
  update --arg id "$1" "$lib"'
    deps as $d
    | ([.units[].id | select(. as $u | any(closure($d; $u)[]; . == $id))] + [$id]) as $drop
    | .units |= map(if .id | IN($drop[]) then .status = "skipped" else . end)'
  jq -r --arg id "$1" '.units[] | select(.status == "skipped") | .id' "$dag"
  ;;
ship-mark)
  [ $# -ge 2 ] || usage
  id=$1
  status=$2
  shift 2
  case " $ship_statuses " in *" $status "*) ;; *)
    echo "dag.sh: unknown shipment status '$status' (one of: $ship_statuses)" >&2
    exit 2
    ;;
  esac
  require_ship "$id"
  fields='{}'
  for pair in "$@"; do
    key=${pair%%=*}
    [ "$key" != "$pair" ] || usage
    case " $ship_keys " in *" $key "*) ;; *)
      echo "dag.sh: ship-mark cannot set '$key' (one of: $ship_keys)" >&2
      exit 2
      ;;
    esac
    value=${pair#*=}
    case $key in pr_number | diff_lines)
      [[ $value =~ ^[0-9]+$ ]] || {
        echo "dag.sh: ship-mark needs a whole number for $key, got '$value'" >&2
        exit 2
      }
      fields=$(jq -c --arg k "$key" --argjson v "$value" '.[$k] = $v' <<<"$fields")
      continue
      ;;
    esac
    fields=$(jq -c --arg k "$key" --arg v "$value" '.[$k] = $v' <<<"$fields")
  done
  update --arg id "$id" --arg s "$status" --argjson f "$fields" "$lib"'
    parents as $parents
    | .shipments |= map(
        if .id == $id then . + $f | .status = $s
        elif $s == "blocked"
          and (.status // "pending" | IN("pending", "running", "done", "verified"))
          and (.id as $child | $id | IN(ancestors($parents; $child)[]))
        then .status = "blocked" | .note = "parent \($id) blocked"
        else . end)'
  ;;
ship-list)
  [ $# -le 1 ] || usage
  filter=${1:-}
  if [ -n "$filter" ]; then
    case " $ship_statuses " in *" $filter "*) ;; *)
      echo "dag.sh: unknown shipment status '$filter' (one of: $ship_statuses)" >&2
      exit 2
      ;;
    esac
  fi
  jq -r --arg s "$filter" "$lib"'
    [ship_walk(.shipments // []; null; 0).s]
    | .[] | select($s == "" or (.status // "pending") == $s) | .id' "$dag"
  ;;
render)
  [ $# -eq 0 ] || usage
  jq -r "$lib"'
    def node: gsub("[^A-Za-z0-9_]"; "_");
    def cell: tostring | gsub("\\|"; "\\|") | gsub("\n"; " ");
    def line: tostring | gsub("\n"; " ");
    def table($us):
      "| Unit | Title | Kind | Skill | Repo | Backend | Depends on | Status |",
      "| --- | --- | --- | --- | --- | --- | --- | --- |",
      ($us[] | "| \(.id) | \(.title | cell) | \(.kind) | \(.skill) | \(.repo | split("/") | last) | \(.backend // "auto") | \((.depends_on // []) | join(", ") | if . == "" then "-" else . end) | \(.status // "pending") |");
    def pr: if .pr_url then " | PR: \(if .pr_number then "#\(.pr_number) " else "" end)\(.pr_url)" else "" end;
    def graph_node: "[\"\(.id): \(.title | gsub("\""; "'"'"'"))\"]";
    # Stacked shipments nest inside their parent, so the picture shows what builds on what.
    def clusters($all; $units; $p; $ind):
      $all[] | select((.parent // null) == $p) | .id as $id
      | "\($ind)subgraph ship_\($id | node)[\"\($id): \(.title | gsub("\""; "'"'"'"))\"]",
        ($units[] | select(.shipment == $id) | "\($ind)  \(.id | node)\(graph_node)"),
        clusters($all; $units; $id; $ind + "  "),
        "\($ind)end";
    (.shipments // []) as $ships
    | .units as $units
    | [$ships[].id] as $sids
    | ([$units[] | select(.shipment as $s | $sids | index($s) | not)]) as $loose
    | (if .delivery then "Delivery: \(.delivery)", "" else empty end),
      (ship_walk($ships; null; 0)
        | .s as $s
        | "### \(if .depth > 0 then "↳ " else "" end)\($s.id): \($s.title | line)",
          "Parent: \($s.parent // "none") | Status: \($s.status // "pending")\($s | pr)",
          "Standalone: \($s.standalone | line)",
          (if $s.oversize_reason then "Oversize: \($s.oversize_reason | line)" else empty end),
          (if ($s.shared // []) | length > 0 then "Shared: \($s.shared | join(", "))" else empty end),
          "",
          table([$units[] | select(.shipment == $s.id)]),
          ""),
      (if ($loose | length) > 0 then "### No shipment", "", table($loose), "" else empty end),
      ([$units[] | .status // "pending"] | group_by(.) | map("\(.[0]): \(length)") | join(", ")),
      (if ($ships | length) > 0 then "Shipments: " + ([$ships[] | .status // "pending"] | group_by(.) | map("\(.[0]): \(length)") | join(", ")) else empty end),
      "",
      ([$units[] | select(has("env"))] as $linked
        | if ($linked | length) == 0 then empty else
            "Linked machines exchange branches through the remote:",
            ($linked[] | "- \(.id) on \(.env): fetches orch-base/<task>/\(.id), pushes orch/<task>/\(.id)"),
            "" end),
      "```mermaid",
      "graph TD",
      clusters($ships; $units; null; "  "),
      ($loose[] | "  \(.id | node)\(graph_node)"),
      ($units[] | .id as $id | (.depends_on // [])[] | "  \(node) --> \($id | node)"),
      "```"' "$dag"
  ;;
verification)
  [ $# -le 1 ] || usage
  receipts=(--argjson state '[]')
  if [ $# -eq 1 ]; then
    receipts=(--slurpfile state "$1")
  fi
  jq "${receipts[@]}" '
    [$state[] | .checks[]? | objects | select(.exit_code == 0)
      | select((.duration_seconds | type) == "number" and .duration_seconds >= 0)
      | select((.finished_at | type) == "number")] as $checks
    | [.units[] | select(.kind == "change" and (.status // "pending") == "pending")]
    | group_by([.repo, .verify])
    | map(select(length > 1) | .[0] as $first
      | {repo: $first.repo, verify: $first.verify, units: map(.id), duration_seconds:
          ([$checks[] | select(.repo == $first.repo and .command == $first.verify)]
           | max_by(.finished_at) | .duration_seconds)})' "$dag"
  ;;
summary)
  # One line for every status post: what is left, in units, dependency waves and time.
  case $# in 2 | 3 | 4) ;; *) usage ;; esac
  [[ $1 =~ ^[1-9][0-9]*$ && $2 =~ ^[1-9][0-9]*$ ]] || {
    echo "dag.sh: summary needs the unit deadline in minutes and the worker count, both whole numbers" >&2
    exit 2
  }
  exec_file=${3:-}
  state_md=${4:-}
  base_line=$(jq -r --argjson fallback "$(($1 * 60))" --argjson slots "$2" '
    def st: .status // "pending";
    def hm: (. / 60 | floor) as $m
      | if $m < 60 then "\($m)m" else "\($m / 60 | floor)h\($m % 60 | tostring | if length < 2 then "0" + . else . end)m" end;
    # A unit'"'"'s wave is one more than the deepest unfinished unit it waits on.
    def waves($open):
      [$open[].id] as $ids
      | def go($lv):
          [$open[] | select(.id as $i | $lv | has($i) | not)
           | select(all((.depends_on // [])[]; . as $d | ($lv | has($d)) or ($d | IN($ids[]) | not)))] as $free
          | if ($free | length) == 0 then $lv
            else go(reduce $free[] as $u ($lv; .[$u.id] = 1 + ([($u.depends_on // [])[] | $lv[.] // 0] | max // 0)))
            end;
        go({});
    def sched($open; $lv; $left; $now; $fixed):
      def udur: if $fixed != null then $fixed
        else ((.estimate_minutes | if type == "number" and . > 0 then . * 60 | floor else null end) // $fallback) end;
      ([range(1; $left + 1) as $w | [$open[] | select($lv[.id] == $w)]
        | ([.[] | select(.exclusive != true) | udur]) as $par
        | ([.[] | select(.exclusive == true) | udur] | add // 0) as $alone
        | (((($par | length) + $slots - 1) / $slots | floor) * ($par | max // 0)) + $alone] | add // 0) as $tot
      | [$open[] | select(st == "running") | udur as $d | {d: $d, rest: ([$d - ($now - (.started_at // $now)), 0] | max)}] as $run
      | (if ($run | length) == 0 then 0 else ([$run[].d] | max) - ([$run[].rest] | max) end) as $sp
      | [$tot - $sp, 0] | max;
    (now | floor) as $now
    | .units as $all
    | (.shipments // []) as $ships
    | [$all[] | select(st | IN("pending", "running"))] as $open
    | waves($open) as $lv
    | ([$lv[]] | max // 0) as $left
    | ([$all[] | select(st | IN("done", "merged")) | select(.started_at and .ended_at) | .ended_at - .started_at] | sort) as $took
    | (if ($took | length) > 0 then ($took | add / length | floor) else null end) as $avg
    | sched($open; $lv; $left; $now; $avg) as $eta
    | (if $left > 0 and ($took | length) >= 2 and ($took[0] < $took[-1]) then
         ($took[((($took | length) - 1) * 0.25 | floor)]) as $ld
         | ($took[((($took | length) - 1) * 0.75 | ceil)]) as $hd
         | sched($open; $lv; $left; $now; $ld) as $leta
         | sched($open; $lv; $left; $now; $hd) as $heta
         | if ($leta | hm) != ($heta | hm) then "\($leta | hm)-\($heta | hm)" else ($eta | hm) end
       else ($eta | hm) end) as $eta_label
    | ([$all[] | select(st | IN("done", "merged"))] | length) as $done
    | ([$all[] | select(st == "running")] | length) as $running
    | ([$all[] | select(st == "pending")] | length) as $waiting
    | ([$all[] | select(st | IN("blocked", "failed", "skipped")) | st] | group_by(.) | map("\(length) \(.[0])") | join(", ")) as $off
    | "Run: \($done) of \($all | length) units done, \($running) running, \($waiting) waiting"
      + (if $off == "" then "" else ", \($off)" end)
      + (if $left == 0 then "; nothing left to run"
         else "; \($left) wave\(if $left == 1 then "" else "s" end) left, about \($eta_label) to go ("
           + (if ($took | length) > 0 then "a unit has taken \($avg | hm) on average over \($took | length)"
              elif ([$open[] | select((.estimate_minutes | type) != "number")] | length) == 0 then "no unit has finished yet, so the estimates"
              else "no unit has finished yet, so the estimates, \($fallback | hm) for a unit without one" end)
           + ")" end)
      + (if ($ships | length) == 0 then ""
         else " | Shipments: \($ships | length), " + ($ships | map(st) | group_by(.) | map("\(length) \(.[0])") | join(", ")) end)' "$dag")
  if [ -n "$exec_file" ] && [ -f "$exec_file" ]; then
    script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
    m_args=(python3 "$script_dir/execution.py" --dag "$dag" --state "$exec_file" metrics --deadline "$1" --workers "$2")
    [ -n "$state_md" ] && [ -f "$state_md" ] && m_args+=(--state-md "$state_md")
    if focus=$("${m_args[@]}" 2>/dev/null | jq -er '.text_summary // empty' 2>/dev/null) && [ -n "$focus" ]; then
      printf '%s | %s\n' "$base_line" "$focus"
    else
      printf '%s\n' "$base_line"
    fi
  else
    printf '%s\n' "$base_line"
  fi
  ;;
*)
  usage
  ;;
esac
