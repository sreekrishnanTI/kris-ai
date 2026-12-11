#!/usr/bin/env bash
# Start KRIS AI web interface in the background (headless).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$APP_DIR"

DATA_DIR="${KRIS_DATA_DIR:-$APP_DIR/data}"
PID_FILE="$DATA_DIR/kris.pid"
LOG_DIR="$DATA_DIR/logs"
mkdir -p "$LOG_DIR"

if [ -f "$PID_FILE" ]; then
    OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
        echo "KRIS is already running (PID $OLD_PID)."
        exit 0
    fi
    rm -f "$PID_FILE"
fi

export KRIS_HEADLESS=true
nohup "$APP_DIR/venv/bin/python" -m app.web --no-browser >> "$LOG_DIR/kris_stdout.log" 2>&1 &
NEW_PID=$!
echo "$NEW_PID" > "$PID_FILE"
echo "KRIS started in background (PID $NEW_PID). Logs: $LOG_DIR/kris.log"
