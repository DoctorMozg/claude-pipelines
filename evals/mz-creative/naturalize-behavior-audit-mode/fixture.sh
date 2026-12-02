#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# Tier-1 tells plus one em dash and one semicolon, so the audit has findings at every level.
cat >draft.md <<'EOF'
# Launching the new billing page

In today's fast-paced digital landscape, billing is more than a chore. Our new billing page lets customers see every invoice, payment and refund in one place — no more digging through emails.

It is important to note that the page also shows upcoming charges; customers asked for this in 41 of the 60 support tickets we reviewed in May. Let's dive in and look at what changed.

I hope this helps the support team answer billing questions faster.
EOF
