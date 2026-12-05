#!/usr/bin/env bash
# Entry point for cron/systemd/launchd. Uses the repo's .venv and logs to logs/.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p logs
# cron and launchd start with a minimal PATH; make sure Calibre's ebook-convert is found.
export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin:/Applications/calibre.app/Contents/MacOS:/opt/calibre"
exec .venv/bin/python -m bhushir_daily --config config.yaml "$@" >> "logs/$(date +%Y-%m).log" 2>&1
