# Shared by setup.sh and update.sh. Source it; do not run it.
APP_DIR=/opt/autd-bot/app
VENV=/opt/autd-bot/.venv
ENV_DIR=/etc/autd-bot
ENV_FILE=$ENV_DIR/.env
STATE_DIR=/var/lib/autd-bot
SERVICE=autd-bot
REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

need_root() {
    if [ "$(id -u)" -ne 0 ]; then
        echo "Run with sudo: sudo bash $0" >&2
        exit 1
    fi
}

# Copy the bot code out of the git checkout (home folders are not readable by autd-bot).
install_app() {
    mkdir -p "$APP_DIR"
    rm -rf "$APP_DIR/bot"
    cp -a "$REPO_DIR/bot" "$APP_DIR/bot"
    cp "$REPO_DIR/requirements.txt" "$APP_DIR/requirements.txt"
    find "$APP_DIR" -name '__pycache__' -prune -exec rm -rf {} +
    chown -R root:autd-bot "$APP_DIR"
    chmod -R u=rwX,g=rX,o= "$APP_DIR"
    "$VENV/bin/pip" install --quiet --disable-pip-version-check -r "$APP_DIR/requirements.txt"
}

# True when the .env has a Discord token and a Roblox key (the values are never printed).
env_configured() {
    grep -Eq '^DISCORD_TOKEN=.+' "$ENV_FILE" 2>/dev/null && grep -Eq '^ROBLOX_API_KEY=.+' "$ENV_FILE" 2>/dev/null
}
