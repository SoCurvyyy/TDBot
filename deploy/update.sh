#!/usr/bin/env bash
# Update to the latest main: git pull, pip install, restart.
# Usage: cd ~/TDBot && sudo bash deploy/update.sh
set -euo pipefail
source "$(dirname "$0")/common.sh"
need_root

# Pull as the folder's owner so root never owns files in the checkout.
OWNER=$(stat -c %U "$REPO_DIR")
echo "== git pull ($OWNER)"
sudo -u "$OWNER" git -C "$REPO_DIR" pull --ff-only

if ! cmp -s "$REPO_DIR/deploy/autd-bot.service" "/etc/systemd/system/$SERVICE.service"; then
    install -m 644 "$REPO_DIR/deploy/autd-bot.service" "/etc/systemd/system/$SERVICE.service"
    systemctl daemon-reload
    echo "Service file updated"
fi

echo "== pip install"
install_app

if ! env_configured; then
    echo "Code updated. Not restarting: $ENV_FILE still needs DISCORD_TOKEN and ROBLOX_API_KEY."
    exit 0
fi
echo "== restart"
systemctl restart "$SERVICE"
sleep 3
systemctl --no-pager --lines=0 status "$SERVICE" | head -n 3
echo "Logs: journalctl -u $SERVICE -n 100 -f"
