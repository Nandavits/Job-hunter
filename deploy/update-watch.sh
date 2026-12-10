#!/bin/bash
# Runs every minute (cron). When the Admin page's "Update from GitHub" button was pressed, install the newest
# version: ~/update-gh.sh (backup first, then the code from GitHub, then a rebuild). Only the request file is read
# from the app; what gets installed is always this repository's main branch.
D=~/jobhunter/data/multi
[ -f "$D/update-request" ] || exit 0
sudo rm -f "$D/update-request"
echo "updating since $(date '+%d %b %H:%M')" | sudo tee "$D/update-status.txt" > /dev/null
if bash ~/update-gh.sh main > ~/update.log 2>&1; then
  sha=$(tar tzf ~/src.tgz | head -1 | sed -E 's#^.*-([0-9a-f]{7,40})/.*#\1#' | cut -c1-7)
  echo "$sha" | sudo tee "$D/version.txt" > /dev/null
  echo "updated $(date '+%d %b %H:%M'): ok" | sudo tee "$D/update-status.txt" > /dev/null
else
  echo "update $(date '+%d %b %H:%M') FAILED: see ~/update.log on the server" | sudo tee "$D/update-status.txt" > /dev/null
fi
