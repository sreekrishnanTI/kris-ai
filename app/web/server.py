"""Local web interface for KRIS AI.

Serves a single chat page plus a small JSON API on 127.0.0.1 only.

Security model (the page is reachable by any program on this PC, and any
website open in the user's browser can try to send requests to it):
- Binds to the loopback interface only; nothing is reachable from the network.
- Host header must be this server's own loopback address (blocks DNS rebinding).
- Every /api call needs a random per-run token. The token is only embedded in
  the page HTML, which other websites cannot read (same-origin policy).
- POST bodies must be JSON and are size-limited; a mismatched Origin is refused.
- Strict Content-Security-Policy, no framing, no caching of responses.
"""

from __future__ import annotations

import datetime as dt
import hmac
import json
import os
import re
import secrets
import socket
import ssl
import sys
import threading
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, unquote, urlsplit

from app.core.logging import get_logger
from app.providers.base import MessageRole
from app.web.uploads import MAX_UPLOAD_BYTES, UploadError, resolve_attachment, save_upload

logger = get_logger("web")

MAX_BODY_BYTES = 8 * 1024 * 1024  # chat requests; long messages are saved as a text file (see LONG_MESSAGE_CHARS)
# Messages longer than this are saved as a .txt attachment that Kris reads part by part, so the
# text box has no practical limit and MAX_INPUT_LENGTH / the model's context are never exceeded.
LONG_MESSAGE_CHARS = 1500
LONG_MESSAGE_PROMPT = ("I sent you a long message ({chars} characters); it is saved as the attached text file. "
                       "Read all of it (every part) and reply to what it asks.")
PAGE_PATH = Path(__file__).with_name("page.html")
TOKEN_PLACEHOLDER = "__KRIS_TOKEN__"
PHONE_PLACEHOLDER = "__KRIS_PHONE__"
LOGIN_PATH = Path(__file__).with_name("login.html")
SESSION_COOKIE = "kris_session"
# Appended to the user's message so the model knows which uploaded file to read
ATTACHMENT_HINT = "\n\n[Attached file: {path} - read it with read_document]"
_ATTACHMENT_HINT_RE = re.compile(r"\n\n\[Attached file: (.+?) - read it with read_document\]$")
HISTORY_TURNS = 25  # earlier turns shown in the chat window when it opens
NEW_CHAT_KEY = "new_chat_at"  # personal-store meta: time of the last "New chat" (UTC ISO)


STOPPED_RESULT = {"ok": False, "stopped": True, "error": "Stopped. Nothing from this message was kept."}


class _StopRequested(Exception):
    """The user pressed Stop during a chat turn."""

    stops_stream = True  # lets the Ollama provider close a reply that is being streamed


class _StopCheckProvider:
    """Wraps the AI provider for one turn: every new model request first checks the Stop button.

    All other attributes (model, on_token, chat_provider ...) pass straight through to the real provider.
    """

    def __init__(self, inner: Any, event: threading.Event, error: type[Exception]) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_event", event)
        object.__setattr__(self, "_error", error)

    def generate_response(self, *args: Any, **kwargs: Any) -> Any:
        if self._event.is_set():
            raise self._error()
        if getattr(self._inner, "supports_stop_check", False):
            def _stop_check() -> None:
                if self._event.is_set():
                    raise self._error()
            kwargs = {**kwargs, "stop_check": _stop_check}
        return self._inner.generate_response(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name in {"_inner", "_event", "_error"}:
            raise AttributeError(name)  # never forward special or own names (copy/pickle probe these)
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __copy__(self) -> "_StopCheckProvider":
        """A copy wraps a copy of the provider, so changes to the copy never touch the real provider."""
        import copy

        return _StopCheckProvider(copy.copy(self._inner), self._event, self._error)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)


class _TurnStop:
    """Marks one turn as running so the Stop button can reach it (used inside the agent lock)."""

    def __init__(self, app: "KrisWebApp") -> None:
        self.app = app
        self.event = app._stop_event

    def __enter__(self) -> "_TurnStop":
        self.event.clear()
        self.app._turn_running = True
        return self

    def __exit__(self, *exc: Any) -> None:
        self.app._turn_running = False
        self.event.clear()

    def wrap_tokens(self, on_token: Optional[Callable[[str], None]]) -> Optional[Callable[[str], None]]:
        if on_token is None:
            return None

        def checked(piece: str) -> None:
            if self.event.is_set():
                raise _StopRequested()
            on_token(piece)

        return checked


def _app_files() -> dict[str, Callable[[], tuple[bytes, str]]]:
    from app.web import icons

    return {
        "/manifest.webmanifest": lambda: (icons.manifest(), "application/manifest+json"),
        "/icon.svg": lambda: (icons.ICON_SVG.encode("utf-8"), "image/svg+xml"),
        "/icon-192.png": lambda: (icons.png_icon(192), "image/png"),
        "/icon-512.png": lambda: (icons.png_icon(512), "image/png"),
    }


_APP_FILES = _app_files()

SOON_MINUTES = 60


def urgency(due_iso: Optional[str], now: Optional[dt.datetime] = None) -> str:
    """Colour meaning on the page: "overdue" (red), "soon" (amber, within an hour), "later" (neutral)."""
    try:
        due = dt.datetime.fromisoformat(str(due_iso))
    except (TypeError, ValueError):
        return "later"
    now = now or dt.datetime.now()
    if due.tzinfo is not None:
        due = due.astimezone().replace(tzinfo=None)
    if due < now:
        return "overdue"
    return "soon" if due - now <= dt.timedelta(minutes=SOON_MINUTES) else "later"


def _local_day(iso: str) -> str:
    """'Today', 'Yesterday' or e.g. 'Thu 19 Nov' for a saved timestamp."""
    try:
        when = dt.datetime.fromisoformat(iso)
    except ValueError:
        return ""
    day = (when.astimezone() if when.tzinfo else when).date()
    today = dt.date.today()
    if day == today:
        return "Today"
    if day == today - dt.timedelta(days=1):
        return "Yesterday"
    return day.strftime("%a %d %b %Y")

_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; media-src blob:; manifest-src 'self'; base-uri 'none'; "
        "form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

_ROUTE_TODO_DONE = re.compile(r"^/api/todos/(\d{1,9})/done$")
_ROUTE_REMINDER_CANCEL = re.compile(r"^/api/reminders/(\d{1,9})/cancel$")
_ROUTE_REMINDER_SNOOZE = re.compile(r"^/api/reminders/(\d{1,9})/snooze$")
_ROUTE_LIVE_SESSION = re.compile(r"^/api/live/sessions/(\d{1,9})$")
_ROUTE_LIVE_DELETE = re.compile(r"^/api/live/sessions/(\d{1,9})/delete$")
_ROUTE_LIVE_RENAME = re.compile(r"^/api/live/sessions/(\d{1,9})/rename$")


class KrisWebApp:
    """Application logic behind the HTTP layer (kept separate so it is easy to test)."""

    def __init__(self, agent: Any, store: Any, token: Optional[str] = None,
                 uploads_dir: Optional[Path] = None, speech: Any = None, tts: Any = None,
                 malayalam_tts: Any = None) -> None:
        self.agent = agent
        self.store = store
        self.uploads_dir = uploads_dir
        self.speech = speech  # SpeechRecognizer, or None when voice input is not installed
        self.tts = tts  # VoiceSynth, or None: the page then falls back to the browser's local voices
        self.malayalam_tts = malayalam_tts if malayalam_tts is not None else getattr(tts, "malayalam", None)
        self.phone_access: Any = None  # PhoneAccess when running as the web app (switch for /phone)
        # Set by app/web/__main__.py: called with "restart" or "off" after the reply has been sent
        self.on_power: Optional[Callable[[str], None]] = None
        self.token = token or secrets.token_urlsafe(32)
        self._agent_lock = threading.Lock()  # the Agent is not thread-safe; one turn at a time
        self._stop_event = threading.Event()  # set by the Stop button; checked before each model call
        self._turn_running = False
        self._notify_lock = threading.Lock()
        self._notifications: deque[dict[str, Any]] = deque(maxlen=50)
        self._notify_seq = 0

    # ---- Reminders delivered by the background notifier --------------------
    def push_notification(self, reminder: Any) -> None:
        from app.personal import format_due

        self._push({"kind": "reminder", "id": reminder.id, "text": reminder.text,
                    "due": format_due(reminder.due_at)})

    def push_briefing(self, text: str) -> None:
        self._push({"kind": "briefing", "text": text})

    def _push(self, item: dict[str, Any]) -> None:
        with self._notify_lock:
            self._notify_seq += 1
            self._notifications.append({"seq": self._notify_seq, **item})

    def notifications_after(self, seq: int) -> dict[str, Any]:
        with self._notify_lock:
            items = [n for n in self._notifications if n["seq"] > seq]
            return {"latest": self._notify_seq, "items": items}

    # ---- Chat ---------------------------------------------------------------
    def upload(self, filename: str, data: bytes) -> dict[str, Any]:
        if self.uploads_dir is None:
            return {"ok": False, "error": "Uploads are not available in this session."}
        try:
            stored = save_upload(self.uploads_dir, filename, data)
        except UploadError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "attachment": stored.name}

    def has_malayalam_tts(self) -> bool:
        return (self.malayalam_tts is not None) or (getattr(self.tts, "malayalam", None) is not None)

    def voice(self, wav_bytes: bytes) -> dict[str, Any]:
        """Turn a recording into text on this PC; the audio is not stored."""
        from app.personal.speech import SpeechError

        if self.speech is None:
            return {"ok": False, "error": "Voice input is not installed (see README, section Voice)."}
        try:
            if hasattr(self.speech, "transcribe_with_language"):
                text, lang = self.speech.transcribe_with_language(wav_bytes)
            else:
                text = self.speech.transcribe(wav_bytes)
                lang = (getattr(self.speech, "language", None) or "en").strip().lower()
        except SpeechError as exc:
            return {"ok": False, "error": str(exc)}
        if not text:
            return {"ok": False, "error": "I didn't catch that. Please try again."}
        return {"ok": True, "text": text, "language": lang or "en"}

    def speak(self, text: str, voice: str) -> Optional[bytes]:
        """WAV audio for one or two sentences (Kokoro for English, Piper ONNX for Malayalam)."""
        from app.personal.malayalam_tts import has_malayalam
        from app.personal.tts import TTSError

        if has_malayalam(text):
            ml_voice = self.malayalam_tts or getattr(self.tts, "malayalam", None)
            if ml_voice is not None:
                return ml_voice.speak(text)
            raise TTSError("No Malayalam voice installed")
        return self.tts.speak(text, voice) if self.tts is not None else None

    def chat(self, message: str, attachment: Optional[str] = None,
             on_token: Optional[Callable[[str], None]] = None) -> dict[str, Any]:
        """One chat turn. With on_token, the reply's text is also passed on piece by piece as it is written."""
        text = message.strip()
        if attachment and (text.split(maxsplit=1) or [""])[0].lower() == "/deep":
            return {"ok": False, "error": "Cloud brain (/deep) cannot access attached files. Use normal chat with the local model."}
        if not attachment and len(text) > LONG_MESSAGE_CHARS and not text.startswith("/"):
            if self.uploads_dir is None:
                return {"ok": False, "error": "Message too long. Please send it in smaller parts."}
            try:
                stored = save_upload(self.uploads_dir, "long_message.txt", text.encode("utf-8"))
            except UploadError as exc:
                return {"ok": False, "error": str(exc)}
            text, attachment = LONG_MESSAGE_PROMPT.format(chars=len(text)), stored.name
        if attachment:
            try:
                path = resolve_attachment(self.uploads_dir, attachment)
            except UploadError as exc:
                return {"ok": False, "error": str(exc)}
            text = (text or "Please read this file and summarise it.") + ATTACHMENT_HINT.format(path=path.name)
        if not text:
            return {"ok": False, "error": "Message is empty."}

        if text.split(maxsplit=1)[0].lower() == "/phone":
            reply = (self.phone_access.command(text[len("/phone"):]) if self.phone_access is not None
                     else "Phone access is only available in the Kris web app.")
            return {"ok": True, "reply": reply, "model": "command"}
        if text.split(maxsplit=1)[0].lower() == "/digest":
            parts = text.split(maxsplit=1)
            arg = parts[1].strip().lower() if len(parts) > 1 else ""
            if arg == "refresh":
                digest_service = getattr(self.agent, "digest", None)
                if digest_service is not None and getattr(digest_service, "config", None) and digest_service.config.enabled:
                    # If cache has something, start background preparation and return immediately
                    if digest_service.store.get_latest_digest() is not None:
                        digest_service.trigger_background_preparation()
                        return {
                            "ok": True,
                            "reply": "Refreshing in the background - type /digest in a minute",
                            "model": "command",
                        }
            result: dict[str, Any] = {"ok": True, "reply": self._run_command(text), "model": "command"}
            if arg in ("", "refresh"):
                report = self._latest_digest()
                if report is not None:
                    result["digest"] = report  # the page draws cards from this; "reply" stays as the text version
            return result
        if text.split(maxsplit=1)[0].lower() == "/research":
            return self._research(text[len("/research"):].strip(), on_token)
        if text.split(maxsplit=1)[0].lower() == "/now":
            return self._now(text[len("/now"):].strip(), on_token)
        if text.split(maxsplit=1)[0].lower() == "/practice":
            return self._practice(text[len("/practice"):].strip())
        if text.split(maxsplit=1)[0].lower() == "/deep":
            return self._deep(text[len("/deep"):].strip())
        if text.startswith("/") or text.lower() == "help":
            return {"ok": True, "reply": self._run_command(text), "model": "command"}

        with self._agent_lock, self._stoppable() as stop:
            # Set inside the lock: another device's turn must never receive this reply's words
            provider = self.agent.provider
            streams = hasattr(provider, "on_token")
            if streams:
                provider.on_token = stop.wrap_tokens(on_token)
            self.agent.provider = _StopCheckProvider(provider, stop.event, _StopRequested)
            response = None
            try:
                response = self.agent.process(text)
            except _StopRequested:
                pass  # the agent rolled the turn back; nothing from it is kept
            finally:
                self.agent.provider = provider
                if streams:
                    provider.on_token = None
            model = getattr(provider, "last_model", None) or getattr(provider, "model", "")
        if response is not None and response.success:
            return {"ok": True, "reply": response.content, "model": model}
        if response is None or stop.event.is_set():
            return STOPPED_RESULT
        return {"ok": False, "error": response.error or "Unknown error."}

    # ---- Stop button ------------------------------------------------------------
    def _stoppable(self) -> "_TurnStop":
        return _TurnStop(self)

    def stop(self) -> dict[str, Any]:
        """The Stop button: the running turn ends at its next step and keeps nothing."""
        running = self._turn_running
        if running:
            self._stop_event.set()
        return {"ok": True, "stopping": running}

    def _research(self, question: str, on_token: Optional[Callable[[str], None]]) -> dict[str, Any]:
        """/research runs the research pipeline; progress lines are streamed and the answer replaces them."""
        if not question:
            return {"ok": True, "reply": "Usage: /research <question> or /research <digest_item_number>", "model": "command"}
        target_question = question
        if question.isdigit():
            digest_service = getattr(self.agent, "digest", None)
            if digest_service is not None:
                item = digest_service.get_item(int(question))
                if item is not None:
                    clean_title = " ".join(item.title.split())[:200]
                    target_question = f"News headline from digest item {question} (from a news feed): {clean_title}"
                else:
                    return {"ok": True, "reply": f"Item {question} not found in the current digest.", "model": "command"}
        from app.research.orchestrator import ResearchStopped

        with self._agent_lock, self._stoppable() as stop:
            def progress(line: str) -> None:
                if stop.event.is_set():
                    raise ResearchStopped()  # checked before every search, page and note
                if on_token is not None:
                    on_token(f"{line}\n")

            orchestrator = getattr(self.agent, "research_orchestrator", None)
            model = getattr(orchestrator, "provider", None)
            if orchestrator is not None:
                orchestrator.provider = _StopCheckProvider(model, stop.event, ResearchStopped)
            try:
                response = self.agent.run_research(target_question, progress=progress)
            except ResearchStopped:
                return STOPPED_RESULT
            finally:
                if orchestrator is not None:
                    orchestrator.provider = model
        if response.success:
            return {"ok": True, "reply": response.content, "model": getattr(model, "model", "") or "research"}
        return {"ok": False, "error": response.error or "Unknown error."}

    def _now(self, topic: str, on_token: Optional[Callable[[str], None]]) -> dict[str, Any]:
        """/now <topic>: recent news research pipeline with streamed progress."""
        if not topic:
            return {"ok": True, "reply": "Usage: /now <topic>", "model": "command"}
        from app.research.orchestrator import ResearchStopped

        with self._agent_lock, self._stoppable() as stop:
            def progress(line: str) -> None:
                if stop.event.is_set():
                    raise ResearchStopped()
                if on_token is not None:
                    on_token(f"{line}\n")

            orchestrator = getattr(self.agent, "research_orchestrator", None)
            model = getattr(orchestrator, "provider", None)
            if orchestrator is not None:
                orchestrator.provider = _StopCheckProvider(model, stop.event, ResearchStopped)
            try:
                response = self.agent.run_now(topic, progress=progress)
            except ResearchStopped:
                return STOPPED_RESULT
            finally:
                if orchestrator is not None:
                    orchestrator.provider = model
        if response.success:
            return {"ok": True, "reply": response.content, "model": getattr(model, "model", "") or "news"}
        return {"ok": False, "error": response.error or "Unknown error."}

    def _practice(self, topic: str) -> dict[str, Any]:
        """/practice <topic>: structured real-world scenario questions fitted to the answer profile."""
        if not topic:
            return {"ok": True, "reply": "Usage: /practice <topic>", "model": "command"}
        with self._agent_lock, self._stoppable() as stop:
            provider = self.agent.provider
            self.agent.provider = _StopCheckProvider(provider, stop.event, _StopRequested)
            try:
                res = self.agent.run_practice(topic)
            except _StopRequested:
                return STOPPED_RESULT
            finally:
                self.agent.provider = provider
        if res.get("ok"):
            return {
                "ok": True,
                "reply": res["text"],
                "practice": res["questions"],
                "model": res.get("model") or "practice",
            }
        return {"ok": False, "error": res.get("error") or "Unknown error."}

    def _profile_store(self) -> Any:
        return self.store or getattr(self.agent, "personal_store", None)

    def get_profile(self) -> dict[str, Any]:
        from app.profile import load_profile

        return load_profile(self._profile_store())

    def update_profile(self, data: dict[str, Any]) -> dict[str, Any]:
        from app.profile import save_profile

        return save_profile(self._profile_store(), data)

    def _deep(self, question: str) -> dict[str, Any]:
        """/deep <question>: build sanitized preview and return confirmation card data without sending."""
        from app.cloud import CLOUD_ENABLE_INSTRUCTIONS
        from app.cloud.context import history_preview
        from app.providers.base import InvalidRequestError

        cloud = getattr(self.agent, "cloud", None)
        if cloud is None:
            reason = getattr(self.agent, "cloud_reason", None)
            msg = CLOUD_ENABLE_INSTRUCTIONS
            if reason and "KRIS_CLOUD_ENABLED=false" not in reason:
                msg = f"Cloud brain is off ({reason}).\n\n{CLOUD_ENABLE_INSTRUCTIONS}"
            return {"ok": True, "model": "command", "reply": msg}
        if not question:
            return {"ok": True, "model": "command", "reply": "Usage: /deep <question>"}

        try:
            with self._agent_lock:
                req_id, msgs, preview = cloud.prepare_deep(
                    question,
                    self.agent.memory.get_messages(),
                    profile=self.get_profile(),
                )
        except InvalidRequestError as exc:
            return {"ok": False, "error": str(exc)}

        return {
            "ok": True,
            "model": "command",
            "reply": preview.format_text(),
            "cloud_confirm": {
                "id": req_id,
                **preview.to_dict(),
                "question": question,
                "included": history_preview(msgs[1:-1]),  # the earlier chat messages that would be sent
            },
        }

    def cloud_confirm(self, req_id: str) -> dict[str, Any]:
        """Execute a confirmed /deep request once; Stop button cancels it cleanly."""
        from app.cloud import record_cloud_turn

        cloud = getattr(self.agent, "cloud", None)
        if cloud is None:
            return {"ok": False, "error": "Cloud brain is off."}

        with self._agent_lock, self._stoppable() as stop:
            checked_provider = _StopCheckProvider(cloud.provider, stop.event, _StopRequested)
            try:
                ok, content, preview, orig_q = cloud.execute_pending(
                    req_id,
                    provider=checked_provider,
                    on_token=stop.wrap_tokens(lambda _piece: None),
                )
            except _StopRequested:
                return STOPPED_RESULT

            if ok and preview is not None:
                record_cloud_turn(self.agent, orig_q, content, preview.label, preview.model)
                return {
                    "ok": True,
                    "reply": content,
                    "model": f"{preview.label} · {preview.model}",
                }
            return {"ok": False, "error": content}

    def cloud_cancel(self, req_id: str) -> dict[str, Any]:
        """Cancel a pending /deep confirmation request."""
        cloud = getattr(self.agent, "cloud", None)
        if cloud is None:
            return {"ok": False, "error": "Cloud brain is off."}
        return {"ok": True, "cancelled": cloud.pending.cancel(req_id)}

    # ---- Live mode ------------------------------------------------------------
    def live_config(self) -> dict[str, Any]:
        live = getattr(self.agent, "live", None)
        ml_ready = self.has_malayalam_tts()
        if live is not None:
            return live.config_summary(
                voice_in=self.speech is not None,
                voice_out=self.tts is not None,
                malayalam_voice=ml_ready,
            )
        from app.live import live_history_turns_from_env

        cloud = getattr(self.agent, "cloud", None)
        brains = ["local"] + (["cloud"] if cloud is not None else [])
        return {
            "brains": brains,
            "cloud_label": cloud.config.name if cloud is not None else "",
            "cloud_model": cloud.config.model if cloud is not None else "",
            "cloud_fallback_models": list(getattr(cloud.config, "fallback_models", ()) or ()) if cloud is not None else [],
            "voice_in": self.speech is not None,
            "voice_out": self.tts is not None,
            "malayalam_voice": ml_ready,
            "history_turns": live_history_turns_from_env(),
        }

    def live_start(self, brain: str, consent: bool = False) -> tuple[int, dict[str, Any]]:
        live = getattr(self.agent, "live", None)
        if live is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live mode is not available."}
        try:
            res = live.start(brain=brain, consent=consent)
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
        return HTTPStatus.OK, {"ok": True, **res}

    def live_end(self, session_id: int) -> tuple[int, dict[str, Any]]:
        from app.live import LiveSessionNotFoundError

        live = getattr(self.agent, "live", None)
        if live is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live mode is not available."}
        try:
            session = live.end(session_id)
        except LiveSessionNotFoundError as exc:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)}
        return HTTPStatus.OK, {"ok": True, "session": session.to_dict()}

    def live_sessions(self, limit: int = 25) -> tuple[int, dict[str, Any]]:
        live = getattr(self.agent, "live", None)
        if live is None:
            return HTTPStatus.OK, {"ok": True, "sessions": []}
        return HTTPStatus.OK, {"ok": True, "sessions": [s.to_dict() for s in live.list_sessions(limit=limit)]}

    def live_get_session(self, session_id: int) -> tuple[int, dict[str, Any]]:
        from app.live import LiveSessionNotFoundError

        live = getattr(self.agent, "live", None)
        if live is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live mode is not available."}
        try:
            session = live.get_session(session_id)
        except LiveSessionNotFoundError as exc:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)}
        return HTTPStatus.OK, {"ok": True, "session": session.to_dict(include_turns=True)}

    def live_delete_session(self, session_id: int) -> tuple[int, dict[str, Any]]:
        from app.live import LiveSessionNotFoundError

        live = getattr(self.agent, "live", None)
        if live is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live mode is not available."}
        try:
            live.delete(session_id)
        except LiveSessionNotFoundError as exc:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)}
        return HTTPStatus.OK, {"ok": True}

    def live_rename_session(self, session_id: int, title: str) -> tuple[int, dict[str, Any]]:
        from app.live import LiveSessionNotFoundError

        live = getattr(self.agent, "live", None)
        if live is None:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live mode is not available."}
        try:
            session = live.rename(session_id, title)
        except LiveSessionNotFoundError as exc:
            return HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)}
        except ValueError as exc:
            return HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)}
        return HTTPStatus.OK, {"ok": True, "session": session.to_dict()}

    def _run_command(self, text: str) -> str:
        """Reuse the CLI's command handling so /today, /remind, /status ... work identically."""
        from app.interfaces.cli import CLI

        output: list[str] = []
        cli = CLI(agent=self.agent, output_fn=output.append, use_color=False, personal_store=self.store)
        with self._agent_lock:
            handled = cli.handle_command(text)
        if not handled:
            return "Unknown command. Type /help for the list."
        return "\n".join(part.strip("\n") for part in output).strip()

    def history(self) -> list[dict[str, str]]:
        """Recent conversation, including earlier sessions when they are saved (tool payloads are not shown)."""
        from app.memory.conversations import parse_time, recent_turns

        persistent = getattr(self.agent, "persistent_memory", None)
        since = parse_time(self.store.get_meta(NEW_CHAT_KEY)) if self.store is not None else None
        with self._agent_lock:
            if persistent is not None:
                entries = []
                for turn in recent_turns(persistent, limit=HISTORY_TURNS):
                    created = parse_time(turn.created_at)
                    if since is not None and created is not None and created < since:
                        continue  # before the last "New chat": saved, but not shown here
                    day = _local_day(turn.created_at)
                    entries += [("user", turn.user, day), ("assistant", turn.assistant, day)]
            else:
                entries = [(m.role.value, m.content, "") for m in self.agent.memory.get_messages()
                           if m.role in (MessageRole.USER, MessageRole.ASSISTANT) and m.content]
        shown = []
        for role, content, day in entries:
            match = _ATTACHMENT_HINT_RE.search(content)
            if match:  # show the attachment as a short label, not the internal hint
                content = content[: match.start()] + f"\n[attached: {Path(match.group(1)).name}]"
            shown.append({"role": role, "content": content, "day": day})
        return shown

    # ---- Today panel ----------------------------------------------------------
    def _latest_digest(self) -> Optional[dict[str, Any]]:
        """The cached digest as plain data, or None when the digest is off or not fetched yet."""
        digest = getattr(self.agent, "digest", None)
        if digest is None or not getattr(getattr(digest, "config", None), "enabled", False):
            return None
        try:
            report = digest.store.get_latest_digest()
        except Exception as exc:  # the panel must never fail because of the digest
            logger.warning("Could not read the digest: %s", type(exc).__name__)
            return None
        return report.to_dict() if report is not None else None

    def today(self) -> dict[str, Any]:
        from app.personal import describe_repeat, format_due

        reminders = self.store.list_reminders()
        todos = self.store.list_todos()
        now = dt.datetime.now()
        headlines = []
        report = self._latest_digest()
        if report is not None:  # the first item of each section, for the Today panel
            for section in report["sections"]:
                if section["items"]:
                    item = section["items"][0]
                    headlines.append({"number": item["number"], "title": item["title"], "section": section["key"],
                                      "label": section["title"], "url": item["url"]})
        return {
            "date": dt.date.today().strftime("%A %d %B %Y"),
            "model": getattr(self.agent.provider, "model", ""),
            "voice": self.speech is not None,
            "voices": self._voice_choices(),
            "malayalam_voice": self.has_malayalam_tts(),
            "reminders": [{"id": r.id, "text": r.text, "when": format_due(r.due_at),
                           "repeat": describe_repeat(r.repeat, r.due_at),
                           "urgency": urgency(r.due_at, now)} for r in reminders],
            "todos": [{"id": t.id, "text": t.text, "due": format_due(t.due_at),
                       "urgency": urgency(t.due_at, now) if t.due_at else "none"} for t in todos],
            "headlines": headlines[:6],
            "digest_time": report["generated_label"] if report else "",
        }

    def _voice_choices(self) -> list[dict[str, str]]:
        from app.personal.tts import VOICES

        return [{"id": key, "label": label} for key, (label, _, _) in VOICES.items()] if self.tts else []

    def complete_todo(self, todo_id: int) -> dict[str, Any]:
        todo = self.store.complete_todo(todo_id)
        return {"ok": bool(todo and todo.done)}

    def cancel_reminder(self, reminder_id: int) -> dict[str, Any]:
        return {"ok": self.store.cancel_reminder(reminder_id)}

    def snooze_reminder(self, reminder_id: int) -> dict[str, Any]:
        from app.personal import format_due
        from app.personal.notifier import SNOOZE_MINUTES

        snoozed = self.store.snooze_reminder(reminder_id, SNOOZE_MINUTES)
        return {"ok": True, "when": format_due(snoozed.due_at)} if snoozed else {"ok": False}

    # ---- New chat / Restart / Turn off -----------------------------------------
    def new_chat(self) -> dict[str, Any]:
        """Start a fresh conversation: the model forgets the current context. Saved turns stay in memory
        (and can still be searched); they are just not shown in the chat window or restored after a restart."""
        with self._agent_lock:
            self.agent.memory.clear()
            stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            if self.store is not None:
                self.store.set_meta(NEW_CHAT_KEY, stamp)
        return {"ok": True}

    def power(self, action: str, local: bool) -> dict[str, Any]:
        """Restart or turn off KRIS. Turning off is only allowed from this PC itself."""
        if action not in {"restart", "off"}:
            return {"ok": False, "error": "Unknown action."}
        if action == "off" and not local:
            return {"ok": False, "error": "Turning Kris off is only possible on the PC or server itself, "
                                          "so you can't lock yourself out from another device."}
        if self.on_power is None:
            return {"ok": False, "error": "Restart and turn off work only in the Kris web app."}
        self.on_power(action)
        return {"ok": True, "action": action}

    def briefing(self) -> dict[str, Any]:
        from app.personal import build_briefing

        return {"text": build_briefing(self.store, digest_service=getattr(self.agent, "digest", None))}

    def render_page(self, phone: bool = False) -> bytes:
        page = PAGE_PATH.read_text(encoding="utf-8").replace(TOKEN_PLACEHOLDER, self.token)
        return page.replace(PHONE_PLACEHOLDER, "1" if phone else "0").encode("utf-8")


def _phone_host_ok(host_header: str, port: int) -> bool:
    """Phone entrance: Host must be a private IP or this PC's name (blocks DNS rebinding)."""
    host, sep, host_port = host_header.rpartition(":")
    if not sep or host_port != str(port):
        return False
    host = host.strip("[]").lower()
    name = socket.gethostname().lower()
    if host in {name, f"{name}.local"}:
        return True
    from app.web.phone import is_private_client

    return is_private_client(host)


def _normalize_allowed_hosts(entries: Iterable[str]) -> frozenset[str]:
    hosts: set[str] = set()
    for item in entries:
        entry = str(item or "").strip().lower()
        if not entry:
            continue
        if "://" in entry:
            entry = urlsplit(entry).netloc.lower()
        entry = entry.rstrip("/")
        if entry.endswith(":443") and not entry.startswith("["):
            entry = entry[:-4]
        host_only = entry.strip("[]")
        if host_only in {"127.0.0.1", "localhost", "::1"}:
            continue
        if entry:
            hosts.add(entry)
    return frozenset(hosts)


def parse_allowed_hosts(raw: Optional[str] = None) -> frozenset[str]:
    """Parse KRIS_ALLOWED_HOSTS comma-separated hostnames (empty by default)."""
    val = raw if raw is not None else os.getenv("KRIS_ALLOWED_HOSTS", "")
    return _normalize_allowed_hosts(val.split(","))


def _match_remote_host(host_header: str, remote_hosts: frozenset[str]) -> Optional[str]:
    """Return canonical allowed host if Host matches KRIS_ALLOWED_HOSTS (port 443 optional)."""
    cleaned = (host_header or "").strip().lower()
    if not cleaned or not remote_hosts:
        return None
    if cleaned in remote_hosts:
        return cleaned
    if cleaned.endswith(":443") and not cleaned.startswith("["):
        bare = cleaned[:-4]
        if bare in remote_hosts:
            return bare
    return None


REMOTE_PASSWORD_REQUIRED_ERROR = (
    "Remote access requires a password first. Run scripts/linux/set_password.sh on Linux "
    "or 'Set Kris phone password.bat' on Windows."
)


def make_handler(
    app: KrisWebApp,
    port: int,
    phone: Any = None,
    allowed_hosts: Optional[Iterable[str]] = None,
    remote_auth: Any = None,
) -> type[BaseHTTPRequestHandler]:
    """phone=None: loopback entrance (plus optional KRIS_ALLOWED_HOSTS behind PhoneAuth).
    With a PhoneAuth: the HTTPS phone entrance, which requires a home-network client and login."""
    from app.web.phone import SESSION_DAYS, is_private_client

    loopback_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    loopback_origins = {f"http://{h}" for h in loopback_hosts}
    remote_hosts = parse_allowed_hosts() if allowed_hosts is None else _normalize_allowed_hosts(allowed_hosts)

    def _get_remote_auth() -> Any:
        if remote_auth is not None:
            return remote_auth
        return getattr(getattr(app, "phone_access", None), "auth", None)

    class Handler(BaseHTTPRequestHandler):
        server_version = "KRIS"
        sys_version = ""
        timeout = 60 if phone is not None else None  # drop idle network connections

        def setup(self) -> None:
            if phone is not None and hasattr(self.request, "do_handshake"):
                self.request.settimeout(15)
                self.request.do_handshake()  # TLS handshake here, not in the accepting thread
            super().setup()

        def log_message(self, fmt: str, *args: Any) -> None:  # route access logs to KRIS logger
            logger.debug("web %s", fmt % args)

        # ---- helpers ----------------------------------------------------------
        def _send(self, status: int, body: bytes, content_type: str,
                  extra_headers: Optional[dict[str, str]] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in {**_SECURITY_HEADERS, **(extra_headers or {})}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _stream_chat(self, message: str, attachment: Optional[str]) -> None:
            """Reply as lines of JSON: {"delta": text} while it is written, then the full result with "done"."""
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            for key, value in _SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            self.close_connection = True  # the body ends when the connection closes
            alive = True

            def emit(item: dict[str, Any]) -> None:
                nonlocal alive
                if not alive:
                    return
                try:
                    self.wfile.write(json.dumps(item).encode("utf-8") + b"\n")
                    self.wfile.flush()
                except OSError:
                    alive = False  # the page went away; the turn still finishes and is saved

            try:
                result = app.chat(message, attachment, on_token=lambda piece: emit({"delta": piece}))
            except Exception as exc:
                logger.exception("Streaming chat failed: %s", type(exc).__name__)
                result = {"ok": False, "error": "Internal error."}
            emit({"done": True, **result})

        def _stream_live_turn(
            self,
            session_id: int,
            text: str,
            source: str,
            language: Optional[str] = None,
        ) -> None:
            """Stream a Live mode turn as NDJSON lines: delta, sentence, and done."""
            from app.live import LiveSessionEndedError, LiveSessionNotFoundError, MAX_LIVE_TEXT_CHARS

            live = getattr(app.agent, "live", None)
            if live is None:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live mode is not available."})
                return
            if not text.strip() or len(text.strip()) > MAX_LIVE_TEXT_CHARS:
                self._json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f"Message must be 1-{MAX_LIVE_TEXT_CHARS} characters."},
                )
                return
            if source not in {"voice", "text"}:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'source' must be 'voice' or 'text'."})
                return
            try:
                sess = live.get_session(session_id)
            except LiveSessionNotFoundError as exc:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
                return
            if sess.ended_at is not None:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "This live session has already ended."})
                return

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            for key, value in _SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            self.close_connection = True
            alive = True

            def emit(item: dict[str, Any]) -> None:
                nonlocal alive
                if not alive:
                    return
                try:
                    self.wfile.write(json.dumps(item).encode("utf-8") + b"\n")
                    self.wfile.flush()
                except OSError:
                    alive = False

            with app._agent_lock, app._stoppable() as stop:
                try:
                    reply, latency_ms = live.turn(
                        session_id,
                        text,
                        source=source,
                        on_token=stop.wrap_tokens(lambda piece: emit({"delta": piece})),
                        on_sentence=lambda sent: emit({"sentence": sent}),
                        provider_wrapper=lambda inner: _StopCheckProvider(inner, stop.event, _StopRequested),
                        language=language,
                    )
                    done_payload: dict[str, Any] = {
                        "done": True,
                        "ok": True,
                        "reply": reply,
                        "latency_ms": latency_ms,
                    }
                except _StopRequested:
                    done_payload = {"done": True, "ok": False, "stopped": True, "error": "Stopped."}
                except (LiveSessionNotFoundError, LiveSessionEndedError, ValueError) as exc:
                    done_payload = {"done": True, "ok": False, "error": str(exc)}
                except Exception as exc:
                    logger.exception("Live turn stream failed: %s", type(exc).__name__)
                    done_payload = {"done": True, "ok": False, "error": "Internal error."}
            emit(done_payload)

        def _session_token(self) -> Optional[str]:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except Exception:
                return None
            morsel = cookie.get(SESSION_COOKIE)
            return morsel.value if morsel else None

        def _phone_basic_ok(self) -> bool:
            """Private client address, own Host and same-origin; no login needed (used by /login)."""
            if not is_private_client(self.client_address[0]):
                self._json(HTTPStatus.FORBIDDEN, {"error": "Only devices on your home network may connect."})
                return False
            host = self.headers.get("Host", "")
            if not _phone_host_ok(host, port):
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host."})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin != f"https://{host}":
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden origin."})
                return False
            return True

        def _handle_login(self, auth: Any = None, require_enabled: bool = True) -> None:
            active_auth = auth or phone
            data = self._read_json()
            if data is None:
                return
            password = data.get("password")
            if not isinstance(password, str) or not password or len(password) > 200:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Enter your password."})
                return
            if require_enabled and not active_auth.enabled:
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Phone access is switched off on the PC."})
                return
            if not active_auth.has_password():
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": REMOTE_PASSWORD_REQUIRED_ERROR})
                return
            token, reason = active_auth.login(self.client_address[0], password)
            if token is None:
                self._json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": reason})
                return
            cookie = (f"{SESSION_COOKIE}={token}; Path=/; Max-Age={SESSION_DAYS * 86400}; "
                      "Secure; HttpOnly; SameSite=Strict")
            self._send(HTTPStatus.OK, b'{"ok": true}', "application/json; charset=utf-8", {"Set-Cookie": cookie})

        def _handle_logout(self, auth: Any = None) -> None:
            active_auth = auth or phone
            active_auth.logout(self._session_token())
            expired = f"{SESSION_COOKIE}=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict"
            self._send(HTTPStatus.OK, b'{"ok": true}', "application/json; charset=utf-8", {"Set-Cookie": expired})

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in loopback_hosts

        def _remote_host(self) -> Optional[str]:
            if phone is not None:
                return None
            return _match_remote_host(self.headers.get("Host", ""), remote_hosts)

        def _remote_basic_ok(self) -> bool:
            """Check allowed remote Host, https:// Origin, and that a password is configured."""
            matched = self._remote_host()
            if not matched:
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host."})
                return False
            host_header = self.headers.get("Host", "").strip().lower()
            origin = self.headers.get("Origin")
            if origin is not None:
                valid_origins = {f"https://{matched}", f"https://{host_header}"}
                if origin.lower() not in valid_origins:
                    self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden origin."})
                    return False
            auth = _get_remote_auth()
            if auth is None or not auth.has_password():
                self._json(HTTPStatus.FORBIDDEN, {"error": REMOTE_PASSWORD_REQUIRED_ERROR})
                return False
            return True

        def _remote_guard(self, require_token: bool) -> bool:
            if not self._remote_basic_ok():
                return False
            auth = _get_remote_auth()
            if not auth.session_ok(self._session_token()):
                if self.command == "GET" and urlsplit(self.path).path == "/":
                    self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": "/login"})
                else:
                    self._json(HTTPStatus.UNAUTHORIZED, {"error": "Please log in."})
                return False
            if require_token and not self._token_ok():
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Missing or invalid token."})
                return False
            return True

        def _phone_guard(self) -> bool:
            if not self._phone_basic_ok():
                return False
            if not phone.enabled or not phone.session_ok(self._session_token()):
                if self.command == "GET" and urlsplit(self.path).path == "/":
                    self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": "/login"})
                else:
                    self._json(HTTPStatus.UNAUTHORIZED, {"error": "Please log in."})
                return False
            return True

        def _token_ok(self) -> bool:
            supplied = self.headers.get("X-Kris-Token", "")
            return hmac.compare_digest(supplied.encode(), app.token.encode())

        def _guard(self, require_token: bool) -> bool:
            if phone is not None:
                if not self._phone_guard():
                    return False
                if require_token and not self._token_ok():
                    self._json(HTTPStatus.UNAUTHORIZED, {"error": "Missing or invalid token."})
                    return False
                return True
            if self._remote_host():
                return self._remote_guard(require_token)
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host."})
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin not in loopback_origins:
                self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden origin."})
                return False
            if require_token and not self._token_ok():
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "Missing or invalid token."})
                return False
            return True

        def _read_json(self) -> Optional[dict[str, Any]]:
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "JSON body required."})
                return None
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY_BYTES:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Message too long. Please send it in smaller parts."})
                return None
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                data = None
            if not isinstance(data, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON object."})
                return None
            return data

        def _read_raw(self, max_bytes: int, too_large: str) -> Optional[bytes]:
            if self.headers.get("Content-Type", "") != "application/octet-stream":
                self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Raw body required."})
                return None
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 < length <= max_bytes:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": too_large})
                return None
            return self.rfile.read(length)

        def _handle_upload(self) -> None:
            data = self._read_raw(MAX_UPLOAD_BYTES, "Files must be under 30 MB.")
            if data is None:
                return
            filename = unquote(self.headers.get("X-Filename", ""))[:200]
            try:
                self._json(HTTPStatus.OK, app.upload(filename, data))
            except Exception as exc:
                logger.exception("Upload failed: %s", type(exc).__name__)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Upload failed."})

        def _handle_speak(self, data: dict[str, Any]) -> None:
            from app.personal.tts import TTSError

            text, voice = data.get("text"), data.get("voice", "female")
            if not isinstance(text, str) or not isinstance(voice, str):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "'text' and 'voice' must be strings."})
                return
            try:
                audio = app.speak(text, voice)
            except TTSError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            if audio is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "Natural voices are not installed."})
                return
            self._send(HTTPStatus.OK, audio, "audio/wav")

        def _handle_voice(self) -> None:
            from app.personal.speech import MAX_AUDIO_BYTES

            data = self._read_raw(MAX_AUDIO_BYTES, "Recordings can be at most 60 seconds.")
            if data is None:
                return
            try:
                self._json(HTTPStatus.OK, app.voice(data))
            except Exception as exc:
                logger.exception("Voice transcription failed: %s", type(exc).__name__)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Voice transcription failed."})

        # ---- routes -------------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            url = urlsplit(self.path)
            is_remote = self._remote_host() is not None
            if url.path == "/login" and (phone is not None or is_remote):
                ok = self._phone_basic_ok() if phone is not None else self._remote_basic_ok()
                if ok:
                    self._send(HTTPStatus.OK, LOGIN_PATH.read_bytes(), "text/html; charset=utf-8")
                return
            if url.path == "/healthz":
                if self._guard(require_token=False):
                    self._json(HTTPStatus.OK, {"app": "kris"})
                return
            if url.path == "/":
                if self._guard(require_token=False):
                    self._send(
                        HTTPStatus.OK,
                        app.render_page(phone=(phone is not None or is_remote)),
                        "text/html; charset=utf-8",
                    )
                return
            if url.path in _APP_FILES:
                # Home-screen app files hold nothing private, and browsers fetch them without the page's
                # token or (for the manifest) the login cookie, so only the host checks apply.
                if (
                    (phone is not None and self._phone_basic_ok())
                    or (is_remote and self._remote_basic_ok())
                    or (phone is None and not is_remote and self._host_ok())
                ):
                    body, content_type = _APP_FILES[url.path]()
                    self._send(HTTPStatus.OK, body, content_type)
                elif phone is None and not is_remote:
                    self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host."})
                return
            if not url.path.startswith("/api/"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
                return
            if not self._guard(require_token=True):
                return
            try:
                if url.path == "/api/today":
                    self._json(HTTPStatus.OK, app.today())
                elif url.path == "/api/briefing":
                    self._json(HTTPStatus.OK, app.briefing())
                elif url.path == "/api/history":
                    self._json(HTTPStatus.OK, {"messages": app.history()})
                elif url.path == "/api/profile":
                    self._json(HTTPStatus.OK, {"ok": True, "profile": app.get_profile()})
                elif url.path == "/api/notifications":
                    after = parse_qs(url.query).get("after", ["0"])[0]
                    self._json(HTTPStatus.OK, app.notifications_after(int(after) if after.isdigit() else 0))
                elif url.path == "/api/live/config":
                    self._json(HTTPStatus.OK, app.live_config())
                elif url.path == "/api/live/sessions":
                    raw_limit = parse_qs(url.query).get("limit", ["25"])[0]
                    limit = int(raw_limit) if raw_limit.isdigit() else 25
                    status, payload = app.live_sessions(limit=limit)
                    self._json(status, payload)
                elif match := _ROUTE_LIVE_SESSION.match(url.path):
                    sid = int(match.group(1))
                    if sid <= 0:
                        self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live session not found."})
                    else:
                        status, payload = app.live_get_session(sid)
                        self._json(status, payload)
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            except Exception as exc:
                logger.exception("GET %s failed: %s", url.path, type(exc).__name__)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Internal error."})

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            is_remote = self._remote_host() is not None
            if path in {"/login", "/logout"} and (phone is not None or is_remote):
                if phone is not None:
                    if self._phone_basic_ok():
                        self._handle_login() if path == "/login" else self._handle_logout()
                else:
                    if self._remote_basic_ok():
                        auth = _get_remote_auth()
                        (
                            self._handle_login(auth=auth, require_enabled=False)
                            if path == "/login"
                            else self._handle_logout(auth=auth)
                        )
                return
            if not self._guard(require_token=True):
                return
            if path == "/api/upload":
                self._handle_upload()
                return
            if path == "/api/voice":
                self._handle_voice()
                return
            data = self._read_json()
            if data is None:
                return
            try:
                if path in {"/api/chat", "/api/chat/stream"}:
                    message = data.get("message")
                    if not isinstance(message, str):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "'message' must be a string."})
                        return
                    attachment = data.get("attachment")
                    if attachment is not None and not isinstance(attachment, str):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "'attachment' must be a string."})
                        return
                    if path == "/api/chat/stream":
                        self._stream_chat(message, attachment)
                    else:
                        self._json(HTTPStatus.OK, app.chat(message, attachment))
                elif match := _ROUTE_TODO_DONE.match(path):
                    self._json(HTTPStatus.OK, app.complete_todo(int(match.group(1))))
                elif match := _ROUTE_REMINDER_CANCEL.match(path):
                    self._json(HTTPStatus.OK, app.cancel_reminder(int(match.group(1))))
                elif match := _ROUTE_REMINDER_SNOOZE.match(path):
                    self._json(HTTPStatus.OK, app.snooze_reminder(int(match.group(1))))
                elif path == "/api/new_chat":
                    self._json(HTTPStatus.OK, app.new_chat())
                elif path == "/api/profile":
                    try:
                        updated = app.update_profile(data)
                    except ValueError as exc:
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                        return
                    self._json(HTTPStatus.OK, {"ok": True, "profile": updated})
                elif path == "/api/power":
                    action = data.get("action")
                    if not isinstance(action, str):
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'action' must be a string."})
                        return
                    local = phone is None and self._remote_host() is None  # this PC's own browser
                    result = app.power(action.strip().lower(), local)
                    self._json(HTTPStatus.OK if result.get("ok") else HTTPStatus.FORBIDDEN, result)
                elif path == "/api/stop":
                    self._json(HTTPStatus.OK, app.stop())
                elif path == "/api/cloud/confirm":
                    req_id = data.get("id")
                    if not isinstance(req_id, str) or not req_id.strip():
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'id' must be a string."})
                        return
                    self._json(HTTPStatus.OK, app.cloud_confirm(req_id.strip()))
                elif path == "/api/cloud/cancel":
                    req_id = data.get("id")
                    if not isinstance(req_id, str) or not req_id.strip():
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'id' must be a string."})
                        return
                    self._json(HTTPStatus.OK, app.cloud_cancel(req_id.strip()))
                elif path == "/api/speak":
                    self._handle_speak(data)
                elif path == "/api/live/start":
                    brain = data.get("brain", "local")
                    consent = data.get("consent", False)
                    if not isinstance(brain, str) or not isinstance(consent, bool):
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'brain' must be a string and 'consent' a boolean."})
                        return
                    status, payload = app.live_start(brain, consent=consent)
                    self._json(status, payload)
                elif path == "/api/live/turn/stream":
                    sid = data.get("session_id")
                    text = data.get("text")
                    source = data.get("source", "text")
                    lang = data.get("language")
                    if isinstance(sid, bool) or not isinstance(sid, int) or sid <= 0:
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'session_id' must be a positive integer."})
                        return
                    if not isinstance(text, str) or not isinstance(source, str):
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'text' and 'source' must be strings."})
                        return
                    if lang is not None and not isinstance(lang, str):
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'language' must be a string."})
                        return
                    self._stream_live_turn(sid, text, source.strip().lower(), language=lang)
                elif path == "/api/live/end":
                    sid = data.get("session_id")
                    if isinstance(sid, bool) or not isinstance(sid, int) or sid <= 0:
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'session_id' must be a positive integer."})
                        return
                    status, payload = app.live_end(sid)
                    self._json(status, payload)
                elif match := _ROUTE_LIVE_DELETE.match(path):
                    sid = int(match.group(1))
                    if sid <= 0:
                        self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live session not found."})
                    else:
                        status, payload = app.live_delete_session(sid)
                        self._json(status, payload)
                elif match := _ROUTE_LIVE_RENAME.match(path):
                    sid = int(match.group(1))
                    title = data.get("title")
                    if sid <= 0:
                        self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Live session not found."})
                    elif not isinstance(title, str):
                        self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'title' must be a string."})
                    else:
                        status, payload = app.live_rename_session(sid, title)
                        self._json(status, payload)
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            except Exception as exc:
                logger.exception("POST %s failed: %s", path, type(exc).__name__)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Internal error."})

    return Handler


class _LoopbackServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second process bind the same port; refuse that instead.
    allow_reuse_address = sys.platform != "win32"


def create_server(
    app: KrisWebApp,
    port: int,
    allowed_hosts: Optional[Iterable[str]] = None,
    remote_auth: Any = None,
) -> ThreadingHTTPServer:
    """Create (but do not start) the HTTP server bound to loopback only."""
    server = _LoopbackServer(
        ("127.0.0.1", port),
        make_handler(app, port, allowed_hosts=allowed_hosts, remote_auth=remote_auth),
    )
    if port == 0:  # tests: rebuild handler with the real assigned port
        actual = server.server_address[1]
        server.RequestHandlerClass = make_handler(
            app, actual, allowed_hosts=allowed_hosts, remote_auth=remote_auth
        )
    server.daemon_threads = True
    return server


class _PhoneServer(_LoopbackServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        # Failed TLS handshakes (e.g. a phone that has not accepted the certificate yet) are normal
        logger.debug("Phone connection from %s dropped", client_address[0])


def create_phone_server(app: KrisWebApp, port: int, phone: Any, cert: Path, key: Path,
                        host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """The HTTPS phone entrance (home network only, login required). Not started here."""
    server = _PhoneServer((host, port), make_handler(app, port, phone))
    if port == 0:
        server.RequestHandlerClass = make_handler(app, server.server_address[1], phone)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert), str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.daemon_threads = True
    return server
