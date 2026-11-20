"""Google Gemini AI Provider for KRIS AI.

Integrates with the Google Gemini API (v1beta REST API) using Python's standard library
(urllib.request), preserving zero-dependency architecture, strict credential isolation,
defensive secret masking, and structured function/tool calling.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Optional

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.providers.base import (
    AIProvider,
    ContentFilterError,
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

logger = get_logger("provider.gemini")

# Standard Gemini API endpoint
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL = "gemini-1.5-flash"
DEFAULT_TIMEOUT_SECONDS = 30.0

# Bounded conservative retry policy for transient server errors
MAX_REQUEST_ATTEMPTS = 2
DEFAULT_RETRY_BACKOFF_SECONDS = 0.5
RETRYABLE_HTTP_STATUSES = {500, 502, 503}
MAX_RATE_LIMIT_RETRY_SECONDS = 2.0


def _schema_type_to_gemini(schema_type: Any) -> str:
    """Normalize JSON schema type strings to uppercase Gemini OpenAPI types."""
    if not isinstance(schema_type, str):
        return "OBJECT"
    normalized = schema_type.strip().upper()
    valid_types = {"STRING", "INTEGER", "NUMBER", "BOOLEAN", "ARRAY", "OBJECT"}
    return normalized if normalized in valid_types else "STRING"


def _clean_schema_for_gemini(schema: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Convert standard JSON Schema to Gemini OpenAPI-compatible parameters schema.
    
    Strips non-standard properties (such as additionalProperties) and normalizes types.
    """
    if not schema or not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}

    result: dict[str, Any] = {
        "type": _schema_type_to_gemini(schema.get("type", "object")),
    }

    if "description" in schema and isinstance(schema["description"], str):
        result["description"] = schema["description"]

    if "properties" in schema and isinstance(schema["properties"], dict):
        cleaned_props: dict[str, Any] = {}
        for prop_name, prop_def in schema["properties"].items():
            if isinstance(prop_def, dict):
                cleaned_props[prop_name] = _clean_schema_for_gemini(prop_def)
            else:
                cleaned_props[prop_name] = {"type": "STRING"}
        result["properties"] = cleaned_props
    elif result["type"] == "OBJECT":
        result["properties"] = {}

    if "required" in schema and isinstance(schema["required"], list):
        result["required"] = [str(r) for r in schema["required"] if isinstance(r, str)]

    if "items" in schema and isinstance(schema["items"], dict):
        result["items"] = _clean_schema_for_gemini(schema["items"])

    return result


class GeminiProvider(AIProvider):
    """Google Gemini AI Provider implementing structured tool calling.
    
    Security & Architecture Guarantees:
    - Zero third-party runtime dependencies (uses Python standard library urllib).
    - API keys are injected exclusively via headers (never in URL query params).
    - API keys are masked in __repr__ and scrubbed from all error messages and exceptions.
    - Provider outputs are strictly structured into ProviderResponse and ToolCallRequest.
    - Network calls are bounded by strict configurable timeouts.
    """

    def __init__(
        self,
        model: str = DEFAULT_GEMINI_MODEL,
        api_key: Optional[str] = None,
        settings: Optional[Settings] = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        base_url: str = DEFAULT_GEMINI_BASE_URL,
    ) -> None:
        """Initialize GeminiProvider with validated credentials and configuration.
        
        Args:
            model: Gemini model identifier (e.g. 'gemini-1.5-flash').
            api_key: Secret API key. If omitted, resolved from environment.
            settings: Optional Settings container.
            timeout: Maximum network request timeout in seconds.
            base_url: Base REST API URL for Google Generative Language service.
            
        Raises:
            InvalidRequestError: If no valid API key can be resolved.
        """
        super().__init__(model=model, settings=settings)
        
        resolved_key = (
            api_key
            or (self.settings.ai_api_key if self.settings else None)
            or os.getenv("GEMINI_API_KEY")
            or os.getenv("AI_API_KEY")
        )
        if not resolved_key or not resolved_key.strip():
            raise InvalidRequestError(
                "Gemini API key is required. Set GEMINI_API_KEY or AI_API_KEY in the environment."
            )

        self._api_key: str = resolved_key.strip()
        self.timeout: float = max(1.0, float(timeout))
        self.base_url: str = base_url.rstrip("/")

    def __repr__(self) -> str:
        """Safe representation masking sensitive credentials."""
        return (
            f"GeminiProvider("
            f"model={self.model!r}, "
            f"api_key='***REDACTED***', "
            f"timeout={self.timeout}"
            f")"
        )

    def _sanitize(self, message: str) -> str:
        """Remove occurrences of the secret API key from log/error text."""
        if not message or not isinstance(message, str):
            return ""
        if self._api_key and self._api_key in message:
            return message.replace(self._api_key, "[REDACTED]")
        return message

    def _convert_messages_to_gemini(
        self, messages: list[Message]
    ) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
        """Convert KRIS Messages into Gemini system instructions and content turns.
        
        Merges adjacent turns with the same role to conform to Gemini turn structure.
        """
        system_chunks: list[str] = []
        contents: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == MessageRole.SYSTEM:
                system_chunks.append(msg.content)
            elif msg.role == MessageRole.USER:
                part = {"text": msg.content}
                if contents and contents[-1]["role"] == "user":
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
            elif msg.role == MessageRole.ASSISTANT:
                part = {"text": msg.content}
                if contents and contents[-1]["role"] == "model":
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "model", "parts": [part]})
            elif msg.role == MessageRole.TOOL:
                # In Gemini, functionResponse is delivered under the 'function' role
                tool_data: Any
                try:
                    tool_data = json.loads(msg.content)
                except Exception:
                    tool_data = {"output": msg.content}

                part = {
                    "functionResponse": {
                        "name": msg.name or "tool",
                        "response": tool_data if isinstance(tool_data, dict) else {"output": tool_data},
                    }
                }
                contents.append({"role": "function", "parts": [part]})

        system_instruction = (
            {"parts": [{"text": "\n\n".join(system_chunks)}]}
            if system_chunks
            else None
        )

        if not contents:
            contents.append({"role": "user", "parts": [{"text": "Hello"}]})

        return system_instruction, contents

    def _convert_tools_to_gemini(
        self, tools: Optional[list[dict[str, Any]]]
    ) -> Optional[list[dict[str, Any]]]:
        """Convert KRIS tool definitions into Gemini functionDeclarations."""
        if not tools:
            return None

        declarations: list[dict[str, Any]] = []
        for tool_def in tools:
            name = tool_def.get("name")
            description = tool_def.get("description", "")
            if not name:
                continue

            input_schema = tool_def.get("input_schema", {})
            parameters = _clean_schema_for_gemini(input_schema)

            declarations.append({
                "name": name,
                "description": description,
                "parameters": parameters,
            })

        if not declarations:
            return None

        return [{"functionDeclarations": declarations}]

    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ProviderResponse:
        """Generate response and structured tool calls from Google Gemini API.
        
        Args:
            messages: List of chronological conversation messages.
            tools: Optional tool definitions available for the model to invoke.
            
        Returns:
            ProviderResponse: Structured model response or tool calls.
            
        Raises:
            InvalidRequestError: On validation errors or HTTP 400 from Gemini.
            ProviderUnavailableError: On authentication, rate limits, timeouts, or network failures.
        """
        self.validate_messages(messages)

        system_instruction, contents = self._convert_messages_to_gemini(messages)
        gemini_tools = self._convert_tools_to_gemini(tools)

        payload: dict[str, Any] = {"contents": contents}
        if system_instruction:
            payload["systemInstruction"] = system_instruction
        if gemini_tools:
            payload["tools"] = gemini_tools

        request_body = json.dumps(payload).encode("utf-8")
        endpoint_url = f"{self.base_url}/models/{self.model}:generateContent"

        # Pass credential securely in header, never in the URL query string
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "x-goog-api-key": self._api_key,
        }

        raw_json: dict[str, Any]
        for attempt in range(1, MAX_REQUEST_ATTEMPTS + 1):
            req = urllib.request.Request(
                url=endpoint_url,
                data=request_body,
                headers=headers,
                method="POST",
            )

            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp_bytes = resp.read()
                    raw_json = json.loads(resp_bytes.decode("utf-8"))
                    break
            except urllib.error.HTTPError as http_err:
                try:
                    raw_err_body = ""
                    try:
                        raw_err_body = http_err.read().decode("utf-8")
                    except Exception:
                        pass
                    sanitized_body = self._sanitize(raw_err_body)

                    # Transient server errors: retry at most once
                    if http_err.code in RETRYABLE_HTTP_STATUSES and attempt < MAX_REQUEST_ATTEMPTS:
                        try:
                            logger.warning(
                                "Transient Gemini API server error (HTTP %d) on attempt %d/%d; retrying in %.1fs...",
                                http_err.code,
                                attempt,
                                MAX_REQUEST_ATTEMPTS,
                                DEFAULT_RETRY_BACKOFF_SECONDS,
                            )
                        except Exception:
                            pass
                        time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS)
                        continue

                    if http_err.code == 400:
                        raise InvalidRequestError(
                            f"Gemini API bad request (HTTP 400): {sanitized_body}"
                        ) from http_err
                    elif http_err.code in (401, 403):
                        raise ProviderUnavailableError(
                            "Gemini API authentication failed. Verify API credentials."
                        ) from http_err
                    elif http_err.code == 429:
                        retry_after = extract_retry_after(
                            getattr(http_err, "headers", None) or getattr(http_err, "hdrs", None)
                        )
                        if (
                            attempt < MAX_REQUEST_ATTEMPTS
                            and retry_after is not None
                            and 0.0 <= retry_after <= MAX_RATE_LIMIT_RETRY_SECONDS
                        ):
                            try:
                                logger.warning(
                                    "Transient Gemini API rate limit (HTTP 429) on attempt %d/%d; retrying in %.1fs...",
                                    attempt,
                                    MAX_REQUEST_ATTEMPTS,
                                    retry_after,
                                )
                            except Exception:
                                pass
                            time.sleep(retry_after)
                            continue

                        raise ProviderRateLimitError(
                            "Gemini API rate limit exceeded.",
                            retry_after=retry_after,
                        ) from http_err
                    else:
                        raise ProviderUnavailableError(
                            f"Gemini API service error (HTTP {http_err.code}): {sanitized_body}"
                        ) from http_err
                finally:
                    try:
                        http_err.close()
                    except Exception:
                        pass
            except urllib.error.URLError as url_err:
                reason_str = self._sanitize(str(url_err.reason))
                if "timed out" in reason_str.lower():
                    raise ProviderTimeoutError(
                        f"Gemini API request timed out after {self.timeout}s.",
                        timeout=self.timeout,
                    ) from url_err
                raise ProviderUnavailableError(
                    f"Gemini API network connection failed: {reason_str}"
                ) from url_err
            except TimeoutError as to_err:
                raise ProviderTimeoutError(
                    f"Gemini API request timed out after {self.timeout}s.",
                    timeout=self.timeout,
                ) from to_err
            except json.JSONDecodeError as json_err:
                raise ProviderUnavailableError(
                    f"Gemini API returned invalid JSON payload: {self._sanitize(str(json_err))}"
                ) from json_err
            except Exception as exc:
                sanitized_exc = self._sanitize(str(exc))
                raise ProviderUnavailableError(
                    f"Unexpected Gemini client failure: {sanitized_exc}"
                ) from exc

        return self._parse_gemini_response(raw_json)

    def _parse_gemini_response(self, raw_json: dict[str, Any]) -> ProviderResponse:
        """Parse Gemini JSON response payload into a structured ProviderResponse."""
        if not isinstance(raw_json, dict):
            raise ProviderUnavailableError("Gemini API returned unexpected non-dictionary response.")

        candidates = raw_json.get("candidates")
        if not candidates or not isinstance(candidates, list):
            # Check if request was blocked by prompt filters
            prompt_feedback = raw_json.get("promptFeedback", {})
            block_reason = prompt_feedback.get("blockReason")
            if block_reason:
                raise ContentFilterError(
                    f"Gemini blocked prompt execution: {block_reason}."
                )
            raise ProviderUnavailableError("Gemini API returned no response candidates.")

        candidate = candidates[0]
        finish_reason_raw = str(candidate.get("finishReason", "STOP")).upper()
        if finish_reason_raw in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}:
            raise ContentFilterError(
                f"Gemini generation blocked by content policy: finishReason={finish_reason_raw}."
            )

        content_block = candidate.get("content", {})
        parts = content_block.get("parts", [])

        text_pieces: list[str] = []
        tool_calls: list[ToolCallRequest] = []

        for part in parts:
            if not isinstance(part, dict):
                continue
            if "text" in part and isinstance(part["text"], str):
                text_pieces.append(part["text"])
            if "functionCall" in part and isinstance(part["functionCall"], dict):
                fc = part["functionCall"]
                name = fc.get("name", "").strip()
                args = fc.get("args") or {}
                if not isinstance(args, dict):
                    args = {}
                call_id = f"call_{uuid.uuid4().hex[:8]}"
                tool_calls.append(
                    ToolCallRequest(
                        id=call_id,
                        name=name,
                        arguments=args,
                    )
                )

        combined_text = "\n".join(text_pieces).strip()
        finish_reason = finish_reason_raw.lower()
        if tool_calls:
            finish_reason = "tool_calls"

        # Parse usage metadata if available
        usage_meta = raw_json.get("usageMetadata", {})
        usage: Optional[dict[str, int]] = None
        if isinstance(usage_meta, dict) and usage_meta:
            usage = {
                "prompt_tokens": int(usage_meta.get("promptTokenCount", 0)),
                "completion_tokens": int(usage_meta.get("candidatesTokenCount", 0)),
                "total_tokens": int(usage_meta.get("totalTokenCount", 0)),
            }

        return ProviderResponse(
            content=combined_text,
            model=self.model,
            finish_reason=finish_reason,
            tool_calls=tool_calls,
            usage=usage,
        )

    def check_status(self) -> dict[str, Any]:
        """Return read-only provider configuration and reachability status without invoking generation."""
        has_key = bool(getattr(self, "_api_key", None) and self._api_key.strip())
        config_status = "configured (API key present)" if has_key else "unconfigured (missing GEMINI_API_KEY)"
        return {
            "configured": has_key,
            "configuration_status": config_status,
            "reachability_status": "not checked (remote API; quota preserved)",
        }
