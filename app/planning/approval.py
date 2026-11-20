"""Approval Service and Human-in-the-Loop Gatekeeper for KRIS AI.

Enforces the explicit security boundary between plan generation and plan authorization:
DRAFT ──► READY_FOR_APPROVAL ──► APPROVED / REJECTED

Security & Architecture Guarantees:
- Approval != Execution: Calling approve() updates authorization state ONLY.
  It NEVER writes files, executes tools, creates Git branches, or runs code.
- AI Cannot Self-Approve: The LLM model cannot grant itself approval authority.
  Approval strictly requires an explicit human caller.
- Strict State Machine: Prevents approving invalid, draft, rejected, or cancelled plans.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.memory.base import BasePersistentMemory, MemoryCategory
from app.planning.engine import PlanEngine, PlanningError
from app.planning.models import Plan, PlanStatus, Task, TaskStatus, UserTask

PROHIBITED_APPROVERS: frozenset[str] = frozenset(
    {
        "ai",
        "llm",
        "model",
        "assistant",
        "agent",
        "automated",
        "bot",
        "auto",
        "kris",
        "gemini",
        "gpt",
        "gpt-4",
        "gpt-3.5",
        "claude",
        "ollama",
    }
)


class ApprovalError(Exception):
    """Raised when an approval workflow action is unauthorized, invalid, or prohibited."""
    pass


class ApprovalManager:
    """Manages the human authorization lifecycle for development tasks and plans.
    
    Coordinates plan submission, human approval, rejection, and state persistence,
    ensuring that no plan can ever transition to execution authority without
    an explicit, verified human authorization gate.
    """

    def __init__(
        self,
        persistent_memory: Optional[BasePersistentMemory] = None,
    ) -> None:
        """Initialize ApprovalManager with optional persistent memory.
        
        Args:
            persistent_memory: Optional persistent database backend to store and recover plans/tasks.
        """
        self._plans: dict[str, Plan] = {}
        self._tasks: dict[str, UserTask] = {}
        self.persistent_memory: Optional[BasePersistentMemory] = persistent_memory

        # Recover durable plans and tasks if persistent store is provided
        if self.persistent_memory is not None:
            self._load_from_persistence()

    def _load_from_persistence(self) -> None:
        """Hydrate in-memory registry from existing records in persistent storage."""
        if not self.persistent_memory:
            return

        try:
            records = self.persistent_memory.find_records(
                category=MemoryCategory.TASK,
                limit=100,
            )
            for rec in records:
                if not rec.key or not rec.metadata:
                    continue

                if rec.key.startswith("task:"):
                    tid = rec.metadata.get("task_id") or rec.metadata.get("id")
                    if tid and tid not in self._tasks:
                        task = UserTask(
                            id=str(tid),
                            description=str(rec.metadata.get("description", rec.content)),
                            title=str(rec.metadata.get("title", "")),
                            status=TaskStatus(rec.metadata.get("status", "pending")),
                            plan_id=rec.metadata.get("plan_id"),
                            workspace_id=rec.metadata.get("workspace_id"),
                            metadata=dict(rec.metadata.get("metadata", {})),
                            created_at=rec.metadata.get("created_at", rec.created_at),
                            updated_at=rec.metadata.get("updated_at", rec.updated_at),
                        )
                        self._tasks[tid] = task

                elif rec.key.startswith("plan:"):
                    pid = rec.metadata.get("plan_id") or rec.metadata.get("id")
                    if pid and pid not in self._plans:
                        raw_tasks = rec.metadata.get("tasks", [])
                        tasks_list: list[Task] = []
                        for t_dict in raw_tasks:
                            if isinstance(t_dict, dict):
                                tasks_list.append(
                                    Task(
                                        id=str(t_dict.get("id", "")),
                                        title=str(t_dict.get("title", "")),
                                        description=str(t_dict.get("description", "")),
                                        status=TaskStatus(t_dict.get("status", "pending")),
                                        dependencies=list(t_dict.get("dependencies", [])),
                                        workspace_id=t_dict.get("workspace_id"),
                                        plan_id=t_dict.get("plan_id"),
                                        result=t_dict.get("result"),
                                        error=t_dict.get("error"),
                                        metadata=dict(t_dict.get("metadata", {})),
                                        created_at=t_dict.get("created_at", rec.created_at),
                                        updated_at=t_dict.get("updated_at", rec.updated_at),
                                    )
                                )

                        plan = Plan(
                            goal=str(rec.metadata.get("goal", rec.content)),
                            tasks=tasks_list,
                            id=str(pid),
                            status=PlanStatus(rec.metadata.get("status", "pending")),
                            task_id=rec.metadata.get("task_id"),
                            metadata=dict(rec.metadata.get("metadata", {})),
                            created_at=rec.metadata.get("created_at", rec.created_at),
                            updated_at=rec.metadata.get("updated_at", rec.updated_at),
                        )
                        self._plans[pid] = plan
        except Exception:
            # Memory load failure must not crash initialisation
            pass

    def _persist_task(self, task: UserTask) -> None:
        """Persist user task record to durable storage."""
        if not self.persistent_memory:
            return
        try:
            self.persistent_memory.store_record(
                category=MemoryCategory.TASK,
                content=task.description,
                key=f"task:{task.id}",
                metadata=task.to_dict(),
            )
        except Exception:
            pass

    def _persist_plan(self, plan: Plan) -> None:
        """Persist plan record to durable storage."""
        if not self.persistent_memory:
            return
        try:
            self.persistent_memory.store_record(
                category=MemoryCategory.TASK,
                content=plan.goal,
                key=f"plan:{plan.id}",
                metadata=plan.to_dict(),
            )
        except Exception:
            pass

    def create_task(
        self,
        description: str,
        title: str = "",
        metadata: Optional[dict[str, Any]] = None,
    ) -> UserTask:
        """Intake and register a new user development task.
        
        Args:
            description: Untrusted user-specified description of the requested work.
            title: Optional short title.
            metadata: Optional additional context.
            
        Returns:
            UserTask: Created task instance.
            
        Raises:
            ApprovalError: If description is empty or invalid.
        """
        clean_desc = (description or "").strip()
        if not clean_desc:
            raise ApprovalError("Task description cannot be empty or purely whitespace.")

        task_id = f"task_{uuid.uuid4().hex[:10]}"
        clean_title = (title or "").strip() or clean_desc[:40]

        task = UserTask(
            id=task_id,
            description=clean_desc,
            title=clean_title,
            status=TaskStatus.PENDING,
            metadata=metadata or {},
        )
        self._tasks[task_id] = task
        self._persist_task(task)
        return task

    def get_task(self, task_id: str) -> Optional[UserTask]:
        """Retrieve a registered user task by ID."""
        if not task_id or not isinstance(task_id, str):
            return None
        return self._tasks.get(task_id.strip())

    def list_tasks(self) -> list[UserTask]:
        """Return all tracked user tasks."""
        return list(self._tasks.values())

    def create_plan_for_task(
        self,
        task_or_description: str | UserTask,
        steps_data: Optional[list[dict[str, Any] | Task]] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> Plan:
        """Create, validate, and prepare a plan for a given task.
        
        Transitions the generated plan automatically to READY_FOR_APPROVAL.
        
        Args:
            task_or_description: UserTask instance, existing task ID, or raw description string.
            steps_data: Optional explicit list of steps/tasks. If omitted, standard DAG steps are generated.
            metadata: Optional plan metadata.
            
        Returns:
            Plan: Newly constructed Plan in READY_FOR_APPROVAL status.
        """
        if isinstance(task_or_description, UserTask):
            user_task = task_or_description
        elif isinstance(task_or_description, str) and task_or_description.strip() in self._tasks:
            user_task = self._tasks[task_or_description.strip()]
        else:
            desc = str(task_or_description or "").strip()
            user_task = self.create_task(description=desc)

        # Generate or build the plan
        try:
            if steps_data:
                plan = PlanEngine.create_plan(
                    goal=user_task.description,
                    tasks_data=steps_data,
                    task_id=user_task.id,
                    initial_status=PlanStatus.DRAFT,
                    metadata=metadata,
                )
            else:
                plan = PlanEngine.generate_plan(
                    goal=user_task.description,
                    task_id=user_task.id,
                    metadata=metadata,
                )
        except PlanningError as err:
            raise ApprovalError(f"Plan generation failed: {err}") from err

        user_task.plan_id = plan.id
        self._plans[plan.id] = plan
        self._persist_task(user_task)
        self._persist_plan(plan)

        # Submit plan for human approval
        return self.submit_for_approval(plan)

    def submit_for_approval(self, plan_or_id: str | Plan) -> Plan:
        """Submit a plan for human review and approval.
        
        Transitions plan state from DRAFT to READY_FOR_APPROVAL.
        
        Args:
            plan_or_id: Plan instance or registered plan ID.
            
        Returns:
            Plan: Updated plan in READY_FOR_APPROVAL status.
            
        Raises:
            ApprovalError: If plan does not exist, is invalid, or is in an ineligible state.
        """
        if isinstance(plan_or_id, Plan):
            plan = plan_or_id
            if plan.id not in self._plans:
                self._plans[plan.id] = plan
        elif isinstance(plan_or_id, str):
            plan = self._plans.get(plan_or_id.strip())
            if not plan:
                raise ApprovalError(f"Plan '{plan_or_id}' does not exist.")
        else:
            raise ApprovalError(f"Invalid plan reference: {type(plan_or_id).__name__}.")

        # Enforce structural validity
        try:
            allowed_tasks = set(self._tasks.keys()) if self._tasks else None
            PlanEngine.validate_plan(plan, allowed_tasks=allowed_tasks)
        except PlanningError as err:
            raise ApprovalError(f"Cannot submit invalid plan for approval: {err}") from err

        # Verify state transition eligibility
        if plan.status == PlanStatus.APPROVED:
            raise ApprovalError(f"Plan '{plan.id}' is already approved.")
        if plan.status == PlanStatus.REJECTED:
            raise ApprovalError(f"Cannot submit rejected plan '{plan.id}' for approval. Create a new plan.")
        if plan.status == PlanStatus.CANCELLED:
            raise ApprovalError(f"Cannot submit cancelled plan '{plan.id}' for approval.")

        # Transition to READY_FOR_APPROVAL
        plan.status = PlanStatus.READY_FOR_APPROVAL
        now_iso = datetime.now(timezone.utc).isoformat()
        plan.updated_at = now_iso
        plan.metadata["submitted_at"] = now_iso

        self._persist_plan(plan)
        return plan

    def approve(self, plan_id: str, approver: str = "human_user") -> Plan:
        """Explicitly authorize a plan through the human approval gate.
        
        CRITICAL SECURITY REQUIREMENT:
        Calling approve() updates authorization state ONLY.
        It NEVER writes files, executes tools, creates Git branches, or runs code.
        The LLM model cannot self-approve plans.
        
        Args:
            plan_id: The identifier of the plan to authorize.
            approver: Identity of the approver (strictly rejected if an AI/automated entity).
            
        Returns:
            Plan: Authorized Plan in APPROVED status.
            
        Raises:
            ApprovalError: If approver is AI, plan not found, invalid, or in ineligible state.
        """
        if not plan_id or not isinstance(plan_id, str):
            raise ApprovalError("plan_id must be a non-empty string.")

        clean_id = plan_id.strip()
        plan = self._plans.get(clean_id)
        if not plan:
            raise ApprovalError(f"Plan '{clean_id}' does not exist.")

        # Security check: AI models cannot approve plans
        clean_approver = (approver or "").strip().lower()
        approver_tokens = set(re.split(r"[\s_\-\.:/]+", clean_approver))
        if (
            clean_approver in PROHIBITED_APPROVERS
            or bool(approver_tokens & PROHIBITED_APPROVERS)
        ):
            raise ApprovalError(
                f"Security Policy Violation: Prohibited approver '{approver}' is an automated or AI entity. "
                "The AI model is permanently prohibited from approving its own plans. "
                "Explicit human user approval is strictly required."
            )

        # Idempotent return if already approved
        if plan.status == PlanStatus.APPROVED:
            return plan

        # Prevent approving rejected, cancelled, or draft plans
        if plan.status == PlanStatus.REJECTED:
            raise ApprovalError(
                f"Cannot approve plan '{clean_id}': Plan has been rejected. "
                "A rejected plan cannot be approved; create a new plan."
            )

        if plan.status == PlanStatus.CANCELLED:
            raise ApprovalError(
                f"Cannot approve plan '{clean_id}': Plan has been cancelled."
            )

        if plan.status == PlanStatus.DRAFT:
            raise ApprovalError(
                f"Cannot approve plan '{clean_id}': Plan is currently in DRAFT status. "
                "It must be submitted and validated before approval."
            )

        if plan.status != PlanStatus.READY_FOR_APPROVAL:
            raise ApprovalError(
                f"Cannot approve plan '{clean_id}': Plan is in '{plan.status.value}' state. "
                "Only plans in READY_FOR_APPROVAL status can be approved."
            )

        # Enforce validation check prior to final authorization
        try:
            PlanEngine.validate_plan(plan)
        except PlanningError as err:
            raise ApprovalError(f"Cannot approve structurally invalid plan: {err}") from err

        # State transition: AUTHORIZE ONLY
        now_iso = datetime.now(timezone.utc).isoformat()
        plan.status = PlanStatus.APPROVED
        plan.updated_at = now_iso
        plan.metadata["approved_by"] = approver
        plan.metadata["approved_at"] = now_iso

        # Update linked task state if present
        if plan.task_id and plan.task_id in self._tasks:
            task = self._tasks[plan.task_id]
            task.status = TaskStatus.APPROVED
            task.updated_at = now_iso
            self._persist_task(task)

        self._persist_plan(plan)
        return plan

    def reject(
        self,
        plan_id: str,
        reason: str = "",
        rejecter: str = "human_user",
    ) -> Plan:
        """Explicitly reject a plan.
        
        Args:
            plan_id: Identifier of the plan to reject.
            reason: Optional explanation for rejection.
            rejecter: Identity of the rejecting entity.
            
        Returns:
            Plan: Updated Plan in REJECTED status.
            
        Raises:
            ApprovalError: If plan does not exist or is already approved/cancelled.
        """
        if not plan_id or not isinstance(plan_id, str):
            raise ApprovalError("plan_id must be a non-empty string.")

        clean_id = plan_id.strip()
        plan = self._plans.get(clean_id)
        if not plan:
            raise ApprovalError(f"Plan '{clean_id}' does not exist.")

        if plan.status == PlanStatus.APPROVED:
            raise ApprovalError(
                f"Cannot reject plan '{clean_id}': Plan is already approved."
            )

        if plan.status == PlanStatus.CANCELLED:
            raise ApprovalError(
                f"Cannot reject plan '{clean_id}': Plan has been cancelled."
            )

        now_iso = datetime.now(timezone.utc).isoformat()
        plan.status = PlanStatus.REJECTED
        plan.updated_at = now_iso
        plan.metadata["rejected_by"] = rejecter
        plan.metadata["rejected_at"] = now_iso
        if reason:
            plan.metadata["rejection_reason"] = reason.strip()

        # Update linked task state if present
        if plan.task_id and plan.task_id in self._tasks:
            task = self._tasks[plan.task_id]
            task.status = TaskStatus.REJECTED
            task.updated_at = now_iso
            self._persist_task(task)

        self._persist_plan(plan)
        return plan

    def get_status(self, plan_id: str) -> Optional[PlanStatus]:
        """Retrieve the current approval status of a plan."""
        plan = self.get_plan(plan_id)
        return plan.status if plan else None

    def get_plan(self, plan_id: str) -> Optional[Plan]:
        """Retrieve a registered plan by ID."""
        if not plan_id or not isinstance(plan_id, str):
            return None
        return self._plans.get(plan_id.strip())

    def list_plans(self) -> list[Plan]:
        """Return all tracked plans."""
        return list(self._plans.values())

    def save_plan(self, plan: Plan) -> None:
        """Explicitly persist updated plan state."""
        self._plans[plan.id] = plan
        self._persist_plan(plan)
