#!/usr/bin/env bash
# Run by hand on the Mac mini: pull, sync, migrate, then (re)start the bot under launchd.
# Alembic reads DATABASE_URL from .env through the app's own settings. Set SIDIS_LAUNCHD_LABEL
# to deploy a different label.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

label="${SIDIS_LAUNCHD_LABEL:-dev.sidis}"
launchd_dir="${SIDIS_LAUNCHD_DIR:-$HOME/Library/LaunchAgents}"
domain="gui/$(id -u)"

git pull --ff-only
uv sync --locked
uv run alembic upgrade head

if launchctl print "$domain/$label" >/dev/null 2>&1; then
    launchctl kickstart -k "$domain/$label"
else
    launchctl bootstrap "$domain" "$launchd_dir/$label.plist"
fi
echo "deployed $label"
