# Oracle Cloud ARM64 (`VM.Standard.A1.Flex`) + DuckDNS + Caddy Deployment Guide

## 1. OCI VCN Security List Ingress Rules
In Oracle Cloud Console -> Networking -> Virtual Cloud Networks -> Subnet -> Security List -> Add Ingress Rules:
- Source CIDR: `0.0.0.0/0`, IP Protocol: `TCP`, Destination Port Range: `80` (HTTP ACME challenge)
- Source CIDR: `0.0.0.0/0`, IP Protocol: `TCP`, Destination Port Range: `443` (HTTPS dashboard)

## 2. DNS Verification
Verify your DuckDNS hostname points to the VM public IP before enabling Caddy:
```bash
dig +short "${DUCKDNS_DOMAIN}"
```

## 3. Bootstrap & Deployment (`/opt/multibot2`)
```bash
git clone https://github.com/shauryananda33-gif/Multibot.git /opt/multibot2
cp /opt/multibot2/.env.example /opt/multibot2/.env
# Edit /opt/multibot2/.env with ADMIN_API_TOKEN, ADMIN_USER_IDS, DUCKDNS_DOMAIN, DUCKDNS_TOKEN
sudo bash /opt/multibot2/deploy/oracle/bootstrap_oracle_arm64.sh
```

## 4. Log Monitoring & Rollback
```bash
journalctl -u multibot2.service -f
journalctl -u caddy.service -n 50 --no-pager
# Rollback:
cd /opt/multibot2 && git checkout <previous-sha> && sudo systemctl restart multibot2.service
```
