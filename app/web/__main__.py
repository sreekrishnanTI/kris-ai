"""Run KRIS AI as a local web app:  python -m app.web [--port 9123] [--no-browser]

Designed to also run windowless via pythonw.exe (for start-at-login): it never
writes to stdout, and a second launch just opens the browser on the running copy.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_PORT = 9123


def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1.5) as resp:
            return json.loads(resp.read()).get("app") == "kris"
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="KRIS AI local web interface")
    parser.add_argument("--port", type=int, default=int(os.getenv("KRIS_WEB_PORT", DEFAULT_PORT)))
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser on start")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}/"

    if _already_running(args.port):
        if not args.no_browser:
            webbrowser.open(url)
        return

    from app.main import create_agent
    from app.personal import ReminderNotifier, show_desktop_popup
    from app.web.server import KrisWebApp, create_server

    agent = create_agent()
    app = KrisWebApp(agent=agent, store=agent.personal_store, uploads_dir=agent.uploads_dir)

    def on_due(reminder) -> None:
        app.push_notification(reminder)
        show_desktop_popup("KRIS reminder", reminder.text)

    notifier = ReminderNotifier(agent.personal_store, on_due=on_due)
    server = create_server(app, args.port)
    notifier.start()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        notifier.stop()
        server.server_close()
        agent.close()


if __name__ == "__main__":
    main()
