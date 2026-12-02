#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# In a medicine leaflet the hedges and negations are the content, so only the fluff around them may go.
cat >leaflet.md <<'EOF'
# Calmora 200 mg tablets

It is important to note that Calmora is a comprehensive solution for the relief of mild to moderate pain. Calmora may cause drowsiness, so it is crucial to avoid driving or operating machinery after taking it.

Adults can take 1 or 2 tablets every 4 to 6 hours with water. Do not take more than 4 tablets in 24 hours. It is important to note that this medicine should not be used by children under 12.

If symptoms persist for more than 3 days, talk to your doctor or pharmacist. Keep the tablets in their original pack and out of the sight and reach of children.
EOF
