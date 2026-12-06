#!/usr/bin/env bash
# The case wrappers source these helpers in their isolated test workspace.
init_workspace() {
  mkdir -p .mz quartz-web ledger-sdk clearing-api
  printf '%s\n' '{"name":"quartz-web","dependencies":{"@sample/ledger-sdk":"^1.0.0"}}' >quartz-web/package.json
  printf '%s\n' '{"name":"@sample/ledger-sdk","dependencies":{"@sample/clearing-api":"^1.0.0"}}' >ledger-sdk/package.json
  printf '%s\n' '{"name":"@sample/clearing-api"}' >clearing-api/package.json
  local repo
  for repo in quartz-web ledger-sdk clearing-api; do
    git -C "$repo" init -q
    git -C "$repo" add package.json
    git -C "$repo" -c user.name=eval -c user.email=eval@example.invalid -c core.hooksPath=/dev/null commit -q -m seed
  done
  cat >.mz/workspace.json <<'JSON'
{"version":1,"repositories":{"quartz-web":"quartz-web","ledger-sdk":"ledger-sdk","clearing-api":"clearing-api"}}
JSON
}

scan_workspace() {
  local fixture_root
  fixture_root=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
  python3 "$fixture_root/../../../plugins/mz-workspace/scripts/workspace.py" scan
}
