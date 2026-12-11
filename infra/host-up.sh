#!/bin/sh
# ============================================================================
# infra/host-up.sh — runs ON THE HOST, as root. deploy.sh sends it there over
# SSH, after lines that set EMAIL_REPO and EMAIL_REF and a block that writes
# /etc/email/server.env.
#
# It puts the repository at that ref in /opt/email, gives it server.env as its
# .env, and starts (or restarts) the server with the internet door open. It is
# the same on every cloud: it needs an Ubuntu host that ran cloud-init.yml.
# ============================================================================
set -eu
export HOME=/root

: "${EMAIL_REPO:?host-up: EMAIL_REPO is not set}"
: "${EMAIL_REF:?host-up: EMAIL_REF is not set}"
[ -s /etc/email/server.env ] || {
  echo "host-up: /etc/email/server.env is missing" >&2
  exit 1
}

# First boot may still be installing Docker. A warning from cloud-init is not
# a reason to stop, so its exit code is ignored and Docker is checked instead.
echo "host-up: waiting for first boot to finish"
cloud-init status --wait >/dev/null 2>&1 || true
command -v docker >/dev/null 2>&1 || {
  echo "host-up: Docker is not installed; read /var/log/cloud-init-output.log on the host" >&2
  exit 1
}

dir=/opt/email
if [ ! -d "$dir/.git" ]; then
  git init -q "$dir"
  git -C "$dir" remote add origin "$EMAIL_REPO"
else
  git -C "$dir" remote set-url origin "$EMAIL_REPO"
fi
git -C "$dir" fetch -q --depth 1 origin "$EMAIL_REF"
git -C "$dir" checkout -q --detach FETCH_HEAD
install -m 0644 /etc/email/server.env "$dir/.env"
echo "host-up: building and starting commit $(git -C "$dir" rev-parse --short HEAD) of $EMAIL_REF"

cd "$dir"
docker compose -f docker-compose.yml -f docker-compose.inbound.yml up -d --build --wait --wait-timeout 300 >/tmp/host-up.log 2>&1 || {
  tail -n 40 /tmp/host-up.log >&2
  echo "host-up: the server did not start" >&2
  exit 1
}

echo "host-up: health $(curl -fsS -m 10 http://127.0.0.1:8025/healthz)"
echo "host-up: the server is running"
