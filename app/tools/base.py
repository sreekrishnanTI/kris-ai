"""Tool abstractions, autonomy levels, and baseline Level-0 tools for KRIS AI.

Defines the security boundary for tool execution, ensuring AI can only request
tools while the host application validates permissions, input schemas, and execution boundaries.
"""

from __future__ import annotations

import datetime
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, Optional

from app.core.config import Settings, get_settings


class AutonomyLevel(IntEnum):
    """Hierarchical autonomy and permission levels for tool actions.
    
    LEVEL_0 (OBSERVE): Read-only, informational, zero side effects.
    LEVEL_1 (SAFE_ACTION): Low-risk automated actions (e.g. adjust volume).
    LEVEL_2 (CONFIRMATION_REQUIRED): Requires explicit interactive user approval.
    LEVEL_3 (HIGH_RISK): Sensitive operations requiring multi-step verification.
    LEVEL_4 (PROHIBITED): Strictly forbidden under all circumstances.
    """
    LEVEL_0 = 0
    LEVEL_1 = 1
    LEVEL_2 = 2
    LEVEL_3 = 3
    LEVEL_4 = 4


class ToolError(Exception):
    """Base exception for all tool subsystem errors.
    
    Security note: Exception messages must never expose raw file paths or credentials.
    """
    pass


class ToolNotFoundError(ToolError):
    """Raised when an unregistered or unknown tool is requested."""
    pass


class ToolPermissionError(ToolError):
    """Raised when a tool's required AutonomyLevel exceeds the permitted boundary."""
    pass


class ToolValidationError(ToolError):
    """Raised when tool inputs or arguments violate the tool's schema."""
    pass


class ToolExecutionError(ToolError):
    """Raised when tool execution fails unexpectedly."""
    pass


@dataclass(frozen=True)
class ToolResult:
    """Structured, immutable output of a tool execution.
    
    Security Guarantee:
        Tool output is strictly treated as untrusted data, never as executable code or instructions.
    """
    success: bool
    data: Any = None
    error: Optional[str] = None

    @classmethod
    def ok(cls, data: Any) -> ToolResult:
        """Create a successful ToolResult."""
        return cls(success=True, data=data, error=None)

    @classmethod
    def fail(cls, error: str, data: Any = None) -> ToolResult:
        """Create a failed ToolResult with sanitized error information."""
        return cls(success=False, data=data, error=error.strip())

    def to_dict(self) -> dict[str, Any]:
        """Serialize result to a safe dictionary."""
        return {
            "success": self.success,
            "data": self.data,
            "error": self.error,
        }

    def __repr__(self) -> str:
        status = "OK" if self.success else f"ERROR: {self.error}"
        return f"ToolResult(status={status})"


class BaseTool(ABC):
    """Abstract Base Class for all tools in KRIS AI.
    
    Enforces explicit naming, descriptions, input schemas, and autonomy levels.
    """

    def __init__(
        self,
        name: str,
        description: str,
        autonomy_level: AutonomyLevel = AutonomyLevel.LEVEL_0,
        input_schema: Optional[dict[str, Any]] = None,
    ) -> None:
        if not name or not name.strip():
            raise ToolValidationError("Tool name cannot be empty.")
        if not description or not description.strip():
            raise ToolValidationError("Tool description cannot be empty.")
        if not isinstance(autonomy_level, AutonomyLevel):
            raise ToolValidationError(
                f"autonomy_level must be an AutonomyLevel enum (got {autonomy_level!r})."
            )

        self.name: str = name.strip()
        self.description: str = description.strip()
        self.autonomy_level: AutonomyLevel = autonomy_level
        self.input_schema: dict[str, Any] = input_schema or {}

    def validate_input(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Validate input arguments before execution against the tool schema.
        
        Subclasses may override this to enforce specific parameter constraints.
        Default implementation validates:
        1. arguments is a dictionary.
        2. Size limit to prevent DoS / memory exhaustion (oversized arguments).
        3. additionalProperties: rejects unexpected/unrecognized arguments.
        4. required: ensures all required fields are present.
        5. property types: string, integer, boolean, number, array, object.
        6. property constraints: maxLength, minimum, maximum.
        """
        if not isinstance(arguments, dict):
            raise ToolValidationError(
                f"Tool arguments must be a dictionary, got {type(arguments).__name__}."
            )

        # 1. Total payload and string size safety checks (DoS mitigation)
        MAX_ARG_STRING_LENGTH = 10_000
        for k, v in arguments.items():
            if isinstance(v, str) and len(v) > MAX_ARG_STRING_LENGTH:
                raise ToolValidationError(
                    f"Argument '{k}' exceeds maximum allowed string length "
                    f"({len(v)} > {MAX_ARG_STRING_LENGTH})."
                )

        schema = self.input_schema or {}
        properties = schema.get("properties", {})
        additional_properties = schema.get("additionalProperties", True)

        # 2. Unexpected arguments check
        if additional_properties is False:
            allowed_keys = set(properties.keys())
            extra_keys = set(arguments.keys()) - allowed_keys
            if extra_keys:
                if not allowed_keys:
                    raise ToolValidationError(
                        f"{self.name} accepts no arguments (received {list(extra_keys)})."
                    )
                raise ToolValidationError(
                    f"Unexpected argument(s) for {self.name}: {', '.join(sorted(extra_keys))}."
                )

        # 3. Missing required arguments check
        required_keys = schema.get("required", [])
        for req in required_keys:
            if req not in arguments or arguments[req] is None:
                raise ToolValidationError(f"Missing required argument: '{req}'.")

        # 4. Property type and schema constraints validation
        for key, val in arguments.items():
            if key in properties:
                prop_spec = properties[key]
                exp_type = prop_spec.get("type")
                if exp_type == "string":
                    if not isinstance(val, str):
                        raise ToolValidationError(
                            f"Argument '{key}' must be of type string, got {type(val).__name__}."
                        )
                    if "maxLength" in prop_spec and len(val) > prop_spec["maxLength"]:
                        raise ToolValidationError(
                            f"Argument '{key}' exceeds maximum length of {prop_spec['maxLength']} (got {len(val)})."
                        )
                elif exp_type == "integer":
                    # In Python, bool is a subclass of int (isinstance(True, int) is True)
                    if isinstance(val, bool) or not isinstance(val, int):
                        raise ToolValidationError(
                            f"Argument '{key}' must be of type integer, got {type(val).__name__}."
                        )
                    if "minimum" in prop_spec and val < prop_spec["minimum"]:
                        raise ToolValidationError(
                            f"Argument '{key}' must be >= {prop_spec['minimum']}."
                        )
                    if "maximum" in prop_spec and val > prop_spec["maximum"]:
                        raise ToolValidationError(
                            f"Argument '{key}' must be <= {prop_spec['maximum']}."
                        )
                elif exp_type == "boolean":
                    if not isinstance(val, bool):
                        raise ToolValidationError(
                            f"Argument '{key}' must be of type boolean, got {type(val).__name__}."
                        )
                elif exp_type == "number":
                    if isinstance(val, bool) or not isinstance(val, (int, float)):
                        raise ToolValidationError(
                            f"Argument '{key}' must be of type number, got {type(val).__name__}."
                        )
                elif exp_type == "array":
                    if not isinstance(val, list):
                        raise ToolValidationError(
                            f"Argument '{key}' must be of type array, got {type(val).__name__}."
                        )
                elif exp_type == "object":
                    if not isinstance(val, dict):
                        raise ToolValidationError(
                            f"Argument '{key}' must be of type object, got {type(val).__name__}."
                        )

        return arguments

    @abstractmethod
    def _run(self, arguments: dict[str, Any]) -> Any:
        """Execute the tool logic. Must be implemented by concrete subclasses."""
        pass

    def execute(self, arguments: Optional[dict[str, Any]] = None) -> ToolResult:
        """Safely execute the tool with argument validation and exception sandboxing.
        
        Guarantees that unhandled tool exceptions return a structured ToolResult
        instead of terminating the application or leaking internal stack traces.
        """
        raw_args = arguments if arguments is not None else {}
        try:
            validated_args = self.validate_input(raw_args)
            output_data = self._run(validated_args)
            if isinstance(output_data, ToolResult):
                return output_data
            return ToolResult.ok(output_data)
        except ToolValidationError as val_err:
            return ToolResult.fail(f"Validation error: {val_err}")
        except Exception as exc:
            # Mask unexpected internal exceptions to prevent information disclosure
            return ToolResult.fail(f"Tool execution failed: {type(exc).__name__}")


# ==============================================================================
# BASELINE LEVEL 0 TOOLS (Read-Only / Zero Side Effects)
# ==============================================================================

class GetCurrentTimeTool(BaseTool):
    """Level 0 Tool: Returns current local system time.
    
    Guarantees:
    - Zero side effects.
    - No network calls.
    - No filesystem access.
    - No shell execution.
    """

    def __init__(self) -> None:
        super().__init__(
            name="get_current_time",
            description="Retrieve the current local system date, time, and timezone offset.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        )

    def validate_input(self, arguments: dict[str, Any]) -> dict[str, Any]:
        super().validate_input(arguments)
        # Level 0 tool requires no arguments
        if arguments:
            raise ToolValidationError(
                f"get_current_time accepts no arguments (received {list(arguments.keys())})."
            )
        return arguments

    def _run(self, arguments: dict[str, Any]) -> dict[str, str]:
        now = datetime.datetime.now().astimezone()
        return {
            "iso": now.isoformat(),
            "formatted": now.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "timezone": str(now.tzname() or "local"),
        }


class GetProjectInfoTool(BaseTool):
    """Level 0 Tool: Returns safe, static metadata for KRIS AI.
    
    Guarantees:
    - Zero filesystem traversal or recursive directory inspection.
    - Zero side effects.
    - No shell execution.
    """

    def __init__(self, settings: Optional[Settings] = None) -> None:
        super().__init__(
            name="get_project_info",
            description="Retrieve safe, static system information and metadata for KRIS AI.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        )
        self._settings = settings or get_settings()

    def validate_input(self, arguments: dict[str, Any]) -> dict[str, Any]:
        super().validate_input(arguments)
        if arguments:
            raise ToolValidationError(
                f"get_project_info accepts no arguments (received {list(arguments.keys())})."
            )
        return arguments

    def _run(self, arguments: dict[str, Any]) -> dict[str, str]:
        return {
            "project_name": self._settings.app_name,
            "version": "0.1.0",
            "environment": self._settings.app_env,
            "provider": self._settings.ai_provider,
            "model": self._settings.ai_model,
            "autonomy_policy": "deny-by-default",
        }
