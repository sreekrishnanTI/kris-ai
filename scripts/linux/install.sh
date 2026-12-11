#!/usr/bin/env bash
# First-time setup for KRIS AI on Linux (Ubuntu 24.04 / Debian). Run as your normal user (no sudo).
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$APP_DIR"

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is not installed. Install Python 3.11+ first." >&2
    exit 1
fi

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
    PY_VER="$(python3 -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
    echo "Error: Python 3.11 or newer is required (found $PY_VER)." >&2
    exit 1
fi

if [ ! -d "venv" ]; then
    echo "Creating virtual environment in $APP_DIR/venv ..."
    python3 -m venv venv
fi

echo "Installing Python dependencies..."
"$APP_DIR/venv/bin/python" -m pip install --upgrade pip
"$APP_DIR/venv/bin/pip" install -r requirements.txt

if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "Created .env from .env.example (edit .env before starting KRIS)."
else
    echo ".env already exists; leaving it untouched."
fi

cat <<'EOF'

KRIS AI setup complete.

Next steps:
  1. Edit .env (set AI_PROVIDER=ollama, AI_MODEL=..., KRIS_HEADLESS=true, and KRIS_DATA_DIR if needed).
  2. Install Ollama and pull your model (e.g. ollama pull qwen3.5:4b-q4_K_M).
  3. If enabling Tailscale remote access (KRIS_ALLOWED_HOSTS), set a login password:
       ./scripts/linux/set_password.sh
  4. Start manually:
       ./scripts/linux/start.sh
     Or install scripts/linux/kris.service as a systemd service (see comments inside that file).
EOF
