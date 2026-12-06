#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../_lib/fixture.sh"
init_workspace
scan_workspace
printf '%s\n' '{"name":"quartz-web","dependencies":{"@sample/clearing-api":"^1.0.0"}}' >quartz-web/package.json
