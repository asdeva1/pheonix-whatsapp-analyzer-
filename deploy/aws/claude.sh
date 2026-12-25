#!/bin/bash
# Turns on Claude. The key is typed here, hidden, and kept only on this server.
set -euo pipefail
cd "$(dirname "$0")/.."
read -rsp "Paste your Anthropic API key and press Enter: " key
echo
[ -n "$key" ] || { echo "No key entered. Nothing changed."; exit 1; }
sed -i '/^ANTHROPIC_API_KEY=/d' .env
printf 'ANTHROPIC_API_KEY=%s\n' "$key" >> .env
grep -q '^COMPOSE_FILE=.*claude\.yml' .env || sed -i 's/^COMPOSE_FILE=.*/&:claude.yml/' .env
docker compose up -d
echo "Claude is on. Record consent for it on each case."
