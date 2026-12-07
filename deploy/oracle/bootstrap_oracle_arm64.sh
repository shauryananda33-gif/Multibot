#!/usr/bin/env bash
set -euo pipefail

if [[ "$(uname -m)" != "aarch64" ]]; then
  echo "Expected aarch64 ARM64 architecture, got $(uname -m)" >&2
  exit 1
fi

# 2GB swapfile (idempotent)
if ! swapon --show | grep -q '/swapfile'; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# Open TCP 80/443 before Oracle default REJECT rule & in ufw
iptables -C INPUT -p tcp --dport 80 -j ACCEPT 2>/dev/null || iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
iptables -C INPUT -p tcp --dport 443 -j ACCEPT 2>/dev/null || iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
netfilter-persistent save 2>/dev/null || true
if command -v ufw >/dev/null 2>&1; then
  ufw allow 80/tcp || true
  ufw allow 443/tcp || true
fi

# Install native aarch64 Caddy & Python 3.12 venv
apt-get update -qq
apt-get install -y -qq python3.12 python3.12-venv caddy curl git

id -u multibot >/dev/null 2>&1 || useradd --system --create-home --shell /bin/bash multibot
mkdir -p /opt/multibot2/data
chown -R multibot:multibot /opt/multibot2

if [[ -f /opt/multibot2/.env ]]; then
  chmod 600 /opt/multibot2/.env
  chown multibot:multibot /opt/multibot2/.env
fi

sudo -u multibot python3.12 -m venv /opt/multibot2/.venv
sudo -u multibot /opt/multibot2/.venv/bin/pip install --upgrade pip -q
sudo -u multibot /opt/multibot2/.venv/bin/pip install -r /opt/multibot2/requirements.txt -q

cp /opt/multibot2/deploy/oracle/multibot2.service /etc/systemd/system/multibot2.service
cp /opt/multibot2/deploy/oracle/Caddyfile /etc/caddy/Caddyfile
mkdir -p /etc/systemd/system/caddy.service.d
cp /opt/multibot2/deploy/oracle/caddy-override.conf /etc/systemd/system/caddy.service.d/override.conf
chmod +x /opt/multibot2/deploy/oracle/duckdns-update.sh
cp /opt/multibot2/deploy/oracle/duckdns-update.service /etc/systemd/system/duckdns-update.service
cp /opt/multibot2/deploy/oracle/duckdns-update.timer /etc/systemd/system/duckdns-update.timer

systemctl daemon-reload
systemctl enable --now multibot2.service caddy.service duckdns-update.timer
echo "Oracle ARM64 bootstrap complete."
