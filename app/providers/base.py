"""Base abstractions and contracts for AI Providers in KRIS AI.

Defines the core provider contract, message structure, structured responses,
and provider-specific exception hierarchies.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from app.core.config import Settings, get_settings


class MessageRole(str, Enum):
    """Standardized roles for conversation participants."""
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ProviderError(Exception):
    """Base exception for all AI provider errors.
    
    Security note: Exception messages must never reveal raw API keys or secrets.
    """
    pass


class InvalidRequestError(ProviderError):
    """Raised when request payload or message sequence violates validation constraints."""
    pass


class ProviderUnavailableError(ProviderError):
    """Raised when the downstream provider fails, is unreachable, or encounters an outage."""
    pass


@dataclass(frozen=True)
class ToolCallRequest:
    """Structured representation of a model-requested tool invocation.
    
    Reserved for future tool execution phases.
    """
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id or not self.id.strip():
            raise InvalidRequestError("ToolCallRequest 'id' cannot be empty.")
        if not self.name or not self.name.strip():
            raise InvalidRequestError("ToolCallRequest 'name' cannot be empty.")
        if not isinstance(self.arguments, dict):
            raise InvalidRequestError(
                f"ToolCallRequest 'arguments' must be a dictionary, got {type(self.arguments).__name__}."
            )


@dataclass(frozen=True)
class Message:
    """Immutable, strongly typed conversation message.
    
    Attributes:
        role: The participant role (system, user, assistant, tool).
        content: The text payload of the message.
        name: Optional identifier (e.g. tool name or user alias).
    """
    role: MessageRole
    content: str
    name: Optional[str] = None

    def __init__(self, role: MessageRole | str, content: str, name: Optional[str] = None) -> None:
        # Validate and normalize role
        if isinstance(role, str):
            try:
                normalized_role = MessageRole(role.strip().lower())
            except ValueError:
                valid_roles = [r.value for r in MessageRole]
                raise InvalidRequestError(
                    f"Invalid message role: '{role}'. Must be one of {valid_roles}."
                )
        elif isinstance(role, MessageRole):
            normalized_role = role
        else:
            raise InvalidRequestError(f"Role must be a string or MessageRole, got {type(role).__name__}.")

        # Validate content
        if not isinstance(content, str):
            raise InvalidRequestError(f"Message content must be a string, got {type(content).__name__}.")

        cleaned_content = content.strip()
        if not cleaned_content:
            raise InvalidRequestError("Message content cannot be empty or purely whitespace.")

        # Assign values to frozen dataclass
        object.__setattr__(self, "role", normalized_role)
        object.__setattr__(self, "content", cleaned_content)
        object.__setattr__(self, "name", name.strip() if name and name.strip() else None)

    def to_dict(self) -> dict[str, Any]:
        """Convert message to provider-compatible dictionary representation."""
        data: dict[str, Any] = {
            "role": self.role.value,
            "content": self.content,
        }
        if self.name:
            data["name"] = self.name
        return data


@dataclass(frozen=True)
class ProviderResponse:
    """Structured response from an AI provider.
    
    Separates standard conversational output from tool calls and execution metadata.
    """
    content: str
    model: str
    finish_reason: str = "stop"
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    usage: Optional[dict[str, int]] = None

    @property
    def has_tool_calls(self) -> bool:
        """Indicates whether the response includes tool invocation requests."""
        return len(self.tool_calls) > 0

    @property
    def is_success(self) -> bool:
        """Indicates whether the response finished normally."""
        return self.finish_reason in {"stop", "tool_calls"}


class AIProvider(ABC):
    """Abstract Base Class for all AI model providers.
    
    Isolates the core agent logic from specific commercial SDKs or model implementations.
    """

    def __init__(self, model: str, settings: Optional[Settings] = None) -> None:
        self.model = model
        self.settings = settings or get_settings()

    def validate_messages(self, messages: list[Message]) -> None:
        """Validate input message sequence against boundary and DoS limits.
        
        Raises:
            InvalidRequestError: If sequence is empty, exceeds limits, or contains invalid items.
        """
        if not isinstance(messages, list):
            raise InvalidRequestError(f"Expected a list of Message objects, got {type(messages).__name__}.")

        if not messages:
            raise InvalidRequestError("Message sequence cannot be empty.")

        max_messages = self.settings.max_short_term_messages
        if len(messages) > max_messages:
            raise InvalidRequestError(
                f"Message count ({len(messages)}) exceeds maximum allowed limit ({max_messages})."
            )

        max_length = self.settings.max_input_length
        for idx, msg in enumerate(messages):
            if not isinstance(msg, Message):
                raise InvalidRequestError(
                    f"Item at index {idx} is not a Message instance (got {type(msg).__name__})."
                )
            if len(msg.content) > max_length:
                raise InvalidRequestError(
                    f"Message at index {idx} exceeds maximum input length of {max_length} characters "
                    f"({len(msg.content)} characters)."
                )

    @abstractmethod
    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ProviderResponse:
        """Generate a response from the model given a sequence of messages and optional tools.
        
        Args:
            messages: List of conversation messages in chronological order.
            tools: Optional list of tool schemas available for the model to invoke.
            
        Returns:
            ProviderResponse: Structured model output.
            
        Raises:
            InvalidRequestError: If the input messages fail validation.
            ProviderUnavailableError: If the downstream service encounters an error.
        """
        pass
