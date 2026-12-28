#!/usr/bin/env bash
# Sets up or updates mixgrab on a fresh Debian or Ubuntu server. Run as root; safe to run again.
#   curl -fsSL https://raw.githubusercontent.com/avtii/mixgrab/main/deploy/kargi/install.sh | bash
# A timer re-runs it every 10 minutes, and it restarts mixgrab only when main has changed.
set -euo pipefail

REPO=${MIXGRAB_REPO:-https://github.com/avtii/mixgrab.git}
BASE=/opt/mixgrab
SRC=$BASE/src

# In a function, so bash has read all of it before the update below replaces this file.
main() {
exec 9>/run/mixgrab-install.lock
flock -n 9 || { echo "Another install is running."; exit 0; }

if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1 || ! command -v git >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -y -q ca-certificates curl git openssl
  curl -fsSL https://get.docker.com | sh
fi

mkdir -p "$BASE/data" "$BASE/browser/.config/chromium"
chown 1000:1000 "$BASE/data" "$BASE/browser" "$BASE/browser/.config" "$BASE/browser/.config/chromium"

# The login. A password you put here yourself is kept; otherwise a random one is made.
if [ ! -s "$BASE/.env" ]; then
  (umask 077; printf "MIXGRAB_USER='owner'\nMIXGRAB_PASSWORD='%s'\n" "$(openssl rand -hex 16)" > "$BASE/.env")
  echo "Made a login. Read it with: cat $BASE/.env"
fi

[ -d "$SRC/.git" ] || git clone -q --branch main "$REPO" "$SRC"
git -C "$SRC" fetch -q origin main
new=$(git -C "$SRC" rev-parse origin/main)
if [ "$new" != "$(cat "$BASE/deployed" 2>/dev/null || true)" ]; then
  git -C "$SRC" reset -q --hard "$new"
  cd "$SRC/deploy/kargi"
  docker compose pull -q --ignore-buildable
  docker compose build -q --pull
  docker compose up -d --remove-orphans
  docker compose restart caddy            # the Caddyfile is mounted, so a changed one needs a restart
  ok=
  for _ in $(seq 30); do
    if docker exec mixgrab python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8080/healthz').read().decode())" 2>/dev/null; then ok=1; break; fi
    sleep 2
  done
  [ -n "$ok" ] || { docker compose ps; docker compose logs --tail 40 mixgrab; echo "mixgrab didn't start."; exit 1; }
  echo "$new" > "$BASE/deployed"
  docker image prune -f >/dev/null
  echo "mixgrab is running ($new)."
fi

if [ ! -f /etc/systemd/system/mixgrab-update.timer ]; then
  cat > /etc/systemd/system/mixgrab-update.service <<UNIT
[Unit]
Description=Update mixgrab from main
After=docker.service network-online.target
Wants=network-online.target
[Service]
Type=oneshot
ExecStart=/bin/bash $SRC/deploy/kargi/install.sh
UNIT
  cat > /etc/systemd/system/mixgrab-update.timer <<UNIT
[Unit]
Description=Check for mixgrab updates every 10 minutes
[Timer]
OnBootSec=2min
OnUnitInactiveSec=10min
[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now mixgrab-update.timer
fi
}

main "$@"; exit
