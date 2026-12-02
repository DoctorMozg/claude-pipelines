#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# The seeded tells match no pattern-table row; only the scan's computed rhythm families find them.
cat >release_note.md <<'EOF'
# Release 4.2

Version 4.2 moves the whole build into a single command, `make dist`, and drops the old packaging scripts that lived in the tools folder.

The upshot? Simpler builds.

Fewer steps. Fewer surprises. Fewer pages.

The release also raises the minimum supported Python to 3.11, so check your CI images before you upgrade.
EOF
