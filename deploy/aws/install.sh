#!/bin/bash
# Writes the server settings and starts Phoenix. Safe to run again, for example after the IP address changes.
set -euo pipefail
cd "$(dirname "$0")/.."

# The public address: given by you, else asked from AWS, else (Azure and others) from an outside service.
ip=${PHOENIX_IP:-}
if [ -z "$ip" ]; then
    token=$(curl -sf -m 5 -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60") || token=""
    if [ -n "$token" ]; then
        ip=$(curl -sf -m 5 -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4) || ip=""
    fi
fi
[ -n "$ip" ] || ip=$(curl -sf -m 10 https://api.ipify.org) || ip=""
if ! [[ $ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
    echo "Could not find the public IP address. Run: sudo PHOENIX_IP=1.2.3.4 bash $0" >&2
    exit 1
fi

if [ ! -f .env ]; then
    umask 077
    printf 'CONNECTOR_TOKEN=%s\nPHOENIX_TIMEZONE=Asia/Kolkata\nBIND_ADDRESS=0.0.0.0\nCOMPOSE_FILE=docker-compose.yml:aws.yml\n' \
        "$(openssl rand -hex 32)" > .env
fi
# A web address, once given, is remembered in .env so that updates do not go back to the number.
name=${PHOENIX_DOMAIN:-$(sed -n 's/^PHOENIX_DOMAIN=//p' .env)}
if [ -n "$name" ] && ! [[ $name =~ ^([a-z0-9-]+\.)+[a-z]{2,}$ ]]; then
    echo "Not a web address: $name" >&2
    exit 1
fi
sed -i '/^PHOENIX_HOST=/d; /^PHOENIX_DOMAIN=/d; /^PHOENIX_CADDYFILE=/d' .env
if [ -n "$name" ]; then
    printf 'PHOENIX_DOMAIN=%s\nPHOENIX_CADDYFILE=Caddyfile.public\n' "$name" >> .env
fi
echo "PHOENIX_HOST=${name:-$ip}" >> .env

docker compose up -d --build
echo "Phoenix is at https://${name:-$ip}"
