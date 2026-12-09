#!/usr/bin/env bash
# Renders README hero banners: render.sh <art> <id> <title> <tagline> [main]  -> ../<art>.webp
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
art="$1"; id="$2"; title="$3"; tagline="$4"; main="${5:-}"
enc() { python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1]))' "$1"; }
url="file://$here/hero.html?art=$(enc "$art")&id=$(enc "$id")&title=$(enc "$title")&tagline=$(enc "$tagline")&main=$main"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
google-chrome --headless=new --disable-gpu --hide-scrollbars --allow-file-access-from-files \
  --virtual-time-budget=3000 --window-size=1600,678 --screenshot="$tmp/h.png" "$url" 2>/dev/null
python3 -c 'import sys;from PIL import Image;Image.open(sys.argv[1]).convert("RGB").save(sys.argv[2],quality=88,method=6)' "$tmp/h.png" "$here/../$art.webp"
echo "rendered $here/../$art.webp"
