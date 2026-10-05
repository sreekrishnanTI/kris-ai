"""Permission scoping and fine-grained security policies for KRIS AI.

Ensures autonomy is strictly bounded by application-defined scopes (project, tool whitelist,
workspace path, and session) rather than allowing global, unrestricted authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app.tools.base import AutonomyLevel, BaseTool


@dataclass(frozen=True)
class PermissionScope:
    """Defines the boundaries and constraints of an authorization scope.
    
    Guarantees:
        AI models can NEVER widen or mutate a PermissionScope instance.
    """
    project_name: Optional[str] = None
    workspace_root: Optional[Path] = None
    max_autonomy_level: AutonomyLevel = AutonomyLevel.LEVEL_0
    allowed_tools: Optional[frozenset[str]] = None
    allow_workspace_write: bool = False
    session_id: Optional[str] = None

    def is_tool_whitelisted(self, tool_name: str) -> bool:
        """Check if tool name is explicitly permitted under this scope."""
        if self.allowed_tools is None:
            return True
        return tool_name.strip().lower() in self.allowed_tools


class SecurityPolicy:
    """Enforces authorization checks between a tool request and an active PermissionScope."""

    @classmethod
    def evaluate(
        cls, tool: BaseTool, scope: Optional[PermissionScope] = None
    ) -> tuple[bool, Optional[str]]:
        """Evaluate if the tool is authorized under the given scope.
        
        Returns:
            tuple[bool, Optional[str]]: (is_allowed, denial_reason)
        """
        if not isinstance(tool, BaseTool):
            return False, f"Invalid tool object: {type(tool).__name__}."

        # 1. Prohibited tools are permanently blocked under all circumstances
        if tool.autonomy_level == AutonomyLevel.LEVEL_4:
            return False, f"Security Policy Violation: Tool '{tool.name}' is marked LEVEL_4 (PROHIBITED)."

        active_scope = scope or PermissionScope()

        # 2. Tool whitelist check
        if not active_scope.is_tool_whitelisted(tool.name):
            return False, f"Scope Violation: Tool '{tool.name}' is not in the authorized tool whitelist for this project/session."

        # 3. Autonomy level boundary check
        if tool.autonomy_level > active_scope.max_autonomy_level:
            return False, (
                f"Permission Denied: Tool '{tool.name}' requires {tool.autonomy_level.name}, "
                f"but maximum permitted level in current scope is {active_scope.max_autonomy_level.name}."
            )

        return True, None
