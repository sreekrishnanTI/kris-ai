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


def should_open_browser(no_browser_flag: bool = False) -> bool:
    """True only when a desktop session is available and headless mode is off."""
    if no_browser_flag:
        return False
    if os.getenv("KRIS_HEADLESS", "false").strip().lower() in {"true", "1", "yes"}:
        return False
    if sys.platform not in {"win32", "darwin"} and not (
        os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")
    ):
        return False
    return True


RESTART_EXIT_CODE = 75  # under systemd (Restart=on-failure) a non-zero exit makes the service start again


def relaunch(port: int) -> None:
    """Start a fresh KRIS process after this one has closed its ports (the "Restart" button)."""
    if os.getenv("INVOCATION_ID"):  # running as a systemd service: let systemd start us again
        sys.exit(RESTART_EXIT_CODE)
    import subprocess

    command = [sys.executable, "-m", "app.web", "--no-browser", "--port", str(port)]
    options: dict = {"cwd": str(PROJECT_ROOT), "close_fds": True}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    subprocess.Popen(command, **options)


def main() -> None:
    parser = argparse.ArgumentParser(description="KRIS AI local web interface")
    parser.add_argument("--port", type=int, default=int(os.getenv("KRIS_WEB_PORT", DEFAULT_PORT)))
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser on start")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}/"

    if _already_running(args.port):
        if should_open_browser(args.no_browser):
            webbrowser.open(url)
        return

    from app.core.config import resolve_data_dir
    from app.main import create_agent
    from app.personal import (ReminderNotifier, briefing_time_from_env, build_briefing,
                              show_desktop_popup, show_reminder_popup)
    from app.web.server import KrisWebApp, create_server

    agent = create_agent()
    from app.personal.malayalam_tts import MalayalamVoice
    from app.personal.speech import SpeechRecognizer
    from app.personal.tts import VoiceSynth

    data_dir = getattr(agent, "data_dir", None) or (
        agent.uploads_dir.parent if agent.uploads_dir else resolve_data_dir()
    )
    tts = VoiceSynth.from_env(data_dir)
    malayalam_tts = getattr(tts, "malayalam", None) or MalayalamVoice.from_env(data_dir)
    app = KrisWebApp(agent=agent, store=agent.personal_store, uploads_dir=agent.uploads_dir,
                     speech=SpeechRecognizer.from_env(data_dir), tts=tts, malayalam_tts=malayalam_tts)

    def on_due(reminder) -> None:
        app.push_notification(reminder)
        show_reminder_popup(agent.personal_store, reminder)

    def on_briefing() -> None:
        text = build_briefing(agent.personal_store, digest_service=getattr(agent, "digest", None))
        app.push_briefing(text)
        show_desktop_popup("KRIS - your day", text)

    from app.web.phone import PhoneAccess, PhoneAuth

    phone = PhoneAccess(app, PhoneAuth(data_dir / "phone.json"), data_dir / "tls",
                        int(os.getenv("KRIS_PHONE_PORT", "9124")))
    app.phone_access = phone
    if phone.auth.enabled:  # it was switched on before Kris last stopped
        try:
            phone.start()
        except OSError:
            pass  # e.g. port in use; /phone shows the state and can retry

    notifier = ReminderNotifier(agent.personal_store, on_due=on_due, on_briefing=on_briefing,
                                briefing_time=briefing_time_from_env())
    server = create_server(app, args.port)
    power = {"action": None}

    def on_power(action: str) -> None:
        """Restart / Turn off from the web page: finish the reply, then stop serving."""
        import threading

        power["action"] = action
        threading.Timer(0.5, server.shutdown).start()

    app.on_power = on_power
    notifier.start()
    if should_open_browser(args.no_browser):
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        notifier.stop()
        phone.stop()
        server.server_close()
        agent.close()
    if power["action"] == "restart":
        relaunch(args.port)


if __name__ == "__main__":
    main()
