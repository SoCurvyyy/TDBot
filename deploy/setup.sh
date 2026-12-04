#!/usr/bin/env bash
# First install on Ubuntu: system user, Python 3.11+ venv, /etc/autd-bot/.env, systemd service.
# Usage: cd ~/TDBot && sudo bash deploy/setup.sh      (safe to run again)
set -euo pipefail
source "$(dirname "$0")/common.sh"
need_root

echo "== Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git ca-certificates software-properties-common >/dev/null

# A stable (non-pre-release) Python 3.11+ with venv. Ubuntu 22.04's "python3.11" is 3.11.0rc1,
# so it is skipped and Python 3.12 comes from the deadsnakes PPA instead.
good_python() {
    command -v "$1" >/dev/null && "$1" -c 'import sys, venv, ensurepip
sys.exit(not (sys.version_info >= (3, 11) and sys.version_info.releaselevel == "final"))' 2>/dev/null
}
PY=""
for v in python3.13 python3.12 python3.11 python3; do
    if good_python "$v"; then PY=$(command -v "$v"); break; fi
done
if [ -z "$PY" ]; then
    echo "No stable Python 3.11+ found; installing python3.12 from the deadsnakes PPA"
    add-apt-repository -y ppa:deadsnakes/ppa >/dev/null
    apt-get update -qq
    apt-get install -y -qq python3.12 python3.12-venv >/dev/null
    PY=$(command -v python3.12)
    good_python "$PY" || { echo "Python 3.12 install failed" >&2; exit 1; }
fi
echo "Using $($PY --version)"

echo "== User and folders"
if ! id autd-bot >/dev/null 2>&1; then
    useradd --system --home-dir "$STATE_DIR" --no-create-home --shell /usr/sbin/nologin autd-bot
fi
install -d -o autd-bot -g autd-bot -m 700 "$STATE_DIR"
install -d -o root -g autd-bot -m 750 /opt/autd-bot
install -d -o autd-bot -g autd-bot -m 700 "$ENV_DIR"

echo "== Settings file"
if [ ! -f "$ENV_FILE" ]; then
    cp "$REPO_DIR/.env.example" "$ENV_FILE"
    echo "Created $ENV_FILE from .env.example"
else
    echo "$ENV_FILE already exists; left unchanged"
fi
chown autd-bot:autd-bot "$ENV_FILE"
chmod 600 "$ENV_FILE"

echo "== Virtualenv"
if [ ! -x "$VENV/bin/python" ] || ! "$VENV/bin/python" -c 'import sys; sys.exit(not (sys.version_info >= (3, 11) and sys.version_info.releaselevel == "final"))'; then
    rm -rf "$VENV"
    "$PY" -m venv "$VENV"
fi
"$VENV/bin/pip" install --quiet --disable-pip-version-check --upgrade pip
install_app

echo "== Service"
install -m 644 "$REPO_DIR/deploy/autd-bot.service" "/etc/systemd/system/$SERVICE.service"
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1

if env_configured; then
    systemctl restart "$SERVICE"
    echo "Service $SERVICE enabled and (re)started."
else
    systemctl stop "$SERVICE" 2>/dev/null || true
    echo
    echo "Service $SERVICE is installed and enabled, but not started: $ENV_FILE has no values yet."
    echo "Next: sudo nano $ENV_FILE   (fill in every value), then: sudo systemctl restart $SERVICE"
fi
