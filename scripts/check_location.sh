#!/usr/bin/env bash
# Sourced by setup.sh and deploy.sh with the repo root as $1. Exits 1 when the repo sits in a
# folder that macOS privacy protection hides from launchd jobs.
here="$(cd "$1" && pwd -P)"
home="$(cd "$HOME" && pwd -P)"
case "$here" in
    "$home"/Documents | "$home"/Documents/* | "$home"/Desktop | "$home"/Desktop/* \
        | "$home"/Downloads | "$home"/Downloads/* \
        | "$home"/Library/Mobile\ Documents/* | "$home"/Library/CloudStorage/* \
        | "$home"/Library/Containers/* | "$home"/Library/Group\ Containers/* \
        | /Volumes/*)
        echo "refusing: $here is a macOS privacy-protected or synced folder; launchd cannot run the bot from here and it would hang with an empty log. Check the repo out at ~/sidis (see docs/ops.md)." >&2
        exit 1
        ;;
esac
