#!/bin/bash
# Paste all of this into "User data" when launching an Ubuntu 24.04 EC2 instance. It holds no secrets.
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y docker.io docker-compose-v2 git curl openssl
systemctl enable --now docker
git clone https://github.com/asdeva1/pheonix-whatsapp-analyzer-.git /opt/phoenix
bash /opt/phoenix/deploy/aws/install.sh
