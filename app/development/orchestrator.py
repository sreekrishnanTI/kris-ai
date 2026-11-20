"""Development Orchestrator for KRIS AI (Phase 4 Step 4).

Coordinates step-by-step execution of human-approved plans within active Git worktrees:
- Strict step lifecycle: PENDING -> READY -> AWAITING_CONFIRMATION -> APPROVED_FOR_EXECUTION -> IN_PROGRESS -> VERIFYING -> COMPLETED
- DAG dependency enforcement: No step runs until its prerequisites are COMPLETED.
- Real human confirmation gate: Mutating actions require explicit confirmation bound to (plan, step, tool, path).
- Plan immutability during execution: Approved plans cannot be silently expanded or mutated.
- Verification after each step: A step is only COMPLETED if all actions and non-executing verifications pass.
- Bounded actions and retries: Prevents infinite loops and denial-of-service.
- Structured audit trail: Comprehensive event log of all orchestration lifecycle states.
- Diff review boundary: Inspects worktree modifications without automated commit, merge, or deployment.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

from app.development.context import DevelopmentContext
from app.development.exceptions import (
    ActionLimitExceededError,
    ActiveContextNotFoundError,
    ConfirmationMismatchError,
    ConfirmationRequiredError,
    InvalidStepTransitionError,
    IsolationNotReadyError,
    OrchestrationError,
    PlanImmutableError,
    PlanNotApprovedError,
    StepDependencyError,
    StepNotExecutableError,
    VerificationFailedError,
)
from app.git.manager import GitManager
from app.git.models import IsolationStatus
from app.planning.approval import ApprovalManager
from app.planning.engine import PlanEngine
from app.planning.models import (
    Plan,
    PlanStatus,
    StepStatus,
    Task,
    TaskStatus,
    VALID_STEP_TRANSITIONS,
    validate_step_transition,
)
from app.tools.base import AutonomyLevel, ToolResult
from app.tools.registry import ToolRegistry


class ExecutionMode(str, Enum):
    """Execution orchestration modes."""
    MANUAL_STEP = "manual_step"


@dataclass
class ActionConfirmation:
    """Represents a human confirmation bound to a specific development action."""
    confirmation_id: str
    plan_id: str
    step_id: str
    tool_name: str
    target_path: str
    summary: str
    granted: bool = False
    consumed: bool = False
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    confirmed_by: Optional[str] = None
    confirmed_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "confirmation_id": self.confirmation_id,
            "plan_id": self.plan_id,
            "step_id": self.step_id,
            "tool_name": self.tool_name,
            "target_path": self.target_path,
            "summary": self.summary,
            "granted": self.granted,
            "consumed": self.consumed,
            "created_at": self.created_at,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at,
        }


@dataclass
class AuditEvent:
    """Immutable audit trail record of orchestration and tool operations."""
    event_id: str
    timestamp: str
    event_type: str
    plan_id: str
    step_id: Optional[str] = None
    tool_name: Optional[str] = None
    target_path: Optional[str] = None
    status: str = "success"
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "timestamp": self.timestamp,
            "event_type": self.event_type,
            "plan_id": self.plan_id,
            "step_id": self.step_id,
            "tool_name": self.tool_name,
            "target_path": self.target_path,
            "status": self.status,
            "details": dict(self.details),
        }


@dataclass
class StepExecutionResult:
    """Outcome of orchestrating a plan step."""
    success: bool
    plan_id: str
    step_id: str
    status: StepStatus
    actions_executed: list[dict[str, Any]] = field(default_factory=list)
    verification: dict[str, Any] = field(default_factory=dict)
    diff_summary: Optional[dict[str, Any]] = None
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "plan_id": self.plan_id,
            "step_id": self.step_id,
            "status": self.status.value,
            "actions_executed": list(self.actions_executed),
            "verification": dict(self.verification),
            "diff_summary": dict(self.diff_summary) if self.diff_summary else None,
            "error": self.error,
        }


class DevelopmentOrchestrator:
    """Safe, human-in-the-loop orchestrator for approved development plans."""

    def __init__(
        self,
        approval_manager: ApprovalManager,
        development_context: DevelopmentContext,
        tool_registry: ToolRegistry,
        git_manager: GitManager,
        plan_engine: Optional[PlanEngine] = None,
        execution_mode: ExecutionMode = ExecutionMode.MANUAL_STEP,
        max_actions_per_step: int = 10,
        max_total_actions_per_plan: int = 50,
        max_retries_per_step: int = 2,
        max_confirmations_per_step: int = 5,
    ) -> None:
        self.approval_manager: ApprovalManager = approval_manager
        self.development_context: DevelopmentContext = development_context
        self.tool_registry: ToolRegistry = tool_registry
        self.git_manager: GitManager = git_manager
        self.plan_engine: PlanEngine = plan_engine or PlanEngine()
        self.execution_mode: ExecutionMode = execution_mode

        # Safety Boundaries
        self.max_actions_per_step: int = max_actions_per_step
        self.max_total_actions_per_plan: int = max_total_actions_per_plan
        self.max_retries_per_step: int = max_retries_per_step
        self.max_confirmations_per_step: int = max_confirmations_per_step

        # Internal State
        self._audit_trail: list[AuditEvent] = []
        self._confirmations: dict[str, ActionConfirmation] = {}
        self._step_action_counts: dict[str, int] = {}
        self._plan_action_counts: dict[str, int] = {}
        self._step_retries: dict[str, int] = {}
        self._step_confirmations_count: dict[str, int] = {}

        # Wire confirmation hook into DevelopmentContext
        self.development_context.require_action_confirmation = True
        self.development_context.confirmation_validator = self.validate_and_consume_confirmation

    # -------------------------------------------------------------------------
    # Audit Trail Logging
    # -------------------------------------------------------------------------

    def _record_audit_event(
        self,
        event_type: str,
        plan_id: str,
        step_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        target_path: Optional[str] = None,
        status: str = "success",
        details: Optional[dict[str, Any]] = None,
    ) -> AuditEvent:
        event = AuditEvent(
            event_id=f"evt_{uuid.uuid4().hex[:10]}",
            timestamp=datetime.now(timezone.utc).isoformat(),
            event_type=event_type,
            plan_id=plan_id,
            step_id=step_id,
            tool_name=tool_name,
            target_path=target_path,
            status=status,
            details=details or {},
        )
        self._audit_trail.append(event)
        return event

    def get_audit_trail(
        self,
        plan_id: Optional[str] = None,
        step_id: Optional[str] = None,
    ) -> list[AuditEvent]:
        """Return recorded audit trail, optionally filtered by plan or step."""
        events = self._audit_trail
        if plan_id:
            events = [e for e in events if e.plan_id == plan_id]
        if step_id:
            events = [e for e in events if e.step_id == step_id]
        return list(events)

    # -------------------------------------------------------------------------
    # Step Dependency & Executability
    # -------------------------------------------------------------------------

    def get_executable_steps(self, plan_id: str) -> list[Task]:
        """Identify all steps in the plan that are currently eligible to run."""
        plan = self._get_verified_plan(plan_id)
        completed_ids = {
            t.id for t in plan.tasks
            if t.status in {TaskStatus.COMPLETED, StepStatus.COMPLETED}
        }
        failed_or_blocked = {
            t.id for t in plan.tasks
            if t.status in {TaskStatus.FAILED, StepStatus.FAILED, TaskStatus.BLOCKED, StepStatus.BLOCKED, TaskStatus.CANCELLED, StepStatus.CANCELLED}
        }

        executable: list[Task] = []
        for step in plan.tasks:
            # Check step state
            step_status_str = step.status.value if hasattr(step.status, "value") else str(step.status)
            if step_status_str in {StepStatus.PENDING.value, StepStatus.READY.value}:
                # If any dependency is failed or blocked, step cannot execute
                if any(dep in failed_or_blocked for dep in step.dependencies):
                    continue
                # If all dependencies are completed, step is executable
                if all(dep in completed_ids for dep in step.dependencies):
                    executable.append(step)

        return executable

    def get_next_executable_step(self, plan_id: str) -> Optional[Task]:
        """Return the next executable step according to DAG ordering."""
        executable = self.get_executable_steps(plan_id)
        return executable[0] if executable else None

    def check_step_dependencies(self, plan: Plan, step: Task) -> None:
        """Verify that all prerequisite dependencies for a step are satisfied."""
        completed_ids = {
            t.id for t in plan.tasks
            if t.status in {TaskStatus.COMPLETED, StepStatus.COMPLETED}
        }
        unsatisfied = [dep for dep in step.dependencies if dep not in completed_ids]
        if unsatisfied:
            raise StepDependencyError(
                f"Step '{step.id}' cannot execute: Dependencies {unsatisfied} are not completed."
            )

    # -------------------------------------------------------------------------
    # Step Lifecycle State Transitions
    # -------------------------------------------------------------------------

    def transition_step_status(
        self,
        plan: Plan,
        step: Task,
        target_status: StepStatus,
        reason: str = "",
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        """Enforce strict step lifecycle state transitions and persist updates."""
        cur_status_val = step.status.value if hasattr(step.status, "value") else str(step.status)
        try:
            cur_enum = StepStatus(cur_status_val.lower())
        except ValueError:
            cur_enum = StepStatus.PENDING

        if cur_enum == target_status:
            return

        if not validate_step_transition(cur_enum, target_status):
            raise InvalidStepTransitionError(
                f"Illegal step transition for step '{step.id}': "
                f"Cannot transition from '{cur_enum.value.upper()}' to '{target_status.value.upper()}'."
            )

        step.status = target_status
        step.updated_at = datetime.now(timezone.utc).isoformat()
        if reason:
            step.metadata["last_transition_reason"] = reason

        self.approval_manager.save_plan(plan)

        self._record_audit_event(
            event_type=f"STEP_TRANSITION_{target_status.value.upper()}",
            plan_id=plan.id,
            step_id=step.id,
            status="success",
            details={
                "from_status": cur_enum.value,
                "to_status": target_status.value,
                "reason": reason,
                **(details or {}),
            },
        )

    # -------------------------------------------------------------------------
    # Human Confirmation Management
    # -------------------------------------------------------------------------

    def request_confirmation(
        self,
        plan_id: str,
        step_id: str,
        tool_name: str,
        target_path: str,
        summary: str,
    ) -> ActionConfirmation:
        """Create a pending confirmation for a specific mutating development action."""
        # Enforce confirmation limits
        step_conf_count = self._step_confirmations_count.get(step_id, 0) + 1
        if step_conf_count > self.max_confirmations_per_step:
            raise ActionLimitExceededError(
                f"Maximum confirmations ({self.max_confirmations_per_step}) exceeded for step '{step_id}'."
            )
        self._step_confirmations_count[step_id] = step_conf_count

        conf_id = f"conf_{uuid.uuid4().hex[:8]}"
        confirmation = ActionConfirmation(
            confirmation_id=conf_id,
            plan_id=plan_id,
            step_id=step_id,
            tool_name=tool_name,
            target_path=target_path,
            summary=summary,
            granted=False,
            consumed=False,
        )
        self._confirmations[conf_id] = confirmation

        # Transition step to AWAITING_CONFIRMATION if in READY or PENDING
        plan = self._get_verified_plan(plan_id)
        step = plan.get_task(step_id)
        if step:
            cur_s = step.status.value if hasattr(step.status, "value") else str(step.status)
            if cur_s in {StepStatus.PENDING.value, TaskStatus.PENDING.value}:
                self.transition_step_status(
                    plan, step, StepStatus.READY, reason="Step ready for confirmation"
                )
            cur_s = step.status.value if hasattr(step.status, "value") else str(step.status)
            if cur_s in {StepStatus.READY.value, TaskStatus.READY.value}:
                self.transition_step_status(
                    plan, step, StepStatus.AWAITING_CONFIRMATION, reason=f"Confirmation requested: {summary}"
                )

        self._record_audit_event(
            event_type="CONFIRMATION_REQUESTED",
            plan_id=plan_id,
            step_id=step_id,
            tool_name=tool_name,
            target_path=target_path,
            details={"confirmation_id": conf_id, "summary": summary},
        )
        return confirmation

    def _grant_confirmation(self, confirmation_id: str) -> ActionConfirmation:
        """Grant a pending confirmation after a trusted application callback returns True.

        This is intentionally private and accepts no caller-supplied approver identity.
        The LLM/tool layer has no public API for manufacturing a granted confirmation.
        """
        confirmation = self._confirmations.get(confirmation_id)
        if not confirmation:
            raise ConfirmationMismatchError(f"Confirmation '{confirmation_id}' not found.")

        if confirmation.consumed:
            raise ConfirmationMismatchError(
                f"Confirmation '{confirmation_id}' has already been consumed."
            )

        now_iso = datetime.now(timezone.utc).isoformat()
        confirmation.granted = True
        confirmation.confirmed_by = "trusted_human_confirmation_callback"
        confirmation.confirmed_at = now_iso

        plan = self._get_verified_plan(confirmation.plan_id)
        step = plan.get_task(confirmation.step_id)
        if step and step.status == StepStatus.AWAITING_CONFIRMATION:
            self.transition_step_status(
                plan,
                step,
                StepStatus.APPROVED_FOR_EXECUTION,
                reason="Confirmed by trusted human application callback",
            )

        self._record_audit_event(
            event_type="CONFIRMATION_GRANTED",
            plan_id=confirmation.plan_id,
            step_id=confirmation.step_id,
            tool_name=confirmation.tool_name,
            target_path=confirmation.target_path,
            details={
                "confirmation_id": confirmation_id,
                "approver": confirmation.confirmed_by,
            },
        )
        return confirmation

    def reject_confirmation(
        self,
        confirmation_id: str,
        reason: str = "User rejected confirmation",
        rejecter: str = "human_user",
    ) -> ActionConfirmation:
        """Reject a pending confirmation, stopping the action and marking step FAILED."""
        confirmation = self._confirmations.get(confirmation_id)
        if not confirmation:
            raise ConfirmationMismatchError(f"Confirmation '{confirmation_id}' not found.")

        confirmation.granted = False
        confirmation.consumed = True

        plan = self._get_verified_plan(confirmation.plan_id)
        step = plan.get_task(confirmation.step_id)
        if step and step.status == StepStatus.AWAITING_CONFIRMATION:
            self.transition_step_status(
                plan, step, StepStatus.FAILED, reason=f"Rejected by {rejecter}: {reason}"
            )

        self._record_audit_event(
            event_type="CONFIRMATION_REJECTED",
            plan_id=confirmation.plan_id,
            step_id=confirmation.step_id,
            tool_name=confirmation.tool_name,
            target_path=confirmation.target_path,
            status="failed",
            details={"confirmation_id": confirmation_id, "rejecter": rejecter, "reason": reason},
        )
        return confirmation

    def validate_and_consume_confirmation(
        self,
        plan_id: str,
        step_id: str,
        tool_name: str,
        target_path: str,
    ) -> bool:
        """Verify that an active, granted confirmation exists for this exact action and consume it.
        
        Returns:
            bool: True if authorized and consumed; False if not authorized.
        """
        clean_path = target_path.strip().replace("\\", "/")

        for conf in self._confirmations.values():
            if (
                conf.plan_id == plan_id
                and conf.step_id == step_id
                and conf.tool_name == tool_name
                and conf.target_path.replace("\\", "/") == clean_path
                and conf.granted
                and not conf.consumed
            ):
                conf.consumed = True
                return True

        return False

    # -------------------------------------------------------------------------
    # Plan Immutability Guard
    # -------------------------------------------------------------------------

    def modify_plan(self, plan_id: str, updates: dict[str, Any]) -> None:
        """Reject attempts to modify an approved plan during execution."""
        plan = self._get_verified_plan(plan_id)
        if plan.status in {PlanStatus.APPROVED, PlanStatus.RUNNING}:
            raise PlanImmutableError(
                f"Security Policy Violation: Plan '{plan_id}' is APPROVED and immutable during execution. "
                "To modify plan steps or goals, cancel the current plan and submit a new one for human review."
            )

    # -------------------------------------------------------------------------
    # Core Step Execution (MANUAL_STEP Mode)
    # -------------------------------------------------------------------------

    def execute_step(
        self,
        plan_id: str,
        step_id: Optional[str] = None,
        planned_actions: Optional[list[dict[str, Any]]] = None,
        confirmation_callback: Optional[Callable[[ActionConfirmation], bool]] = None,
    ) -> StepExecutionResult:
        """Orchestrate execution of a single approved plan step under human-supervised gating.
        
        Workflow:
        1. Verify plan is APPROVED/RUNNING and Git isolation is READY_FOR_DEVELOPMENT.
        2. Resolve target step; enforce DAG dependencies and executability.
        3. Transition step -> READY.
        4. For mutating actions, transition -> AWAITING_CONFIRMATION and obtain confirmation.
        5. Transition step -> IN_PROGRESS and execute bounded actions.
        6. Transition step -> VERIFYING and execute non-executing AST/JSON checks.
        7. If verified: Transition step -> COMPLETED, refresh plan state.
           If verification fails: Increment retries; transition -> FAILED or BLOCKED.
        8. Return structured StepExecutionResult with diff summary.
        """
        # 1. Verify Plan Authorization
        plan = self._get_verified_plan(plan_id)
        if plan.status not in {PlanStatus.APPROVED, PlanStatus.RUNNING}:
            raise PlanNotApprovedError(
                f"Cannot execute plan '{plan_id}': Status is '{plan.status.value.upper()}', expected APPROVED."
            )

        # 2. Verify Git Isolation
        ctx = self.development_context.isolation_manager.get_isolation_context(plan_id)
        if not ctx or ctx.isolation_status != IsolationStatus.READY_FOR_DEVELOPMENT:
            raise IsolationNotReadyError(
                f"Git isolation for plan '{plan_id}' is not READY_FOR_DEVELOPMENT."
            )

        # 3. Resolve Target Step
        if step_id:
            step = plan.get_task(step_id.strip())
            if not step:
                raise StepNotExecutableError(f"Step '{step_id}' does not belong to plan '{plan_id}'.")
        else:
            step = self.get_next_executable_step(plan_id)
            if not step:
                raise StepNotExecutableError(f"No executable steps found for plan '{plan_id}'.")

        # 4. Enforce Dependencies
        self.check_step_dependencies(plan, step)

        # 5. Check Executability
        step_status_str = step.status.value if hasattr(step.status, "value") else str(step.status)
        if step_status_str in {StepStatus.COMPLETED.value, TaskStatus.COMPLETED.value}:
            raise StepNotExecutableError(f"Step '{step.id}' is already COMPLETED.")
        if step_status_str in {StepStatus.BLOCKED.value, TaskStatus.BLOCKED.value}:
            raise StepNotExecutableError(f"Step '{step.id}' is BLOCKED by failed dependencies or retry limits.")
        if step_status_str in {StepStatus.CANCELLED.value, TaskStatus.CANCELLED.value}:
            raise StepNotExecutableError(f"Step '{step.id}' is CANCELLED.")

        # 6. Transition to READY
        self.transition_step_status(plan, step, StepStatus.READY, reason="Step selected for execution")

        # Setup DevelopmentContext binding
        self.development_context.set_active_plan(plan.id, step_id=step.id)

        # Default planned actions if none supplied
        actions = planned_actions or step.metadata.get("actions", [])
        if not actions and step.description:
            actions = [{"tool": "read_workspace_file", "arguments": {"path": "README.md"}}]

        # Check Step Action Limit
        if len(actions) > self.max_actions_per_step:
            raise ActionLimitExceededError(
                f"Step '{step.id}' specifies {len(actions)} actions, exceeding limit of {self.max_actions_per_step}."
            )

        executed_actions: list[dict[str, Any]] = []

        # 7. Execute Actions with Confirmation
        for action in actions:
            tool_name = action.get("tool", "")
            args = action.get("arguments", {})
            target_path = args.get("path", "")

            # Check Total Plan Action Limit
            plan_actions = self._plan_action_counts.get(plan.id, 0) + 1
            if plan_actions > self.max_total_actions_per_plan:
                raise ActionLimitExceededError(
                    f"Total plan action limit ({self.max_total_actions_per_plan}) exceeded for plan '{plan.id}'."
                )
            self._plan_action_counts[plan.id] = plan_actions

            tool = self.tool_registry.get(tool_name)
            if not tool:
                raise OrchestrationError(f"Requested tool '{tool_name}' is not registered.")

            # Require confirmation for Level 2 mutating tools (Write / Edit)
            if tool.autonomy_level >= AutonomyLevel.LEVEL_2:
                summary = action.get("summary", f"{tool_name} on {target_path}")
                conf = self.request_confirmation(
                    plan_id=plan.id,
                    step_id=step.id,
                    tool_name=tool_name,
                    target_path=target_path,
                    summary=summary,
                )

                # Prompt via callback if provided
                if confirmation_callback:
                    granted = confirmation_callback(conf)
                    if granted:
                        self._grant_confirmation(conf.confirmation_id)
                    else:
                        self.reject_confirmation(conf.confirmation_id)
                        return StepExecutionResult(
                            success=False,
                            plan_id=plan.id,
                            step_id=step.id,
                            status=StepStatus.FAILED,
                            error="Action rejected by user confirmation.",
                        )
                else:
                    # Require pre-granted confirmation
                    if not conf.granted:
                        return StepExecutionResult(
                            success=False,
                            plan_id=plan.id,
                            step_id=step.id,
                            status=StepStatus.AWAITING_CONFIRMATION,
                            error=f"Confirmation required for {tool_name} on {target_path}.",
                        )

            # Transition step to IN_PROGRESS
            self.transition_step_status(
                plan, step, StepStatus.IN_PROGRESS, reason=f"Executing tool {tool_name}"
            )

            # Execute tool action
            result = self.tool_registry.execute(tool_name, args)
            executed_actions.append({
                "tool": tool_name,
                "arguments": args,
                "success": result.success,
                "data": result.data,
                "error": result.error,
            })

            self._record_audit_event(
                event_type="TOOL_ACTION_EXECUTED",
                plan_id=plan.id,
                step_id=step.id,
                tool_name=tool_name,
                target_path=target_path,
                status="success" if result.success else "failed",
                details={"arguments": args, "error": result.error},
            )

            if not result.success:
                retries = self._step_retries.get(step.id, 0) + 1
                self._step_retries[step.id] = retries
                if retries > self.max_retries_per_step:
                    target_status = StepStatus.BLOCKED
                    reason = f"Max retries ({self.max_retries_per_step}) exceeded. Step is BLOCKED."
                else:
                    target_status = StepStatus.FAILED
                    reason = f"Tool execution failed: {result.error}"

                self.transition_step_status(plan, step, target_status, reason=reason)
                plan._refresh_plan_status()
                self.approval_manager.save_plan(plan)
                return StepExecutionResult(
                    success=False,
                    plan_id=plan.id,
                    step_id=step.id,
                    status=target_status,
                    actions_executed=executed_actions,
                    error=result.error,
                )

        # 8. Transition to VERIFYING
        self.transition_step_status(
            plan, step, StepStatus.VERIFYING, reason="Running step self-verification"
        )

        verification_result = self._run_step_verification(plan, step, executed_actions)

        # 9. Handle Verification Outcome
        if verification_result.get("passed", False):
            self.transition_step_status(
                plan, step, StepStatus.COMPLETED, reason="Step verification passed"
            )
            step_success = True
            step_error = None
        else:
            step_success = False
            step_error = verification_result.get("summary", "Verification failed.")
            retries = self._step_retries.get(step.id, 0) + 1
            self._step_retries[step.id] = retries

            if retries > self.max_retries_per_step:
                self.transition_step_status(
                    plan, step, StepStatus.BLOCKED, reason=f"Max retries ({self.max_retries_per_step}) exceeded."
                )
            else:
                self.transition_step_status(
                    plan, step, StepStatus.FAILED, reason=f"Verification failed (attempt {retries}): {step_error}"
                )

        # Update overall plan state
        plan._refresh_plan_status()
        self.approval_manager.save_plan(plan)

        # 10. Generate Diff Summary
        ws_root = self.development_context.get_active_workspace()
        diff_summary = self.git_manager.get_worktree_diff(ws_root)

        return StepExecutionResult(
            success=step_success,
            plan_id=plan.id,
            step_id=step.id,
            status=step.status if isinstance(step.status, StepStatus) else StepStatus(step.status.value),
            actions_executed=executed_actions,
            verification=verification_result,
            diff_summary=diff_summary,
            error=step_error,
        )

    # -------------------------------------------------------------------------
    # Verification Hook
    # -------------------------------------------------------------------------

    def _run_step_verification(
        self,
        plan: Plan,
        step: Task,
        actions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Perform non-executing verification on files touched during step execution."""
        ws_root = self.development_context.get_active_workspace()
        verifier = self.development_context.isolation_manager if hasattr(self.development_context, "isolation_manager") else None
        
        # Check files modified in this step
        for action in actions:
            target_path = action.get("arguments", {}).get("path")
            if not target_path:
                continue
            
            clean_rel = target_path.strip().replace("\\", "/")
            full_path = ws_root / clean_rel
            if not full_path.exists():
                continue

            ext = full_path.suffix.lower()
            if ext == ".py":
                try:
                    import ast
                    content = full_path.read_text(encoding="utf-8", errors="replace")
                    ast.parse(content, filename=str(full_path))
                except SyntaxError as syn_err:
                    return {
                        "passed": False,
                        "verifier": "python_syntax",
                        "summary": f"Python syntax error in '{clean_rel}': {syn_err.msg} at line {syn_err.lineno}",
                    }
            elif ext == ".json":
                try:
                    import json
                    content = full_path.read_text(encoding="utf-8", errors="replace")
                    json.loads(content)
                except Exception as json_err:
                    return {
                        "passed": False,
                        "verifier": "json_format",
                        "summary": f"Malformed JSON in '{clean_rel}': {json_err}",
                    }

        return {
            "passed": True,
            "verifier": "static_verifiers",
            "summary": "All modified files passed syntax and structure verification.",
        }

    # -------------------------------------------------------------------------
    # Internal Helpers
    # -------------------------------------------------------------------------

    def _get_verified_plan(self, plan_id: str) -> Plan:
        clean_id = str(plan_id or "").strip()
        plan = self.approval_manager.get_plan(clean_id)
        if not plan:
            raise ActiveContextNotFoundError(f"Plan '{clean_id}' does not exist.")
        return plan
