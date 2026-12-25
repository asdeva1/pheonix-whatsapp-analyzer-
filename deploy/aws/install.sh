#!/bin/bash
# Writes the server settings and starts Phoenix. Safe to run again, for example after the IP address changes.
set -euo pipefail
cd "$(dirname "$0")/.."

token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
ip=$(curl -sf -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4)

if [ ! -f .env ]; then
    umask 077
    printf 'CONNECTOR_TOKEN=%s\nPHOENIX_TIMEZONE=Asia/Kolkata\nBIND_ADDRESS=0.0.0.0\nCOMPOSE_FILE=docker-compose.yml:aws.yml\n' \
        "$(openssl rand -hex 32)" > .env
fi
sed -i '/^PHOENIX_HOST=/d' .env
echo "PHOENIX_HOST=$ip" >> .env

docker compose up -d --build
echo "Phoenix is at https://$ip"
