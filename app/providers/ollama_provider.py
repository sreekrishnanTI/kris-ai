"""Local Ollama AI Provider for KRIS AI.

Integrates with locally hosted Ollama instances via its HTTP REST API (http://localhost:11434),
enabling private, offline, GPU/CPU-powered AI execution without cloud dependencies or API keys.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable, Optional

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.providers.base import (
    AIProvider,
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderRateLimitError,
    ProviderResponse,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ToolCallRequest,
    extract_retry_after,
)

logger = get_logger("provider.ollama")

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "llama3.2"
# Local models on a small GPU write ~6-7 words/s, so a long answer needs minutes, not 60 s
DEFAULT_TIMEOUT_SECONDS = 180.0
# Ollama defaults to a 4096-token context on small GPUs; reading a multi-part document
# overflows that and the model runs out of room before answering.
CONTEXT_TOKENS = 8192

# Bounded conservative retry policy for transient server errors
MAX_REQUEST_ATTEMPTS = 2
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5
RETRYABLE_HTTP_STATUSES = {500, 502, 503}

NO_TOOLS_NOTICE = (
    "IMPORTANT: The current model cannot call tools, so you cannot save notes, to-dos or reminders, "
    "or read them. Never say you did. If the user asks for one, tell them to use the commands "
    "/note, /todo, /remind <text> @ <when>, /today, or to switch to a model that supports tools."
)
MAX_RATE_LIMIT_RETRY_SECONDS = 2.0


class OllamaProvider(AIProvider):
    """Local Ollama AI Provider supporting local GPU/CPU model inference and tool calling.
    
    Security & Architecture Guarantees:
    - Zero third-party runtime dependencies (standard library urllib.request).
    - Zero external network egress; all requests stay on localhost / local private network.
    - No API keys required.
    - Bounded request timeouts to prevent indefinite hangs if local model stalls.
    - Structured tool calling using Ollama /api/chat tool declarations.
    """

    def __init__(
        self,
        model: str = DEFAULT_OLLAMA_MODEL,
        settings: Optional[Settings] = None,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(model=model, settings=settings)
        # Allow environment override for base_url (e.g. remote LAN Ollama server)
        configured_url = os.getenv("OLLAMA_BASE_URL") or base_url
        self.base_url: str = configured_url.rstrip("/")
        self.timeout: float = max(1.0, float(timeout))
        # Set by the web app for one turn: receives the reply text piece by piece as it is written
        self.on_token: Optional[Callable[[str], None]] = None
        # Remembered per provider instance if the model/server rejects the "think" field
        self._think_unsupported: bool = False

    def _should_disable_thinking(self) -> bool:
        """Return True when payload should include 'think': False."""
        if self._think_unsupported:
            return False
        return os.getenv("OLLAMA_THINK", "false").strip().lower() not in {"true", "1", "yes"}

    def __repr__(self) -> str:
        return (
            f"OllamaProvider("
            f"model={self.model!r}, "
            f"base_url={self.base_url!r}, "
            f"timeout={self.timeout}"
            f")"
        )

    def _convert_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        """Convert KRIS Message objects into Ollama /api/chat format."""
        formatted: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.role.value
            formatted.append({"role": role, "content": msg.content})
        return formatted

    def _convert_tools(
        self, tools: Optional[list[dict[str, Any]]]
    ) -> Optional[list[dict[str, Any]]]:
        """Convert KRIS tool definitions into Ollama tools format."""
        if not tools:
            return None

        ollama_tools: list[dict[str, Any]] = []
        for tool_def in tools:
            name = tool_def.get("name")
            if not name:
                continue

            ollama_tools.append({
                "type": "function",
                "function": {
                    "name": name,
                    "description": tool_def.get("description", ""),
                    "parameters": tool_def.get("input_schema", {"type": "object", "properties": {}}),
                },
            })

        return ollama_tools if ollama_tools else None

    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ProviderResponse:
        """Query local Ollama server and parse text or tool call responses.
        
        Raises:
            InvalidRequestError: If input messages violate boundaries.
            ProviderUnavailableError: If Ollama is not installed, not running, or timed out.
        """
        self.validate_messages(messages)

        formatted_messages = self._convert_messages(messages)
        ollama_tools = self._convert_tools(tools)

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": formatted_messages,
            "stream": False,
            "options": {"num_ctx": CONTEXT_TOKENS},
        }
        if self._should_disable_thinking():
            payload["think"] = False
        if ollama_tools:
            payload["tools"] = ollama_tools
        # Plain replies are streamed so the user sees words at once; tool decisions are not
        payload["stream"] = self.on_token is not None and not ollama_tools

        request_body = json.dumps(payload).encode("utf-8")
        endpoint_url = f"{self.base_url}/api/chat"

        headers = {
            "Content-Type": "application/json; charset=utf-8",
        }

        raw_json: dict[str, Any]
        transient_attempt = 1
        max_total_attempts = MAX_REQUEST_ATTEMPTS + 2  # allow one think fallback + one tools fallback
        for _ in range(max_total_attempts):
            req = urllib.request.Request(
                url=endpoint_url,
                data=request_body,
                headers=headers,
                method="POST",
            )

            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    if payload["stream"]:
                        raw_json = self._read_stream(resp)
                    else:
                        resp_bytes = resp.read()
                        raw_json = json.loads(resp_bytes.decode("utf-8"))
                    break
            except urllib.error.HTTPError as http_err:
                try:
                    raw_err = ""
                    try:
                        raw_err = http_err.read().decode("utf-8")
                    except Exception:
                        pass
                    from app.memory.base import scrub_secrets
                    raw_err = scrub_secrets(raw_err.strip())
                    if len(raw_err) > 300:
                        raw_err = raw_err[:300] + "..."

                    # Transient server errors: retry at most once
                    if http_err.code in RETRYABLE_HTTP_STATUSES and transient_attempt < MAX_REQUEST_ATTEMPTS:
                        try:
                            logger.warning(
                                "Transient Ollama server error (HTTP %d) on attempt %d/%d; retrying in %.1fs...",
                                http_err.code,
                                transient_attempt,
                                MAX_REQUEST_ATTEMPTS,
                                DEFAULT_RETRY_BACKOFF_SECONDS,
                            )
                        except Exception:
                            pass
                        transient_attempt += 1
                        time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS)
                        continue

                    if http_err.code == 400 and "think" in raw_err.lower() and "think" in payload:
                        # Model/server does not support the "think" field; remember and retry once without it
                        logger.info(
                            "Ollama model '%s' does not support 'think' field. Retrying without it.",
                            self.model,
                        )
                        self._think_unsupported = True
                        payload.pop("think", None)
                        request_body = json.dumps(payload).encode("utf-8")
                        continue

                    if http_err.code == 400 and "does not support tools" in raw_err and payload.get("tools"):
                        # Model lacks native function calling metadata; fallback to plain conversational inference
                        logger.info(
                            "Ollama model '%s' does not support tools. Retrying without tools payload.",
                            self.model,
                        )
                        payload.pop("tools", None)
                        # Without this the model claims to have saved reminders/notes that do not exist
                        payload["messages"] = payload["messages"] + [{
                            "role": "system",
                            "content": NO_TOOLS_NOTICE,
                        }]
                        request_body = json.dumps(payload).encode("utf-8")
                        continue

                    if http_err.code == 404:
                        raise ProviderUnavailableError(
                            f"Ollama model '{self.model}' not found on local instance. "
                            f"If you already downloaded it, check Ollama's model location setting; "
                            f"otherwise run 'ollama pull {self.model}'."
                        ) from http_err
                    elif http_err.code == 429:
                        retry_after = extract_retry_after(
                            getattr(http_err, "headers", None) or getattr(http_err, "hdrs", None)
                        )
                        if (
                            transient_attempt < MAX_REQUEST_ATTEMPTS
                            and retry_after is not None
                            and 0.0 <= retry_after <= MAX_RATE_LIMIT_RETRY_SECONDS
                        ):
                            try:
                                logger.warning(
                                    "Transient Ollama rate limit (HTTP 429) on attempt %d/%d; retrying in %.1fs...",
                                    transient_attempt,
                                    MAX_REQUEST_ATTEMPTS,
                                    retry_after,
                                )
                            except Exception:
                                pass
                            transient_attempt += 1
                            time.sleep(retry_after)
                            continue

                        raise ProviderRateLimitError(
                            "Ollama rate limit exceeded (HTTP 429).",
                            retry_after=retry_after,
                        ) from http_err
                    else:
                        raise ProviderUnavailableError(
                            f"Ollama server error (HTTP {http_err.code}): {raw_err}"
                        ) from http_err
                finally:
                    try:
                        http_err.close()
                    except Exception:
                        pass
            except urllib.error.URLError as url_err:
                reason_str = str(url_err.reason)
                if "timed out" in reason_str.lower():
                    raise ProviderTimeoutError(
                        f"Ollama request timed out after {self.timeout}s.",
                        timeout=self.timeout,
                    ) from url_err
                if "refused" in reason_str.lower() or "connect" in reason_str.lower():
                    raise ProviderUnavailableError(
                        f"Local Ollama service is not reachable at {self.base_url}. "
                        "Ensure Ollama is installed and running ('ollama serve')."
                    ) from url_err
                raise ProviderUnavailableError(
                    f"Ollama network error: {reason_str}"
                ) from url_err
            except TimeoutError as to_err:
                raise ProviderTimeoutError(
                    f"Ollama request timed out after {self.timeout}s.",
                    timeout=self.timeout,
                ) from to_err
            except json.JSONDecodeError as json_err:
                raise ProviderUnavailableError(
                    f"Ollama returned invalid JSON: {json_err}"
                ) from json_err
            except Exception as exc:
                if getattr(exc, "stops_stream", False):
                    raise  # Stop pressed while streaming: keep the signal so callers report "stopped"
                raise ProviderUnavailableError(
                    f"Unexpected Ollama failure: {type(exc).__name__}: {exc}"
                ) from exc

        return self._parse_ollama_response(raw_json)

    def _read_stream(self, resp: Any) -> dict[str, Any]:
        """Read Ollama's line-by-line stream, passing each text piece on; returns the joined reply.

        The timeout applies to each piece, so a long answer is never cut off while it is being written.
        """
        pieces: list[str] = []
        last: dict[str, Any] = {}
        for line in resp:
            if not line.strip():
                continue
            last = json.loads(line.decode("utf-8"))
            if last.get("error"):
                return last
            piece = (last.get("message") or {}).get("content") or ""
            if piece:
                pieces.append(piece)
                try:
                    self.on_token(piece)
                except Exception as exc:
                    if getattr(exc, "stops_stream", False):
                        raise  # the user pressed Stop: close the stream so Ollama stops writing
                    # otherwise the page went away; finish the reply so it is still saved
            if last.get("done"):
                break
        message = dict(last.get("message") or {"role": "assistant"})
        message["content"] = "".join(pieces)
        return {**last, "message": message}

    def _parse_ollama_response(self, raw_json: dict[str, Any]) -> ProviderResponse:
        """Parse Ollama response payload into structured ProviderResponse."""
        if not isinstance(raw_json, dict):
            raise ProviderUnavailableError("Ollama returned non-dictionary response.")

        if "error" in raw_json and raw_json["error"]:
            from app.memory.base import scrub_secrets
            err_val = raw_json["error"]
            err_msg = scrub_secrets(str(err_val).strip())
            if len(err_msg) > 300:
                err_msg = err_msg[:300] + "..."
            raise ProviderUnavailableError(f"Ollama server error: {err_msg}")

        message_obj = raw_json.get("message", {})
        content_text = message_obj.get("content", "") or ""
        tool_calls_raw = message_obj.get("tool_calls", [])

        tool_calls: list[ToolCallRequest] = []
        if isinstance(tool_calls_raw, list):
            for tc in tool_calls_raw:
                func = tc.get("function", {})
                name = func.get("name", "").strip()
                args = func.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}
                if not isinstance(args, dict):
                    args = {}

                call_id = f"call_ol_{uuid.uuid4().hex[:8]}"
                tool_calls.append(
                    ToolCallRequest(
                        id=call_id,
                        name=name,
                        arguments=args,
                    )
                )

        finish_reason = "tool_calls" if tool_calls else ("stop" if raw_json.get("done") else "stop")

        # Parse usage tokens if available
        prompt_tokens = int(raw_json.get("prompt_eval_count", 0))
        completion_tokens = int(raw_json.get("eval_count", 0))
        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }

        return ProviderResponse(
            content=content_text.strip(),
            model=self.model,
            finish_reason=finish_reason,
            tool_calls=tool_calls,
            usage=usage,
        )

    def check_status(self) -> dict[str, Any]:
        """Return read-only provider configuration and reachability status without invoking generation."""
        endpoint = self.base_url
        reachability = "not checked"
        try:
            req = urllib.request.Request(
                f"{endpoint}/api/tags",
                headers={"User-Agent": "KRIS-AI-HealthCheck"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                if resp.status == 200:
                    reachability = "reachable (daemon responding at endpoint)"
                else:
                    reachability = f"endpoint returned HTTP {resp.status}"
        except urllib.error.URLError:
            reachability = "unreachable (connection refused or daemon offline)"
        except Exception:
            reachability = "unreachable (check failed)"

        return {
            "configured": True,
            "configuration_status": f"configured (endpoint: {endpoint})",
            "reachability_status": reachability,
        }
