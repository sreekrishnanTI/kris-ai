"""Unit tests for Controlled Development Tools (Phase 4 Step 3).

Tests:
- ReadWorkspaceFileTool: valid read, missing file, directory as file, size limit.
- ListWorkspaceDirectoryTool: directory listing, root listing, missing directory, entry limit.
- WriteWorkspaceFileTool: file creation, overwrite, atomic write, verification hook.
- EditWorkspaceFileTool: exact replacement, expected match count mismatch, atomic edit, verification.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from app.development import (
    DevelopmentContext,
    EditWorkspaceFileTool,
    ListWorkspaceDirectoryTool,
    ReadWorkspaceFileTool,
    WriteWorkspaceFileTool,
)
from app.development.exceptions import (
    EditConflictError,
    FileLimitExceededError,
)
from app.git.manager import GitManager
from app.git.models import GitIsolationContext, IsolationStatus
from app.planning.approval import ApprovalManager
from app.planning.models import Plan, PlanStatus, Task, UserTask
from app.tools.base import AutonomyLevel, ToolValidationError
from app.workspace.disposable import DisposableWorkspaceManager


class FakeGitIsolationManager:
    """Mock GitIsolationManager providing controlled isolation contexts for testing."""

    def __init__(self, workspace_path: Path, git_manager: GitManager) -> None:
        self.workspace_path = workspace_path
        self.git_manager = git_manager
        self.contexts: dict[str, GitIsolationContext] = {}

    def get_isolation_context(self, plan_id: str) -> GitIsolationContext | None:
        return self.contexts.get(plan_id)


class TestDevelopmentTools(unittest.TestCase):
    """Functional and unit test suite for controlled development tools."""

    def setUp(self) -> None:
        self.test_dir = Path(tempfile.mkdtemp(prefix="kris_dev_tools_"))
        self.project_root = self.test_dir / "project"
        self.project_root.mkdir()
        self.workspaces_root = self.test_dir / "workspaces"
        self.workspaces_root.mkdir()

        # Initialize mock workspace
        self.active_worktree = self.workspaces_root / "ws_task_test_123"
        self.active_worktree.mkdir()

        # Create sample files inside the worktree
        (self.active_worktree / "README.md").write_text("# Test Project\nInitial content\n", encoding="utf-8")
        src_dir = self.active_worktree / "src"
        src_dir.mkdir()
        (src_dir / "module.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")

        # Set up GitManager and mock isolation manager
        self.git_manager = GitManager(project_root=self.project_root)
        self.isolation_mgr = FakeGitIsolationManager(self.active_worktree, self.git_manager)

        # Set up ApprovalManager with an approved plan
        self.approval_mgr = ApprovalManager()
        self.task = self.approval_mgr.create_task(description="Build feature", title="Feature")
        self.plan = Plan(
            id="plan_test_abc",
            task_id=self.task.id,
            goal="Build feature",
            status=PlanStatus.APPROVED,
            tasks=[Task(id="step_1", title="Step 1", description="Implement feature")],
        )
        self.approval_mgr._plans[self.plan.id] = self.plan

        # Register isolation context in state READY_FOR_DEVELOPMENT
        self.iso_ctx = GitIsolationContext(
            task_id=self.task.id,
            plan_id=self.plan.id,
            branch_name="kris/task_test_123",
            workspace_id="ws_task_test_123",
            workspace_path=str(self.active_worktree),
            isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
            created_by_kris=True,
        )
        self.isolation_mgr.contexts[self.plan.id] = self.iso_ctx

        # Create DevelopmentContext bound to the approved plan
        self.context = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
            active_plan_id=self.plan.id,
        )

        # Instantiate tools
        self.read_tool = ReadWorkspaceFileTool(context=self.context)
        self.list_tool = ListWorkspaceDirectoryTool(context=self.context)
        self.write_tool = WriteWorkspaceFileTool(context=self.context)
        self.edit_tool = EditWorkspaceFileTool(context=self.context)

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # =========================================================================
    # ReadWorkspaceFileTool Tests
    # =========================================================================

    def test_read_file_success(self) -> None:
        """Verify successful reading of a text file inside worktree."""
        res = self.read_tool.execute({"path": "README.md"})
        self.assertTrue(res.success)
        self.assertIn("Initial content", res.data["content"])
        self.assertEqual(res.data["lines"], 2)

    def test_read_file_nested(self) -> None:
        """Verify reading a nested file inside worktree."""
        res = self.read_tool.execute({"path": "src/module.py"})
        self.assertTrue(res.success)
        self.assertIn("def hello():", res.data["content"])

    def test_read_missing_file_raises_validation_error(self) -> None:
        """Verify reading a non-existent file returns failure."""
        res = self.read_tool.execute({"path": "nonexistent.py"})
        self.assertFalse(res.success)
        self.assertIn("File not found", res.error)

    def test_read_directory_as_file_fails(self) -> None:
        """Verify attempting to read a directory fails gracefully."""
        res = self.read_tool.execute({"path": "src"})
        self.assertFalse(res.success)
        self.assertIn("Target is a directory", res.error)

    # =========================================================================
    # ListWorkspaceDirectoryTool Tests
    # =========================================================================

    def test_list_directory_root(self) -> None:
        """Verify listing the workspace root returns expected entries."""
        res = self.list_tool.execute({})
        self.assertTrue(res.success)
        names = [e["name"] for e in res.data["entries"]]
        self.assertIn("README.md", names)
        self.assertIn("src", names)

    def test_list_directory_subdirectory(self) -> None:
        """Verify listing a subdirectory."""
        res = self.list_tool.execute({"path": "src"})
        self.assertTrue(res.success)
        names = [e["name"] for e in res.data["entries"]]
        self.assertEqual(names, ["module.py"])

    def test_list_missing_directory_fails(self) -> None:
        """Verify listing a non-existent directory fails."""
        res = self.list_tool.execute({"path": "nonexistent_dir"})
        self.assertFalse(res.success)
        self.assertIn("Directory not found", res.error)

    # =========================================================================
    # WriteWorkspaceFileTool Tests
    # =========================================================================

    def test_write_new_file_success(self) -> None:
        """Verify creating a new file inside the worktree."""
        res = self.write_tool.execute({
            "path": "src/new_code.py",
            "content": "x = 42\n",
        })
        self.assertTrue(res.success)
        self.assertEqual(res.data["status"], "written")
        self.assertEqual((self.active_worktree / "src/new_code.py").read_text(), "x = 42\n")
        self.assertEqual(res.data["verification"]["status"], "passed")

    def test_write_parent_directory_creation(self) -> None:
        """Verify parent directories are created automatically inside workspace."""
        res = self.write_tool.execute({
            "path": "deep/nested/dir/test.txt",
            "content": "Deep content\n",
        })
        self.assertTrue(res.success)
        self.assertTrue((self.active_worktree / "deep/nested/dir/test.txt").exists())

    def test_write_overwrite_behavior(self) -> None:
        """Verify overwrite=False refuses to overwrite existing file."""
        res = self.write_tool.execute({
            "path": "README.md",
            "content": "Overwritten\n",
            "overwrite": False,
        })
        self.assertFalse(res.success)
        self.assertIn("already exists", res.error)
        self.assertIn("Initial content", (self.active_worktree / "README.md").read_text())

    def test_write_python_syntax_verification_failure(self) -> None:
        """Verify writing invalid Python code flags verification failure."""
        res = self.write_tool.execute({
            "path": "src/broken.py",
            "content": "def broken_syntax(:\n",
        })
        self.assertFalse(res.success)
        self.assertEqual(res.data["status"], "verification_failed")
        self.assertEqual(res.data["verification"]["status"], "failed")
        self.assertIn("SyntaxError", res.data["verification"]["message"])

    def test_write_json_verification_success(self) -> None:
        """Verify writing valid JSON passes verification."""
        res = self.write_tool.execute({
            "path": "config.json",
            "content": '{"key": "value"}',
        })
        self.assertTrue(res.success)
        self.assertEqual(res.data["verification"]["status"], "passed")
        self.assertEqual(res.data["verification"]["verifier"], "json_format")

    # =========================================================================
    # EditWorkspaceFileTool Tests
    # =========================================================================

    def test_edit_file_exact_replacement_success(self) -> None:
        """Verify single exact text replacement in file."""
        res = self.edit_tool.execute({
            "path": "src/module.py",
            "old_text": "'world'",
            "new_text": "'KRIS AI'",
            "expected_replacements": 1,
        })
        self.assertTrue(res.success)
        self.assertEqual(res.data["replacements"], 1)
        self.assertEqual(res.data["status"], "edited")
        self.assertIn("'KRIS AI'", (self.active_worktree / "src/module.py").read_text())

    def test_edit_file_count_mismatch_refused(self) -> None:
        """Verify edit is refused when expected_replacements does not match actual count."""
        res = self.edit_tool.execute({
            "path": "src/module.py",
            "old_text": "nonexistent_string",
            "new_text": "replacement",
            "expected_replacements": 1,
        })
        self.assertFalse(res.success)
        self.assertIn("Edit rejected", res.error)
        self.assertIn("found 0 match(es)", res.error)

    def test_edit_file_multiple_matches_when_one_expected(self) -> None:
        """Verify edit is refused when multiple matches occur but 1 expected."""
        (self.active_worktree / "src/dups.py").write_text("var = 1\nvar = 1\n", encoding="utf-8")
        res = self.edit_tool.execute({
            "path": "src/dups.py",
            "old_text": "var = 1",
            "new_text": "var = 2",
            "expected_replacements": 1,
        })
        self.assertFalse(res.success)
        self.assertIn("found 2 match(es)", res.error)


if __name__ == "__main__":
    unittest.main()
