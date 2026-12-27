#!/bin/bash
# Installs a new version from GitHub when there is one and nobody is working. Run by a timer: see install-auto.sh.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$here/../.."
backups=${PHOENIX_BACKUPS:-/root/phoenix-backups}
# The timer runs as root and the folder belongs to the user who installed it; git refuses that unless told.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$(cd "$repo" && pwd)"
marker="$repo/.git/phoenix-installed"   # written only after a build succeeds, so a failed one is tried again

git -C "$repo" fetch -q origin main
latest=$(git -C "$repo" rev-parse origin/main)
[ -f "$marker" ] || git -C "$repo" rev-parse HEAD > "$marker"
[ "$latest" != "$(cat "$marker")" ] || exit 0

cd "$repo/deploy"
if ! docker compose exec -T phoenix python -m app.idle; then
    echo "A new version is waiting. It will be installed when nobody is working."
    exit 0
fi

mkdir -p "$backups"
chmod 700 "$backups"
docker compose cp phoenix:/data "$backups/$(date +%Y%m%d-%H%M%S)"
find "$backups" -mindepth 1 -maxdepth 1 -name '20*' | sort | head -n -3 | xargs -r rm -rf   # keeps the newest three

bash "$here/update.sh"
echo "$latest" > "$marker"
echo "Installed $latest"
