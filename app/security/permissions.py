"""Permission scoping and fine-grained security policies for KRIS AI.

Ensures autonomy is strictly bounded by application-defined scopes (project, tool whitelist,
workspace path, and session) rather than allowing global, unrestricted authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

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
    task_id: Optional[str] = None
    plan_id: Optional[str] = None

    def is_tool_whitelisted(self, tool_name: str) -> bool:
        """Check if tool name is explicitly permitted under this scope."""
        if self.allowed_tools is None:
            return True
        return tool_name.strip().lower() in self.allowed_tools


class SecurityPolicy:
    """Enforces authorization checks between a tool request and an active PermissionScope."""

    @classmethod
    def is_mutating_tool(cls, tool: BaseTool) -> bool:
        """Determine whether a tool performs mutating operations."""
        if not isinstance(tool, BaseTool):
            return False
        return (
            tool.autonomy_level >= AutonomyLevel.LEVEL_2
            or getattr(tool, "is_mutating", False)
            or tool.name in {"write_workspace_file", "edit_workspace_file"}
        )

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

        is_mutating = cls.is_mutating_tool(tool)

        # 4. Explicit workspace write permission check when scope is provided
        if scope is not None and is_mutating and not scope.allow_workspace_write:
            return False, "Permission Denied: Workspace write/edit operations are not permitted in current scope."

        # 5. Task and plan boundary check for development tools
        if hasattr(tool, "context"):
            ctx = getattr(tool, "context", None)
            if ctx:
                active_plan_id = getattr(ctx, "active_plan_id", None)
                approval_mgr = getattr(ctx, "approval_manager", None)
                if active_plan_id and approval_mgr:
                    plan = approval_mgr.get_plan(active_plan_id)
                    if plan:
                        plan_status_str = str(
                            plan.status.value if hasattr(plan.status, "value") else plan.status
                        ).lower()
                        if is_mutating:
                            if plan_status_str == "completed":
                                return False, (
                                    f"Permission Denied: Plan '{active_plan_id}' is COMPLETED. "
                                    "Mutating operations are not permitted on completed plans."
                                )
                            if plan_status_str not in {"approved", "running"}:
                                return False, (
                                    f"Permission Denied: Active plan '{active_plan_id}' is in state "
                                    f"'{plan_status_str.upper()}', expected APPROVED or RUNNING."
                                )
                        else:
                            if plan_status_str not in {"approved", "running", "completed"}:
                                return False, (
                                    f"Permission Denied: Active plan '{active_plan_id}' is in state "
                                    f"'{plan_status_str.upper()}', expected APPROVED or RUNNING."
                                )

                if scope is not None and scope.plan_id and hasattr(ctx, "active_plan_id"):
                    active_plan = ctx.active_plan_id
                    if active_plan and active_plan != scope.plan_id:
                        return False, (
                            f"Scope Violation: Active plan '{active_plan}' does not match "
                            f"authorized scope plan '{scope.plan_id}'."
                        )
                if scope is not None and scope.task_id and hasattr(ctx, "get_active_task"):
                    active_task = ctx.get_active_task()
                    active_task_id = active_task.id if active_task else getattr(ctx, "active_step_id", None)
                    if active_task_id and active_task_id != scope.task_id:
                        return False, (
                            f"Scope Violation: Active task '{active_task_id}' does not match "
                            f"authorized scope task '{scope.task_id}'."
                        )

        # 6. Workspace path consistency check
        if scope is not None and scope.workspace_root:
            if hasattr(tool, "workspace"):
                ws_mgr = getattr(tool, "workspace", None)
                if ws_mgr is not None:
                    raw_root = getattr(ws_mgr, "root_path", getattr(ws_mgr, "root_dir", None))
                    if raw_root is None:
                        return False, "Scope Violation: Tool workspace manager does not expose a valid root path."
                    try:
                        if Path(raw_root).resolve() != Path(scope.workspace_root).resolve():
                            return False, "Scope Violation: Scope workspace_root does not match tool workspace."
                    except Exception:
                        return False, "Invalid workspace_root path in scope or workspace configuration."
            if hasattr(tool, "context"):
                ctx = getattr(tool, "context", None)
                if ctx and hasattr(ctx, "get_active_workspace"):
                    try:
                        active_ws = ctx.get_active_workspace()
                        if active_ws:
                            if Path(active_ws).resolve() != Path(scope.workspace_root).resolve():
                                return False, "Scope Violation: Scope workspace_root does not match active worktree path."
                    except Exception:
                        return False, "Invalid workspace_root path in scope or active workspace."

        return True, None

    @classmethod
    def is_tool_authorized_for_model(
        cls,
        tool: BaseTool,
        scope: Optional[PermissionScope] = None,
        context: Optional[Any] = None,
    ) -> tuple[bool, Optional[str]]:
        """Determine whether a tool should be exposed to the model in provider function declarations.

        Enforces task- and authorization-aware filtering as defense in depth:
        - Rejects LEVEL_4 (PROHIBITED) tools under all circumstances.
        - Enforces PermissionScope autonomy levels and tool whitelists.
        - Fails closed for mutating tools (LEVEL_2+) if scope is missing, max autonomy < LEVEL_2,
          or allow_workspace_write is False.
        - When no development plan is active, tools requiring development context are excluded,
          while explicitly safe informational/observational tools remain exposed if permitted by scope.
        - When a plan is active, development tools are exposed only if:
            1. The active plan exists and is in an authorized lifecycle state (APPROVED, RUNNING, COMPLETED).
            2. Git isolation context is verified and in status READY_FOR_DEVELOPMENT.
            3. The scope's plan_id and task_id (if specified) match the active context.
        - Fails closed on any ambiguity, mismatch, or missing required context.
        """
        if not isinstance(tool, BaseTool):
            return False, f"Invalid tool object: {type(tool).__name__}."

        # 1. Prohibited tools are permanently blocked from model exposure
        if tool.autonomy_level == AutonomyLevel.LEVEL_4:
            return False, f"Tool '{tool.name}' is marked LEVEL_4 (PROHIBITED)."

        active_scope = scope or PermissionScope()

        # 2. Scope whitelist check
        if not active_scope.is_tool_whitelisted(tool.name):
            return False, f"Tool '{tool.name}' is not in the authorized whitelist for this scope."

        # 3. Mutating operations check: require explicit scope with allow_workspace_write=True and LEVEL_2+
        is_mutating = cls.is_mutating_tool(tool)
        if is_mutating:
            if scope is None:
                return False, f"Mutating tool '{tool.name}' requires explicit authorization scope."
            if not scope.allow_workspace_write:
                return False, f"Mutating tool '{tool.name}' requires allow_workspace_write=True in scope."
            if scope.max_autonomy_level < AutonomyLevel.LEVEL_2:
                return False, f"Mutating tool '{tool.name}' requires at least LEVEL_2 autonomy."

        # 4. Autonomy level boundary check
        if tool.autonomy_level > active_scope.max_autonomy_level:
            return False, (
                f"Tool '{tool.name}' requires {tool.autonomy_level.name}, "
                f"which exceeds maximum permitted level {active_scope.max_autonomy_level.name}."
            )

        # 5. Development context & plan lifecycle verification
        tool_ctx = getattr(tool, "context", None)
        requires_dev_context = tool_ctx is not None
        effective_dev_ctx = tool_ctx or context

        if requires_dev_context:
            if effective_dev_ctx is None:
                return False, f"Tool '{tool.name}' requires development context, but none is available."

            active_plan_id = getattr(effective_dev_ctx, "active_plan_id", None)
            if not active_plan_id or not isinstance(active_plan_id, str) or not active_plan_id.strip():
                return False, f"Tool '{tool.name}' requires an active development plan, but no plan is active."

            clean_plan_id = active_plan_id.strip()

            # Verify plan exists and is in approved/running lifecycle state
            approval_mgr = getattr(effective_dev_ctx, "approval_manager", None)
            if approval_mgr:
                plan = approval_mgr.get_plan(clean_plan_id)
                if not plan:
                    return False, f"Active plan '{clean_plan_id}' does not exist in approval manager."
                plan_status_str = str(
                    plan.status.value if hasattr(plan.status, "value") else plan.status
                ).lower()

                if is_mutating:
                    if plan_status_str == "completed":
                        return False, (
                            f"Plan '{clean_plan_id}' is COMPLETED. "
                            "Mutating tools are not permitted on completed plans."
                        )
                    if plan_status_str not in {"approved", "running"}:
                        return False, (
                            f"Active plan '{clean_plan_id}' is in state '{plan_status_str.upper()}', "
                            "expected APPROVED or RUNNING."
                        )
                else:
                    if plan_status_str not in {"approved", "running", "completed"}:
                        return False, (
                            f"Active plan '{clean_plan_id}' is in state '{plan_status_str.upper()}', "
                            "expected APPROVED or RUNNING."
                        )

            # Verify Git isolation context and readiness status
            iso_mgr = getattr(effective_dev_ctx, "isolation_manager", None)
            if iso_mgr:
                iso_ctx = iso_mgr.get_isolation_context(clean_plan_id)
                if not iso_ctx:
                    return False, f"No Git isolation context found for active plan '{clean_plan_id}'."
                iso_status_val = str(
                    iso_ctx.isolation_status.value
                    if hasattr(iso_ctx.isolation_status, "value")
                    else iso_ctx.isolation_status
                ).lower()
                if iso_status_val != "ready_for_development":
                    return False, (
                        f"Git isolation for plan '{clean_plan_id}' is in state '{iso_status_val.upper()}', "
                        "expected 'READY_FOR_DEVELOPMENT'."
                    )

            # Scope plan_id consistency
            if scope is not None and scope.plan_id:
                if scope.plan_id.strip() != clean_plan_id:
                    return False, (
                        f"Scope plan_id '{scope.plan_id}' does not match active plan '{clean_plan_id}'."
                    )

            # Scope task_id consistency
            if scope is not None and scope.task_id:
                active_task = getattr(effective_dev_ctx, "get_active_task", lambda: None)()
                active_step_id = getattr(effective_dev_ctx, "active_step_id", None)
                active_task_id = active_task.id if active_task else active_step_id
                if not active_task_id:
                    return False, (
                        f"Scope specifies task_id '{scope.task_id}', but active context has no active task."
                    )
                if scope.task_id.strip() != active_task_id.strip():
                    return False, (
                        f"Scope task_id '{scope.task_id}' does not match active task '{active_task_id}'."
                    )

            # Scope workspace_root consistency
            if scope is not None and scope.workspace_root:
                active_ws = getattr(effective_dev_ctx, "get_active_workspace", lambda: None)()
                if active_ws:
                    try:
                        if Path(scope.workspace_root).resolve() != Path(active_ws).resolve():
                            return False, "Scope workspace_root does not match active worktree path."
                    except Exception:
                        return False, "Invalid workspace_root path in scope."

        # 6. WorkspaceManager root consistency (for Phase 2 tools if present)
        if hasattr(tool, "workspace"):
            ws_mgr = getattr(tool, "workspace", None)
            if ws_mgr is not None and scope is not None and scope.workspace_root:
                raw_root = getattr(ws_mgr, "root_path", getattr(ws_mgr, "root_dir", None))
                if raw_root is None:
                    return False, "Tool workspace manager does not expose a valid root path."
                try:
                    if Path(raw_root).resolve() != Path(scope.workspace_root).resolve():
                        return False, "Scope workspace_root does not match tool workspace."
                except Exception:
                    return False, "Invalid workspace_root path in scope or workspace configuration."

        return True, None
