#!/usr/bin/env bash
set -euo pipefail
source /opt/multibot2/.env
SUBDOMAIN="${DUCKDNS_DOMAIN%%.duckdns.org}"
curl -fsS "https://www.duckdns.org/update?domains=${SUBDOMAIN}&token=${DUCKDNS_TOKEN}&ip=" > /dev/null
