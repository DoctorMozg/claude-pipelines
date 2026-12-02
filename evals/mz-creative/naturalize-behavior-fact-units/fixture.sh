#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# Padded prose around facts a rewrite is tempted to reword: a spoken quote, spelled numbers, a hedge and a negation.
cat >housing.md <<'EOF'
# Ridgeway Housing Trust repair programme

For two decades, the Ridgeway Housing Trust has played a pivotal role in the community — a testament to its unwavering commitment to safe and affordable homes. It is important to note that nearly 40 percent of its 1,200 households live in buildings that need roof repairs.

"We'll fix the roofs before the rains come," Amara Okafor said at the board meeting on March 3, 2025. Moreover, the programme may cost more than the first estimate of £2.4 million, but the trust has not cut any other budget to pay for it.

In today's fast-paced world, residents can follow the work in real time — updates are posted at https://ridgewayhousing.example.org/repairs every Friday.
EOF
