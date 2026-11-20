"""Task and Plan domain models for KRIS AI Planning Engine.

Defines the structure of goals, plans, tasks, steps, dependencies, and approval states,
ensuring strict separation between plan representation, authorization, and execution authority.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


class PlanStatus(str, Enum):
    """Lifecycle states for plans and task steps."""
    DRAFT = "draft"
    READY_FOR_APPROVAL = "ready_for_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    # Execution states
    PENDING = "pending"
    READY = "ready"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    APPROVED_FOR_EXECUTION = "approved_for_execution"
    IN_PROGRESS = "in_progress"
    RUNNING = "running"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"


class StepStatus(str, Enum):
    """Lifecycle states for individual plan steps (Phase 4 Step 4)."""
    PENDING = "pending"
    READY = "ready"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    APPROVED_FOR_EXECUTION = "approved_for_execution"
    IN_PROGRESS = "in_progress"
    RUNNING = "running"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


VALID_STEP_TRANSITIONS: dict[StepStatus, set[StepStatus]] = {
    StepStatus.PENDING: {StepStatus.READY, StepStatus.BLOCKED, StepStatus.CANCELLED},
    StepStatus.READY: {
        StepStatus.AWAITING_CONFIRMATION,
        StepStatus.IN_PROGRESS,
        StepStatus.RUNNING,
        StepStatus.BLOCKED,
        StepStatus.CANCELLED,
    },
    StepStatus.AWAITING_CONFIRMATION: {
        StepStatus.APPROVED_FOR_EXECUTION,
        StepStatus.FAILED,
        StepStatus.CANCELLED,
    },
    StepStatus.APPROVED_FOR_EXECUTION: {
        StepStatus.IN_PROGRESS,
        StepStatus.RUNNING,
        StepStatus.CANCELLED,
    },
    StepStatus.IN_PROGRESS: {
        StepStatus.VERIFYING,
        StepStatus.FAILED,
        StepStatus.BLOCKED,
        StepStatus.CANCELLED,
    },
    StepStatus.RUNNING: {
        StepStatus.VERIFYING,
        StepStatus.FAILED,
        StepStatus.BLOCKED,
        StepStatus.CANCELLED,
    },
    StepStatus.VERIFYING: {
        StepStatus.COMPLETED,
        StepStatus.FAILED,
        StepStatus.BLOCKED,
        StepStatus.CANCELLED,
    },
    StepStatus.FAILED: {
        StepStatus.READY,
        StepStatus.PENDING,
        StepStatus.BLOCKED,
        StepStatus.CANCELLED,
    },
    StepStatus.BLOCKED: {
        StepStatus.READY,
        StepStatus.PENDING,
        StepStatus.CANCELLED,
    },
    StepStatus.COMPLETED: set(),  # Terminal state
    StepStatus.CANCELLED: set(),  # Terminal state
}


def validate_step_transition(current: StepStatus | PlanStatus | str, target: StepStatus | PlanStatus | str) -> bool:
    """Validate whether transitioning from current to target step state is permitted."""
    try:
        cur_val = current.value if hasattr(current, "value") else str(current)
        tgt_val = target.value if hasattr(target, "value") else str(target)
        cur_enum = StepStatus(cur_val.lower())
        tgt_enum = StepStatus(tgt_val.lower())
    except (ValueError, AttributeError):
        return False
    allowed = VALID_STEP_TRANSITIONS.get(cur_enum, set())
    return tgt_enum in allowed


# Backward-compatible alias for existing tests and components
TaskStatus = PlanStatus


@dataclass
class UserTask:
    """Represents a user-initiated development task requested from KRIS AI."""
    id: str
    description: str
    title: str = ""
    status: TaskStatus = TaskStatus.PENDING
    plan_id: Optional[str] = None
    workspace_id: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @property
    def task_id(self) -> str:
        return self.id

    @property
    def state(self) -> TaskStatus:
        return self.status

    def to_dict(self) -> dict[str, Any]:
        """Serialize user task to dictionary representation."""
        return {
            "id": self.id,
            "task_id": self.id,
            "title": self.title,
            "description": self.description,
            "status": self.status.value,
            "state": self.status.value,
            "plan_id": self.plan_id,
            "workspace_id": self.workspace_id,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class Task:
    """Individual actionable unit or step within a Plan."""
    id: str
    title: str
    description: str = ""
    status: TaskStatus = TaskStatus.PENDING
    dependencies: list[str] = field(default_factory=list)
    workspace_id: Optional[str] = None
    plan_id: Optional[str] = None
    result: Optional[str] = None
    error: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @property
    def task_id(self) -> str:
        """Alias for id."""
        return self.id

    @property
    def step_id(self) -> str:
        """Alias for id representing a plan step."""
        return self.id

    @property
    def state(self) -> TaskStatus:
        """Alias for status."""
        return self.status

    def to_dict(self) -> dict[str, Any]:
        """Serialize task/step to dictionary representation."""
        return {
            "id": self.id,
            "task_id": self.id,
            "step_id": self.id,
            "title": self.title,
            "description": self.description,
            "status": self.status.value,
            "state": self.status.value,
            "dependencies": list(self.dependencies),
            "workspace_id": self.workspace_id,
            "plan_id": self.plan_id,
            "result": self.result,
            "error": self.error,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass
class Plan:
    """Structured plan coordinating multiple steps toward a goal."""
    goal: str
    tasks: list[Task] = field(default_factory=list)
    id: str = field(default_factory=lambda: f"plan_{uuid.uuid4().hex[:10]}")
    status: PlanStatus = PlanStatus.PENDING
    task_id: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @property
    def plan_id(self) -> str:
        """Alias for id."""
        return self.id

    @property
    def steps(self) -> list[Task]:
        """Alias for tasks representing plan steps."""
        return self.tasks

    @property
    def state(self) -> PlanStatus:
        """Alias for status."""
        return self.status

    def get_task(self, task_id: str) -> Optional[Task]:
        """Find step/task by ID."""
        for t in self.tasks:
            if t.id == task_id:
                return t
        return None

    def get_step(self, step_id: str) -> Optional[Task]:
        """Find step by ID."""
        return self.get_task(step_id)

    def get_next_runnable_task(self) -> Optional[Task]:
        """Identify the next step eligible for execution based on dependency resolution."""
        completed_ids = {t.id for t in self.tasks if t.status == TaskStatus.COMPLETED}
        failed_or_cancelled_ids = {
            t.id for t in self.tasks if t.status in {TaskStatus.FAILED, TaskStatus.CANCELLED}
        }

        for task in self.tasks:
            if task.status in {TaskStatus.PENDING, StepStatus.READY}:
                # If any dependency failed, mark task blocked
                if any(dep_id in failed_or_cancelled_ids for dep_id in task.dependencies):
                    task.status = TaskStatus.BLOCKED
                    task.updated_at = datetime.now(timezone.utc).isoformat()
                    continue

                # If all dependencies are satisfied, this task is ready to run
                if all(dep_id in completed_ids for dep_id in task.dependencies):
                    return task

        return None

    def update_task_status(
        self,
        task_id: str,
        status: TaskStatus | StepStatus,
        result: Optional[str] = None,
        error: Optional[str] = None,
    ) -> bool:
        """Update status and outputs of a task and refresh plan-level state."""
        task = self.get_task(task_id)
        if not task:
            return False

        task.status = status
        if result is not None:
            task.result = result
        if error is not None:
            task.error = error
        task.updated_at = datetime.now(timezone.utc).isoformat()

        self._refresh_plan_status()
        self.updated_at = datetime.now(timezone.utc).isoformat()
        return True

    def _refresh_plan_status(self) -> None:
        """Derive overall plan execution status from individual task states."""
        if not self.tasks:
            if self.status not in {PlanStatus.APPROVED, PlanStatus.DRAFT, PlanStatus.READY_FOR_APPROVAL}:
                self.status = TaskStatus.PENDING
            return

        statuses = {t.status for t in self.tasks}
        if all(s in {TaskStatus.COMPLETED, StepStatus.COMPLETED} for s in statuses):
            self.status = TaskStatus.COMPLETED
        elif any(s in {TaskStatus.BLOCKED, StepStatus.BLOCKED} for s in statuses):
            self.status = TaskStatus.BLOCKED
        elif any(
            s in {
                TaskStatus.RUNNING,
                StepStatus.IN_PROGRESS,
                StepStatus.RUNNING,
                StepStatus.VERIFYING,
                StepStatus.READY,
                StepStatus.AWAITING_CONFIRMATION,
                StepStatus.APPROVED_FOR_EXECUTION,
            }
            for s in statuses
        ) or any(s in {TaskStatus.COMPLETED, StepStatus.COMPLETED} for s in statuses):
            self.status = TaskStatus.RUNNING
        elif any(s in {TaskStatus.FAILED, StepStatus.FAILED} for s in statuses):
            if self.status in {PlanStatus.APPROVED, PlanStatus.RUNNING, TaskStatus.RUNNING}:
                self.status = TaskStatus.RUNNING
            else:
                self.status = TaskStatus.FAILED
        elif TaskStatus.CANCELLED in statuses and not any(
            s in {TaskStatus.RUNNING, StepStatus.IN_PROGRESS} for s in statuses
        ):
            self.status = TaskStatus.CANCELLED
        elif all(s in {TaskStatus.BLOCKED, StepStatus.BLOCKED} for s in statuses):
            self.status = TaskStatus.BLOCKED
        else:
            if self.status not in {PlanStatus.APPROVED, PlanStatus.DRAFT, PlanStatus.READY_FOR_APPROVAL}:
                self.status = TaskStatus.PENDING

    @property
    def is_complete(self) -> bool:
        """Check if all tasks in the plan are completed."""
        return self.status == TaskStatus.COMPLETED

    @property
    def is_failed(self) -> bool:
        """Check if plan has failed."""
        return self.status == TaskStatus.FAILED

    def to_dict(self) -> dict[str, Any]:
        """Serialize plan to dictionary."""
        return {
            "id": self.id,
            "plan_id": self.id,
            "task_id": self.task_id,
            "goal": self.goal,
            "status": self.status.value,
            "state": self.status.value,
            "tasks": [t.to_dict() for t in self.tasks],
            "steps": [t.to_dict() for t in self.tasks],
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
