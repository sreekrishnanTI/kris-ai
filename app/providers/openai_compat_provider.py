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
from typing import Any, Callable, Optional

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
MAX_REQUEST_ATTEMPTS = 2
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5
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


class OpenAICompatibleProvider(AIProvider):
    """OpenAI-compatible /chat/completions provider with SSE streaming and secret scrubbing."""

    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str = "",
        settings: Optional[Settings] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        validated_model = validate_cloud_model(model)
        validated_url = validate_cloud_base_url(base_url)
        super().__init__(model=validated_model, settings=settings)

        self.base_url: str = validated_url
        self._api_key: str = (api_key or "").strip()
        self.timeout: float = max(1.0, float(timeout))
        self.on_token: Optional[Callable[[str], None]] = None

    def __repr__(self) -> str:
        masked = "***REDACTED***" if self._api_key else ""
        return (
            f"OpenAICompatibleProvider("
            f"model={self.model!r}, "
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
    ) -> ProviderResponse:
        """Send chat completion request to OpenAI-compatible endpoint (tools never sent)."""
        self.validate_messages(messages)
        formatted_messages = self._convert_messages(messages)

        stream = self.on_token is not None
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": formatted_messages,
            "stream": stream,
        }
        request_body = json.dumps(payload).encode("utf-8")
        endpoint_url = f"{self.base_url}/chat/completions"

        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        for attempt in range(1, MAX_REQUEST_ATTEMPTS + 1):
            req = urllib.request.Request(
                url=endpoint_url,
                data=request_body,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    if stream:
                        resp_headers = getattr(resp, "headers", None)
                        ctype = (resp_headers.get("Content-Type", "") if resp_headers else "").lower()
                        if "application/json" in ctype and "text/event-stream" not in ctype:
                            raw_json = json.loads(resp.read().decode("utf-8"))
                            parsed = self._parse_response(raw_json)
                            if parsed.content and self.on_token is not None:
                                try:
                                    self.on_token(parsed.content)
                                except Exception as exc:
                                    if getattr(exc, "stops_stream", False):
                                        raise
                            return parsed
                        return self._read_sse_stream(resp)
                    raw_bytes = resp.read()
                    raw_json = json.loads(raw_bytes.decode("utf-8"))
                    return self._parse_response(raw_json)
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

                    if 500 <= http_err.code < 600 and attempt < MAX_REQUEST_ATTEMPTS:
                        logger.warning(
                            "Transient cloud server error (HTTP %d) on attempt %d/%d; retrying...",
                            http_err.code,
                            attempt,
                            MAX_REQUEST_ATTEMPTS,
                        )
                        time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS)
                        continue

                    if http_err.code in (401, 403):
                        raise ProviderAuthenticationError(
                            "Cloud provider authentication failed. Check KRIS_CLOUD_API_KEY."
                        ) from http_err

                    if http_err.code == 429:
                        retry_after = extract_retry_after(
                            getattr(http_err, "headers", None) or getattr(http_err, "hdrs", None)
                        )
                        raise ProviderRateLimitError(
                            "Cloud provider rate limit exceeded (HTTP 429).",
                            retry_after=retry_after,
                        ) from http_err

                    if http_err.code == 400:
                        raise InvalidRequestError(
                            f"Cloud provider rejected request (HTTP 400): {safe_err}"
                        ) from http_err

                    raise ProviderUnavailableError(
                        f"Cloud provider error (HTTP {http_err.code}): {safe_err}"
                    ) from http_err
                finally:
                    try:
                        http_err.close()
                    except Exception:
                        pass
            except urllib.error.URLError as url_err:
                reason = self._sanitize(str(url_err.reason))
                if "timed out" in reason.lower():
                    raise ProviderTimeoutError(
                        f"Cloud provider request timed out after {self.timeout}s.",
                        timeout=self.timeout,
                    ) from url_err
                raise ProviderUnavailableError(
                    f"Could not reach cloud provider at {self.base_url}: {reason}"
                ) from url_err
            except TimeoutError as to_err:
                raise ProviderTimeoutError(
                    f"Cloud provider request timed out after {self.timeout}s.",
                    timeout=self.timeout,
                ) from to_err
            except json.JSONDecodeError as json_err:
                raise ProviderUnavailableError(
                    f"Cloud provider returned invalid JSON: {self._sanitize(str(json_err))}"
                ) from json_err
            except Exception as exc:
                if getattr(exc, "stops_stream", False):
                    raise
                if isinstance(exc, (InvalidRequestError, ProviderUnavailableError)):
                    raise
                raise ProviderUnavailableError(
                    f"Unexpected cloud provider error: {type(exc).__name__}: {self._sanitize(str(exc))}"
                ) from exc

        raise ProviderUnavailableError("Cloud provider request failed after retries.")

    def _read_sse_stream(self, resp: Any) -> ProviderResponse:
        """Read Server-Sent Events ('data: ...' lines ending with '[DONE]')."""
        pieces: list[str] = []
        finish_reason = "stop"
        usage: Optional[dict[str, int]] = None

        for raw_line in resp:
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
                raise ProviderUnavailableError(
                    f"Cloud provider stream error: {self._sanitize(str(chunk['error']))}"
                )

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
                    except Exception as exc:
                        if getattr(exc, "stops_stream", False):
                            raise

        return ProviderResponse(
            content="".join(pieces).strip(),
            model=self.model,
            finish_reason=finish_reason or "stop",
            usage=usage,
        )

    def _parse_response(self, raw_json: dict[str, Any]) -> ProviderResponse:
        """Parse non-streaming OpenAI chat completion JSON."""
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
            model=self.model,
            finish_reason=finish_reason,
            usage=usage,
        )
