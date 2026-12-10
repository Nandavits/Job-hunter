#!/bin/bash
# Runs every minute (cron). When the Admin page's "Update from GitHub" button was pressed, install the newest
# version: ~/update-gh.sh (backup first, then the code from GitHub, then a rebuild). Only the request file is read
# from the app; what gets installed is always this repository's newest main.
D=~/jobhunter/data/multi
[ -f "$D/update-request" ] || exit 0
sudo rm -f "$D/update-request"
say() { echo "$1" | sudo tee "$D/update-status.txt" > /dev/null; }
say "updating since $(date '+%d %b %H:%M')"
sha=$(curl -sf https://api.github.com/repos/Nandavits/job-hunter/commits/main | grep -m1 '"sha"' | cut -d'"' -f4 | cut -c1-7)
[ -n "$sha" ] || { say "update $(date '+%d %b %H:%M') FAILED: GitHub not reachable"; exit 1; }
if bash ~/update-gh.sh "$sha" > ~/update.log 2>&1; then
  echo "$sha" | sudo tee "$D/version.txt" > /dev/null
  say "updated $(date '+%d %b %H:%M'): ok"
  cp ~/jobhunter/deploy/update-watch.sh ~/update-watch.sh      # this script updates itself too
else
  say "update $(date '+%d %b %H:%M') FAILED: see ~/update.log on the server"
fi
