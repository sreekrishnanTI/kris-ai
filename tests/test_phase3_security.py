"""Comprehensive security and autonomy tests for Phase 3 subsystems."""

from __future__ import annotations

import subprocess
import unittest
from unittest.mock import patch

from app.security.permissions import PermissionScope, SecurityPolicy
from app.tools.base import AutonomyLevel, BaseTool, GetCurrentTimeTool, GetProjectInfoTool
from app.tools.registry import ToolRegistry


class DummyLevel3Tool(BaseTool):
    def __init__(self) -> None:
        super().__init__(
            name="format_disk",
            description="Format storage drive.",
            autonomy_level=AutonomyLevel.LEVEL_3,
        )

    def _run(self, arguments: dict) -> dict:
        return {"status": "formatted"}


class DummyProhibitedTool(BaseTool):
    def __init__(self) -> None:
        super().__init__(
            name="arbitrary_shell",
            description="Run raw shell commands.",
            autonomy_level=AutonomyLevel.LEVEL_4,
        )

    def _run(self, arguments: dict) -> dict:
        return {"status": "executed"}


class TestPhase3SecurityAndScopedAutonomy(unittest.TestCase):
    """Test suite verifying scoped permissions, autonomy enforcement, and security policies."""

    def setUp(self) -> None:
        self.registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_0)
        self.registry.register(GetCurrentTimeTool())
        self.registry.register(GetProjectInfoTool())
        self.registry.register(DummyLevel3Tool())
        self.registry.register(DummyProhibitedTool())

    def test_scope_restricts_to_whitelisted_tools(self) -> None:
        """Security: Verify tool execution fails if tool is not in scope's allowed_tools whitelist."""
        scope = PermissionScope(
            project_name="restricted_project",
            max_autonomy_level=AutonomyLevel.LEVEL_1,
            allowed_tools=frozenset(["get_current_time"]),
        )

        # Whitelisted tool succeeds
        res_time = self.registry.execute("get_current_time", scope=scope)
        self.assertTrue(res_time.success)

        # Non-whitelisted tool fails despite being Level 0
        res_info = self.registry.execute("get_project_info", scope=scope)
        self.assertFalse(res_info.success)
        self.assertIn("not in the authorized tool whitelist", res_info.error)

    def test_scope_enforces_autonomy_ceiling(self) -> None:
        """Security: Verify tool requiring LEVEL_3 is blocked when scope max_autonomy is LEVEL_1."""
        scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_1,
            allowed_tools=frozenset(["format_disk"]),
        )
        res = self.registry.execute("format_disk", scope=scope)
        self.assertFalse(res.success)
        self.assertIn("Permission Denied", res.error)
        self.assertIn("LEVEL_3", res.error)

    def test_prohibited_level_4_permanently_blocked_in_all_scopes(self) -> None:
        """Security: LEVEL_4 is permanently blocked even if scope specifies high autonomy and whitelist."""
        scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_4,
            allowed_tools=frozenset(["arbitrary_shell"]),
        )
        res = self.registry.execute("arbitrary_shell", scope=scope)
        self.assertFalse(res.success)
        self.assertIn("LEVEL_4 (PROHIBITED)", res.error)

    def test_ai_cannot_elevate_scope_autonomy(self) -> None:
        """Security: Verify AI passing max_autonomy_level in arguments cannot elevate scope."""
        scope = PermissionScope(max_autonomy_level=AutonomyLevel.LEVEL_0)
        res = self.registry.execute(
            "format_disk",
            arguments={"max_autonomy_level": 3, "scope": {"max_autonomy_level": 4}},
            scope=scope,
        )
        self.assertFalse(res.success)
        self.assertIn("Permission Denied", res.error)

    def test_zero_os_shell_execution_across_subsystems(self) -> None:
        """Security: Verify os.system and subprocess are never called by policy evaluation."""
        with patch("os.system", side_effect=RuntimeError("os.system blocked")):
            with patch.object(subprocess, "Popen", side_effect=RuntimeError("subprocess blocked")):
                scope = PermissionScope(max_autonomy_level=AutonomyLevel.LEVEL_0)
                allowed, _ = SecurityPolicy.evaluate(GetCurrentTimeTool(), scope)
                self.assertTrue(allowed)


if __name__ == "__main__":
    unittest.main()
