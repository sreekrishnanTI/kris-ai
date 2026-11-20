"""Development Context binding active tasks, plans, and isolation worktrees (Phase 4 Step 3).

Guarantees:
- The LLM can NEVER specify an arbitrary workspace directory or switch workspaces directly.
- The active workspace is deterministically resolved from the approved plan's Git isolation context.
- Development tools strictly operate only when isolation_status == READY_FOR_DEVELOPMENT.
- Path traversal, symlink escapes, cross-task breakouts, and .git metadata access are blocked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from app.development.exceptions import (
    ActiveContextNotFoundError,
    ConfirmationRequiredError,
    CrossTaskAccessError,
    GitMetadataAccessError,
    IsolationNotReadyError,
    PlanNotApprovedError,
)
from app.git.isolation import GitIsolationManager
from app.git.models import GitIsolationContext, IsolationStatus
from app.planning.approval import ApprovalManager
from app.planning.models import Plan, PlanStatus, UserTask
from app.workspace.manager import WorkspaceSecurityError


class DevelopmentContext:
    """Coordinates and enforces the active workspace boundary for development tools."""

    def __init__(
        self,
        isolation_manager: GitIsolationManager,
        approval_manager: ApprovalManager,
        active_plan_id: Optional[str] = None,
        active_step_id: Optional[str] = None,
    ) -> None:
        self.isolation_manager: GitIsolationManager = isolation_manager
        self.approval_manager: ApprovalManager = approval_manager
        self._active_plan_id: Optional[str] = None
        self._active_step_id: Optional[str] = None
        self.require_action_confirmation: bool = False
        self.confirmation_validator: Optional[Any] = None

        if active_plan_id:
            self.set_active_plan(active_plan_id, step_id=active_step_id)

    @property
    def active_plan_id(self) -> Optional[str]:
        """Return the identifier of the active plan."""
        return self._active_plan_id

    @property
    def active_step_id(self) -> Optional[str]:
        """Return the active step identifier within the plan if set."""
        return self._active_step_id

    def set_active_plan(self, plan_id: str, step_id: Optional[str] = None) -> None:
        """Bind development tools to an approved plan with active Git isolation.
        
        Args:
            plan_id: Identifier of the plan.
            step_id: Optional step identifier within the plan.
            
        Raises:
            PlanNotApprovedError: If the plan does not exist or is not APPROVED/RUNNING.
            IsolationNotReadyError: If isolation is missing or not READY_FOR_DEVELOPMENT.
        """
        if not plan_id or not isinstance(plan_id, str):
            raise ActiveContextNotFoundError("plan_id must be a non-empty string.")

        clean_id = plan_id.strip()

        # 1. Verify Plan and Approval Status
        plan = self.approval_manager.get_plan(clean_id)
        if not plan:
            raise ActiveContextNotFoundError(f"Plan '{clean_id}' does not exist.")

        plan_status_str = str(plan.status.value if hasattr(plan.status, "value") else plan.status).lower()
        if plan_status_str not in {"approved", "running", "completed"}:
            raise PlanNotApprovedError(
                f"Cannot activate development on plan '{clean_id}'. "
                f"Plan must be APPROVED first. Current status: '{plan_status_str.upper()}'."
            )

        # 2. Verify Git Isolation Status
        ctx = self.isolation_manager.get_isolation_context(clean_id)
        if not ctx:
            raise IsolationNotReadyError(
                f"No Git isolation context found for plan '{clean_id}'. "
                "Prepare isolation with /prepare before starting development."
            )

        if ctx.isolation_status != IsolationStatus.READY_FOR_DEVELOPMENT:
            raise IsolationNotReadyError(
                f"Git isolation for plan '{clean_id}' is in state '{ctx.isolation_status.value.upper()}', "
                "expected 'READY_FOR_DEVELOPMENT'."
            )

        # 3. Verify Worktree Path on Disk
        ws_path = Path(ctx.workspace_path).resolve()
        if not ws_path.exists() or not ws_path.is_dir():
            raise IsolationNotReadyError(
                f"Worktree directory for plan '{clean_id}' does not exist: '{ctx.workspace_path}'."
            )

        self._active_plan_id = clean_id
        self._active_step_id = step_id.strip() if step_id else None

    def validate_action_confirmation(self, tool_name: str, relative_path: str) -> None:
        """Enforce per-action human confirmation for mutating tools when enabled."""
        if not self.require_action_confirmation or not self.confirmation_validator:
            return

        plan_id = self._active_plan_id or ""
        step_id = self._active_step_id or ""
        is_valid = self.confirmation_validator(plan_id, step_id, tool_name, relative_path)
        if not is_valid:
            raise ConfirmationRequiredError(
                f"Action '{tool_name}' on '{relative_path}' requires explicit human confirmation "
                f"bound to plan '{plan_id}' and step '{step_id}'."
            )

    def clear_active_plan(self) -> None:
        """Reset active development binding."""
        self._active_plan_id = None
        self._active_step_id = None
        self._active_step_id = None

    def get_active_plan(self) -> Optional[Plan]:
        """Retrieve the active Plan instance."""
        if not self._active_plan_id:
            return None
        return self.approval_manager.get_plan(self._active_plan_id)

    def get_active_task(self) -> Optional[UserTask]:
        """Retrieve the active UserTask instance."""
        plan = self.get_active_plan()
        if not plan or not plan.task_id:
            return None
        return self.approval_manager.get_task(plan.task_id)

    def get_active_isolation_context(self) -> Optional[GitIsolationContext]:
        """Retrieve active GitIsolationContext."""
        if not self._active_plan_id:
            return None
        return self.isolation_manager.get_isolation_context(self._active_plan_id)

    def get_active_workspace(self) -> Path:
        """Resolve and return the canonical Path of the active isolated worktree.
        
        Raises:
            ActiveContextNotFoundError: If no plan is active.
            PlanNotApprovedError: If the plan status changed from APPROVED.
            IsolationNotReadyError: If isolation is not in READY_FOR_DEVELOPMENT state.
        """
        if not self._active_plan_id:
            raise ActiveContextNotFoundError(
                "No active development context selected. "
                "An approved plan must be prepared and activated before using development tools."
            )

        plan = self.approval_manager.get_plan(self._active_plan_id)
        plan_status_str = str(plan.status.value if hasattr(plan.status, "value") else plan.status).lower() if plan else "not_found"
        if not plan or plan_status_str not in {"approved", "running", "completed"}:
            raise PlanNotApprovedError(
                f"Active plan '{self._active_plan_id}' is not APPROVED (status: {plan_status_str.upper()})."
            )

        ctx = self.isolation_manager.get_isolation_context(self._active_plan_id)
        if not ctx or ctx.isolation_status != IsolationStatus.READY_FOR_DEVELOPMENT:
            status_str = ctx.isolation_status.value.upper() if ctx else "NONE"
            raise IsolationNotReadyError(
                f"Isolation context for plan '{self._active_plan_id}' is not ready (status: {status_str})."
            )

        ws_path = Path(ctx.workspace_path).resolve()
        if not ws_path.exists() or not ws_path.is_dir():
            raise IsolationNotReadyError(
                f"Authorized workspace directory not found: '{ctx.workspace_path}'."
            )

        return ws_path

    def validate_task_access(self, task_id: Optional[str]) -> None:
        """Enforce task boundary, preventing cross-task workspace access."""
        if not task_id:
            return
        active_task = self.get_active_task()
        if active_task and active_task.id != task_id.strip():
            raise CrossTaskAccessError(
                f"Cross-task access denied: Active task is '{active_task.id}', "
                f"but operation targeted task '{task_id}'."
            )

    def validate_path_access(self, relative_path: str, allow_root: bool = False) -> Path:
        """Resolve an untrusted relative path strictly within the active workspace jail.
        
        Args:
            relative_path: Untrusted path string requested by the caller/LLM.
            allow_root: Whether resolving to the workspace root itself is permitted.
            
        Returns:
            Path: Canonical, validated Path strictly inside the active workspace.
            
        Raises:
            WorkspaceSecurityError: If path contains null bytes, invalid traversal, or escapes workspace.
            GitMetadataAccessError: If path attempts to access .git or Git internals.
        """
        if not relative_path or not isinstance(relative_path, str):
            if allow_root and relative_path == "":
                relative_path = "."
            else:
                raise WorkspaceSecurityError("Workspace path must be a non-empty string.")

        if "\0" in relative_path:
            raise WorkspaceSecurityError("Null byte injection detected in path.")

        cleaned = relative_path.strip()

        # Git metadata protection: reject access to .git and internal git configuration
        path_parts = Path(cleaned).parts
        if any(part.lower() == ".git" for part in path_parts):
            raise GitMetadataAccessError("Access to Git administrative metadata (.git) is prohibited.")

        workspace_root = self.get_active_workspace()

        # Combine workspace root with relative path and resolve canonical target
        try:
            candidate = (workspace_root / cleaned).resolve()
        except Exception as exc:
            raise WorkspaceSecurityError(f"Failed to resolve workspace path: {exc}") from exc

        # Containment verification: Candidate must reside strictly inside workspace_root
        if not allow_root and candidate == workspace_root:
            raise WorkspaceSecurityError("Operation cannot target the workspace root directory directly.")

        if candidate != workspace_root and not candidate.is_relative_to(workspace_root):
            raise WorkspaceSecurityError(
                f"Access Denied: Path '{relative_path}' resolves outside the authorized workspace."
            )

        # Symlink / Junction Defense: If candidate exists, its target must be inside workspace_root
        if candidate.exists():
            resolved_target = candidate.resolve()
            if resolved_target != workspace_root and not resolved_target.is_relative_to(workspace_root):
                raise WorkspaceSecurityError(
                    f"Access Denied: Symlink '{relative_path}' points outside the authorized workspace."
                )

        # Parent directory symlink defense for non-existent targets (new files)
        if candidate != workspace_root:
            parent_resolved = candidate.parent.resolve()
            if parent_resolved != workspace_root and not parent_resolved.is_relative_to(workspace_root):
                raise WorkspaceSecurityError(
                    f"Access Denied: Parent directory of '{relative_path}' escapes the authorized workspace."
                )

        # Main repository protection: Verify candidate is NOT the project root or escaping to project root
        main_project_root = self.isolation_manager.git_manager.project_root.resolve()
        if candidate == main_project_root:
            raise WorkspaceSecurityError("Access Denied: Cannot target the primary project root.")

        return candidate
