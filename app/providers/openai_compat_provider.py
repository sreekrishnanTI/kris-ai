"""OpenAI-compatible HTTP AI Provider for KRIS AI (optional cloud brain).

Supports /chat/completions endpoints (such as OmniRoute on localhost or HTTPS cloud APIs)
using Python's standard library urllib. No third-party runtime dependencies.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional, Sequence

from app.core.config import Settings
from app.core.logging import get_logger
from app.memory.base import scrub_secrets
from app.providers.base import (
    AIProvider,
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponse,
    ProviderTimeoutError,
    ProviderUnavailableError,
    extract_retry_after,
)

logger = get_logger("provider.openai_compat")

DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5
MAX_FALLBACK_MODELS = 3
MAX_STREAM_TOTAL_SECONDS = 600.0  # hard cap for one streamed answer, keep-alives included
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ALLOWED_ROLES = frozenset({MessageRole.SYSTEM, MessageRole.USER, MessageRole.ASSISTANT})


def validate_cloud_base_url(base_url: str) -> str:
    """Validate and normalize base URL for the OpenAI-compatible cloud endpoint.

    Allows https:// URLs, or http:// strictly for localhost, 127.0.0.1, or [::1].
    """
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        raise InvalidRequestError("Cloud base URL cannot be empty.")

    parsed = urllib.parse.urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()

    if not host:
        raise InvalidRequestError(f"Invalid cloud base URL '{cleaned}': missing host.")
    if parsed.username or parsed.password:
        raise InvalidRequestError("Cloud base URL must not embed credentials.")

    if scheme == "https":
        return cleaned
    if scheme == "http" and host in _LOCAL_HTTP_HOSTS:
        return cleaned

    raise InvalidRequestError(
        f"Refused insecure cloud base URL '{cleaned}': must use https://, "
        "or http:// only for localhost, 127.0.0.1, or [::1]."
    )


def validate_cloud_model(model: str) -> str:
    """Validate explicit cloud model selection; refuses empty or 'auto'."""
    cleaned = (model or "").strip()
    if not cleaned:
        raise InvalidRequestError(
            "Cloud model is required (KRIS_CLOUD_MODEL cannot be empty)."
        )
    if cleaned.lower() == "auto":
        raise InvalidRequestError(
            "Cloud model 'auto' is refused: specify an explicit model so you know which provider receives your text."
        )
    return cleaned


def validate_cloud_fallback_models(
    models: Optional[Sequence[str]],
    primary_model: str = "",
) -> tuple[str, ...]:
    """Validate optional fallback models (each checked via validate_cloud_model, deduped, max 3)."""
    if not models:
        return ()
    if isinstance(models, str):
        raise InvalidRequestError("fallback_models must be a list or sequence of model names.")
    primary_clean = (primary_model or "").strip()
    deduped: list[str] = []
    seen: set[str] = {primary_clean} if primary_clean else set()
    for raw in models:
        validated = validate_cloud_model(raw)
        if validated not in seen:
            seen.add(validated)
            deduped.append(validated)
    return tuple(deduped[:MAX_FALLBACK_MODELS])


class _RetryableStreamError(ProviderUnavailableError):
    """Stream error chunk or transient failure raised before any token was emitted."""


def _short_failure_reason(exc: BaseException) -> str:
    """Return a concise sanitized failure reason for WARNING logs (no prompt/secrets)."""
    if isinstance(exc, ProviderTimeoutError):
        return "timeout"
    if isinstance(exc, ProviderRateLimitError):
        return "rate limit HTTP 429"
    code = getattr(exc, "_http_code", None)
    if code is not None:
        return f"HTTP {code}"
    if isinstance(exc, _RetryableStreamError):
        return "stream error"
    return type(exc).__name__


class OpenAICompatibleProvider(AIProvider):
    """OpenAI-compatible /chat/completions provider with SSE streaming, fallback models, and secret scrubbing."""

    supports_stop_check = True

    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str = "",
        settings: Optional[Settings] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        fallback_models: Optional[Sequence[str]] = None,
    ) -> None:
        validated_model = validate_cloud_model(model)
        validated_url = validate_cloud_base_url(base_url)
        validated_fallbacks = validate_cloud_fallback_models(fallback_models, primary_model=validated_model)
        super().__init__(model=validated_model, settings=settings)

        self.base_url: str = validated_url
        self._api_key: str = (api_key or "").strip()
        self.timeout: float = max(1.0, float(timeout))
        self.fallback_models: tuple[str, ...] = validated_fallbacks
        self.last_model_used: str = validated_model
        self.on_token: Optional[Callable[[str], None]] = None

    def __repr__(self) -> str:
        masked = "***REDACTED***" if self._api_key else ""
        return (
            f"OpenAICompatibleProvider("
            f"model={self.model!r}, "
            f"fallback_models={self.fallback_models!r}, "
            f"base_url={self.base_url!r}, "
            f"api_key={masked!r}, "
            f"timeout={self.timeout}"
            f")"
        )

    def _sanitize(self, text: str) -> str:
        """Scrub API key and common credential patterns from error/log messages."""
        if not text:
            return ""
        cleaned = str(text)
        if self._api_key and self._api_key in cleaned:
            cleaned = cleaned.replace(self._api_key, "[REDACTED_SECRET]")
        custom = [self._api_key] if self._api_key else None
        return scrub_secrets(cleaned, custom_secrets=custom)

    def _convert_messages(self, messages: list[Message]) -> list[dict[str, str]]:
        """Convert KRIS system/user/assistant messages to OpenAI chat format."""
        formatted: list[dict[str, str]] = []
        for idx, msg in enumerate(messages):
            if msg.role not in _ALLOWED_ROLES:
                raise InvalidRequestError(
                    f"Message at index {idx} has unsupported role '{msg.role.value}' for cloud provider."
                )
            formatted.append({"role": msg.role.value, "content": msg.content})
        return formatted

    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
        *,
        stop_check: Optional[Callable[[], None]] = None,
    ) -> ProviderResponse:
        """Send chat completion request to OpenAI-compatible endpoint (tools never sent).

        Retries the primary model once on stream error/5xx/429 before any token is emitted
        (timeouts skip retry), then falls back sequentially through fallback_models.
        """
        self.last_model_used = self.model
        self.validate_messages(messages)
        formatted_messages = self._convert_messages(messages)

        stream = self.on_token is not None
        endpoint_url = f"{self.base_url}/chat/completions"

        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        def _invoke_once(target_model: str) -> tuple[ProviderResponse, bool]:
            """Execute one HTTP request for target_model; returns (response, emitted_any)."""
            if stop_check is not None:
                stop_check()
            payload: dict[str, Any] = {
                "model": target_model,
                "messages": formatted_messages,
                "stream": stream,
            }
            request_body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                url=endpoint_url,
                data=request_body,
                headers=headers,
                method="POST",
            )
            emitted_flag = [False]
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    if stream:
                        resp_headers = getattr(resp, "headers", None)
                        ctype = (resp_headers.get("Content-Type", "") if resp_headers else "").lower()
                        if "application/json" in ctype and "text/event-stream" not in ctype:
                            raw_json = json.loads(resp.read().decode("utf-8"))
                            parsed = self._parse_response(raw_json, model_name=target_model)
                            if parsed.content and self.on_token is not None:
                                try:
                                    self.on_token(parsed.content)
                                    emitted_flag[0] = True
                                except Exception as exc:
                                    if getattr(exc, "stops_stream", False):
                                        raise
                            return parsed, emitted_flag[0]
                        return self._read_sse_stream(resp, target_model, emitted_flag, stop_check), emitted_flag[0]
                    raw_bytes = resp.read()
                    raw_json = json.loads(raw_bytes.decode("utf-8"))
                    return self._parse_response(raw_json, model_name=target_model), False
            except urllib.error.HTTPError as http_err:
                try:
                    raw_err = ""
                    try:
                        raw_err = http_err.read().decode("utf-8", errors="replace")
                    except Exception:
                        pass
                    safe_err = self._sanitize(raw_err.strip())
                    if len(safe_err) > 300:
                        safe_err = safe_err[:300] + "..."

                    if http_err.code in (401, 403) and "provider_not_configured" in raw_err:
                        # OmniRoute answers 401 "No active credentials for provider" when it has
                        # locked out one model or opened its circuit breaker. The key itself is
                        # fine, so go straight to the next fallback model (no same-model retry).
                        blocked = ProviderUnavailableError(
                            f"Cloud model {target_model} is blocked by the router (HTTP {http_err.code})."
                        )
                        setattr(blocked, "_http_code", http_err.code)
                        setattr(blocked, "_emitted_any", emitted_flag[0])
                        setattr(blocked, "_skip_same_model_retry", True)
                        raise blocked from http_err

                    if http_err.code in (401, 403):
                        raise ProviderAuthenticationError(
                            "Cloud provider authentication failed. Check KRIS_CLOUD_API_KEY."
                        ) from http_err

                    if http_err.code == 429:
                        retry_after = extract_retry_after(
                            getattr(http_err, "headers", None) or getattr(http_err, "hdrs", None)
                        )
                        err_429 = ProviderRateLimitError(
                            "Cloud provider rate limit exceeded (HTTP 429).",
                            retry_after=retry_after,
                        )
                        setattr(err_429, "_http_code", 429)
                        raise err_429 from http_err

                    if http_err.code == 400:
                        raise InvalidRequestError(
                            f"Cloud provider rejected request (HTTP 400): {safe_err}"
                        ) from http_err

                    err_unavail = ProviderUnavailableError(
                        f"Cloud provider error (HTTP {http_err.code}): {safe_err}"
                    )
                    setattr(err_unavail, "_http_code", http_err.code)
                    setattr(err_unavail, "_emitted_any", emitted_flag[0])
                    raise err_unavail from http_err
                finally:
                    try:
                        http_err.close()
                    except Exception:
                        pass
            except urllib.error.URLError as url_err:
                reason = self._sanitize(str(url_err.reason))
                if "timed out" in reason.lower():
                    to_exc = ProviderTimeoutError(
                        f"Cloud provider request timed out after {self.timeout}s.",
                        timeout=self.timeout,
                    )
                    setattr(to_exc, "_emitted_any", emitted_flag[0])
                    raise to_exc from url_err
                unavail_exc = ProviderUnavailableError(
                    f"Could not reach cloud provider at {self.base_url}: {reason}"
                )
                setattr(unavail_exc, "_emitted_any", emitted_flag[0])
                raise unavail_exc from url_err
            except TimeoutError as to_err:
                to_exc = ProviderTimeoutError(
                    f"Cloud provider request timed out after {self.timeout}s.",
                    timeout=self.timeout,
                )
                setattr(to_exc, "_emitted_any", emitted_flag[0])
                raise to_exc from to_err
            except json.JSONDecodeError as json_err:
                json_exc = ProviderUnavailableError(
                    f"Cloud provider returned invalid JSON: {self._sanitize(str(json_err))}"
                )
                setattr(json_exc, "_emitted_any", emitted_flag[0])
                raise json_exc from json_err
            except Exception as exc:
                if getattr(exc, "stops_stream", False):
                    raise
                if isinstance(exc, (InvalidRequestError, ProviderAuthenticationError)):
                    raise
                if isinstance(exc, ProviderUnavailableError):
                    if not hasattr(exc, "_emitted_any"):
                        setattr(exc, "_emitted_any", emitted_flag[0])
                    raise
                wrapped = ProviderUnavailableError(
                    f"Unexpected cloud provider error: {type(exc).__name__}: {self._sanitize(str(exc))}"
                )
                setattr(wrapped, "_emitted_any", emitted_flag[0])
                raise wrapped from exc

        def _is_retryable(exc: BaseException) -> bool:
            if getattr(exc, "stops_stream", False):
                return False
            if isinstance(exc, (InvalidRequestError, ProviderAuthenticationError)):
                return False
            if getattr(exc, "_emitted_any", False):
                return False
            return isinstance(exc, (ProviderUnavailableError, ProviderRateLimitError, ProviderTimeoutError))

        # Primary model attempt 1
        last_exc: Optional[BaseException] = None
        prev_model = self.model
        try:
            resp, _ = _invoke_once(self.model)
            self.last_model_used = self.model
            return resp
        except Exception as exc:
            if not _is_retryable(exc):
                raise
            last_exc = exc

        # Retry primary model once ONLY for non-timeout retryable failures (stream error / 5xx / 429)
        if not isinstance(last_exc, ProviderTimeoutError) and not getattr(
            last_exc, "_skip_same_model_retry", False
        ):
            if stop_check is not None:
                stop_check()
            logger.warning(
                "Transient cloud error (%s) on %s; retrying...",
                _short_failure_reason(last_exc),
                self.model,
            )
            time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS)
            if stop_check is not None:
                stop_check()
            try:
                resp, _ = _invoke_once(self.model)
                self.last_model_used = self.model
                return resp
            except Exception as exc:
                if not _is_retryable(exc):
                    raise
                last_exc = exc

        # Sequential single attempts across configured fallback models
        for fb_model in self.fallback_models:
            if stop_check is not None:
                stop_check()
            logger.warning(
                "cloud model %s failed (%s); trying %s",
                prev_model,
                _short_failure_reason(last_exc),
                fb_model,
            )
            prev_model = fb_model
            try:
                resp, _ = _invoke_once(fb_model)
                self.last_model_used = fb_model
                return resp
            except Exception as exc:
                if not _is_retryable(exc):
                    raise
                last_exc = exc

        assert last_exc is not None
        raise last_exc

    def _read_sse_stream(
        self,
        resp: Any,
        model_name: Optional[str] = None,
        emitted_flag: Optional[list[bool]] = None,
        stop_check: Optional[Callable[[], None]] = None,
    ) -> ProviderResponse:
        """Read Server-Sent Events ('data: ...' lines ending with '[DONE]').

        Routers such as OmniRoute send keep-alive chunks while the upstream model is busy,
        so the socket timeout alone never fires. Two clocks guard against a stream that
        never ends: no real text within self.timeout seconds (retryable, so fallback models
        can answer), and an overall cap of MAX_STREAM_TOTAL_SECONDS. Stop is checked on
        every line, keep-alives included.
        """
        target_model = model_name or self.model
        pieces: list[str] = []
        finish_reason = "stop"
        usage: Optional[dict[str, int]] = None
        started = time.monotonic()

        def _stream_timeout(limit: float, what: str) -> ProviderTimeoutError:
            exc = ProviderTimeoutError(
                f"Cloud provider {what} after {limit:g}s.",
                timeout=limit,
            )
            setattr(exc, "_emitted_any", bool(emitted_flag[0]) if emitted_flag else bool(pieces))
            return exc

        for raw_line in resp:
            if stop_check is not None:
                stop_check()
            elapsed = time.monotonic() - started
            if not pieces and elapsed > self.timeout:
                raise _stream_timeout(self.timeout, "sent no text (only keep-alives)")
            if elapsed > MAX_STREAM_TOTAL_SECONDS:
                raise _stream_timeout(MAX_STREAM_TOTAL_SECONDS, "stream did not finish")
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break

            chunk = json.loads(data_str)
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                err = _RetryableStreamError(
                    f"Cloud provider stream error: {self._sanitize(str(chunk['error']))}"
                )
                setattr(err, "_emitted_any", bool(emitted_flag[0]) if emitted_flag else bool(pieces))
                raise err

            if isinstance(chunk.get("usage"), dict):
                u = chunk["usage"]
                usage = {
                    "prompt_tokens": int(u.get("prompt_tokens", 0)),
                    "completion_tokens": int(u.get("completion_tokens", 0)),
                    "total_tokens": int(u.get("total_tokens", 0)),
                }

            choices = chunk.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                continue
            first = choices[0]
            if first.get("finish_reason"):
                finish_reason = str(first["finish_reason"])
            delta = first.get("delta") or {}
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                pieces.append(piece)
                if self.on_token is not None:
                    try:
                        self.on_token(piece)
                        if emitted_flag is not None:
                            emitted_flag[0] = True
                    except Exception as exc:
                        if getattr(exc, "stops_stream", False):
                            raise

        return ProviderResponse(
            content="".join(pieces).strip(),
            model=target_model,
            finish_reason=finish_reason or "stop",
            usage=usage,
        )

    def _parse_response(self, raw_json: dict[str, Any], model_name: Optional[str] = None) -> ProviderResponse:
        """Parse non-streaming OpenAI chat completion JSON."""
        target_model = model_name or self.model
        if not isinstance(raw_json, dict):
            raise ProviderUnavailableError("Cloud provider returned non-dictionary response.")
        if raw_json.get("error"):
            raise ProviderUnavailableError(
                f"Cloud provider error: {self._sanitize(str(raw_json['error']))}"
            )

        choices = raw_json.get("choices")
        if not choices or not isinstance(choices, list) or not isinstance(choices[0], dict):
            raise ProviderUnavailableError("Cloud provider returned no choices.")

        first = choices[0]
        message = first.get("message") or {}
        content = message.get("content") or ""
        if not isinstance(content, str):
            content = str(content)
        finish_reason = str(first.get("finish_reason") or "stop")

        usage: Optional[dict[str, int]] = None
        if isinstance(raw_json.get("usage"), dict):
            u = raw_json["usage"]
            usage = {
                "prompt_tokens": int(u.get("prompt_tokens", 0)),
                "completion_tokens": int(u.get("completion_tokens", 0)),
                "total_tokens": int(u.get("total_tokens", 0)),
            }

        return ProviderResponse(
            content=content.strip(),
            model=target_model,
            finish_reason=finish_reason,
            usage=usage,
        )
