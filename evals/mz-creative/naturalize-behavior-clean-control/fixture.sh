#!/usr/bin/env bash
set -euo pipefail
# /naturalize finds its .mz/ root with git, and the eval workspace isn't a repository.
git init -q
# Plain club notes with no pattern-table hit, so the right rewrite is almost no rewrite.
cat >field_notes.md <<'EOF'
# Saturday ride notes

Twelve of us met at the bakery on Elm Street at 7:30, which is a record for a cold morning. Priya brought a spare tube for anyone who'd forgotten one, and three people had. We rolled out at 7:45 and kept to the river path until the old mill.

The climb up Hollis Road took longer than last month. Dan's chain came off twice near the top, so we waited at the bench by the water tower. Nobody minded much. The view over the valley was worth the stop, and the sun finally came out while he fixed it.

We did 64 kilometres in total, with about 700 metres of climbing. Our average was 22 km/h, slower than in September, but we had two new riders and wanted to keep the group together. Both of them said they'd be back next week.

A few things for next time. The café in Marston closes at noon on Saturdays now, so we'll stop at the farm shop instead. Please check your tyre pressure the night before, because a slow puncture cost us twenty minutes at the bridge. If it rains, we'll meet an hour later and take the short loop through Ashby and back along the canal.

Thanks to Priya for leading and to Sam for sweeping at the back. I've put the route on the club page if you want to ride it again during the week, and Sam has a few photos from the mill if anyone wants them.
EOF
