#!/usr/bin/env bash
# Weekly update of football.db (macOS / Linux). Used by cron; also fine to run by hand.
# Expects football.db in the same folder as this script (edit DB below if it lives elsewhere).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DB="$HERE/football.db"
PYTHON="${PYTHON:-python3}"          # or the full path to a virtualenv's python
# export FOOTBALL_DATA_ORG_KEY="your-free-key"   # optional: full Champions League
cd "$HERE"
"$PYTHON" "$HERE/update_db.py" --db "$DB"
