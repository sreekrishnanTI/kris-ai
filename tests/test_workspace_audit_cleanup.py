"""Comprehensive test suite for safe workspace audit and garbage collection (Phase 6C Step 4).

Covers:
- /workspaces read-only inventory and bounded measurement
- Path containment and symlink escape defenses
- Active workspace deletion prevention (even with force)
- Ambiguous orphan preservation and reporting
- User confirmation gates for single and orphan cleanups
- Partial Git cleanup failure reporting
- Source branch preservation
- Secret scrubbing and CLI error privacy
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import git

from app.core.agent import Agent
from app.core.config import Settings
from app.development.context import DevelopmentContext
from app.git.isolation import GitIsolationManager
from app.git.manager import GitManager
from app.git.models import IsolationStatus
from app.interfaces.cli import CLI
from app.memory.persistent import SQLitePersistentMemory
from app.planning.approval import ApprovalManager
from app.planning.models import PlanStatus
from app.providers.mock_provider import MockProvider
from app.workspace.disposable import (
    DisposableWorkspaceManager,
    WorkspaceLifecycleState,
    format_size_bytes,
)
from app.workspace.manager import WorkspaceSecurityError


class FakeIO:
    """Helper capturing input prompts and output messages for CLI tests."""

    def __init__(self, inputs: list[str]) -> None:
        self.inputs: list[str] = list(inputs)
        self.outputs: list[str] = []

    def input_fn(self, prompt: str = "") -> str:
        if self.inputs:
            return self.inputs.pop(0)
        return "n"

    def output_fn(self, text: str) -> None:
        self.outputs.append(text)

    def get_output_text(self) -> str:
        return "\n".join(self.outputs)


class TestWorkspaceAuditAndCleanup(unittest.TestCase):
    """Test suite for Phase 6C Step 4 safe audit and garbage collection."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="kris_ws_gc_test_")
        self.project_root = Path(self.temp_dir) / "project"
        self.project_root.mkdir(parents=True, exist_ok=True)

        # Initialize Git repo
        self.repo = git.Repo.init(self.project_root)
        readme = self.project_root / "README.md"
        readme.write_text("# Test Project\n", encoding="utf-8")
        gitignore = self.project_root / ".gitignore"
        gitignore.write_text(".kris/\n*.db\n", encoding="utf-8")
        self.repo.index.add(["README.md", ".gitignore"])
        self.repo.index.commit("Initial commit")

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
        self.development_context = DevelopmentContext(
            isolation_manager=self.isolation_manager,
            approval_manager=self.approval_manager,
        )
        self.agent = Agent(
            settings=Settings(ai_api_key="AIzaSySuperSecretApiKey1234567890"),
            provider=MockProvider(),
            approval_manager=self.approval_manager,
            isolation_manager=self.isolation_manager,
            development_context=self.development_context,
            workspace_manager=self.workspace_manager,
            persistent_memory=self.persistent_memory,
        )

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

    # =========================================================================
    # 1. FORMAT & MEASUREMENT UNIT TESTS
    # =========================================================================

    def test_format_size_bytes(self) -> None:
        """Verify size formatting across units."""
        self.assertEqual(format_size_bytes(None), "unknown")
        self.assertEqual(format_size_bytes(500), "500 B")
        self.assertEqual(format_size_bytes(2048), "2.0 KB")
        self.assertEqual(format_size_bytes(2 * 1024 * 1024), "2.0 MB")
        self.assertEqual(format_size_bytes(3 * 1024 * 1024 * 1024), "3.0 GB")

    def test_measure_workspace_bounded(self) -> None:
        """Verify measure_workspace traverses files safely with bounds."""
        ws = self.workspace_manager.create_workspace(task_id="measure-task")
        ws.write_file("file1.txt", "Hello 1")
        ws.write_file("subdir/file2.txt", "Hello 22")

        file_count, size_bytes = self.workspace_manager.measure_workspace(ws.id)
        self.assertEqual(file_count, 2)
        self.assertGreater(size_bytes, 10)

        # Test max_files bound
        count_bounded, _ = self.workspace_manager.measure_workspace(ws.id, max_files=1)
        self.assertEqual(count_bounded, 1)

    def test_measure_workspace_does_not_follow_symlinks(self) -> None:
        """Verify directory traversal ignores symlinks."""
        ws = self.workspace_manager.create_workspace(task_id="symlink-test")
        ws.write_file("regular.txt", "Content")

        outside_dir = Path(self.temp_dir) / "outside"
        outside_dir.mkdir(parents=True, exist_ok=True)
        outside_file = outside_dir / "secret.txt"
        outside_file.write_text("Secret Data Outside", encoding="utf-8")

        # Create symlink inside workspace pointing outside
        symlink_path = ws.root_path / "leak_symlink"
        try:
            os.symlink(outside_dir, symlink_path, target_is_directory=True)
        except OSError:
            # Skip symlink creation if OS privileges disallow
            return

        file_count, size_bytes = self.workspace_manager.measure_workspace(ws.id)
        # Should only count regular.txt, ignoring symlink contents
        self.assertEqual(file_count, 1)

    # =========================================================================
    # 2. CONTAINMENT & SECURITY POLICY TESTS
    # =========================================================================

    def test_cleanup_rejects_path_traversal(self) -> None:
        """Verify path traversal in cleanup target raises WorkspaceSecurityError."""
        with self.assertRaises(WorkspaceSecurityError):
            self.workspace_manager.cleanup_workspace("../escaped")

        with self.assertRaises(WorkspaceSecurityError):
            self.workspace_manager.cleanup_workspace("sub/../../escaped")

    def test_cleanup_rejects_project_root_deletion(self) -> None:
        """Verify cleanup can never delete the project root even with force."""
        with self.assertRaises(WorkspaceSecurityError):
            self.workspace_manager.cleanup_workspace(str(self.project_root), force=True)

    def test_cleanup_rejects_workspaces_base_dir_deletion(self) -> None:
        """Verify cleanup can never delete the workspaces container directory itself."""
        with self.assertRaises(WorkspaceSecurityError):
            self.workspace_manager.cleanup_workspace(
                self.workspace_manager.workspaces_base_dir.name, force=True
            )

    def test_cleanup_symlink_escape_rejection(self) -> None:
        """Verify symlink pointing outside workspaces base dir is rejected."""
        outside_target = Path(self.temp_dir) / "outside_victim"
        outside_target.mkdir(parents=True, exist_ok=True)

        symlink_name = "ws_task_symlink_escape"
        symlink_path = self.workspace_manager.workspaces_base_dir / symlink_name
        try:
            os.symlink(outside_target, symlink_path, target_is_directory=True)
        except OSError:
            return

        with self.assertRaises(WorkspaceSecurityError):
            self.workspace_manager.cleanup_workspace(symlink_name, force=True)

        self.assertTrue(outside_target.exists(), "Outside target must never be deleted")

    # =========================================================================
    # 3. ACTIVE WORKSPACE & KEPT WORKSPACE PROTECTION TESTS
    # =========================================================================

    def test_active_workspace_deletion_prevented_even_with_force(self) -> None:
        """Verify active development workspace cannot be deleted even with force=True."""
        plan = self.agent.create_plan_for_task("Active dev plan")
        self.agent.approve_plan(plan.id)
        ctx = self.agent.prepare_isolation(plan.id)
        self.agent.set_active_plan(plan.id)

        # Attempting deletion of active workspace MUST raise WorkspaceSecurityError
        with self.assertRaises(WorkspaceSecurityError):
            self.agent.cleanup_workspace(ctx.workspace_id, force=True)

        with self.assertRaises(WorkspaceSecurityError):
            self.agent.cleanup_workspace(plan.id, force=True)

        # Directory must still exist
        self.assertTrue(Path(ctx.workspace_path).exists())

    def test_kept_workspace_protection(self) -> None:
        """Verify KEPT workspace is preserved unless force=True is provided."""
        ws = self.workspace_manager.create_workspace(task_id="kept-task")
        self.workspace_manager.keep_workspace(ws.id, reason="Preserve for audit")

        # Without force, deletion is refused
        with self.assertRaises(WorkspaceSecurityError):
            self.agent.cleanup_workspace(ws.id, force=False)
        self.assertTrue(ws.root_path.exists())

        # With force, deletion succeeds
        res = self.agent.cleanup_workspace(ws.id, force=True)
        self.assertTrue(res["success"])
        self.assertFalse(ws.root_path.exists())

    # =========================================================================
    # 4. AUDIT & ELIGIBILITY TESTS
    # =========================================================================

    def test_audit_workspaces_inventory(self) -> None:
        """Verify get_workspaces_audit returns accurate inventory with no raw absolute paths."""
        plan1 = self.agent.create_plan_for_task("Plan Completed")
        self.agent.approve_plan(plan1.id)
        ctx1 = self.agent.prepare_isolation(plan1.id)
        plan1.status = PlanStatus.COMPLETED
        self.agent.clear_active_plan()

        audit = self.agent.get_workspaces_audit()
        self.assertEqual(len(audit), 1)
        item = audit[0]
        self.assertEqual(item["workspace_id"], ctx1.workspace_id)
        self.assertEqual(item["plan_id"], plan1.id)
        self.assertEqual(item["eligibility"], "eligible")
        self.assertTrue(item["is_git_worktree"])
        self.assertFalse(item["is_active"])
        # No absolute drive/path leakage
        self.assertTrue(item["relative_path"].startswith(".kris/workspaces/"))
        self.assertNotIn(":", item["relative_path"])

    def test_ambiguous_orphan_classified_as_unknown_and_preserved(self) -> None:
        """Verify an untracked on-disk workspace directory is classified as unknown."""
        orphan_dir = self.workspace_manager.workspaces_base_dir / "ws_task_untracked_orphan_1234"
        orphan_dir.mkdir(parents=True, exist_ok=True)
        (orphan_dir / "untracked.py").write_text("print('orphan')", encoding="utf-8")

        audit = self.agent.get_workspaces_audit()
        orphan_item = next((i for i in audit if i["workspace_id"] == "ws_task_untracked_orphan_1234"), None)
        self.assertIsNotNone(orphan_item)
        self.assertEqual(orphan_item["eligibility"], "unknown")
        self.assertIn("No associated plan record", orphan_item["eligibility_reason"])

        # Running orphan cleanup must NOT touch the ambiguous orphan
        summary = self.agent.cleanup_orphan_workspaces()
        self.assertEqual(summary["total_cleaned"], 0)
        self.assertEqual(len(summary["preserved_unknown"]), 1)
        self.assertTrue(orphan_dir.exists(), "Ambiguous workspace must be preserved")

    # =========================================================================
    # 5. DISCRETE GIT & PARTIAL CLEANUP TESTS
    # =========================================================================

    def test_partial_git_cleanup_failure_reported(self) -> None:
        """Verify that when Git unlinking fails but FS succeeds, partial failure is reported."""
        plan = self.agent.create_plan_for_task("Test Partial Failure")
        self.agent.approve_plan(plan.id)
        ctx = self.agent.prepare_isolation(plan.id)
        plan.status = PlanStatus.COMPLETED
        self.agent.clear_active_plan()

        # Simulate GitCommandError during worktree remove
        with patch.object(
            self.git_manager,
            "remove_worktree_discrete",
            side_effect=RuntimeError("Simulated Git worktree lock"),
        ):
            res = self.agent.cleanup_workspace(plan.id)
            self.assertTrue(res["partial"], "Result must be marked partial")
            self.assertFalse(res["git_cleaned"], "Git cleanup must be marked failed")
            self.assertIn("Simulated Git worktree lock", res["git_error"])
            self.assertTrue(res["fs_cleaned"], "Filesystem cleanup must succeed")
            self.assertFalse(res["success"], "Overall success must be False on partial failure")

    def test_source_branch_never_deleted_during_cleanup(self) -> None:
        """Verify source Git branch is strictly preserved during workspace cleanup."""
        plan = self.agent.create_plan_for_task("Branch Preservation Test")
        self.agent.approve_plan(plan.id)
        ctx = self.agent.prepare_isolation(plan.id)
        branch_name = ctx.branch_name
        self.assertTrue(self.git_manager.branch_exists(branch_name))

        plan.status = PlanStatus.COMPLETED
        self.agent.clear_active_plan()
        res = self.agent.cleanup_workspace(plan.id)
        self.assertTrue(res["success"])

        # Branch must STILL exist
        self.assertTrue(
            self.git_manager.branch_exists(branch_name),
            "Source Git branch must never be deleted during workspace cleanup",
        )

    # =========================================================================
    # 6. CLI INTERACTION & CONFIRMATION TESTS
    # =========================================================================

    def test_cli_workspaces_command(self) -> None:
        """Verify /workspaces prints inventory table via CLI."""
        plan = self.agent.create_plan_for_task("Plan CLI")
        self.agent.approve_plan(plan.id)
        self.agent.prepare_isolation(plan.id)

        io = FakeIO(["/workspaces", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("DISPOSABLE WORKSPACES INVENTORY", output)
        self.assertIn(plan.id, output)
        self.assertIn("Total:", output)

    def test_cli_cleanup_confirmation_declined(self) -> None:
        """Verify declining confirmation aborts deletion without modifying disk."""
        plan = self.agent.create_plan_for_task("Decline Test")
        self.agent.approve_plan(plan.id)
        ctx = self.agent.prepare_isolation(plan.id)
        plan.status = PlanStatus.COMPLETED
        self.agent.clear_active_plan()

        # User responds 'n' to confirmation
        io = FakeIO([f"/cleanup {plan.id}", "n", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Cleanup cancelled by user.", output)
        self.assertTrue(Path(ctx.workspace_path).exists())

    def test_cli_cleanup_confirmation_accepted(self) -> None:
        """Verify accepting confirmation ('y') deletes the workspace."""
        plan = self.agent.create_plan_for_task("Accept Test")
        self.agent.approve_plan(plan.id)
        ctx = self.agent.prepare_isolation(plan.id)
        plan.status = PlanStatus.COMPLETED
        self.agent.clear_active_plan()

        io = FakeIO([f"/cleanup {plan.id}", "y", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("cleaned up successfully.", output)
        self.assertFalse(Path(ctx.workspace_path).exists())

    def test_cli_cleanup_orphans_flow(self) -> None:
        """Verify /cleanup --orphans presents candidates, confirms, and preserves unknown."""
        plan = self.agent.create_plan_for_task("Orphan Cleaned")
        self.agent.approve_plan(plan.id)
        ctx = self.agent.prepare_isolation(plan.id)
        plan.status = PlanStatus.COMPLETED
        self.agent.clear_active_plan()

        # Create an ambiguous orphan on disk
        orphan_dir = self.workspace_manager.workspaces_base_dir / "ws_task_ambiguous_orphan_9999"
        orphan_dir.mkdir(parents=True, exist_ok=True)

        io = FakeIO(["/cleanup --orphans", "y", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Notice: Preserving 1 unknown/ambiguous workspace(s)", output)
        self.assertIn("ws_task_ambiguous_orphan_9999", output)
        self.assertIn("Eligible orphan workspace(s) for cleanup", output)
        self.assertIn(f"Cleaned up workspace '{ctx.workspace_id}'.", output)

        self.assertFalse(Path(ctx.workspace_path).exists())
        self.assertTrue(orphan_dir.exists(), "Ambiguous orphan must be preserved")

    def test_cli_secret_scrubbing_on_cleanup_error(self) -> None:
        """Verify custom secrets (e.g. API keys) are scrubbed from CLI error outputs."""
        secret_key = "AIzaSySuperSecretApiKey1234567890"

        with patch.object(
            self.agent,
            "get_workspaces_audit",
            side_effect=RuntimeError(f"Database error with key {secret_key}"),
        ):
            io = FakeIO(["/workspaces", "exit"])
            cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
            cli.run()

            output = io.get_output_text()
            self.assertIn("Failed to inspect disposable workspaces:", output)
            self.assertIn("[REDACTED_SECRET]", output)
            self.assertNotIn(secret_key, output)


if __name__ == "__main__":
    unittest.main()
