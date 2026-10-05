"""Domain models for Git Isolation in KRIS AI (Phase 4 Step 2).

Defines lifecycle status enums, repository health status containers,
and persistent isolation context records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


class IsolationStatus(str, Enum):
    """Lifecycle states for a task's Git isolation boundary."""
    NOT_STARTED = "not_started"
    BRANCH_CREATED = "branch_created"
    WORKSPACE_CREATED = "workspace_created"
    READY_FOR_DEVELOPMENT = "ready_for_development"
    FAILED = "failed"
    CLEANED = "cleaned"


@dataclass(frozen=True)
class GitRepositoryStatus:
    """Read-only snapshot of working tree cleanliness and current branch."""
    is_clean: bool
    current_branch: str
    has_untracked_files: bool = False
    has_modified_files: bool = False
    has_staged_files: bool = False
    uncommitted_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert repository status to a safe dictionary."""
        return {
            "is_clean": self.is_clean,
            "current_branch": self.current_branch,
            "has_untracked_files": self.has_untracked_files,
            "has_modified_files": self.has_modified_files,
            "has_staged_files": self.has_staged_files,
            "uncommitted_summary": self.uncommitted_summary,
        }


@dataclass
class GitIsolationContext:
    """Persistent state record binding a plan, task, Git branch, and isolated workspace."""
    task_id: str
    plan_id: str
    branch_name: str
    workspace_id: str
    workspace_path: str
    isolation_status: IsolationStatus = IsolationStatus.NOT_STARTED
    created_by_kris: bool = True
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize isolation context to dictionary format."""
        return {
            "task_id": self.task_id,
            "plan_id": self.plan_id,
            "branch_name": self.branch_name,
            "workspace_id": self.workspace_id,
            "workspace_path": self.workspace_path,
            "isolation_status": self.isolation_status.value,
            "created_by_kris": self.created_by_kris,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GitIsolationContext:
        """Hydrate an isolation context instance from a dictionary."""
        raw_status = data.get("isolation_status", IsolationStatus.NOT_STARTED.value)
        try:
            status = IsolationStatus(raw_status)
        except ValueError:
            status = IsolationStatus.NOT_STARTED

        return cls(
            task_id=str(data.get("task_id", "")),
            plan_id=str(data.get("plan_id", "")),
            branch_name=str(data.get("branch_name", "")),
            workspace_id=str(data.get("workspace_id", "")),
            workspace_path=str(data.get("workspace_path", "")),
            isolation_status=status,
            created_by_kris=bool(data.get("created_by_kris", True)),
            created_at=str(data.get("created_at", datetime.now(timezone.utc).isoformat())),
            updated_at=str(data.get("updated_at", datetime.now(timezone.utc).isoformat())),
            metadata=dict(data.get("metadata", {})),
        )
