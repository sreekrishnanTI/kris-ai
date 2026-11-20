"""Tool registry and permission policy enforcement for KRIS AI.

Ensures tools are explicitly registered, checked against the host application's
autonomy boundary (deny-by-default), and executed inside controlled sandboxes.
"""

from __future__ import annotations

from typing import Any, Optional

from app.core.config import Settings
from app.tools.base import (
    AutonomyLevel,
    BaseTool,
    GetCurrentTimeTool,
    GetProjectInfoTool,
    ToolNotFoundError,
    ToolPermissionError,
    ToolResult,
    ToolValidationError,
)


class ToolRegistry:
    """Central registry and permission policy router for AI tools.
    
    Security & Architecture Rules:
    - Deny-by-Default: Execution requests default to permitting only LEVEL_0 (OBSERVE).
    - Unregistered Rejection: Only explicitly registered tools can ever be executed.
    - AI Cannot Elevate Privileges: The model's request payload can only specify the tool
      name and input arguments; the host application policy determines allowed autonomy levels.
    - Prohibited Enclosure: LEVEL_4 tools are permanently blocked from execution.
    """

    def __init__(self, max_allowed_level: AutonomyLevel = AutonomyLevel.LEVEL_0) -> None:
        self._tools: dict[str, BaseTool] = {}
        self._max_allowed_level: AutonomyLevel = max_allowed_level

    @property
    def max_allowed_level(self) -> AutonomyLevel:
        """The maximum AutonomyLevel currently authorized by application policy."""
        return self._max_allowed_level

    def register(self, tool: BaseTool) -> None:
        """Register a new tool instance in the registry.
        
        Raises:
            ToolValidationError: If the tool is invalid or its name is already registered.
        """
        if not isinstance(tool, BaseTool):
            raise ToolValidationError(
                f"Expected BaseTool instance, got {type(tool).__name__}."
            )

        name = tool.name.strip().lower()
        if name in self._tools:
            raise ToolValidationError(
                f"Tool spoofing/collision prevented: Tool '{name}' is already registered."
            )

        self._tools[name] = tool

    def get(self, name: str) -> Optional[BaseTool]:
        """Retrieve a registered tool by name (case-insensitive)."""
        return self._tools.get(name.strip().lower())

    def has(self, name: str) -> bool:
        """Check if a tool is registered."""
        return name.strip().lower() in self._tools

    def list_tools(
        self,
        scope: Optional[Any] = None,
        context: Optional[Any] = None,
        filter_authorized: bool = False,
    ) -> list[dict[str, Any]]:
        """Return safe metadata schemas for registered tools.

        Args:
            scope: Optional PermissionScope constraining autonomy and authorized tools.
            context: Optional development context (e.g. DevelopmentContext).
            filter_authorized: If True, applies SecurityPolicy.is_tool_authorized_for_model()
                to expose only tools authorized for the given scope and context.
                Defaults to False for backward compatibility with general metadata queries.

        Returns:
            list[dict[str, Any]]: Provider-compatible tool definitions.
        """
        tools_to_return = self._tools.values()
        if filter_authorized or scope is not None or context is not None:
            from app.security.permissions import SecurityPolicy
            tools_to_return = [
                tool for tool in tools_to_return
                if SecurityPolicy.is_tool_authorized_for_model(
                    tool=tool,
                    scope=scope,
                    context=context,
                )[0]
            ]

        return [
            {
                "name": tool.name,
                "description": tool.description,
                "autonomy_level": tool.autonomy_level.name,
                "input_schema": dict(tool.input_schema),
            }
            for tool in tools_to_return
        ]

    def get_authorized_tools(
        self,
        scope: Optional[Any] = None,
        context: Optional[Any] = None,
    ) -> list[dict[str, Any]]:
        """Return safe metadata schemas strictly for authorized tools in current context."""
        return self.list_tools(scope=scope, context=context, filter_authorized=True)


    def execute(
        self,
        name: str,
        arguments: Optional[dict[str, Any]] = None,
        max_allowed_level: Optional[AutonomyLevel] = None,
        scope: Optional[Any] = None,
        raise_on_error: bool = False,
    ) -> ToolResult:
        """Execute a tool through the security and permission pipeline.
        
        Pipeline:
            Lookup -> Existence Check -> Scope/Autonomy Policy Check -> Validation -> Execution
            
        Args:
            name: The registered tool identifier.
            arguments: Dictionary of input parameters for the tool.
            max_allowed_level: Optional override of permitted autonomy level (defaults to registry policy).
            scope: Optional PermissionScope constraining tools, projects, and permissions.
            raise_on_error: If True, raises specific ToolError exceptions; otherwise returns ToolResult.fail.
            
        Returns:
            ToolResult: Structured execution output or sanitized failure.
        """
        tool_name = (name or "").strip().lower()

        # 1. Existence Check
        tool = self.get(tool_name)
        if tool is None:
            err_msg = f"Tool '{tool_name}' is not registered."
            if raise_on_error:
                raise ToolNotFoundError(err_msg)
            return ToolResult.fail(err_msg)

        # 2. Scope-based evaluation if scope is provided
        if scope is not None:
            from app.security.permissions import SecurityPolicy
            allowed, denial_reason = SecurityPolicy.evaluate(tool, scope)
            if not allowed:
                err_msg = denial_reason or "Permission denied by security policy."
                if raise_on_error:
                    raise ToolPermissionError(err_msg)
                return ToolResult.fail(err_msg)
        else:
            # 2a. Prohibited Level Check (LEVEL_4 is permanently blocked)
            if tool.autonomy_level == AutonomyLevel.LEVEL_4:
                err_msg = f"Security Policy Violation: Tool '{tool_name}' is marked LEVEL_4 (PROHIBITED) and cannot be executed."
                if raise_on_error:
                    raise ToolPermissionError(err_msg)
                return ToolResult.fail(err_msg)

            # 2b. Autonomy Level Boundary Check
            effective_max = (
                max_allowed_level if max_allowed_level is not None else self._max_allowed_level
            )
            if tool.autonomy_level > effective_max:
                err_msg = (
                    f"Permission Denied: Tool '{tool_name}' requires {tool.autonomy_level.name}, "
                    f"but maximum permitted level is {effective_max.name}."
                )
                if raise_on_error:
                    raise ToolPermissionError(err_msg)
                return ToolResult.fail(err_msg)

        # 3. Input Validation & Execution
        return tool.execute(arguments)


def create_default_registry(
    settings: Optional[Settings] = None,
    persistent_memory: Optional[Any] = None,
    workspace: Optional[Any] = None,
) -> ToolRegistry:
    """Factory creating a standard ToolRegistry pre-configured with safe tools."""
    registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_0)
    registry.register(GetCurrentTimeTool())
    registry.register(GetProjectInfoTool(settings=settings))

    if persistent_memory is not None:
        from app.memory.tools import RecallMemoryTool, SetUserPreferenceTool
        registry.register(SetUserPreferenceTool(persistent_memory=persistent_memory))
        registry.register(RecallMemoryTool(persistent_memory=persistent_memory))

    if workspace is not None:
        from app.workspace.tools import (
            ListWorkspaceDirTool,
            ReadWorkspaceFileTool,
            WriteWorkspaceFileTool,
        )
        registry.register(ListWorkspaceDirTool(workspace=workspace))
        registry.register(ReadWorkspaceFileTool(workspace=workspace))
        registry.register(WriteWorkspaceFileTool(workspace=workspace))

    return registry

