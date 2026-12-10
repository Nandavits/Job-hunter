#!/bin/bash
# Nightly backup of Job Hunter on the server: database + keys/documents, 14 days kept on the server.
# Off-server copy: if ~/.backup-par holds an Oracle Object Storage pre-authenticated URL (write-only, made in
# Cloud Shell), each night's files are also uploaded to the private bucket (kept 30 days there).
# Installed as ~/backup.sh, run by cron at 03:15:  15 3 * * * /home/ubuntu/backup.sh >> /home/ubuntu/backups/backup.log 2>&1
set -e
cd ~/jobhunter
d=$(date +%F)
sudo docker compose -f docker-compose.multi.yml -f docker-compose.server.yml --env-file data/multi/multi.env \
  exec -T db pg_dump -U owner jobhunter < /dev/null | gzip > ~/backups/db-$d.sql.gz.tmp
mv ~/backups/db-$d.sql.gz.tmp ~/backups/db-$d.sql.gz
sudo tar czf ~/backups/files-$d.tgz --exclude=multi/shared -C ~/jobhunter/data multi
sudo chown ubuntu:ubuntu ~/backups/*; chmod 600 ~/backups/*
find ~/backups -type f -mtime +14 -delete
if [ -s ~/.backup-par ]; then
  par=$(cat ~/.backup-par)
  for f in ~/backups/db-$d.sql.gz ~/backups/files-$d.tgz; do
    curl -sf -X PUT --data-binary @"$f" "$par$(basename "$f")" -o /dev/null && echo "uploaded $(basename "$f")" \
      || echo "UPLOAD FAILED: $(basename "$f")"
  done
fi
echo "$(date) backup ok: $(du -sh ~/backups | cut -f1)"
