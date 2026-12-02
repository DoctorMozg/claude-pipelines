#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# Older-era tells only, so any newer tell in the output was put there by the rewrite.
cat >onboarding.md <<'EOF'
# Welcome to the team

Embarking on your first week at Northwind can feel overwhelming, but rest assured that we have crafted a seamless onboarding experience for you. It is worth noting that our vibrant culture is a testament to the dedication of every team member.

In the realm of internal tools, you will delve into a rich tapestry of systems. Furthermore, your manager will help you navigate the intricate landscape of our codebase and foster meaningful connections with colleagues across the company.

On your first day, you will receive a laptop, a badge, and access to the wiki. Your buddy will meet you at 9:00 in the lobby on the second floor. By Friday, you will have shipped your first small change to the staging server.

In conclusion, we are thrilled to have you on board and look forward to the innovative contributions you will bring to our dynamic team.
EOF
