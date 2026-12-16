"""Cloud brain configuration and orchestration service."""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

from app.cloud.context import CloudPreview, MAX_CLOUD_HISTORY_MESSAGES, build_cloud_messages
from app.cloud.log import CloudLog, default_cloud_log_path
from app.cloud.pending import PendingCloudRequests
from app.core.config import Settings
from app.core.logging import get_logger
from app.memory.base import scrub_secrets
from app.profile import load_profile
from app.providers.base import (
    MAX_GENERATED_MESSAGE_LENGTH,
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderError,
)
from app.providers.openai_compat_provider import (
    OpenAICompatibleProvider,
    validate_cloud_base_url,
    validate_cloud_fallback_models,
    validate_cloud_model,
)
from app.visuals import validate_visuals

logger = get_logger("cloud")

DEFAULT_CLOUD_BASE_URL = "http://localhost:20128/v1"
DEFAULT_CLOUD_NAME = "OmniRoute"
DEFAULT_CLOUD_TIMEOUT = 60.0
DEFAULT_CLOUD_HISTORY_MESSAGES = 4

CLOUD_ENABLE_INSTRUCTIONS = (
    "Cloud brain is off. To enable it, add these lines to your .env file and restart Kris:\n"
    "  KRIS_CLOUD_ENABLED=true\n"
    "  KRIS_CLOUD_BASE_URL=http://localhost:20128/v1\n"
    "  KRIS_CLOUD_MODEL=<explicit-model-name>   (never 'auto')\n"
    "  KRIS_CLOUD_API_KEY=<your-key-if-needed>\n"
    "  KRIS_CLOUD_NAME=OmniRoute"
)


def _safe_url_for_display(raw_url: str) -> str:
    """Return URL stripped of any accidental userinfo/credentials."""
    import urllib.parse

    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.username or parsed.password:
            host = parsed.hostname or ""
            if ":" in host:
                host = f"[{host}]"
            port = f":{parsed.port}" if parsed.port else ""
            return urllib.parse.urlunsplit((parsed.scheme, f"{host}{port}", parsed.path, "", ""))
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    except Exception:
        return cleaned


def parse_fallback_models_env(raw: str, primary_model: str = "") -> tuple[str, ...]:
    """Parse KRIS_CLOUD_FALLBACK_MODELS comma list into validated, deduped fallback models (max 3)."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return ()
    parts = [part.strip() for part in cleaned.split(",") if part.strip()]
    return validate_cloud_fallback_models(parts, primary_model=primary_model)


@dataclass(frozen=True)
class CloudConfig:
    enabled: bool = False
    base_url: str = DEFAULT_CLOUD_BASE_URL
    api_key: str = ""
    model: str = ""
    name: str = DEFAULT_CLOUD_NAME
    timeout: float = DEFAULT_CLOUD_TIMEOUT
    history_messages: int = DEFAULT_CLOUD_HISTORY_MESSAGES
    fallback_models: tuple[str, ...] = ()

    @classmethod
    def inspect_env(cls) -> tuple[bool, str, dict[str, Any]]:
        """Read cloud env vars safely without raising.

        Returns:
            (valid_and_enabled, reason, safe_summary_dict)
        """
        enabled = os.getenv("KRIS_CLOUD_ENABLED", "false").strip().lower() in {"true", "1", "yes"}
        base_url = (os.getenv("KRIS_CLOUD_BASE_URL") or DEFAULT_CLOUD_BASE_URL).strip()
        model = (os.getenv("KRIS_CLOUD_MODEL") or "").strip()
        raw_fallbacks = os.getenv("KRIS_CLOUD_FALLBACK_MODELS") or ""
        name = (os.getenv("KRIS_CLOUD_NAME") or DEFAULT_CLOUD_NAME).strip() or DEFAULT_CLOUD_NAME
        raw_timeout = (os.getenv("KRIS_CLOUD_TIMEOUT") or str(int(DEFAULT_CLOUD_TIMEOUT))).strip()
        raw_history = (os.getenv("KRIS_CLOUD_HISTORY_MESSAGES") or str(DEFAULT_CLOUD_HISTORY_MESSAGES)).strip()

        summary = {
            "enabled": enabled,
            "label": name,
            "model": model or "(not set)",
            "fallback_models": [p.strip() for p in raw_fallbacks.split(",") if p.strip()],
            "base_url": _safe_url_for_display(base_url),
        }
        if not enabled:
            return False, "disabled (KRIS_CLOUD_ENABLED=false)", summary

        try:
            validate_cloud_base_url(base_url)
            validated_model = validate_cloud_model(model)
            fallbacks = parse_fallback_models_env(raw_fallbacks, primary_model=validated_model)
            summary["fallback_models"] = list(fallbacks)
            timeout = float(raw_timeout)
            if not (1.0 <= timeout <= 600.0):
                raise ValueError("KRIS_CLOUD_TIMEOUT must be between 1 and 600 seconds.")
            history = int(raw_history)
            if not (0 <= history <= MAX_CLOUD_HISTORY_MESSAGES):
                raise ValueError(
                    f"KRIS_CLOUD_HISTORY_MESSAGES must be between 0 and {MAX_CLOUD_HISTORY_MESSAGES}."
                )
        except Exception as exc:
            return False, f"invalid configuration: {exc}", summary

        return True, "enabled", summary

    @classmethod
    def from_env(cls) -> CloudConfig:
        """Parse and strictly validate cloud config when KRIS_CLOUD_ENABLED=true."""
        enabled = os.getenv("KRIS_CLOUD_ENABLED", "false").strip().lower() in {"true", "1", "yes"}
        base_url = (os.getenv("KRIS_CLOUD_BASE_URL") or DEFAULT_CLOUD_BASE_URL).strip()
        api_key = (os.getenv("KRIS_CLOUD_API_KEY") or "").strip()
        model = (os.getenv("KRIS_CLOUD_MODEL") or "").strip()
        raw_fallbacks = os.getenv("KRIS_CLOUD_FALLBACK_MODELS") or ""
        name = (os.getenv("KRIS_CLOUD_NAME") or DEFAULT_CLOUD_NAME).strip() or DEFAULT_CLOUD_NAME

        if not enabled:
            return cls(
                enabled=False,
                base_url=_safe_url_for_display(base_url) or DEFAULT_CLOUD_BASE_URL,
                api_key="",
                model=model,
                name=name,
            )

        validated_url = validate_cloud_base_url(base_url)
        validated_model = validate_cloud_model(model)
        validated_fallbacks = parse_fallback_models_env(raw_fallbacks, primary_model=validated_model)

        raw_timeout = (os.getenv("KRIS_CLOUD_TIMEOUT") or str(int(DEFAULT_CLOUD_TIMEOUT))).strip()
        try:
            timeout = float(raw_timeout)
        except ValueError as exc:
            raise InvalidRequestError(f"KRIS_CLOUD_TIMEOUT must be a number (got '{raw_timeout}').") from exc
        if not (1.0 <= timeout <= 600.0):
            raise InvalidRequestError("KRIS_CLOUD_TIMEOUT must be between 1 and 600 seconds.")

        raw_history = (os.getenv("KRIS_CLOUD_HISTORY_MESSAGES") or str(DEFAULT_CLOUD_HISTORY_MESSAGES)).strip()
        try:
            history = int(raw_history)
        except ValueError as exc:
            raise InvalidRequestError(
                f"KRIS_CLOUD_HISTORY_MESSAGES must be an integer (got '{raw_history}')."
            ) from exc
        if not (0 <= history <= MAX_CLOUD_HISTORY_MESSAGES):
            raise InvalidRequestError(
                f"KRIS_CLOUD_HISTORY_MESSAGES must be between 0 and {MAX_CLOUD_HISTORY_MESSAGES}."
            )

        return cls(
            enabled=True,
            base_url=validated_url,
            api_key=api_key,
            model=validated_model,
            name=name,
            timeout=timeout,
            history_messages=history,
            fallback_models=validated_fallbacks,
        )


class CloudService:
    """Coordinates /deep confirmation previews, cloud execution, and audit logging."""

    def __init__(
        self,
        config: CloudConfig,
        provider: OpenAICompatibleProvider,
        pending: Optional[PendingCloudRequests] = None,
        log: Optional[CloudLog] = None,
        personal_store: Optional[Any] = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.pending = pending or PendingCloudRequests()
        self.log = log or CloudLog()
        self.personal_store = personal_store

    def prepare_deep(
        self,
        question: str,
        recent_messages: Sequence[Message],
        profile: Optional[Mapping[str, Any]] = None,
    ) -> tuple[str, list[Message], CloudPreview]:
        """Build sanitized cloud context + preview and register a pending confirmation ID."""
        active_profile = profile if profile is not None else (
            load_profile(self.personal_store) if self.personal_store is not None else None
        )
        messages, preview = build_cloud_messages(
            question,
            recent_messages,
            self.config.history_messages,
            model=self.config.model,
            label=self.config.name,
            fallback_models=self.config.fallback_models,
            profile=active_profile,
        )
        req_id = self.pending.create(question, messages, preview)
        return req_id, messages, preview

    def execute_pending(
        self,
        req_id: str,
        *,
        provider: Optional[Any] = None,
        on_token: Optional[Callable[[str], None]] = None,
    ) -> tuple[bool, str, Optional[CloudPreview], str]:
        """Consume a pending confirmation ID, send once to cloud, and log metadata.

        Returns:
            (ok, content_or_error, preview, original_question)
        """
        req = self.pending.confirm(req_id)
        if req is None:
            return (
                False,
                "That cloud request has expired or was already used. Run /deep again.",
                None,
                "",
            )

        preview = req.preview or CloudPreview(
            model=self.config.model,
            label=self.config.name,
            chars=sum(len(m.content) for m in req.messages),
            history=max(0, len(req.messages) - 2),
        )
        active_provider = provider or self.provider
        custom_secrets = [self.config.api_key] if self.config.api_key else None

        had_on_token = hasattr(active_provider, "on_token")
        if had_on_token and on_token is not None:
            active_provider.on_token = on_token
        try:
            resp = active_provider.generate_response(req.messages)
        except Exception as exc:
            if getattr(exc, "stops_stream", False):
                self.log.record(
                    model=self.config.model,
                    label=self.config.name,
                    purpose="deep",
                    chars=preview.chars,
                    history=preview.history,
                    ok=False,
                    error="stopped",
                    custom_secrets=custom_secrets,
                )
                raise
            clean_err = scrub_secrets(str(exc), custom_secrets=custom_secrets) or type(exc).__name__
            self.log.record(
                model=self.config.model,
                label=self.config.name,
                purpose="deep",
                chars=preview.chars,
                history=preview.history,
                ok=False,
                error=clean_err,
                custom_secrets=custom_secrets,
            )
            return False, clean_err, preview, req.question
        finally:
            if had_on_token and on_token is not None:
                active_provider.on_token = None

        if not resp.is_success or not resp.content.strip():
            err_msg = f"Cloud provider returned empty or incomplete response ({resp.finish_reason})."
            self.log.record(
                model=self.config.model,
                label=self.config.name,
                purpose="deep",
                chars=preview.chars,
                history=preview.history,
                ok=False,
                error=err_msg,
                custom_secrets=custom_secrets,
            )
            return False, err_msg, preview, req.question

        used_model = (getattr(resp, "model", None) or "").strip() or self.config.model
        validated_content = validate_visuals(resp.content.strip())
        self.log.record(
            model=used_model,
            label=self.config.name,
            purpose="deep",
            chars=preview.chars,
            history=preview.history,
            ok=True,
            custom_secrets=custom_secrets,
        )
        actual_preview = dataclasses.replace(preview, model=used_model)
        return True, validated_content, actual_preview, req.question


def create_cloud_service(
    settings: Optional[Settings] = None,
    data_dir: Optional[Any] = None,
    personal_store: Optional[Any] = None,
) -> tuple[Optional[CloudService], str]:
    """Build CloudService only when enabled and valid; otherwise return (None, reason)."""
    raw_enabled = os.getenv("KRIS_CLOUD_ENABLED", "false").strip().lower() in {"true", "1", "yes"}
    if not raw_enabled:
        return None, "disabled (KRIS_CLOUD_ENABLED=false)"

    try:
        config = CloudConfig.from_env()
        provider = OpenAICompatibleProvider(
            model=config.model,
            base_url=config.base_url,
            api_key=config.api_key,
            settings=settings,
            timeout=config.timeout,
            fallback_models=config.fallback_models,
        )
        log = CloudLog(default_cloud_log_path(data_dir))
        service = CloudService(config=config, provider=provider, log=log, personal_store=personal_store)
        return service, "enabled"
    except Exception as exc:
        api_key = (os.getenv("KRIS_CLOUD_API_KEY") or "").strip()
        custom = [api_key] if api_key else None
        reason = scrub_secrets(str(exc), custom_secrets=custom)
        logger.warning("Cloud brain disabled due to invalid configuration: %s", reason)
        return None, f"disabled ({reason})"


def record_cloud_turn(
    agent: Any,
    question: str,
    answer: str,
    label: str,
    model: str,
) -> str:
    """Record a /deep turn in short-term and persistent memory with a clear cloud prefix."""
    prefixed = f"[cloud: {label} · {model}]\n{answer}".strip()
    user_text = f"/deep {question}".strip()

    memory = getattr(agent, "memory", None)
    if memory is not None:
        snapshot = tuple(memory.get_messages())
        try:
            memory.add_message(Message(role=MessageRole.USER, content=user_text))
            memory.add_message(
                Message(role=MessageRole.ASSISTANT, content=prefixed[:MAX_GENERATED_MESSAGE_LENGTH])
            )
        except Exception:
            if hasattr(memory, "restore"):
                memory.restore(snapshot)

    persistent = getattr(agent, "persistent_memory", None)
    if persistent is not None:
        try:
            persistent.store_record(
                category="conversation",
                content=f"User: {user_text}\nAssistant: {prefixed}",
                metadata={"role": "assistant"},
            )
        except Exception:
            pass
    return prefixed
