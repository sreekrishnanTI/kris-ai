"""Unit and integration tests for GitIsolationManager in KRIS AI (Phase 4 Step 2).

Verifies plan approval prerequisites, repository cleanliness requirements,
transactional rollback, concurrency of tasks, and persistent isolation contexts.
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

import git

from app.git.exceptions import (
    BranchExistsError,
    GitIsolationError,
    PlanNotApprovedError,
    RepositoryDirtyError,
    RepositoryNotFoundError,
)
from app.git.isolation import GitIsolationManager
from app.git.manager import GitManager
from app.git.models import IsolationStatus
from app.memory.persistent import SQLitePersistentMemory
from app.planning.approval import ApprovalManager
from app.planning.models import PlanStatus
from app.workspace.disposable import DisposableWorkspaceManager


class TestGitIsolation(unittest.TestCase):
    """Test suite covering the end-to-end Git isolation workflow."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="kris_isolation_test_")
        self.project_root = Path(self.temp_dir) / "project"
        self.project_root.mkdir(parents=True, exist_ok=True)

        # Initialize clean git repository with initial commit and .gitignore
        self.repo = git.Repo.init(self.project_root)
        readme = self.project_root / "README.md"
        readme.write_text("# Project Root\n", encoding="utf-8")
        gitignore = self.project_root / ".gitignore"
        gitignore.write_text(".kris/\n*.db\n", encoding="utf-8")
        self.repo.index.add(["README.md", ".gitignore"])
        self.repo.index.commit("Initial commit")

        # Setup subsystems
        self.git_manager = GitManager(project_root=self.project_root)
        self.workspace_manager = DisposableWorkspaceManager(parent_root=self.project_root)
        self.db_path = str(Path(self.temp_dir) / "test_memory.db")
        self.persistent_memory = SQLitePersistentMemory(db_path=self.db_path)
        self.approval_manager = ApprovalManager(persistent_memory=self.persistent_memory)

        self.isolation_manager = GitIsolationManager(
            git_manager=self.git_manager,
            workspace_manager=self.workspace_manager,
            approval_manager=self.approval_manager,
            persistent_memory=self.persistent_memory,
        )

        # Helper task & plan
        self.task = self.approval_manager.create_task("Add user login authentication")
        self.plan = self.approval_manager.create_plan_for_task(self.task.id)

    def tearDown(self) -> None:
        try:
            self.persistent_memory.close()
        except Exception:
            pass
        try:
            self.repo.close()
        except Exception:
            pass
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_draft_plan_cannot_be_isolated(self) -> None:
        """Verify plans in DRAFT status are strictly rejected from isolation."""
        self.plan.status = PlanStatus.DRAFT
        with self.assertRaises(PlanNotApprovedError) as ctx:
            self.isolation_manager.prepare_isolation(self.plan.id)
        self.assertIn("must be APPROVED first", str(ctx.exception))
        self.assertIn("DRAFT", str(ctx.exception))

    def test_ready_for_approval_plan_cannot_be_isolated(self) -> None:
        """Verify plans in READY_FOR_APPROVAL status are strictly rejected from isolation."""
        self.assertEqual(self.plan.status, PlanStatus.READY_FOR_APPROVAL)
        with self.assertRaises(PlanNotApprovedError) as ctx:
            self.isolation_manager.prepare_isolation(self.plan.id)
        self.assertIn("must be APPROVED first", str(ctx.exception))
        self.assertIn("READY_FOR_APPROVAL", str(ctx.exception))

    def test_rejected_plan_cannot_be_isolated(self) -> None:
        """Verify plans in REJECTED status are strictly rejected from isolation."""
        self.approval_manager.reject(self.plan.id, reason="Security review failed")
        with self.assertRaises(PlanNotApprovedError) as ctx:
            self.isolation_manager.prepare_isolation(self.plan.id)
        self.assertIn("REJECTED", str(ctx.exception))

    def test_cancelled_plan_cannot_be_isolated(self) -> None:
        """Verify plans in CANCELLED status are strictly rejected from isolation."""
        self.plan.status = PlanStatus.CANCELLED
        with self.assertRaises(PlanNotApprovedError) as ctx:
            self.isolation_manager.prepare_isolation(self.plan.id)
        self.assertIn("CANCELLED", str(ctx.exception))

    def test_approved_plan_isolates_successfully(self) -> None:
        """Verify an APPROVED plan successfully creates a branch and disposable worktree."""
        self.approval_manager.approve(self.plan.id, approver="human_dev")
        self.assertEqual(self.plan.status, PlanStatus.APPROVED)

        context = self.isolation_manager.prepare_isolation(self.plan.id)

        self.assertEqual(context.isolation_status, IsolationStatus.READY_FOR_DEVELOPMENT)
        self.assertTrue(self.git_manager.branch_exists(context.branch_name))
        self.assertTrue(Path(context.workspace_path).exists())
        self.assertTrue((Path(context.workspace_path) / "README.md").exists())

        # Verify task and plan associations
        task = self.approval_manager.get_task(self.task.id)
        self.assertEqual(task.workspace_id, context.workspace_id)
        plan = self.approval_manager.get_plan(self.plan.id)
        self.assertIn("isolation", plan.metadata)

    def test_dirty_repository_refused_and_changes_preserved(self) -> None:
        """Verify uncommitted changes prevent isolation and are never discarded."""
        self.approval_manager.approve(self.plan.id, approver="human_dev")

        # Dirty the repository with an uncommitted user file
        user_file = self.project_root / "uncommitted_user_work.py"
        user_file.write_text("# precious user work", encoding="utf-8")

        with self.assertRaises(RepositoryDirtyError) as ctx:
            self.isolation_manager.prepare_isolation(self.plan.id)

        self.assertIn("uncommitted user changes", str(ctx.exception))
        # Ensure user work was NOT deleted or stashed
        self.assertTrue(user_file.exists())
        self.assertEqual(user_file.read_text(encoding="utf-8"), "# precious user work")

    def test_non_git_repository_rejected(self) -> None:
        """Verify non-git directories raise RepositoryNotFoundError without creating repo."""
        non_git_dir = Path(self.temp_dir) / "not_a_repo"
        non_git_dir.mkdir(parents=True, exist_ok=True)
        bad_git = GitManager(project_root=non_git_dir)
        bad_isolation = GitIsolationManager(
            git_manager=bad_git,
            workspace_manager=self.workspace_manager,
            approval_manager=self.approval_manager,
        )

        self.approval_manager.approve(self.plan.id, approver="human_dev")
        with self.assertRaises(RepositoryNotFoundError):
            bad_isolation.prepare_isolation(self.plan.id)

    def test_branch_collision_prevented(self) -> None:
        """Verify attempting to isolate when branch already exists raises BranchExistsError."""
        self.approval_manager.approve(self.plan.id, approver="human_dev")

        # Pre-create the branch that would be generated
        branch_name = self.git_manager.generate_branch_name(self.task.id)
        self.git_manager.create_branch(branch_name)

        with self.assertRaises(BranchExistsError):
            self.isolation_manager.prepare_isolation(self.plan.id)

    def test_concurrency_of_independent_tasks(self) -> None:
        """Verify task_A and task_B get separate branches and distinct isolated workspaces."""
        task_a = self.approval_manager.create_task("Task Alpha")
        plan_a = self.approval_manager.create_plan_for_task(task_a.id)
        self.approval_manager.approve(plan_a.id, approver="human_dev")

        task_b = self.approval_manager.create_task("Task Beta")
        plan_b = self.approval_manager.create_plan_for_task(task_b.id)
        self.approval_manager.approve(plan_b.id, approver="human_dev")

        ctx_a = self.isolation_manager.prepare_isolation(plan_a.id)
        ctx_b = self.isolation_manager.prepare_isolation(plan_b.id)

        # Branches must be distinct
        self.assertNotEqual(ctx_a.branch_name, ctx_b.branch_name)
        self.assertTrue(self.git_manager.branch_exists(ctx_a.branch_name))
        self.assertTrue(self.git_manager.branch_exists(ctx_b.branch_name))

        # Workspaces must be distinct
        self.assertNotEqual(ctx_a.workspace_id, ctx_b.workspace_id)
        self.assertNotEqual(ctx_a.workspace_path, ctx_b.workspace_path)
        self.assertTrue(Path(ctx_a.workspace_path).exists())
        self.assertTrue(Path(ctx_b.workspace_path).exists())

    def test_transactional_rollback_on_worktree_failure(self) -> None:
        """Verify KRIS-created branch is cleaned up if worktree mounting fails."""
        self.approval_manager.approve(self.plan.id, approver="human_dev")
        branch_name = self.git_manager.generate_branch_name(self.task.id)

        # Simulate worktree failure
        with patch.object(self.git_manager, "create_worktree", side_effect=RuntimeError("Mount failed")):
            with self.assertRaises(GitIsolationError):
                self.isolation_manager.prepare_isolation(self.plan.id)

        # Branch should have been rolled back
        self.assertFalse(self.git_manager.branch_exists(branch_name))

    def test_persistence_recovery_across_instances(self) -> None:
        """Verify isolation context recovers across process / manager restarts."""
        self.approval_manager.approve(self.plan.id, approver="human_dev")
        ctx = self.isolation_manager.prepare_isolation(self.plan.id)

        # Create new manager instance sharing the same SQLite DB
        new_isolation_manager = GitIsolationManager(
            git_manager=self.git_manager,
            workspace_manager=self.workspace_manager,
            approval_manager=self.approval_manager,
            persistent_memory=self.persistent_memory,
        )

        recovered_ctx = new_isolation_manager.get_isolation_context(self.plan.id)
        self.assertIsNotNone(recovered_ctx)
        self.assertEqual(recovered_ctx.branch_name, ctx.branch_name)
        self.assertEqual(recovered_ctx.workspace_id, ctx.workspace_id)
        self.assertEqual(recovered_ctx.isolation_status, IsolationStatus.READY_FOR_DEVELOPMENT)

    def test_cleanup_isolation(self) -> None:
        """Verify cleanup_isolation removes worktree and transitions state to CLEANED."""
        self.approval_manager.approve(self.plan.id, approver="human_dev")
        ctx = self.isolation_manager.prepare_isolation(self.plan.id)
        ws_path = Path(ctx.workspace_path)
        self.assertTrue(ws_path.exists())

        self.isolation_manager.cleanup_isolation(self.plan.id, force=True)

        self.assertFalse(ws_path.exists())
        updated_ctx = self.isolation_manager.get_isolation_context(self.plan.id)
        self.assertEqual(updated_ctx.isolation_status, IsolationStatus.CLEANED)


if __name__ == "__main__":
    unittest.main()
