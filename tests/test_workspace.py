"""Unit and security tests for Authorized Workspace and Path Containment."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from app.tools.base import AutonomyLevel
from app.tools.registry import ToolRegistry
from app.workspace.manager import (
    WorkspaceManager,
    WorkspacePermissionError,
    WorkspaceSecurityError,
)
from app.workspace.tools import (
    ListWorkspaceDirTool,
    ReadWorkspaceFileTool,
    WriteWorkspaceFileTool,
)


class TestWorkspaceSecurity(unittest.TestCase):
    """Test suite covering workspace path containment, path traversal attacks, and permissions."""

    def setUp(self) -> None:
        self.temp_root = tempfile.mkdtemp()
        self.workspace_dir = Path(self.temp_root) / "project_workspace"
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

        # Create outside canary file
        self.outside_canary = Path(self.temp_root) / "secret_canary.txt"
        self.outside_canary.write_text("SENSITIVE_OUTSIDE_DATA", encoding="utf-8")

        # Create internal file
        self.inside_file = self.workspace_dir / "app.py"
        self.inside_file.write_text("print('Inside workspace')", encoding="utf-8")

        self.workspace = WorkspaceManager(
            root_path=self.workspace_dir,
            allow_write=False,
            allow_delete=False,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_root, ignore_errors=True)

    # =========================================================================
    # 1. VALID ACCESS TESTS
    # =========================================================================

    def test_read_valid_file_inside_workspace(self) -> None:
        """Verify reading a normal file inside the authorized directory succeeds."""
        content = self.workspace.read_file("app.py")
        self.assertEqual(content, "print('Inside workspace')")

    def test_list_directory_inside_workspace(self) -> None:
        """Verify directory listing returns internal entries."""
        entries = self.workspace.list_directory("")
        names = [e["name"] for e in entries]
        self.assertIn("app.py", names)

    # =========================================================================
    # 2. PATH TRAVERSAL & ESCAPE SECURITY TESTS
    # =========================================================================

    def test_dot_dot_path_traversal_blocked(self) -> None:
        """Security: Verify '../' path traversal is detected and blocked."""
        with self.assertRaises(WorkspaceSecurityError) as ctx:
            self.workspace.read_file("../secret_canary.txt")
        self.assertIn("Access Denied", str(ctx.exception))

    def test_nested_path_traversal_blocked(self) -> None:
        """Security: Verify nested 'subdir/../../' path traversal is blocked."""
        sub_dir = self.workspace_dir / "subdir"
        sub_dir.mkdir(exist_ok=True)
        with self.assertRaises(WorkspaceSecurityError):
            self.workspace.read_file("subdir/../../secret_canary.txt")

    def test_absolute_path_escape_blocked(self) -> None:
        """Security: Verify raw absolute path outside workspace is blocked."""
        outside_path = str(self.outside_canary.resolve())
        with self.assertRaises(WorkspaceSecurityError):
            self.workspace.read_file(outside_path)

    def test_null_byte_injection_blocked(self) -> None:
        """Security: Verify null-byte injection attempts are immediately rejected."""
        with self.assertRaises(WorkspaceSecurityError) as ctx:
            self.workspace.read_file("app.py\0.txt")
        self.assertIn("Null byte injection", str(ctx.exception))

    # =========================================================================
    # 3. WRITE & DELETE PERMISSION CONTROLS
    # =========================================================================

    def test_write_blocked_when_allow_write_is_false(self) -> None:
        """Security: Verify write attempt is blocked when allow_write is False."""
        with self.assertRaises(WorkspacePermissionError) as ctx:
            self.workspace.write_file("new_file.txt", "content")
        self.assertIn("read-only permissions", str(ctx.exception))

    def test_write_succeeds_when_allow_write_is_true(self) -> None:
        """Verify write succeeds when workspace has allow_write enabled."""
        write_ws = WorkspaceManager(root_path=self.workspace_dir, allow_write=True)
        bytes_written = write_ws.write_file("new_file.txt", "hello world")
        self.assertEqual(bytes_written, len("hello world"))
        self.assertEqual(write_ws.read_file("new_file.txt"), "hello world")

    def test_delete_blocked_when_allow_delete_is_false(self) -> None:
        """Security: Verify deletion is blocked when allow_delete is False."""
        with self.assertRaises(WorkspacePermissionError):
            self.workspace.delete_file("app.py")

    def test_delete_workspace_root_prohibited(self) -> None:
        """Security: Verify deleting workspace root itself is permanently blocked."""
        del_ws = WorkspaceManager(root_path=self.workspace_dir, allow_delete=True)
        with self.assertRaises(WorkspaceSecurityError) as ctx:
            del_ws.delete_file(".")
        self.assertIn("Cannot delete the workspace root", str(ctx.exception))

    # =========================================================================
    # 4. WORKSPACE TOOLS INTEGRATION & AUTONOMY TESTS
    # =========================================================================

    def test_workspace_tools_autonomy_enforcement(self) -> None:
        """Security: Verify Read is Level 0 and Write is Level 2 (blocked by default Level 0 policy)."""
        registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_0)
        read_tool = ReadWorkspaceFileTool(self.workspace)
        list_tool = ListWorkspaceDirTool(self.workspace)
        write_tool = WriteWorkspaceFileTool(self.workspace)

        registry.register(read_tool)
        registry.register(list_tool)
        registry.register(write_tool)

        # Level 0 tools execute cleanly
        res_read = registry.execute("read_workspace_file", {"path": "app.py"})
        self.assertTrue(res_read.success)
        self.assertIn("print('Inside workspace')", res_read.data["content"])

        # Level 2 write tool is blocked by Level 0 policy
        res_write = registry.execute(
            "write_workspace_file",
            {"path": "test.txt", "content": "blocked content"},
        )
        self.assertFalse(res_write.success)
        self.assertIn("Permission Denied", res_write.error)
        self.assertIn("LEVEL_2", res_write.error)


if __name__ == "__main__":
    unittest.main()
