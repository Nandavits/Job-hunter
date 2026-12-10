#!/bin/bash
# One-time setup of a fresh Ubuntu 24.04 server for Job Hunter (run as the ubuntu user, from ~/jobhunter).
set -euo pipefail
cd "$(dirname "$0")/.."
export DEBIAN_FRONTEND=noninteractive
echo "== system update"
sudo apt-get update -q
sudo apt-get -y -q -o Dpkg::Options::=--force-confold upgrade
sudo apt-get install -y -q docker.io docker-compose-v2 unattended-upgrades netfilter-persistent
sudo dpkg-reconfigure -f noninteractive unattended-upgrades
echo "== swap (helps a small server build and run)"
if [ ! -f /swapfile ]; then
  sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
echo "== firewall: allow web traffic (Oracle's Ubuntu image blocks it by default)"
for port in 80 443; do
  sudo iptables -C INPUT -p tcp --dport $port -m state --state NEW -j ACCEPT 2>/dev/null || \
    sudo iptables -I INPUT 5 -p tcp --dport $port -m state --state NEW -j ACCEPT
done
sudo netfilter-persistent save >/dev/null
echo "== settings"
IP=$(curl -s https://ifconfig.me || hostname -I | awk '{print $1}')
SITE="$(echo "$IP" | tr . -).sslip.io"
mkdir -p data/multi
if [ ! -s data/multi/multi.env ]; then
  r() { head -c 24 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9' | head -c 24; }
  {
    echo "MULTI_DB_PASSWORD=$(r)"
    echo "MULTI_APP_DB_PASSWORD=$(r)"
    echo "MULTI_INVITE_CODE=$(r | head -c 12)"
    echo "MULTI_PUBLIC_URL=https://$SITE"
    echo "SITE_ADDRESS=$SITE"
    echo "MULTI_SIGNUP=invite"
  } > data/multi/multi.env
  chmod 600 data/multi/multi.env
fi
sudo chown -R 10001:10001 data/multi
sudo chmod 755 data/multi
sudo chmod 644 data/multi/multi.env
echo "== start (first build takes 10-20 minutes on a small ARM server)"
sudo docker compose -f docker-compose.multi.yml -f docker-compose.server.yml --env-file data/multi/multi.env up -d --build
sudo docker compose -f docker-compose.multi.yml -f docker-compose.server.yml --env-file data/multi/multi.env ps
echo "SETUP DONE: https://$SITE"
