#!/usr/bin/env bash
# The git side of an orchestration run: the integration worktree, unit merges, the scope check, checkpoint probes and cleanup.
{ set +x; } 2>/dev/null
set -euo pipefail
script_dir=$(cd -P -- "$(dirname "${BASH_SOURCE[0]}")" && pwd)

usage() {
  cat >&2 <<'EOF'
usage: integrate.sh init <repo> <task> <shipment> <base-ref> <worktree>
       integrate.sh merge <worktree> <unit-branch> <message>
       integrate.sh conclude <worktree>
       integrate.sh land <checkout> <start-branch> <integration-ref-or-approved-sha>
       integrate.sh abort <worktree>
       integrate.sh scope <repo> <base> <unit-branch> <glob> [<glob> ...]
       integrate.sh cleanup <repo> <unit-worktree|none> <unit-branch> <integration-branch>
       integrate.sh merges <worktree> <since-commit>
       integrate.sh probe <repo> <path> <commit>
       integrate.sh unprobe <repo> <path>
       integrate.sh publish <repo> <remote> <commit> <ref>
       integrate.sh fetch <repo> <remote> <ref>
       integrate.sh retract <repo> <remote> <ref>
       integrate.sh push <repo> <remote> <shipment-branch>
EOF
  exit 2
}

[ $# -ge 1 ] || usage
cmd=$1
shift

fail() {
  { set +x; } 2>/dev/null
  printf 'integrate.sh: %s\n' "$*" | python3 "$script_dir/execution_redact.py" >&2
  exit 1
}

require_repo() {
  git -C "$1" rev-parse --git-dir >/dev/null 2>&1 || fail "$1 is not a git repository"
}

merging() {
  git -C "$1" rev-parse -q --verify MERGE_HEAD >/dev/null
}

# Prints "<checkout> <branch-or-commit>" for the checkout a Claude session worktree was made from.
# A --bg session isolates into <checkout>/.claude/worktrees/<name>, locked "claude session ...";
# any other worktree prints nothing. Reads only this worktree's view, never git -C <checkout>.
session_origin() {
  local top origin path="" head="" ref="" lock="" is_session=no start=""
  top=$(git -C "$1" rev-parse --show-toplevel)
  case $top in */.claude/worktrees/*) ;; *) return 0 ;; esac
  origin=${top%/.claude/worktrees/*}
  while IFS= read -r line || [ -n "$path" ]; do
    case $line in
    "worktree "*) path=${line#worktree } ;;
    "HEAD "*) head=${line#HEAD } ;;
    "branch refs/heads/"*) ref=${line#branch refs/heads/} ;;
    "locked "*) lock=${line#locked } ;;
    "")
      if [ "$path" = "$top" ] && [[ $lock == "claude session "* ]]; then is_session=yes; fi
      if [ "$path" = "$origin" ]; then start=${ref:-$head}; fi
      path="" head="" ref="" lock=""
      ;;
    esac
  done < <(git -C "$1" worktree list --porcelain)
  if [ "$is_session" = yes ] && [ -n "$start" ]; then
    printf '%s %s\n' "$origin" "$start"
  fi
}

# Only a unit's own refs, orch/<task>/<id> and orch-base/<task>/<id>, may cross through publish, fetch and retract;
# a shipment branch crosses to a remote only through push, and the user's branches never do.
require_unit_ref() {
  if [[ $1 =~ ^orch(-base)?/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ && $1 != *..* && $1 != *.lock ]]; then
    return 0
  fi
  fail "$1 is not a unit ref (orch/<task>/<id> or orch-base/<task>/<id>)"
}

require_shipment_ref() {
  if [[ $1 =~ ^orchestrate/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ && $1 != *..* && $1 != *.lock ]]; then
    return 0
  fi
  fail "$1 is not a shipment branch (orchestrate/<task>/<shipment>)"
}

require_remote() {
  git -C "$1" remote get-url "$2" >/dev/null 2>&1 || fail "no remote $2 in $1"
}

require_branch_outside_operations() {
  local repo=$1 ref=$2 common admin state operation_ref
  common=$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir) ||
    fail "could not inspect worktree operations in $repo"
  if [[ -d $common/worktrees && ( ! -r $common/worktrees || ! -x $common/worktrees ) ]]; then
    fail "could not inspect worktree operations in $common/worktrees"
  fi
  for admin in "$common" "$common"/worktrees/*; do
    [ -d "$admin" ] || continue
    [ -x "$admin" ] || fail "could not inspect worktree operations in $admin"
    # A rebase or bisect can detach HEAD while Git still needs the branch.
    for state in rebase-merge/head-name rebase-apply/head-name BISECT_START rebase-merge/update-refs; do
      if [[ -e $admin/$state || -L $admin/$state ]]; then
        operation_ref=$(cat "$admin/$state") || fail "could not inspect $admin/$state"
        if grep -Fxq -e "$ref" -e "${ref#refs/heads/}" <<<"$operation_ref"; then
          fail "$ref is used by an in-progress operation in $admin; keeping it"
        fi
      fi
    done
  done
}

case "$cmd" in
init)
  [ $# -eq 5 ] || usage
  repo=$1 task=$2 shipment=$3 base_ref=$4 worktree=$5
  require_repo "$repo"
  [[ $shipment =~ ^[A-Za-z0-9-]+(_[A-Za-z0-9]+)+$ && ${#shipment} -le 32 ]] ||
    fail "shipment id $shipment must look like S1_Name (letters, digits, - and _), at most 32 characters"
  base=$(git -C "$repo" rev-parse -q --verify "$base_ref^{commit}") || fail "base ref $base_ref does not resolve in $repo"
  branch="orchestrate/$task/$shipment"
  origin=$(session_origin "$repo")
  if [ -n "$origin" ]; then
    # A --bg session may not look into the checkout it left, so its edits there are unknown.
    checkout=${origin% *} start=${origin##* } dirty=unknown
  else
    checkout=$(git -C "$repo" rev-parse --show-toplevel)
    start=$(git -C "$repo" symbolic-ref -q --short HEAD || git -C "$repo" rev-parse HEAD)
    # The integration branch starts from committed work only; uncommitted edits stay in the user's checkout.
    dirty=no
    [ -z "$(git -C "$repo" status --porcelain --untracked-files=no)" ] || dirty=yes
  fi
  if [ -d "$worktree" ]; then
    [ "$(git -C "$worktree" symbolic-ref -q --short HEAD)" = "$branch" ] ||
      fail "$worktree exists but is not on $branch"
  elif git -C "$repo" show-ref -q --verify "refs/heads/$branch"; then
    git -C "$repo" worktree add -q "$worktree" "$branch"
  else
    git -C "$repo" worktree add -q -b "$branch" "$worktree" "$base"
  fi
  printf 'start_branch=%s\nstart_checkout=%s\nintegration_branch=%s\nworktree=%s\ntip=%s\ndirty=%s\n' \
    "$start" "$checkout" "$branch" "$(cd "$worktree" && pwd)" "$(git -C "$worktree" rev-parse HEAD)" "$dirty"
  ;;
merge)
  [ $# -eq 3 ] || usage
  worktree=$1 branch=$2 message=$3
  require_repo "$worktree"
  merging "$worktree" && fail "a merge is already in progress in $worktree; conclude or abort it first"
  git -C "$worktree" rev-parse -q --verify "$branch^{commit}" >/dev/null || fail "no branch $branch"
  if git -C "$worktree" merge-base --is-ancestor "$branch" HEAD; then
    printf 'state=up-to-date\ntip=%s\n' "$(git -C "$worktree" rev-parse HEAD)"
    exit 0
  fi
  # The merge is staged, not committed, so verify runs on the merged tree before conclude commits it.
  if out=$(git -C "$worktree" merge -q --no-ff --no-commit "$branch" 2>&1); then
    git -C "$worktree" rev-parse -q --verify MERGE_HEAD >/dev/null || fail "merge of $branch left no merge state"
    printf '%s\n' "$message" >"$(git -C "$worktree" rev-parse --path-format=absolute --git-path MERGE_MSG)"
    echo "state=staged"
    exit 0
  fi
  conflicted=$(git -C "$worktree" diff --name-only --diff-filter=U)
  if [ -z "$conflicted" ]; then
    merging "$worktree" && git -C "$worktree" merge --abort
    fail "merge of $branch failed without conflicts: $out"
  fi
  printf '%s\n' "$message" >"$(git -C "$worktree" rev-parse --path-format=absolute --git-path MERGE_MSG)"
  # Exit 3 leaves the merge in progress for the resolver.
  while IFS= read -r file; do echo "conflicted=$file"; done <<<"$conflicted"
  exit 3
  ;;
conclude)
  [ $# -eq 1 ] || usage
  worktree=$1
  merging "$worktree" || fail "no merge in progress in $worktree"
  unmerged=$(git -C "$worktree" diff --name-only --diff-filter=U)
  [ -z "$unmerged" ] || fail "still unmerged: $(echo "$unmerged" | tr '\n' ' ')"
  if markers=$(git -C "$worktree" diff --cached --name-only -G '^(<<<<<<<|>>>>>>>) ' HEAD) && [ -n "$markers" ]; then
    fail "conflict markers left in: $(echo "$markers" | tr '\n' ' ')"
  fi
  git -C "$worktree" commit -q --no-edit
  echo "tip=$(git -C "$worktree" rev-parse HEAD)"
  ;;
land)
  [ $# -eq 3 ] || usage
  checkout=$1 start=$2 branch=$3
  require_repo "$checkout"
  top=$(git -C "$checkout" rev-parse --show-toplevel)
  # Running this script must not get a --bg session past the guard that keeps it out of the user's checkout.
  if git rev-parse --git-dir >/dev/null 2>&1; then
    origin=$(session_origin .)
    [ "${origin% *}" != "$top" ] ||
      fail "this session is isolated from $top; the user runs: git -C $top merge --ff-only $branch"
  fi
  current=$(git -C "$checkout" symbolic-ref -q --short HEAD || echo detached)
  [ "$current" = "$start" ] || fail "$top is on $current, not $start"
  git -C "$checkout" merge-base --is-ancestor "$start" "$branch" ||
    fail "$start has commits $branch lacks; merge $start into $branch first"
  git -C "$checkout" merge -q --ff-only "$branch" || fail "fast-forward of $start in $top failed"
  echo "tip=$(git -C "$checkout" rev-parse HEAD)"
  ;;
abort)
  [ $# -eq 1 ] || usage
  merging "$1" || fail "no merge in progress in $1"
  git -C "$1" merge --abort
  echo "aborted"
  ;;
scope)
  [ $# -ge 4 ] || usage
  repo=$1 base=$2 branch=$3
  shift 3
  require_repo "$repo"
  # Prints "<changed lines><TAB><file>" for each file the unit changed outside its owns globs, "-" for a
  # binary file; * matches across directories here. Renames count as a delete plus an add, so both paths show.
  git -C "$repo" diff --numstat --no-renames "$base" "$branch" | while IFS=$'\t' read -r added deleted file; do
    inside=no
    for glob in "$@"; do
      # shellcheck disable=SC2053
      if [[ $file == $glob ]]; then
        inside=yes
        break
      fi
    done
    [ "$inside" = yes ] && continue
    if [ "$added" = - ]; then
      printf -- '-\t%s\n' "$file"
    else
      printf '%s\t%s\n' "$((added + deleted))" "$file"
    fi
  done
  ;;
cleanup)
  [ $# -eq 4 ] || usage
  repo=$1 worktree=$2 branch=$3 into=$4
  require_repo "$repo"
  branch_ref="refs/heads/$branch"
  git check-ref-format "$branch_ref" || fail "invalid branch $branch"
  ref_info=$(git -C "$repo" for-each-ref --count=1 --format='%(refname) %(objectname)' -- "$branch_ref" 2>&1) ||
    fail "could not inspect $branch in $repo: $ref_info"
  [[ $ref_info != *$'\n'* ]] || fail "could not inspect $branch in $repo: $ref_info"
  read -r ref branch_tip <<<"$ref_info"
  # Only merged work is thrown away; a failed or skipped unit keeps its branch for the user.
  case $ref in
    "$branch_ref")
      [[ $branch_tip =~ ^[0-9a-f]+$ ]] || fail "could not inspect tip of $branch in $repo"
      git -C "$repo" merge-base --is-ancestor "$branch_tip" "$into" || {
        [ "$?" -ne 1 ] || fail "$branch is not merged into $into; keeping it"
        fail "could not verify that $branch is merged into $into"
      }
      require_branch_outside_operations "$repo" "$branch_ref"
      ;;
    ""|"$branch_ref/"*) ;; # A ref below this prefix is a different branch.
    *) fail "could not inspect $branch in $repo: $ref" ;;
  esac
  if [[ $worktree != none && ( -e $worktree || -L $worktree ) ]]; then
    root=$(git -C "$worktree" rev-parse --show-toplevel) || fail "could not inspect $worktree"
    git_dir=$(git -C "$worktree" rev-parse --absolute-git-dir) || fail "could not inspect $worktree"
    common=$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir) || fail "could not inspect $repo"
    worktree_common=$(git -C "$worktree" rev-parse --path-format=absolute --git-common-dir) ||
      fail "could not inspect $worktree"
    [[ $worktree -ef $root && $worktree_common -ef $common && ${git_dir%/*} -ef $common/worktrees ]] ||
      fail "$worktree is not a linked worktree of $repo"
    gitfile=$(cat "$git_dir/gitdir") || fail "could not verify registration for $worktree"
    [[ $gitfile = /* ]] || gitfile=$git_dir/$gitfile
    [[ $gitfile -ef $root/.git && ${gitfile%/*} -ef $root ]] ||
      fail "could not verify registration for $worktree"

    # The ancestry check only protects commits on the named branch.
    if ! checked_out=$(git -C "$root" symbolic-ref --quiet HEAD) ||
      [[ $checked_out != "$branch_ref" || $ref != "$branch_ref" ]]; then
      fail "$root is not on the expected branch $branch; keeping it"
    fi

    # Cleanup callers must wait for the worker to stop writing.
    # A merged branch does not account for ignored files left by the worker.
    status=$(git --no-optional-locks -C "$root" status --porcelain --untracked-files=all --ignored --ignore-submodules=none 2>&1) ||
      fail "could not inspect files in $root: $status"
    [ -z "$status" ] || fail "$root did not report a clean status; keeping it"
    # Both status and worktree removal can miss edits hidden by index flags.
    index_entries=$(git -C "$root" ls-files -v 2>&1) || fail "could not inspect index flags in $root: $index_entries"
    if grep -qE '^[[:lower:]S] ' <<<"$index_entries"; then
      fail "$root has tracked files hidden by index flags; keeping it"
    fi
    # Superproject status can miss ignored files inside populated submodules.
    submodules=$(git -C "$root" submodule foreach --quiet 'echo populated' 2>&1) ||
      fail "could not inspect submodules in $root: $submodules"
    [[ -z $submodules && ! -d $git_dir/modules ]] || fail "$root contains initialized submodule state; keeping it"

    checkout_tip=$(git -C "$root" rev-parse --verify HEAD) || fail "could not inspect HEAD in $root"
    [ "$checkout_tip" = "$branch_tip" ] || fail "$branch changed during cleanup; keeping $root"
    if [ -e "$git_dir/locked" ]; then
      git -C "$repo" worktree unlock "$root"
    fi
    git -C "$repo" worktree remove "$root"
  fi
  git -C "$repo" worktree prune
  if [ "$ref" = "$branch_ref" ]; then
    checked_out_in=$(git -C "$repo" for-each-ref --count=1 --format='%(worktreepath)' -- "$branch_ref" 2>&1) ||
      fail "could not check where $branch is checked out: $checked_out_in"
    [ -z "$checked_out_in" ] || fail "$branch is checked out in $checked_out_in; keeping it"
    require_branch_outside_operations "$repo" "$branch_ref"
    git -C "$repo" update-ref --no-deref -d "$branch_ref" "$branch_tip" ||
      fail "$branch changed or could not be deleted; keeping it"
  fi
  echo "removed $branch"
  ;;
merges)
  [ $# -eq 2 ] || usage
  require_repo "$1"
  # One line per merge on the integration branch, oldest first: the steps a checkpoint bisects.
  git -C "$1" log --first-parent --reverse --format='%H %s' "$2..HEAD"
  ;;
probe)
  [ $# -eq 3 ] || usage
  repo=$1 path=$2 commit=$3
  require_repo "$repo"
  sha=$(git -C "$repo" rev-parse -q --verify "$commit^{commit}") || fail "no commit $commit"
  # A detached worktree, so the suite runs on a fixed commit while merges go on in the integration worktree.
  if [ -d "$path" ] && git -C "$path" rev-parse --git-dir >/dev/null 2>&1; then
    git -C "$path" checkout -q --force --detach "$sha"
  else
    git -C "$repo" worktree add -q --detach "$path" "$sha"
  fi
  printf 'probe=%s\ncommit=%s\n' "$(cd "$path" && pwd)" "$sha"
  ;;
unprobe)
  [ $# -eq 2 ] || usage
  require_repo "$1"
  [ ! -d "$2" ] || git -C "$1" worktree remove --force "$2"
  git -C "$1" worktree prune
  echo "removed $2"
  ;;
publish)
  [ $# -eq 4 ] || usage
  repo=$1 remote=$2 commit=$3 ref=$4
  require_repo "$repo"
  require_unit_ref "$ref"
  require_remote "$repo" "$remote"
  sha=$(git -C "$repo" rev-parse -q --verify "$commit^{commit}") || fail "no commit $commit"
  # No force: a ref that already holds other work is a conflict to report, not to overwrite.
  git -C "$repo" push -q "$remote" "$sha:refs/heads/$ref" || fail "push of $ref to $remote was rejected or failed"
  printf 'ref=%s\ncommit=%s\n' "$ref" "$sha"
  ;;
fetch)
  [ $# -eq 3 ] || usage
  repo=$1 remote=$2 ref=$3
  require_repo "$repo"
  require_unit_ref "$ref"
  require_remote "$repo" "$remote"
  git -C "$repo" ls-remote --exit-code --heads "$remote" "$ref" >/dev/null 2>&1 || fail "$remote has no $ref"
  # Into a private ref first, so a failed fetch leaves no half-made branch.
  git -C "$repo" fetch -q "$remote" "+refs/heads/$ref:refs/orchestrate-fetch/$ref" || fail "fetch of $ref from $remote failed"
  sha=$(git -C "$repo" rev-parse "refs/orchestrate-fetch/$ref")
  if git -C "$repo" show-ref -q --verify "refs/heads/$ref"; then
    have=$(git -C "$repo" rev-parse "refs/heads/$ref")
    [ "$have" = "$sha" ] || fail "branch $ref already exists at $have, not at the fetched $sha"
  else
    git -C "$repo" update-ref "refs/heads/$ref" "$sha"
  fi
  git -C "$repo" update-ref -d "refs/orchestrate-fetch/$ref"
  echo "tip=$sha"
  ;;
retract)
  [ $# -eq 3 ] || usage
  repo=$1 remote=$2 ref=$3
  require_repo "$repo"
  require_unit_ref "$ref"
  require_remote "$repo" "$remote"
  git -C "$repo" push -q "$remote" --delete "refs/heads/$ref" || fail "could not delete $ref on $remote"
  echo "retracted $ref"
  ;;
push)
  [ $# -eq 3 ] || usage
  repo=$1 remote=$2 branch=$3
  require_repo "$repo"
  require_shipment_ref "$branch"
  require_remote "$repo" "$remote"
  sha=$(git -C "$repo" rev-parse -q --verify "refs/heads/$branch") || fail "no branch $branch in $repo"
  # No force of any kind: a rejected push is the caller's to resolve by merging, never by overwriting.
  out=$(git -C "$repo" push -q "$remote" "$branch:$branch" 2>&1) || fail "push of $branch to $remote failed: $out"
  printf 'pushed=%s sha=%s\n' "$branch" "$sha"
  ;;
*)
  usage
  ;;
esac
