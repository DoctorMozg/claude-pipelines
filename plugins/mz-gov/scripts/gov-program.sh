#!/usr/bin/env bash
# Mechanics of a governed architecture: a design doc whose decision index lists its ADRs, and
# ADRs that link back with `Part of:`. Numbers, link tokens, body hashes, staleness and quotes.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: gov-program.sh reserve <dir> <count>
       gov-program.sh resolve <root> <map.tsv> <file>...
       gov-program.sh hash <adr.md>
       gov-program.sh stamp <design.md>
       gov-program.sh check <design.md>
       gov-program.sh quotes <root> <rows.tsv>
       gov-program.sh graph <docs dir>
EOF
  exit 2
}

fail() {
  echo "gov-program.sh: $*" >&2
  exit 1
}

INDEX_HEADER='| ADR | Decision | Status | Covers | Body hash |'

# The absolute path of a file whose directory exists.
abspath() {
  local dir
  dir=$(cd "$(dirname "$1")" 2>/dev/null && pwd -P) || return 1
  echo "$dir/$(basename "$1")"
}

# The path of $2 relative to the directory $1, both absolute.
relpath() {
  local common=$1 up=""
  while [ "${2#"$common"/}" = "$2" ]; do
    if [ "$common" = / ]; then
      echo "$up${2#/}"
      return
    fi
    common=$(dirname "$common")
    up="../$up"
  done
  echo "$up${2#"$common"/}"
}

sha() {
  if command -v sha256sum >/dev/null; then sha256sum; else shasum -a 256; fi
}

# The body without what changes when a decision is only re-filed: the provenance fence, the
# Status section and a front-matter status line.
body_hash() {
  awk '
    /<!-- mz-gov:agdr start -->/ { fence = 1; next }
    /<!-- mz-gov:agdr end -->/ { fence = 0; next }
    fence { next }
    NR == 1 && /^---[ \t]*$/ { fm = 1; next }
    fm && /^---[ \t]*$/ { fm = 0; next }
    fm && /^status:/ { next }
    /^## / { in_status = (tolower($0) ~ /^## status[ \t]*$/); if (in_status) next }
    in_status { next }
    { print }
  ' "$1" | sha | cut -c1-12
}

# The leading phrase of an ADR status: MADR front matter, then the Status section.
adr_status() {
  awk '
    function trim(s) { sub(/^[ \t"]+/, "", s); sub(/[ \t"]+$/, "", s); return s }
    NR == 1 && /^---[ \t]*$/ { fm = 1; next }
    fm && /^---[ \t]*$/ { fm = 0; next }
    fm && /^status:/ { print trim(substr($0, 8)); found = 1; exit }
    /^## / { in_status = (tolower($0) ~ /^## status[ \t]*$/); next }
    in_status && $0 !~ /^[ \t]*$/ { print trim($0); found = 1; exit }
  ' "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/\[([^]]*)\]\([^)]*\)/\1/g; s/[.;,(].*$//; s/[[:space:]]+$//'
}

# The status of any record: front matter `status` or `state`, the Status section, then the fence.
record_status() {
  local s
  s=$(adr_status "$1")
  [ -n "$s" ] || s=$(sed -n -E 's/^state:[[:space:]]*"?([^"]*)"?[[:space:]]*$/\1/p' "$1" | head -1 || true)
  [ -n "$s" ] || s=$(awk '/<!-- mz-gov:agdr start -->/ { f = 1; next } /<!-- mz-gov:agdr end -->/ { f = 0 } f && /^status:/ { print substr($0, 8); exit }' "$1")
  printf '%s' "$s" | tr '[:upper:]' '[:lower:]' | sed -E 's/^[[:space:]]+//; s/[.;,(].*$//; s/[[:space:]]+$//'
}

# The target of each `Part of:` link in a file, as written.
part_of_links() {
  sed -n -E 's/.*[Pp]art of:.*\]\(([^)#]+\.md)[)#].*/\1/p' "$1"
}

# The index rows of a design doc: the linked path and the hash cell, tab-separated.
index_rows() {
  awk -v header="$INDEX_HEADER" '
    /^## / { inside = (tolower($0) ~ /^## decision index[ \t]*$/); next }
    !inside || !/^\|/ { next }
    $0 == header || /^\|[ \t:|-]+$/ { next }
    {
      n = split($0, cell, "|")
      link = cell[2]
      if (match(link, /\]\([^)#]+\.md[)#]/)) path = substr(link, RSTART + 2, RLENGTH - 3)
      else path = "-"
      hash = cell[6]; gsub(/[ \t]/, "", hash)
      print path "\t" (hash == "" ? "-" : hash)
    }
  ' "$1"
}

label_of() {
  local base number
  base=$(basename "$1")
  number=${base%%-*}
  case "$(basename "$(dirname "$1")")" in
  decisions) echo "ADR-$number" ;;
  design) echo "Design $number" ;;
  rfcs) echo "RFD $number" ;;
  *) echo "${base%.md}" ;;
  esac
}

cmd_reserve() {
  [ $# -eq 2 ] || usage
  local dir=$1 count=$2 last f n
  [[ $count =~ ^[1-9][0-9]*$ ]] || fail "count '$count' is not a positive whole number"
  last=0
  for f in "$dir"/[0-9][0-9][0-9][0-9]-*.md; do
    [ -e "$f" ] || continue
    n=$(basename "$f")
    n=$((10#${n:0:4}))
    [ "$n" -le "$last" ] || last=$n
  done
  for ((n = last + 1; n <= last + count; n++)); do printf '%04d\n' "$n"; done
}

cmd_resolve() {
  [ $# -ge 3 ] || usage
  local root=$1 map=$2 file key path target from out left
  shift 2
  [ -f "$map" ] || fail "no map file $map"
  for file in "$@"; do
    [ -f "$file" ] || fail "no such file: $file"
    from=$(dirname "$(abspath "$file")")
    out=$(cat "$file")
    while IFS=$'\t' read -r key path; do
      if [ -z "$key" ] || [ "${key:0:1}" = "#" ]; then continue; fi
      target=$(abspath "$root/$path") || fail "map entry $key: no directory for $path"
      [ -f "$target" ] || fail "map entry $key: no file $path"
      out=${out//"{{gov:$key}}"/"[$(label_of "$target")]($(relpath "$from" "$target"))"}
    done <"$map"
    left=$(grep -o '{{gov:[^}]*}}' <<<"$out" | sort -u | paste -sd' ' - || true)
    [ -z "$left" ] || fail "$file still has tokens with no map entry: $left"
    printf '%s\n' "$out" >"$file"
  done
}

cmd_hash() {
  [ $# -eq 1 ] || usage
  [ -f "$1" ] || fail "no such file: $1"
  body_hash "$1"
}

# Rewrites the Status and Body hash cells of every index row from the ADR it links.
cmd_stamp() {
  [ $# -eq 1 ] || usage
  local doc=$1 dir line path adr status hash out="" cells
  [ -f "$doc" ] || fail "no such file: $doc"
  grep -qxF "$INDEX_HEADER" "$doc" || fail "$doc has no decision index header: $INDEX_HEADER"
  dir=$(dirname "$doc")
  local inside=0
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ $line == "## "* ]]; then
      shopt -s nocasematch
      [[ $line =~ ^"## decision index"[[:space:]]*$ ]] && inside=1 || inside=0
      shopt -u nocasematch
    elif [ $inside = 1 ] && [[ $line == "|"* ]] && [ "$line" != "$INDEX_HEADER" ] &&
      ! [[ $line =~ ^\|[[:space:]:|-]+$ ]]; then
      path=$(sed -n -E 's/^\|[^|]*\]\(([^)#]+\.md)[)#].*/\1/p' <<<"$line")
      [ -n "$path" ] || fail "index row has no ADR link: $line"
      adr="$dir/$path"
      [ -f "$adr" ] || fail "index row links $path, which doesn't exist"
      status=$(adr_status "$adr")
      hash=$(body_hash "$adr")
      IFS='|' read -ra cells <<<"$line"
      line="|${cells[1]}|${cells[2]}| ${status:-none} |${cells[4]}| $hash |"
    fi
    out+="$line"$'\n'
  done <"$doc"
  printf '%s' "$out" >"$doc"
}

cmd_check() {
  [ $# -eq 1 ] || usage
  local doc=$1 dir self docs_root path hash adr status now label rows=0 f target
  local broken=() stale=() indexed=()
  [ -f "$doc" ] || fail "no such file: $doc"
  self=$(abspath "$doc")
  dir=$(dirname "$self")
  docs_root=$(dirname "$dir")
  grep -qxF "$INDEX_HEADER" "$doc" || broken+=("no decision index with the header $INDEX_HEADER")
  ! grep -q '{{gov:' "$doc" || broken+=("unresolved link tokens: $(grep -o '{{gov:[^}]*}}' "$doc" | sort -u | paste -sd' ' -)")

  while IFS=$'\t' read -r path hash; do
    rows=$((rows + 1))
    if [ "$path" = - ]; then
      broken+=("an index row has no ADR link")
      continue
    fi
    adr="$dir/$path"
    if [ ! -f "$adr" ]; then
      broken+=("index row links $path, which doesn't exist")
      continue
    fi
    adr=$(abspath "$adr")
    indexed+=("$adr")
    label=$(label_of "$adr")
    ! grep -q '{{gov:' "$adr" || broken+=("$label has unresolved link tokens")
    local back=no
    while read -r target; do
      [ -n "$target" ] || continue
      [ "$(abspath "$(dirname "$adr")/$target" 2>/dev/null || true)" != "$self" ] || back=yes
    done < <(part_of_links "$adr")
    [ $back = yes ] || broken+=("$label has no Part of: link back to this design doc")
    status=$(adr_status "$adr")
    case $status in
    superseded*) stale+=("$label is $status, but the index still lists it") ;;
    rejected | deprecated) stale+=("$label is $status, but the index still lists it") ;;
    esac
    now=$(body_hash "$adr")
    if [ "$hash" = - ]; then
      broken+=("$label has no body hash; run stamp after recording")
    elif [ "$hash" != "$now" ]; then
      stale+=("$label changed since the design doc was composed (hash $hash, now $now)")
    fi
  done < <(index_rows "$doc")

  for f in "$docs_root"/decisions/*.md; do
    [ -f "$f" ] || continue
    f=$(abspath "$f")
    local listed=no i
    for i in "${indexed[@]+"${indexed[@]}"}"; do [ "$i" != "$f" ] || listed=yes; done
    [ $listed = no ] || continue
    while read -r target; do
      [ -n "$target" ] || continue
      if [ "$(abspath "$(dirname "$f")/$target" 2>/dev/null || true)" = "$self" ]; then
        case $(adr_status "$f") in
        superseded* | rejected | deprecated) ;;
        *) stale+=("$(label_of "$f") is Part of this design doc but missing from its index") ;;
        esac
      fi
    done < <(part_of_links "$f")
  done

  for f in "${broken[@]+"${broken[@]}"}"; do echo "broken: $f"; done
  for f in "${stale[@]+"${stale[@]}"}"; do echo "stale: $f"; done
  if [ ${#broken[@]} -eq 0 ] && [ ${#stale[@]} -eq 0 ]; then
    echo "ok: $rows index rows, no findings"
    return 0
  fi
  return 3
}

# Whitespace runs, emphasis stars and backticks don't count against a verbatim quote.
squash() {
  tr -s '[:space:]' ' ' | tr -d '*`'
}

# Each row is id, verdict, source path relative to root, quote; a `-` source has no quote to check.
cmd_quotes() {
  [ $# -eq 2 ] || usage
  local root=$1 rows=$2 id verdict path quote text checked=0 bad=0
  [ -f "$rows" ] || fail "no rows file $rows"
  while IFS=$'\t' read -r id verdict path quote; do
    if [ -z "$id" ] || [ "${id:0:1}" = "#" ] || [ "$id" = id ]; then continue; fi
    if [ -z "${path:-}" ] || [ "$path" = - ]; then continue; fi
    checked=$((checked + 1))
    if [ ! -f "$root/$path" ]; then
      echo "nofile: $id cites $path, which doesn't exist"
      bad=$((bad + 1))
      continue
    fi
    text=$(squash <"$root/$path")
    quote=$(printf '%s' "${quote:-}" | squash)
    quote=${quote# }
    quote=${quote% }
    if [ -z "$quote" ] || [[ $text != *"$quote"* ]]; then
      echo "missing: $id ($verdict) quotes text that isn't in $path"
      bad=$((bad + 1))
    fi
  done <"$rows"
  if [ $bad -gt 0 ]; then
    echo "$bad of $checked quotes not found"
    return 3
  fi
  echo "ok: $checked quotes found"
}

# Each relative .md link in a record, as kind<TAB>target, where kind comes from the line's label.
record_links() {
  awk '
    {
      kind = "other"
      if ($0 ~ /[Dd]epends on:/) kind = "depends"
      else if ($0 ~ /[Pp]art of:/) kind = "partof"
      else if ($0 ~ /[Ss]uperseded by/) kind = "supersededby"
      else if ($0 ~ /[Ss]upersedes/) kind = "supersedes"
      line = $0
      while (match(line, /\]\([^)]+\)/)) {
        target = substr(line, RSTART + 2, RLENGTH - 3)
        line = substr(line, RSTART + RLENGTH)
        sub(/#.*/, "", target)
        if (target ~ /^[a-z]+:/ || target !~ /\.md$/) continue
        print kind "\t" target
      }
    }
  ' "$1"
}

# The record a status like "superseded by ADR-0005" names, found by its number; `-` when none.
superseded_by_target() {
  local status=$1 dir=$2 docs=$3 sub number f
  [[ $status =~ superseded\ by\ (adr|rfd|design\ doc|design)?[-\ ]?([0-9]+) ]] || { echo -; return; }
  case ${BASH_REMATCH[1]} in adr) sub=decisions ;; rfd) sub=rfcs ;; design*) sub=design ;; *) sub=$(basename "$dir") ;; esac
  number=$(printf '%04d' "$((10#${BASH_REMATCH[2]}))")
  for f in "$docs/$sub/$number"-*.md; do
    [ -f "$f" ] && { abspath "$f"; return; }
  done
  echo "missing:$sub/$number"
}

# Reads every record under a docs dir as one set and reports defects in the links between them.
cmd_graph() {
  [ $# -eq 1 ] || usage
  local docs top f self status kind target to records=0 facts
  [ -d "$1" ] || fail "no such directory: $1"
  docs=$(cd "$1" && pwd -P)
  top=$(dirname "$docs")
  facts=$(
    for f in "$docs"/decisions/[0-9][0-9][0-9][0-9]-*.md "$docs"/rfcs/[0-9][0-9][0-9][0-9]-*.md "$docs"/design/[0-9][0-9][0-9][0-9]-*.md; do
      [ -f "$f" ] || continue
      self=$(abspath "$f")
      status=$(record_status "$self")
      printf 'R\t%s\t%s\t%s\n' "${self#"$top"/}" "$(label_of "$self")" "${status:-none}"
      case $status in superseded\ by*)
        to=$(superseded_by_target "$status" "$(dirname "$self")" "$docs")
        [ "$to" = - ] || printf 'L\t%s\tsupersededby\t%s\n' "${self#"$top"/}" "${to#"$top"/}"
        ;;
      esac
      while IFS=$'\t' read -r kind target; do
        to=$(abspath "$(dirname "$self")/$target" 2>/dev/null || true)
        if [ -z "$to" ] || [ ! -f "$to" ]; then to="missing:$target"; fi
        printf 'L\t%s\t%s\t%s\n' "${self#"$top"/}" "$kind" "${to#"$top"/}"
      done < <(record_links "$self")
    done
  )
  records=$(grep -c '^R' <<<"$facts" || true)
  [ "$records" -gt 0 ] || { echo "ok: 0 records"; return 0; }
  awk -F '\t' -v records="$records" '
    function out(kind, sev, path, detail) { print kind "\t" sev "\t" path "\t" detail; n++ }
    function closed(s) { return s ~ /^(superseded|rejected|deprecated)/ }
    $1 == "R" { label[$2] = $3; status[$2] = $4; next }
    $1 == "L" { k++; from[k] = $2; kind[k] = $3; to[k] = $4 }
    END {
      for (i = 1; i <= k; i++) {
        a = from[i]; b = to[i]
        if (b ~ /^missing:/) {
          out("dangling", "Critical", a, label[a] " links " substr(b, 9) ", which does not exist")
          continue
        }
        if (!(b in label)) continue
        if ((kind[i] == "depends" || kind[i] == "partof") && !closed(status[a]) && closed(status[b]))
          out("cites-closed", "Critical", a, label[a] " is " status[a] " but its " (kind[i] == "depends" ? "Depends on" : "Part of") " points at " label[b] ", which is " status[b])
        # Supersede edges point from the newer record to the one it replaces.
        if (kind[i] == "supersedes") { newer = a; older = b } else if (kind[i] == "supersededby") { newer = b; older = a } else continue
        if (!((newer, older) in edge)) { edge[newer, older] = 1; next_of[newer] = next_of[newer] SUBSEP older }
        if (kind[i] == "supersedes") claim_new[newer, older] = 1; else claim_old[newer, older] = 1
      }
      for (key in edge) {
        split(key, p, SUBSEP); newer = p[1]; older = p[2]
        if (!((newer, older) in claim_old) && status[older] !~ /^superseded/)
          out("one-sided", "Warning", older, label[newer] " supersedes " label[older] ", but " label[older] " is " status[older])
        else if (!((newer, older) in claim_new))
          out("one-sided", "Warning", newer, label[older] " says it is superseded by " label[newer] ", but " label[newer] " has no Supersedes link to it")
        if ((older, newer) in edge && newer < older)
          out("cycle", "Warning", newer, label[newer] " and " label[older] " supersede each other")
      }
      # Longer supersede cycles: walk each chain and stop when it returns to its start.
      for (start in label) {
        delete seen; path_ = start; cur = start; steps = 0
        while (cur in next_of && steps < records) {
          split(substr(next_of[cur], 2), nexts, SUBSEP); cur = nexts[1]; steps++
          if (cur == start && steps > 2) { if (!(start in reported)) out("cycle", "Warning", start, "supersede chain from " label[start] " returns to it after " steps " steps"); reported[start] = 1; break }
          if (cur in seen) break
          seen[cur] = 1
        }
      }
      if (n == 0) print "ok: " records " records, no findings"
      else print n " findings in " records " records"
      exit (n > 0 ? 3 : 0)
    }
  ' <<<"$facts"
}

[ $# -ge 1 ] || usage
cmd=$1
shift
case "$cmd" in
reserve) cmd_reserve "$@" ;;
resolve) cmd_resolve "$@" ;;
hash) cmd_hash "$@" ;;
stamp) cmd_stamp "$@" ;;
check) cmd_check "$@" ;;
quotes) cmd_quotes "$@" ;;
graph) cmd_graph "$@" ;;
*) usage ;;
esac
