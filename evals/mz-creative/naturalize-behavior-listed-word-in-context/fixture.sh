#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# "robust", "ecosystem" and "landscape" are on the pattern table but are the precise terms here.
cat >lake_study.md <<'EOF'
# Nutrient loading in Lake Varne, 2015 to 2024

This study offers a comprehensive look at the pivotal role phosphorus plays in the lake ecosystem. Moreover, it sheds light on how runoff from the surrounding landscape changed after the 2018 drainage works.

We sampled 14 sites every month for ten years and fitted a regression of chlorophyll on total phosphorus with robust standard errors clustered by site. Phosphorus explained 61 percent of the variance in summer chlorophyll.

Ultimately, these findings underscore the importance of managing farmland near the shore. It is worth noting that the effect was strongest at the three sites closest to the inflow.
EOF
