#!/bin/bash
# Rebuild the dashboard and open it. Used by the 6:55am schedule and by hand.
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
mkdir -p logs
LOG="logs/$(date +%Y-%m-%d).log"
echo "=== Run started $(date) ===" >> "$LOG"
.venv/bin/python -W ignore build_dashboard.py "$@" >> "$LOG" 2>&1
STATUS=$?
echo "=== Finished with code $STATUS at $(date) ===" >> "$LOG"
# keep the last 30 days of logs
find logs -name "*.log" -mtime +30 -delete
.venv/bin/python -c "import build_dashboard as b; b.open_dashboard(b.ROOT / 'dashboard.html')"
exit $STATUS
