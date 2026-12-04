#!/usr/bin/env bash
# Usage: render_plist.sh LABEL OUT [KEY=VALUE ...]
# Renders ops/launchd/dev.sidis.plist.template to OUT. Each KEY=VALUE becomes an
# EnvironmentVariables entry. Secrets stay in .env, which the bot reads from its working directory.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
label="${1:?label}"
out="${2:?output path}"
shift 2

sed -e "s|@LABEL@|${label}|g" -e "s|@REPO@|${root}|g" \
    "$root/ops/launchd/dev.sidis.plist.template" >"$out"
for pair in "$@"; do
    plutil -insert "EnvironmentVariables.${pair%%=*}" -string "${pair#*=}" "$out"
done
plutil -lint "$out" >/dev/null
