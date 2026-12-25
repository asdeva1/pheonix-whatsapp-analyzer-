#!/bin/bash
# Gets the latest version and restarts. Data is kept.
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
bash aws/install.sh
