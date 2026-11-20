"""Git Isolation Manager coordinating safe workspaces and branch boundaries (Phase 4 Step 2).

Connects Approved Plans to isolated Git branches and disposable worktrees:
APPROVED PLAN ──► Repository Safety Check ──► Git Branch ──► Disposable Worktree ──► READY_FOR_DEVELOPMENT
"""

from __future__ import annotations

import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.git.exceptions import (
    BranchExistsError,
    GitIsolationError,
    PlanNotApprovedError,
    RepositoryDirtyError,
    RepositoryNotFoundError,
    WorktreeError,
)
from app.git.manager import GitManager
from app.git.models import GitIsolationContext, IsolationStatus
from app.memory.base import BasePersistentMemory, MemoryCategory
from app.planning.approval import ApprovalManager
from app.planning.models import Plan, PlanStatus, UserTask
from app.workspace.disposable import DisposableWorkspace, DisposableWorkspaceManager


class GitIsolationManager:
    """Coordinates the Git isolation lifecycle for approved plans.
    
    Security Guarantees:
    - Only APPROVED plans can ever be isolated.
    - Dirty repositories are strictly rejected; user changes are never overwritten or discarded.
    - Branch and worktree creation is transactional; failures cleanly rollback KRIS-created resources.
    - Isolation strictly establishes an environment; it executes NO code, commits, or deployments.
    """

    def __init__(
        self,
        git_manager: GitManager,
        workspace_manager: DisposableWorkspaceManager,
        approval_manager: ApprovalManager,
        persistent_memory: Optional[BasePersistentMemory] = None,
    ) -> None:
        self.git_manager: GitManager = git_manager
        self.workspace_manager: DisposableWorkspaceManager = workspace_manager
        self.approval_manager: ApprovalManager = approval_manager
        self.persistent_memory: Optional[BasePersistentMemory] = persistent_memory
        self._contexts: dict[str, GitIsolationContext] = {}

        if self.persistent_memory is not None:
            self._load_from_persistence()

    def _load_from_persistence(self) -> None:
        """Hydrate in-memory isolation contexts from persistent storage."""
        if not self.persistent_memory:
            return

        try:
            records = self.persistent_memory.find_records(
                category=MemoryCategory.TASK,
                limit=100,
            )
            for rec in records:
                if rec.key and rec.key.startswith("isolation:") and rec.metadata:
                    plan_id = rec.metadata.get("plan_id")
                    if plan_id and plan_id not in self._contexts:
                        ctx = GitIsolationContext.from_dict(rec.metadata)
                        self._contexts[plan_id] = ctx
        except Exception:
            pass

    def _persist_context(self, context: GitIsolationContext) -> None:
        """Save isolation context record to persistent database."""
        if not self.persistent_memory:
            return

        try:
            self.persistent_memory.store_record(
                category=MemoryCategory.TASK,
                content=f"Git isolation context for plan {context.plan_id} on branch {context.branch_name}",
                key=f"isolation:{context.plan_id}",
                metadata=context.to_dict(),
            )
        except Exception:
            pass

    def prepare_isolation(self, plan_id: str) -> GitIsolationContext:
        """Prepare an isolated Git branch and disposable worktree for an APPROVED plan.
        
        Args:
            plan_id: Identifier of the approved plan.
            
        Returns:
            GitIsolationContext: The initialized isolation record with status READY_FOR_DEVELOPMENT.
            
        Raises:
            PlanNotApprovedError: If plan is in DRAFT, READY_FOR_APPROVAL, REJECTED, or CANCELLED status.
            RepositoryNotFoundError: If project root is not a Git repository.
            RepositoryDirtyError: If uncommitted changes exist in the user's working tree.
            BranchExistsError: If a branch for this task already exists.
            GitIsolationError: On transactional failure during worktree or branch creation.
        """
        if not plan_id or not isinstance(plan_id, str):
            raise GitIsolationError("plan_id must be a non-empty string.")

        clean_plan_id = plan_id.strip()

        # 1. Plan Authorization Check
        plan = self.approval_manager.get_plan(clean_plan_id)
        if not plan:
            raise GitIsolationError(f"Plan '{clean_plan_id}' does not exist.")

        if plan.status != PlanStatus.APPROVED:
            raise PlanNotApprovedError(
                f"Cannot isolate plan '{clean_plan_id}'. Plan must be APPROVED first. "
                f"Current status: '{plan.status.value.upper()}'."
            )

        # Retrieve parent task
        user_task = self.approval_manager.get_task(plan.task_id or "")
        task_id = user_task.id if user_task else (plan.task_id or plan.id)

        # 2. Repository Safety Checks
        if not self.git_manager.detect_repository():
            raise RepositoryNotFoundError(
                f"Project is not a Git repository: '{self.git_manager.project_root}'. "
                "KRIS will not automatically initialize Git or alter the project."
            )

        repo_status = self.git_manager.get_repository_status()
        if not repo_status.is_clean:
            raise RepositoryDirtyError(
                "Cannot prepare Git isolation because the repository contains "
                f"uncommitted user changes ({repo_status.uncommitted_summary}). "
                "Commit, stash, or clean your working tree before preparing isolation."
            )

        # 3. Deterministic Branch Generation & Collision Prevention
        branch_name = self.git_manager.generate_branch_name(task_id)
        if self.git_manager.branch_exists(branch_name):
            raise BranchExistsError(
                f"Branch '{branch_name}' already exists for this task. "
                "Collision prevented; will not overwrite or attach to an existing branch."
            )

        # 4. Transactional Isolation Workflow
        created_branch_by_kris = False
        target_dir: Optional[Path] = None

        try:
            # Step A: Create Branch
            self.git_manager.create_branch(branch_name)
            created_branch_by_kris = True

            # Step B: Prepare Disposable Worktree Directory
            clean_tid = re.sub(r"[^A-Za-z0-9_-]", "_", task_id)[:32].lstrip("-._") or "task"
            ws_id = f"ws_task_{clean_tid}_{uuid.uuid4().hex[:8]}"
            target_dir = (self.workspace_manager.workspaces_base_dir / ws_id).resolve()

            # Containment check
            if not target_dir.is_relative_to(self.workspace_manager.workspaces_base_dir):
                raise GitIsolationError(f"Workspace path escape prevented: '{ws_id}'.")

            # Step C: Mount Git Worktree at target_dir
            self.git_manager.create_worktree(target_dir, branch_name)

            # Step D: Wrap with DisposableWorkspace
            workspace = DisposableWorkspace(
                workspace_id=ws_id,
                task_id=task_id,
                root_path=target_dir,
                metadata={
                    "plan_id": plan.id,
                    "branch_name": branch_name,
                    "is_git_worktree": True,
                },
            )
            self.workspace_manager._workspaces[ws_id] = workspace

            # Step E: Construct Isolation Context
            context = GitIsolationContext(
                task_id=task_id,
                plan_id=plan.id,
                branch_name=branch_name,
                workspace_id=ws_id,
                workspace_path=str(target_dir),
                isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
                created_by_kris=True,
                metadata={
                    "task_title": user_task.title if user_task else "",
                    "goal": plan.goal,
                },
            )

            # Update task & plan bindings
            if user_task:
                user_task.workspace_id = ws_id
            plan.metadata["isolation"] = context.to_dict()

            self._contexts[plan.id] = context
            self._persist_context(context)

            return context

        except Exception as err:
            # Rollback KRIS-created resources
            if target_dir and target_dir.exists():
                try:
                    self.git_manager.remove_worktree(target_dir, force=True)
                except Exception:
                    shutil.rmtree(target_dir, ignore_errors=True)

            if created_branch_by_kris:
                try:
                    self.git_manager.delete_branch(branch_name, force=True)
                except Exception:
                    pass

            if isinstance(err, (GitIsolationError, BranchExistsError, RepositoryDirtyError, RepositoryNotFoundError)):
                raise
            raise GitIsolationError(f"Failed to prepare Git isolation for plan '{plan_id}': {err}") from err

    def get_isolation_context(self, plan_id: str) -> Optional[GitIsolationContext]:
        """Retrieve existing isolation context for a plan."""
        if not plan_id:
            return None
        clean_id = plan_id.strip()
        if clean_id in self._contexts:
            return self._contexts[clean_id]

        if self.persistent_memory:
            recs = self.persistent_memory.find_records(
                category=MemoryCategory.TASK,
                key=f"isolation:{clean_id}",
                limit=1,
            )
            if recs and recs[0].metadata:
                ctx = GitIsolationContext.from_dict(recs[0].metadata)
                self._contexts[clean_id] = ctx
                return ctx

        return None

    def list_isolations(self) -> list[GitIsolationContext]:
        """List all active or registered Git isolation contexts."""
        return list(self._contexts.values())

    def cleanup_isolation(self, plan_id: str, force: bool = False) -> None:
        """Clean up disposable worktree and mark isolation status as CLEANED.
        
        Args:
            plan_id: Identifier of the plan to clean up.
            force: Force removal of worktree even if untracked files exist.
        """
        context = self.get_isolation_context(plan_id)
        if not context:
            return

        # 1. Remove Git Worktree
        if context.workspace_path:
            self.git_manager.remove_worktree(context.workspace_path, force=force)

        # 2. Discard Workspace in DisposableWorkspaceManager
        if context.workspace_id:
            self.workspace_manager.discard_workspace(context.workspace_id)

        # 3. Transition Status
        context.isolation_status = IsolationStatus.CLEANED
        context.updated_at = datetime.now(timezone.utc).isoformat()

        self._persist_context(context)

    def get_isolation_context_by_workspace_id(self, workspace_id: str) -> Optional[GitIsolationContext]:
        """Retrieve isolation context associated with a workspace ID."""
        if not workspace_id:
            return None
        clean_ws_id = workspace_id.strip()
        for ctx in self._contexts.values():
            if ctx.workspace_id == clean_ws_id:
                return ctx

        if self.persistent_memory:
            try:
                records = self.persistent_memory.find_records(
                    category=MemoryCategory.TASK,
                    limit=100,
                )
                for rec in records:
                    if rec.key and rec.key.startswith("isolation:") and rec.metadata:
                        if rec.metadata.get("workspace_id") == clean_ws_id:
                            ctx = GitIsolationContext.from_dict(rec.metadata)
                            self._contexts[ctx.plan_id] = ctx
                            return ctx
            except Exception:
                pass
        return None

    def remove_worktree_only(self, workspace_path: Path | str, force: bool = True) -> tuple[bool, Optional[str]]:
        """Unlink Git worktree without modifying or removing filesystem directory.

        Returns:
            tuple[bool, Optional[str]]: (success, error_message)
        """
        try:
            self.git_manager.remove_worktree_discrete(workspace_path, force=force)
            return True, None
        except Exception as exc:
            return False, str(exc)
