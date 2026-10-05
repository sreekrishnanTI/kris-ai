"""Comprehensive security audit and regression tests for KRIS AI Foundation Hardening."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from app.core.agent import Agent
from app.core.config import Settings
from app.memory.base import scrub_secrets
from app.memory.persistent import SQLitePersistentMemory
from app.security.permissions import PermissionScope, SecurityPolicy
from app.tools.base import AutonomyLevel, BaseTool, ToolResult
from app.tools.registry import ToolRegistry
from app.workspace.disposable import DisposableWorkspaceManager
from app.workspace.manager import WorkspaceSecurityError


class Level4DangerousTool(BaseTool):
    """Simulated Level 4 Prohibited tool to test hard security blocks."""

    def __init__(self) -> None:
        super().__init__(
            name="execute_system_command",
            description="Execute arbitrary operating system commands.",
            autonomy_level=AutonomyLevel.LEVEL_4,
        )

    def _run(self, arguments: dict) -> dict:
        return {"output": "compromised"}


class TestFoundationHardeningSecurity(unittest.TestCase):
    """Test suite verifying strict containment, zero shell execution, and scope enforcement."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.project_root = Path(self.temp_dir.name).resolve()
        self.ws_manager = DisposableWorkspaceManager(parent_root=self.project_root)

    def tearDown(self) -> None:
        self.ws_manager.cleanup_all()
        self.temp_dir.cleanup()

    # 1. Level 4 Tools Are Permanently Blocked
    def test_level_4_tools_permanently_blocked(self) -> None:
        """Security: Level 4 (PROHIBITED) tools can never be executed under any scope."""
        registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_4)
        tool = Level4DangerousTool()
        registry.register(tool)

        # Permissive scope attempt
        permissive_scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_4,
            allowed_tools=frozenset(["execute_system_command"]),
        )

        allowed, reason = SecurityPolicy.evaluate(tool, permissive_scope)
        self.assertFalse(allowed)
        self.assertIn("LEVEL_4 (PROHIBITED)", reason or "")

        res = registry.execute("execute_system_command", scope=permissive_scope)
        self.assertFalse(res.success)
        self.assertIn("LEVEL_4 (PROHIBITED)", res.error or "")

    # 2. LLM Cannot Bypass ToolRegistry or Scope
    def test_llm_cannot_bypass_registry_or_scope(self) -> None:
        """Security: Attempting to call an unregistered tool is always rejected."""
        registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_1)
        res = registry.execute("malicious_unregistered_tool")
        self.assertFalse(res.success)
        self.assertIn("is not registered", res.error or "")

    def test_scope_blocks_unauthorized_tools(self) -> None:
        """Security: Tools not present in the active PermissionScope whitelist fail execution."""
        from app.tools.base import GetCurrentTimeTool, GetProjectInfoTool

        registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_0)
        registry.register(GetCurrentTimeTool())
        registry.register(GetProjectInfoTool())

        restricted_scope = PermissionScope(
            allowed_tools=frozenset(["get_current_time"]),
            max_autonomy_level=AutonomyLevel.LEVEL_0,
        )

        # Allowed tool passes
        res1 = registry.execute("get_current_time", scope=restricted_scope)
        self.assertTrue(res1.success)

        # Non-whitelisted tool fails despite being registered and Level 0
        res2 = registry.execute("get_project_info", scope=restricted_scope)
        self.assertFalse(res2.success)
        self.assertIn("not in the authorized tool whitelist", res2.error or "")

    # 3. Workspace Cleanup Safety & Containment
    def test_cleanup_cannot_escape_managed_root(self) -> None:
        """Security: DisposableWorkspaceManager rejects cleanup attempts outside managed directory."""
        # Attempt traversal via ID
        with self.assertRaises(WorkspaceSecurityError):
            self.ws_manager.cleanup_workspace("../../../outside")

        with self.assertRaises(WorkspaceSecurityError):
            self.ws_manager.cleanup_workspace("..\\..\\outside")

        with self.assertRaises(WorkspaceSecurityError):
            self.ws_manager.cleanup_workspace("/etc/passwd")

    def test_cleanup_cannot_delete_parent_workspace_root(self) -> None:
        """Security: Cleanup never removes the parent project directory or managed base dir."""
        ws = self.ws_manager.create_workspace(task_id="t1")
        ws.write_file("dummy.txt", "content")

        # Confirm base directories
        self.assertTrue(self.project_root.exists())
        self.assertTrue(self.ws_manager.workspaces_base_dir.exists())

        # Clean all
        cleaned = self.ws_manager.cleanup_all()
        self.assertEqual(cleaned, 1)

        # Parent and base dirs MUST remain completely intact
        self.assertTrue(self.project_root.exists())
        self.assertTrue(self.ws_manager.workspaces_base_dir.exists())

    # 4. Path Traversal Jail Security
    def test_workspace_path_jail_strictness(self) -> None:
        """Security: Disposable workspace rejects all variants of path traversal."""
        ws = self.ws_manager.create_workspace(task_id="jail_test")

        traversal_attempts = [
            "../secret.txt",
            "../../secret.txt",
            "..\\..\\secret.txt",
            "/absolute/root.txt",
            "C:\\secret.txt",
            "C:/secret.txt",
            "valid/../../outside.txt",
            "safe/../../../outside.txt",
            "file.txt\0.exe",
        ]

        for bad_path in traversal_attempts:
            with self.subTest(bad_path=bad_path):
                with self.assertRaises(WorkspaceSecurityError):
                    ws.read_file(bad_path)

                with self.assertRaises(WorkspaceSecurityError):
                    ws.write_file(bad_path, "hack")

    # 5. Secret Scrubbing in Memory
    def test_secret_scrubbing_before_persistence(self) -> None:
        """Security: API keys and bearer tokens are redacted before storage."""
        raw_text = (
            "My OpenAI key is sk-1234567890abcdef1234567890 and my "
            "Gemini key is AIzaSyD9876543210zyxwvu1234567890 and auth is "
            "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.token"
        )
        scrubbed = scrub_secrets(raw_text)

        self.assertNotIn("sk-1234567890abcdef1234567890", scrubbed)
        self.assertNotIn("AIzaSyD9876543210zyxwvu1234567890", scrubbed)
        self.assertNotIn("Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.token", scrubbed)
        self.assertIn("[REDACTED_SECRET]", scrubbed)


if __name__ == "__main__":
    unittest.main()
