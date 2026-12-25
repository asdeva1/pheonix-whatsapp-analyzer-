#!/bin/bash
# sudo bash add-user.sh NAME   (you type the password; the first user is the admin)
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose exec phoenix python -m app.cli create-user "${1:?give a user name}"
