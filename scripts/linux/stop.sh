#!/usr/bin/env bash
# Stop a background KRIS AI web process started with start.sh.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR="${KRIS_DATA_DIR:-$APP_DIR/data}"
PID_FILE="$DATA_DIR/kris.pid"

if [ -f "$PID_FILE" ]; then
    PID="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
        kill "$PID"
        for _ in 1 2 3 4 5; do
            if ! kill -0 "$PID" 2>/dev/null; then
                break
            fi
            sleep 1
        done
        if kill -0 "$PID" 2>/dev/null; then
            kill -9 "$PID" || true
        fi
        echo "KRIS stopped (PID $PID)."
    else
        echo "KRIS PID file existed, but process is not running."
    fi
    rm -f "$PID_FILE"
    exit 0
fi

if pkill -f "$APP_DIR/venv/bin/python -m app.web" 2>/dev/null; then
    echo "KRIS stopped."
else
    echo "KRIS is not running."
fi
