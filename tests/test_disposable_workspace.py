"""Unit and security tests for DisposableWorkspace and DisposableWorkspaceManager."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from app.verification.verifiers import VerificationEngine
from app.workspace.disposable import (
    DisposableWorkspace,
    DisposableWorkspaceManager,
    WorkspaceLifecycleState,
)
from app.workspace.manager import WorkspaceSecurityError


class TestDisposableWorkspace(unittest.TestCase):
    """Test suite covering disposable workspace lifecycle, isolation, containment, and safety."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.project_root = Path(self.temp_dir.name).resolve()
        self.manager = DisposableWorkspaceManager(parent_root=self.project_root)

    def tearDown(self) -> None:
        self.manager.cleanup_all()
        self.temp_dir.cleanup()

    # 1. Lifecycle and Creation
    def test_workspace_creation_lifecycle(self) -> None:
        """Verify workspace creation initializes with unique ID and state."""
        ws = self.manager.create_workspace(task_id="task-001")
        self.assertEqual(ws.task_id, "task-001")
        self.assertEqual(ws.state, WorkspaceLifecycleState.CREATED)
        self.assertTrue(ws.root_path.exists())
        self.assertTrue(ws.root_path.is_dir())
        self.assertTrue(ws.root_path.is_relative_to(self.manager.workspaces_base_dir))

    def test_unique_workspace_ids(self) -> None:
        """Verify multiple workspaces receive distinct IDs and directories."""
        ws1 = self.manager.create_workspace()
        ws2 = self.manager.create_workspace()
        self.assertNotEqual(ws1.id, ws2.id)
        self.assertNotEqual(ws1.root_path, ws2.root_path)

    # 2. File Operations Inside Workspace
    def test_file_write_and_read(self) -> None:
        """Verify writing and reading files inside the disposable workspace."""
        ws = self.manager.create_workspace()
        bytes_written = ws.write_file("hello.txt", "Hello World!")
        self.assertEqual(bytes_written, 12)
        self.assertEqual(ws.state, WorkspaceLifecycleState.IN_USE)

        content = ws.read_file("hello.txt")
        self.assertEqual(content, "Hello World!")

    def test_nested_directory_creation(self) -> None:
        """Verify nested subdirectories can be created and read inside workspace."""
        ws = self.manager.create_workspace()
        ws.write_file("src/modules/app.py", "print('nested')")
        content = ws.read_file("src/modules/app.py")
        self.assertEqual(content, "print('nested')")

        entries = ws.list_directory("src")
        entry_names = [e["name"] for e in entries]
        self.assertIn("modules", entry_names)

    # 3. Path Traversal & Security Boundary Tests
    def test_dot_dot_traversal_rejection(self) -> None:
        """Security: Verify '../' path traversal is rejected."""
        ws = self.manager.create_workspace()
        with self.assertRaises(WorkspaceSecurityError):
            ws.read_file("../escape.txt")

        with self.assertRaises(WorkspaceSecurityError):
            ws.write_file("../escape.txt", "malicious")

    def test_deep_nested_traversal_rejection(self) -> None:
        """Security: Verify 'subdir/../../' nested traversal is rejected."""
        ws = self.manager.create_workspace()
        with self.assertRaises(WorkspaceSecurityError):
            ws.read_file("subdir/../../escape.txt")

    def test_absolute_path_rejection(self) -> None:
        """Security: Verify absolute path access is rejected."""
        ws = self.manager.create_workspace()
        with self.assertRaises(WorkspaceSecurityError):
            ws.read_file("C:/Windows/System32/drivers/etc/hosts")

        with self.assertRaises(WorkspaceSecurityError):
            ws.read_file("/etc/passwd")

    def test_null_byte_rejection(self) -> None:
        """Security: Verify null-byte injection attempts are blocked."""
        ws = self.manager.create_workspace()
        with self.assertRaises(WorkspaceSecurityError):
            ws.read_file("valid.txt\x00malicious")

        with self.assertRaises(WorkspaceSecurityError):
            ws.write_file("valid.txt\x00malicious", "content")

    # 4. Workspace Isolation
    def test_cross_workspace_isolation(self) -> None:
        """Security: Verify Task A cannot read or write to Task B's workspace directory."""
        ws_a = self.manager.create_workspace(task_id="task-a")
        ws_b = self.manager.create_workspace(task_id="task-b")

        ws_a.write_file("secret_a.txt", "data_a")
        ws_b.write_file("secret_b.txt", "data_b")

        # Attempt to access B from A via path traversal
        escape_path = f"../{ws_b.id}/secret_b.txt"
        with self.assertRaises(WorkspaceSecurityError):
            ws_a.read_file(escape_path)

        # Confirm A's file is intact and isolated
        self.assertEqual(ws_a.read_file("secret_a.txt"), "data_a")

    # 5. Lifecycle Transitions & State Tracking
    def test_mark_verified_transition(self) -> None:
        """Verify lifecycle transition from IN_USE to VERIFIED."""
        ws = self.manager.create_workspace()
        ws.write_file("code.py", "x = 1")
        self.assertEqual(ws.state, WorkspaceLifecycleState.IN_USE)

        ws.mark_verified()
        self.assertEqual(ws.state, WorkspaceLifecycleState.VERIFIED)

    def test_keep_workspace_preserves_directory(self) -> None:
        """Verify keep_workspace transitions to KEPT and preserves directory."""
        ws = self.manager.create_workspace(task_id="task-keep")
        ws.write_file("important.txt", "preserve me")
        kept = self.manager.keep_workspace(ws.id)
        self.assertTrue(kept)
        self.assertEqual(ws.state, WorkspaceLifecycleState.KEPT)
        self.assertTrue(ws.root_path.exists())

    def test_discard_workspace_removes_directory(self) -> None:
        """Verify discard_workspace safely deletes directory and marks DISCARDED."""
        ws = self.manager.create_workspace(task_id="task-discard")
        ws_path = ws.root_path
        ws.write_file("temp.txt", "throw away")
        self.assertTrue(ws_path.exists())

        discarded = self.manager.discard_workspace(ws.id)
        self.assertTrue(discarded)
        self.assertEqual(ws.state, WorkspaceLifecycleState.DISCARDED)
        self.assertFalse(ws_path.exists())

    # 6. Cleanup Safety & Containment
    def test_cleanup_cannot_delete_project_root(self) -> None:
        """Security: Verify cleanup never deletes or modifies the project root."""
        ws = self.manager.create_workspace()
        ws.write_file("dummy.txt", "dummy")

        # Verify project root has not been deleted
        self.assertTrue(self.project_root.exists())

        # Cleanup workspaces
        self.manager.cleanup_all()

        # Project root MUST still exist
        self.assertTrue(self.project_root.exists())
        self.assertFalse(ws.root_path.exists())

    def test_cleanup_containment_validation(self) -> None:
        """Security: Verify internal _safe_delete_workspace rejects paths outside base dir."""
        outside_path = self.project_root / "important_source"
        outside_path.mkdir(parents=True, exist_ok=True)
        (outside_path / "keep.py").write_text("critical code", encoding="utf-8")

        with self.assertRaises(WorkspaceSecurityError):
            self.manager._safe_delete_workspace(outside_path)

        # Source code remains completely intact
        self.assertTrue((outside_path / "keep.py").exists())

    # 7. Verification Engine Integration
    def test_verification_engine_on_workspace_files(self) -> None:
        """Verify VerificationEngine can safely inspect files in a disposable workspace without execution."""
        ws = self.manager.create_workspace()
        valid_py = "def add(a: int, b: int) -> int:\n    return a + b\n"
        ws.write_file("calc.py", valid_py)

        calc_full_path = ws.root_path / "calc.py"
        engine = VerificationEngine()

        # AST syntax verification without executing Python code
        result = engine.run_verification("python_syntax", valid_py)
        self.assertTrue(result.passed)

        # File integrity verification
        integrity = engine.run_verification("file_integrity", str(calc_full_path))
        self.assertTrue(integrity.passed)

        # Direct workspace verification helper
        ws_verif = ws.verify_file("calc.py", "python_syntax", engine)
        self.assertTrue(ws_verif.passed)
        self.assertEqual(ws.state, WorkspaceLifecycleState.VERIFIED)

        # Write invalid syntax
        invalid_py = "def broken(:\n    pass\n"
        ws.write_file("bad.py", invalid_py)
        bad_result = engine.run_verification("python_syntax", invalid_py)
        self.assertFalse(bad_result.passed)


if __name__ == "__main__":
    unittest.main()
