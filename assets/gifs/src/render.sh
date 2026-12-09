#!/usr/bin/env bash
# Renders one README GIF page to assets/gifs/<name>.gif: ffkit draws the page frame by frame
# at 25 fps, then ffmpeg keeps every other frame (80 ms, as before) with one shared palette.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
ffkit="${FFKIT:-$(command -v ffkit || find "$HOME/.claude/plugins/cache/mozg-video/ffmpeg-render" -path "*/bin/ffkit" 2>/dev/null | sort -V | tail -1)}"
[ -x "$ffkit" ] || { echo "render.sh: ffkit not found; set FFKIT=/path/to/ffkit" >&2; exit 1; }
[ $# -ge 1 ] || { echo "usage: render.sh <name> [more names]  (pages are $here/<name>.html)" >&2; exit 2; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
for name in "$@"; do
  page="$here/$name.html"
  [ -f "$page" ] || { echo "render.sh: no page $page" >&2; exit 1; }
  "$ffkit" graphics render "$page" --fps 25 --size 1280x720 --out "$tmp/$name.mov"
  ffmpeg -loglevel error -y -i "$tmp/$name.mov" -vf \
    "fps=12.5,split[a][b];[a]palettegen=max_colors=48:reserve_transparent=0:stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" \
    -loop 0 "$here/../$name.gif"
  echo "rendered $(du -h "$here/../$name.gif" | cut -f1) $here/../$name.gif"
done
