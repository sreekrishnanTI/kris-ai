#!/usr/bin/env bash
# Set or update the password required for remote / phone web access.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$APP_DIR"

exec "$APP_DIR/venv/bin/python" -m app.web.phone set-password
