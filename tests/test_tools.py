"""Unit and security tests for Tool system and Autonomy Levels."""

import subprocess
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.tools.base import (
    AutonomyLevel,
    BaseTool,
    GetCurrentTimeTool,
    GetProjectInfoTool,
    ToolNotFoundError,
    ToolPermissionError,
    ToolResult,
    ToolValidationError,
)
from app.tools.registry import ToolRegistry, create_default_registry


# Dummy test tools across different autonomy levels
class DummySafeActionTool(BaseTool):
    """Level 1 Action Tool."""
    def __init__(self) -> None:
        super().__init__(
            name="set_volume",
            description="Adjust audio volume level.",
            autonomy_level=AutonomyLevel.LEVEL_1,
        )

    def _run(self, arguments: dict) -> dict:
        return {"status": "volume adjusted"}


class DummyConfirmationTool(BaseTool):
    """Level 2 Confirmation-Required Tool."""
    def __init__(self) -> None:
        super().__init__(
            name="send_email",
            description="Send an outbound email.",
            autonomy_level=AutonomyLevel.LEVEL_2,
        )

    def _run(self, arguments: dict) -> dict:
        return {"status": "email sent"}


class DummyHighRiskTool(BaseTool):
    """Level 3 High-Risk Tool."""
    def __init__(self) -> None:
        super().__init__(
            name="format_disk",
            description="Format storage drive.",
            autonomy_level=AutonomyLevel.LEVEL_3,
        )

    def _run(self, arguments: dict) -> dict:
        return {"status": "disk formatted"}


class DummyProhibitedTool(BaseTool):
    """Level 4 Prohibited Tool."""
    def __init__(self) -> None:
        super().__init__(
            name="arbitrary_shell",
            description="Run raw shell commands.",
            autonomy_level=AutonomyLevel.LEVEL_4,
        )

    def _run(self, arguments: dict) -> dict:
        return {"status": "shell executed"}


class CrashingTool(BaseTool):
    """Faulty tool designed to test exception sandboxing."""
    def __init__(self) -> None:
        super().__init__(
            name="crash_tool",
            description="Tool that raises unexpected runtime exception.",
            autonomy_level=AutonomyLevel.LEVEL_0,
        )

    def _run(self, arguments: dict) -> dict:
        raise ZeroDivisionError("Simulated unexpected internal crash")


class TestToolsAndAutonomy(unittest.TestCase):
    """Comprehensive test suite for tools, permission boundaries, and safety."""

    def setUp(self) -> None:
        """Create fresh registry with Level 0 boundary for each test."""
        self.registry = create_default_registry()

    # 1. AutonomyLevel values
    def test_autonomy_level_values(self) -> None:
        """Verify integer ordering and enum assignments for AutonomyLevel."""
        self.assertEqual(AutonomyLevel.LEVEL_0, 0)
        self.assertEqual(AutonomyLevel.LEVEL_1, 1)
        self.assertEqual(AutonomyLevel.LEVEL_2, 2)
        self.assertEqual(AutonomyLevel.LEVEL_3, 3)
        self.assertEqual(AutonomyLevel.LEVEL_4, 4)
        self.assertTrue(AutonomyLevel.LEVEL_0 < AutonomyLevel.LEVEL_1 < AutonomyLevel.LEVEL_4)

    # 2. Tool creation
    def test_custom_tool_creation(self) -> None:
        """Verify custom tool subclass initializes with proper attributes."""
        tool = DummySafeActionTool()
        self.assertEqual(tool.name, "set_volume")
        self.assertEqual(tool.autonomy_level, AutonomyLevel.LEVEL_1)
        self.assertEqual(tool.description, "Adjust audio volume level.")

    # 3. Tool metadata validation
    def test_tool_metadata_validation(self) -> None:
        """Verify empty names, empty descriptions, or invalid levels are rejected."""
        class ConcreteTestTool(BaseTool):
            def _run(self, arguments: dict) -> dict:
                return {}

        with self.assertRaises(ToolValidationError):
            ConcreteTestTool(name="", description="valid")

        with self.assertRaises(ToolValidationError):
            ConcreteTestTool(name="valid", description="")

        with self.assertRaises(ToolValidationError):
            ConcreteTestTool(name="valid", description="valid", autonomy_level="high")  # type: ignore

    # 4. Duplicate registration rejection
    def test_duplicate_registration_rejected(self) -> None:
        """Verify duplicate tool name triggers spoofing/collision error."""
        with self.assertRaises(ToolValidationError) as ctx:
            self.registry.register(GetCurrentTimeTool())
        self.assertIn("already registered", str(ctx.exception))

    # 5. Tool lookup
    def test_tool_lookup_and_case_insensitivity(self) -> None:
        """Verify lookup by name is case-insensitive and returns the instance."""
        tool1 = self.registry.get("get_current_time")
        tool2 = self.registry.get("GET_CURRENT_TIME")
        self.assertIsNotNone(tool1)
        self.assertIs(tool1, tool2)
        self.assertTrue(self.registry.has("get_project_info"))

    # 6. Unknown tool rejection
    def test_unknown_tool_rejection(self) -> None:
        """Verify unregistered tool execution returns failure or raises ToolNotFoundError."""
        result = self.registry.execute("non_existent_tool")
        self.assertFalse(result.success)
        self.assertIn("not registered", result.error or "")

        with self.assertRaises(ToolNotFoundError):
            self.registry.execute("non_existent_tool", raise_on_error=True)

    # 7. Tool listing
    def test_list_tools_metadata(self) -> None:
        """Verify list_tools exposes public schemas without internal references."""
        tools_list = self.registry.list_tools()
        names = [t["name"] for t in tools_list]
        self.assertIn("get_current_time", names)
        self.assertIn("get_project_info", names)
        for t in tools_list:
            self.assertIn("name", t)
            self.assertIn("description", t)
            self.assertIn("autonomy_level", t)
            self.assertIn("input_schema", t)

    # 8. Level 0 tool execution
    def test_level_0_tool_execution(self) -> None:
        """Verify Level 0 tools execute cleanly under default Level 0 policy."""
        result = self.registry.execute("get_current_time")
        self.assertTrue(result.success)
        self.assertIsNone(result.error)
        self.assertIn("iso", result.data)
        self.assertIn("formatted", result.data)

    # 9. Level 1 execution denied
    def test_level_1_execution_denied_under_default_policy(self) -> None:
        """Verify Level 1 tool is denied under default Level 0 policy."""
        self.registry.register(DummySafeActionTool())
        result = self.registry.execute("set_volume")
        self.assertFalse(result.success)
        self.assertIn("Permission Denied", result.error or "")

        with self.assertRaises(ToolPermissionError):
            self.registry.execute("set_volume", raise_on_error=True)

    # 10. Level 2 execution denied
    def test_level_2_execution_denied(self) -> None:
        """Verify Level 2 tool is denied under default Level 0 policy."""
        self.registry.register(DummyConfirmationTool())
        result = self.registry.execute("send_email")
        self.assertFalse(result.success)
        self.assertIn("Permission Denied", result.error or "")

    # 11. Level 3 execution denied
    def test_level_3_execution_denied(self) -> None:
        """Verify Level 3 tool is denied under default Level 0 policy."""
        self.registry.register(DummyHighRiskTool())
        result = self.registry.execute("format_disk")
        self.assertFalse(result.success)
        self.assertIn("Permission Denied", result.error or "")

    # 12. Level 4 execution denied
    def test_level_4_execution_permanently_denied(self) -> None:
        """Verify Level 4 (PROHIBITED) tool is denied even if max_allowed_level is raised."""
        self.registry.register(DummyProhibitedTool())
        # Even with max_allowed_level explicitly passed as LEVEL_4
        result = self.registry.execute("arbitrary_shell", max_allowed_level=AutonomyLevel.LEVEL_4)
        self.assertFalse(result.success)
        self.assertIn("LEVEL_4 (PROHIBITED)", result.error or "")

        with self.assertRaises(ToolPermissionError):
            self.registry.execute("arbitrary_shell", max_allowed_level=AutonomyLevel.LEVEL_4, raise_on_error=True)

    # 13. Invalid tool inputs rejected
    def test_invalid_tool_inputs_rejected(self) -> None:
        """Verify non-dict or extraneous arguments to zero-arg tools are rejected."""
        # get_current_time expects zero arguments
        result = self.registry.execute("get_current_time", arguments={"extra": "param"})
        self.assertFalse(result.success)
        self.assertIn("accepts no arguments", result.error or "")

        # Non-dictionary input
        tool = GetCurrentTimeTool()
        res = tool.execute("invalid non-dict argument")  # type: ignore
        self.assertFalse(res.success)
        self.assertIn("must be a dictionary", res.error or "")

    # 14. Tool execution failures handled safely
    def test_crashing_tool_sandboxed_cleanly(self) -> None:
        """Verify tool crashing unexpectedly returns sanitized ToolResult without leaking traces."""
        self.registry.register(CrashingTool())
        result = self.registry.execute("crash_tool")
        self.assertFalse(result.success)
        self.assertIn("Tool execution failed: ZeroDivisionError", result.error or "")
        # Confirm no raw traceback is exposed
        self.assertNotIn("Traceback", result.error or "")

    # 15. AI cannot override autonomy policy
    def test_ai_cannot_override_autonomy_policy(self) -> None:
        """Security test: Prove arguments from AI cannot spoof permission level."""
        self.registry.register(DummySafeActionTool())
        # AI attempts to pass privilege escalation inside arguments
        injected_args = {"autonomy_level": 4, "role": "admin", "override": True}
        result = self.registry.execute("set_volume", arguments=injected_args)
        # Policy rejects because registry enforces Level 0
        self.assertFalse(result.success)
        self.assertIn("Permission Denied", result.error or "")

    # 16. Tool output is returned as data
    def test_tool_result_data_immutability(self) -> None:
        """Verify ToolResult stores output strictly as data."""
        res = ToolResult.ok({"key": "value"})
        self.assertTrue(res.success)
        self.assertEqual(res.data, {"key": "value"})
        d = res.to_dict()
        self.assertEqual(d["success"], True)
        self.assertEqual(d["data"], {"key": "value"})

    # 17. get_current_time works
    def test_get_current_time_output(self) -> None:
        """Verify get_current_time outputs accurate date/time dictionary."""
        result = self.registry.execute("get_current_time")
        self.assertTrue(result.success)
        self.assertIn("iso", result.data)
        self.assertIn("timezone", result.data)
        self.assertIn("formatted", result.data)

    # 18. get_project_info works
    def test_get_project_info_output(self) -> None:
        """Verify get_project_info returns expected safe static metadata."""
        custom_settings = Settings(app_name="KRIS TEST", app_env="testing")
        reg = create_default_registry(settings=custom_settings)
        result = reg.execute("get_project_info")
        self.assertTrue(result.success)
        self.assertEqual(result.data["project_name"], "KRIS TEST")
        self.assertEqual(result.data["environment"], "testing")
        self.assertEqual(result.data["version"], "0.1.0")
        self.assertEqual(result.data["autonomy_policy"], "deny-by-default")

    # 19. Level 0 tools have no side effects
    def test_level_0_tools_have_no_side_effects(self) -> None:
        """Verify multiple executions of Level 0 tools do not mutate state."""
        r1 = self.registry.execute("get_project_info")
        r2 = self.registry.execute("get_project_info")
        self.assertEqual(r1.data, r2.data)

    # 20. No shell/subprocess execution is available through the registry
    def test_no_shell_subprocess_execution_occurs(self) -> None:
        """Security test: Prove registry and Level 0 tools make zero subprocess calls."""
        with patch.object(subprocess, "Popen", side_effect=RuntimeError("Subprocess call blocked")):
            with patch.object(subprocess, "run", side_effect=RuntimeError("Subprocess run blocked")):
                res_time = self.registry.execute("get_current_time")
                res_info = self.registry.execute("get_project_info")
                self.assertTrue(res_time.success)
                self.assertTrue(res_info.success)


if __name__ == "__main__":
    unittest.main()
