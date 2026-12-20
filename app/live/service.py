"""Live mode conversation engine: real-time spoken turns, isolated context, sentence streaming."""

from __future__ import annotations

import copy
import dataclasses
import os
import re
import threading
import time
from typing import Any, Callable, Optional

from app.core.logging import get_logger
from app.live.store import LiveSession, LiveStore, LiveTurn, VALID_SOURCES
from app.memory.base import scrub_secrets
from app.personal.malayalam_tts import has_malayalam
from app.profile import load_profile, profile_instruction
from app.providers.base import AIProvider, Message, MessageRole, ProviderError
from app.research.orchestrator import research_provider

logger = get_logger("live")

MAX_LIVE_TEXT_CHARS = 2000
DEFAULT_LIVE_HISTORY_TURNS = 6
MAX_LIVE_HISTORY_TURNS = 20
LIVE_CONTEXT_MESSAGES_CAP = 2 * MAX_LIVE_HISTORY_TURNS + 4

LIVE_SYSTEM_PROMPT = (
    "You are KRIS speaking aloud in a live voice conversation. "
    "Answer in 1 to 3 short sentences unless the user asks for more detail. "
    "Use plain spoken text only: no markdown, bullet lists, numbered lists, tables, emojis, or URLs. "
    "Write numbers in a natural, words-friendly spoken form. "
    "If you are not sure about something, say so honestly instead of guessing. "
    "Reply in the same language the user spoke."
)

# Split on . ! ? followed by whitespace (prevents splitting decimals like 3.5), or Indic danda (। / ॥).
_SENTENCE_SPLIT_RE = re.compile(r"(?:[.!?]+[\"'”’)\]]*\s+|[।॥]+[\"'”’)\]]*\s*)")


class LiveSessionNotFoundError(LookupError):
    """Raised when a live session id does not exist."""


class LiveSessionEndedError(ValueError):
    """Raised when attempting a turn on an ended live session."""


class SentenceBuffer:
    """Incrementally extracts completed spoken sentences from streamed token deltas."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, piece: str) -> list[str]:
        if not piece:
            return []
        self._buf += piece
        completed: list[str] = []
        while True:
            match = _SENTENCE_SPLIT_RE.search(self._buf)
            if not match:
                break
            end = match.end()
            sentence = self._buf[:end].strip()
            self._buf = self._buf[end:].lstrip()
            if sentence:
                completed.append(sentence)
        return completed

    def flush(self) -> list[str]:
        rem = self._buf.strip()
        self._buf = ""
        return [rem] if rem else []


def live_history_turns_from_env() -> int:
    raw = os.getenv("KRIS_LIVE_HISTORY_TURNS", str(DEFAULT_LIVE_HISTORY_TURNS)).strip()
    try:
        val = int(raw)
    except ValueError:
        return DEFAULT_LIVE_HISTORY_TURNS
    return max(0, min(MAX_LIVE_HISTORY_TURNS, val))


def live_save_history_from_env() -> bool:
    raw = os.getenv("KRIS_LIVE_SAVE_HISTORY", "true").strip().lower()
    return raw in {"true", "1", "yes"}


def _prepare_live_provider(provider: Any) -> Any:
    """Clone a provider with tools cleared and enough message headroom for live history."""
    clone = copy.copy(provider)
    if hasattr(clone, "on_token"):
        clone.on_token = None
    settings = getattr(clone, "settings", None)
    if settings is not None and dataclasses.is_dataclass(settings):
        clone.settings = dataclasses.replace(
            settings,
            max_short_term_messages=max(settings.max_short_term_messages, LIVE_CONTEXT_MESSAGES_CAP),
        )
    return clone


class _MemorySessionStore:
    """In-memory LiveStore equivalent used when KRIS_LIVE_SAVE_HISTORY=false (writes nothing to disk)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next_session_id = 1
        self._next_turn_id = 1
        self._sessions: dict[int, dict[str, Any]] = {}
        self._turns: dict[int, list[LiveTurn]] = {}

    def start(self, brain: str, model: str, title: str = "") -> LiveSession:
        import datetime as dt

        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        clean_title = " ".join(str(title or "").split())[:60]
        with self._lock:
            sid = self._next_session_id
            self._next_session_id += 1
            rec = {
                "id": sid,
                "title": clean_title,
                "started_at": now,
                "ended_at": None,
                "brain": str(brain),
                "model": str(model),
                "turn_count": 0,
            }
            self._sessions[sid] = rec
            self._turns[sid] = []
            return LiveSession(**rec)

    def add_turn(self, session_id: int, role: str, text: str, source: str = "text", latency_ms: int = 0) -> LiveTurn:
        import datetime as dt

        cleaned = str(text or "").strip()
        if not cleaned:
            raise ValueError("Turn text cannot be empty.")
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            rec = self._sessions.get(int(session_id))
            if rec is None:
                raise LookupError(f"Live session {session_id} not found.")
            tid = self._next_turn_id
            self._next_turn_id += 1
            turn = LiveTurn(
                id=tid,
                session_id=int(session_id),
                role=role,
                text=cleaned,
                source=source,
                created_at=now,
                latency_ms=max(0, int(latency_ms)),
            )
            self._turns[int(session_id)].append(turn)
            rec["turn_count"] += 1
            if role == "user" and not rec["title"]:
                rec["title"] = " ".join(cleaned.split())[:60]
            return turn

    def end(self, session_id: int) -> Optional[LiveSession]:
        import datetime as dt

        with self._lock:
            rec = self._sessions.get(int(session_id))
            if rec is None:
                return None
            if rec["ended_at"] is None:
                rec["ended_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            return LiveSession(**rec)

    def list_sessions(self, limit: int = 25) -> list[LiveSession]:
        cap = max(1, min(100, int(limit)))
        with self._lock:
            ids = sorted(self._sessions.keys(), reverse=True)[:cap]
            return [LiveSession(**self._sessions[sid]) for sid in ids]

    def get_session(self, session_id: int) -> Optional[LiveSession]:
        with self._lock:
            rec = self._sessions.get(int(session_id))
            if rec is None:
                return None
            return LiveSession(**rec, turns=tuple(self._turns.get(int(session_id), ())))

    def rename(self, session_id: int, title: str) -> Optional[LiveSession]:
        clean = " ".join(str(title or "").split())[:60]
        if not clean:
            raise ValueError("Title cannot be empty.")
        with self._lock:
            rec = self._sessions.get(int(session_id))
            if rec is None:
                return None
            rec["title"] = clean
            return LiveSession(**rec)

    def delete(self, session_id: int) -> bool:
        with self._lock:
            existed = int(session_id) in self._sessions
            self._sessions.pop(int(session_id), None)
            self._turns.pop(int(session_id), None)
            return existed

    def close(self) -> None:
        pass


def resolve_live_reply_language(text: str, source: str, voice_language: Optional[str] = None) -> str:
    """Resolve spoken reply language ('English' or 'Malayalam').

    Client-supplied language is trusted on voice turns only when explicitly 'en' or 'ml';
    any other value is ignored and Malayalam-script detection is used instead.
    """
    if source == "voice" and isinstance(voice_language, str):
        norm = voice_language.strip().lower()
        if norm == "ml":
            return "Malayalam"
        if norm == "en":
            return "English"
    return "Malayalam" if has_malayalam(text) else "English"


class LiveService:
    """Coordinates live spoken sessions across local Ollama and optional consented cloud brain."""

    def __init__(
        self,
        store: LiveStore,
        local_provider: AIProvider,
        cloud_service: Optional[Any] = None,
        *,
        history_turns: Optional[int] = None,
        save_history: Optional[bool] = None,
        personal_store: Optional[Any] = None,
    ) -> None:
        self.save_history = live_save_history_from_env() if save_history is None else bool(save_history)
        self.store: Any = store if self.save_history else _MemorySessionStore()
        self._disk_store = store
        self.local_provider = _prepare_live_provider(research_provider(local_provider))
        self.cloud_service = cloud_service
        self.personal_store = personal_store
        self.history_turns = live_history_turns_from_env() if history_turns is None else max(
            0, min(MAX_LIVE_HISTORY_TURNS, int(history_turns))
        )

    @property
    def cloud_available(self) -> bool:
        return self.cloud_service is not None and getattr(self.cloud_service, "provider", None) is not None

    def config_summary(
        self,
        *,
        voice_in: bool = False,
        voice_out: bool = False,
        malayalam_voice: bool = False,
    ) -> dict[str, Any]:
        brains = ["local"]
        cloud_label = ""
        cloud_model = ""
        cloud_fallbacks: list[str] = []
        if self.cloud_available:
            brains.append("cloud")
            cloud_label = self.cloud_service.config.name
            cloud_model = self.cloud_service.config.model
            cloud_fallbacks = list(getattr(self.cloud_service.config, "fallback_models", ()) or ())
        return {
            "brains": brains,
            "cloud_label": cloud_label,
            "cloud_model": cloud_model,
            "cloud_fallback_models": cloud_fallbacks,
            "voice_in": bool(voice_in),
            "voice_out": bool(voice_out),
            "malayalam_voice": bool(malayalam_voice),
            "history_turns": self.history_turns,
        }

    def start(self, brain: str = "local", consent: bool = False) -> dict[str, Any]:
        """Start a live session, requiring explicit once-per-session consent for cloud."""
        chosen = (brain or "local").strip().lower()
        if chosen not in {"local", "cloud"}:
            raise ValueError("Invalid brain. Choose 'local' or 'cloud'.")

        if chosen == "cloud":
            if not self.cloud_available:
                raise ValueError("Cloud brain is not enabled.")
            if not consent:
                return {
                    "needs_consent": True,
                    "label": self.cloud_service.config.name,
                    "model": self.cloud_service.config.model,
                    "fallback_models": list(getattr(self.cloud_service.config, "fallback_models", ()) or ()),
                }
            model_name = self.cloud_service.config.model
        else:
            model_name = getattr(self.local_provider, "model", "")

        session = self.store.start(brain=chosen, model=model_name)
        return {
            "session_id": session.id,
            "brain": session.brain,
            "model": session.model,
        }

    def build_messages(
        self,
        session: LiveSession,
        user_text: str,
        *,
        reply_language: Optional[str] = None,
    ) -> list[Message]:
        """Construct isolated spoken-style messages using only this live session's last N turns."""
        effective_lang = reply_language or ("Malayalam" if has_malayalam(user_text) else "English")
        parts: list[str] = [LIVE_SYSTEM_PROMPT]
        if self.personal_store is not None:
            prof = load_profile(self.personal_store)
            # In Live, override ONLY language when profile is "both"; keep level and length.
            if prof.get("language") == "both":
                prof = {**prof, "language": "ml" if effective_lang == "Malayalam" else "en"}
            prof_note = profile_instruction(
                prof,
                include_interests=False,
                include_scenarios=False,
                spoken=True,
            )
            parts.append(prof_note)
        parts.append(f"The user just spoke {effective_lang}; reply in that language.")
        system_prompt = "\n\n".join(parts)
        msgs: list[Message] = [Message(role=MessageRole.SYSTEM, content=system_prompt)]
        if self.history_turns > 0 and session.turns:
            recent = session.turns[-(2 * self.history_turns):]
            for turn in recent:
                role = MessageRole.USER if turn.role == "user" else MessageRole.ASSISTANT
                msgs.append(Message(role=role, content=turn.text))
        msgs.append(Message(role=MessageRole.USER, content=user_text))
        return msgs

    def turn(
        self,
        session_id: int,
        text: str,
        source: str = "text",
        on_token: Optional[Callable[[str], None]] = None,
        on_sentence: Optional[Callable[[str], None]] = None,
        provider_wrapper: Optional[Callable[[Any], Any]] = None,
        language: Optional[str] = None,
    ) -> tuple[str, int]:
        """Execute one live turn, streaming tokens and completed sentences.

        Returns:
            (reply_text, latency_ms)
        """
        if source not in VALID_SOURCES:
            raise ValueError("Invalid source. Must be 'voice' or 'text'.")
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        if len(cleaned) > MAX_LIVE_TEXT_CHARS:
            raise ValueError(f"Message exceeds {MAX_LIVE_TEXT_CHARS} characters.")

        session = self.store.get_session(int(session_id))
        if session is None:
            raise LiveSessionNotFoundError(f"Live session {session_id} not found.")
        if session.ended_at is not None:
            raise LiveSessionEndedError("This live session has already ended.")

        is_cloud = session.brain == "cloud"
        if is_cloud:
            if not self.cloud_available:
                raise ValueError("Cloud brain is no longer enabled.")
            base_provider = _prepare_live_provider(self.cloud_service.provider)
            custom_secrets = [self.cloud_service.config.api_key] if self.cloud_service.config.api_key else None
        else:
            base_provider = _prepare_live_provider(self.local_provider)
            custom_secrets = None

        reply_lang = resolve_live_reply_language(cleaned, source, language)
        messages = self.build_messages(session, cleaned, reply_language=reply_lang)
        chars_sent = sum(len(m.content) for m in messages)
        history_count = max(0, len(messages) - 2)

        sentence_buf = SentenceBuffer()
        streamed_any = False

        def handle_piece(piece: str) -> None:
            nonlocal streamed_any
            if not piece:
                return
            streamed_any = True
            if on_token is not None:
                on_token(piece)
            if on_sentence is not None:
                for sent in sentence_buf.feed(piece):
                    on_sentence(sent)

        active_provider = provider_wrapper(base_provider) if provider_wrapper is not None else base_provider
        had_on_token = hasattr(active_provider, "on_token")
        if had_on_token:
            active_provider.on_token = handle_piece

        t0 = time.monotonic()
        try:
            resp = active_provider.generate_response(messages, tools=None)
        except Exception as exc:
            if getattr(exc, "stops_stream", False):
                # Stopped / barge-in: save user text only, no assistant reply
                self.store.add_turn(session.id, "user", cleaned, source=source, latency_ms=0)
                if is_cloud:
                    self.cloud_service.log.record(
                        model=self.cloud_service.config.model,
                        label=self.cloud_service.config.name,
                        purpose="live",
                        chars=chars_sent,
                        history=history_count,
                        ok=False,
                        error="stopped",
                        custom_secrets=custom_secrets,
                    )
                raise
            clean_err = scrub_secrets(str(exc), custom_secrets=custom_secrets) or type(exc).__name__
            if is_cloud:
                self.cloud_service.log.record(
                    model=self.cloud_service.config.model,
                    label=self.cloud_service.config.name,
                    purpose="live",
                    chars=chars_sent,
                    history=history_count,
                    ok=False,
                    error=clean_err,
                    custom_secrets=custom_secrets,
                )
            if isinstance(exc, ProviderError):
                raise ValueError(clean_err) from exc
            raise
        finally:
            if had_on_token:
                active_provider.on_token = None

        reply_text = (resp.content or "").strip()
        used_model = (
            (getattr(resp, "model", None) or "").strip() or self.cloud_service.config.model
            if is_cloud
            else getattr(resp, "model", "")
        )
        if not resp.is_success or not reply_text:
            err_msg = f"AI model returned an empty or failed response ({resp.finish_reason})."
            if is_cloud:
                self.cloud_service.log.record(
                    model=used_model,
                    label=self.cloud_service.config.name,
                    purpose="live",
                    chars=chars_sent,
                    history=history_count,
                    ok=False,
                    error=err_msg,
                    custom_secrets=custom_secrets,
                )
            raise ValueError(err_msg)

        if not streamed_any:
            handle_piece(reply_text)
        if on_sentence is not None:
            for rem in sentence_buf.flush():
                on_sentence(rem)

        latency_ms = max(0, int((time.monotonic() - t0) * 1000))
        self.store.add_turn(session.id, "user", cleaned, source=source, latency_ms=0)
        self.store.add_turn(session.id, "assistant", reply_text, source="text", latency_ms=latency_ms)

        if is_cloud:
            self.cloud_service.log.record(
                model=used_model,
                label=self.cloud_service.config.name,
                purpose="live",
                chars=chars_sent,
                history=history_count,
                ok=True,
                custom_secrets=custom_secrets,
            )

        return reply_text, latency_ms

    def end(self, session_id: int) -> LiveSession:
        session = self.store.end(int(session_id))
        if session is None:
            raise LiveSessionNotFoundError(f"Live session {session_id} not found.")
        return session

    def list_sessions(self, limit: int = 25) -> list[LiveSession]:
        return self.store.list_sessions(limit=limit)

    def get_session(self, session_id: int) -> LiveSession:
        session = self.store.get_session(int(session_id))
        if session is None:
            raise LiveSessionNotFoundError(f"Live session {session_id} not found.")
        return session

    def rename(self, session_id: int, title: str) -> LiveSession:
        session = self.store.rename(int(session_id), title)
        if session is None:
            raise LiveSessionNotFoundError(f"Live session {session_id} not found.")
        return session

    def delete(self, session_id: int) -> None:
        if not self.store.delete(int(session_id)):
            raise LiveSessionNotFoundError(f"Live session {session_id} not found.")
