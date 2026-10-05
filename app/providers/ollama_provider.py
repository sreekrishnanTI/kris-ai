"""Local Ollama AI Provider for KRIS AI.

Integrates with locally hosted Ollama instances via its HTTP REST API (http://localhost:11434),
enabling private, offline, GPU/CPU-powered AI execution without cloud dependencies or API keys.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Any, Optional

from app.core.config import Settings, get_settings
from app.providers.base import (
    AIProvider,
    InvalidRequestError,
    Message,
    MessageRole,
    ProviderResponse,
    ProviderUnavailableError,
    ToolCallRequest,
)

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "llama3.2"
DEFAULT_TIMEOUT_SECONDS = 60.0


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
        }
        if ollama_tools:
            payload["tools"] = ollama_tools

        request_body = json.dumps(payload).encode("utf-8")
        endpoint_url = f"{self.base_url}/api/chat"

        headers = {
            "Content-Type": "application/json; charset=utf-8",
        }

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
        except urllib.error.HTTPError as http_err:
            raw_err = ""
            try:
                raw_err = http_err.read().decode("utf-8")
            except Exception:
                pass
            if http_err.code == 404:
                raise ProviderUnavailableError(
                    f"Ollama model '{self.model}' not found on local instance. "
                    f"Run 'ollama pull {self.model}'."
                ) from http_err
            raise ProviderUnavailableError(
                f"Ollama server error (HTTP {http_err.code}): {raw_err}"
            ) from http_err
        except urllib.error.URLError as url_err:
            reason_str = str(url_err.reason)
            if "refused" in reason_str.lower() or "connect" in reason_str.lower():
                raise ProviderUnavailableError(
                    f"Local Ollama service is not reachable at {self.base_url}. "
                    "Ensure Ollama is installed and running ('ollama serve')."
                ) from url_err
            if "timed out" in reason_str.lower():
                raise ProviderUnavailableError(
                    f"Ollama request timed out after {self.timeout}s."
                ) from url_err
            raise ProviderUnavailableError(
                f"Ollama network error: {reason_str}"
            ) from url_err
        except TimeoutError as to_err:
            raise ProviderUnavailableError(
                f"Ollama request timed out after {self.timeout}s."
            ) from to_err
        except json.JSONDecodeError as json_err:
            raise ProviderUnavailableError(
                f"Ollama returned invalid JSON: {json_err}"
            ) from json_err
        except Exception as exc:
            raise ProviderUnavailableError(
                f"Unexpected Ollama failure: {type(exc).__name__}: {exc}"
            ) from exc

        return self._parse_ollama_response(raw_json)

    def _parse_ollama_response(self, raw_json: dict[str, Any]) -> ProviderResponse:
        """Parse Ollama response payload into structured ProviderResponse."""
        if not isinstance(raw_json, dict):
            raise ProviderUnavailableError("Ollama returned non-dictionary response.")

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
