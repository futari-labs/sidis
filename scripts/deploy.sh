#!/usr/bin/env bash
# Run by hand on the Mac mini: pull, sync, migrate, then (re)start the bot under launchd.
# Alembic and setup-checkpointer read DATABASE_URL (the owner) from .env through the app's own
# settings. Set SIDIS_LAUNCHD_LABEL to deploy a different label.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
source "$root/scripts/check_location.sh" "$root"

label="${SIDIS_LAUNCHD_LABEL:-dev.sidis}"
launchd_dir="${SIDIS_LAUNCHD_DIR:-$HOME/Library/LaunchAgents}"
domain="gui/$(id -u)"

log_dir="$root/logs"
(umask 077; mkdir -p "$log_dir")
chmod 700 "$log_dir"
(umask 077; touch "$log_dir/$label.log")
chmod 600 "$log_dir/$label.log"

git pull --ff-only
uv sync --locked
uv run alembic upgrade head
uv run sidis setup-checkpointer

if launchctl print "$domain/$label" >/dev/null 2>&1; then
    launchctl kickstart -k "$domain/$label"
else
    launchctl bootstrap "$domain" "$launchd_dir/$label.plist"
fi
echo "deployed $label"
