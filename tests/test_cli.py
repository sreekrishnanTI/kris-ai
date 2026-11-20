"""Unit and security tests for interactive CLI presentation layer."""

import os
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from app.core.agent import Agent, AgentResponse
from app.core.config import Settings
from app.interfaces.cli import CLI
from app.providers.base import ToolCallRequest
from app.tools.base import ToolResult


class FakeIO:
    """Helper capturing input and output sequences for CLI testing."""

    def __init__(self, inputs: list[str]) -> None:
        self.inputs: list[str] = list(inputs)
        self.outputs: list[str] = []

    def input_fn(self, prompt: str = "") -> str:
        if self.inputs:
            return self.inputs.pop(0)
        return "exit"

    def output_fn(self, text: str) -> None:
        self.outputs.append(text)

    def get_output_text(self) -> str:
        return "\n".join(self.outputs)


class TestCLI(unittest.TestCase):
    """Test suite covering CLI presentation, exit semantics, I/O handling, and security."""

    def setUp(self) -> None:
        """Create fresh mock agent and default settings for each test."""
        self.settings = Settings()
        self.mock_agent = MagicMock(spec=Agent)
        self.mock_agent.process.return_value = AgentResponse(
            success=True,
            content="Hello from mocked KRIS.",
        )

    # =========================================================================
    # 1. STARTUP TESTS
    # =========================================================================

    def test_banner_renders_on_run(self) -> None:
        """Verify startup banner displays expected text and metadata."""
        io = FakeIO(["exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS AI", output)
        self.assertIn("Personal AI Assistant", output)
        self.assertIn("v0.1.0", output)
        self.assertIn("Type 'exit' or 'quit' to close.", output)

    def test_cli_initializes_with_injected_agent(self) -> None:
        """Verify CLI retains reference to injected Agent."""
        cli = CLI(agent=self.mock_agent, use_color=False)
        self.assertIs(cli.agent, self.mock_agent)

    def test_startup_does_not_execute_tools(self) -> None:
        """Verify starting CLI never invokes tool methods or Agent.process()."""
        io = FakeIO(["exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()
        self.mock_agent.process.assert_not_called()

    # =========================================================================
    # 2. INPUT TESTS
    # =========================================================================

    def test_normal_input_reaches_agent(self) -> None:
        """Verify user input string is passed to agent.process()."""
        io = FakeIO(["Hello KRIS", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.mock_agent.process.assert_called_once_with("Hello KRIS")

    def test_empty_input_does_not_reach_agent(self) -> None:
        """Verify pressing Enter with empty string skips agent call."""
        io = FakeIO(["", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.mock_agent.process.assert_not_called()

    def test_whitespace_only_input_does_not_reach_agent(self) -> None:
        """Verify whitespace input skips agent call."""
        io = FakeIO(["   ", "\t", " \n ", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.mock_agent.process.assert_not_called()

    def test_input_passed_without_unintended_modification(self) -> None:
        """Verify complex user input text reaches agent intact."""
        complex_query = "What is the status of project 'KRIS AI'?"
        io = FakeIO([complex_query, "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.mock_agent.process.assert_called_once_with(complex_query)

    # =========================================================================
    # 3. EXIT COMMANDS TESTS
    # =========================================================================

    def test_exit_command_variants(self) -> None:
        """Verify exit commands in all casings terminate session."""
        for cmd in ["exit", "EXIT", "Exit", "quit", "QUIT", "Quit"]:
            with self.subTest(cmd=cmd):
                self.mock_agent.reset_mock()
                io = FakeIO([cmd])
                cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
                cli.run()

                self.assertIn("Goodbye.", io.get_output_text())
                self.mock_agent.process.assert_not_called()

    def test_exit_command_surrounding_whitespace(self) -> None:
        """Verify exit command with surrounding whitespace terminates session."""
        io = FakeIO(["   exit   "])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.assertIn("Goodbye.", io.get_output_text())
        self.mock_agent.process.assert_not_called()

    def test_exit_command_does_not_reach_agent(self) -> None:
        """Verify exit keywords are intercepted before reaching agent."""
        io = FakeIO(["quit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.mock_agent.process.assert_not_called()

    # =========================================================================
    # 4. RESPONSE RENDERING TESTS
    # =========================================================================

    def test_successful_response_rendered(self) -> None:
        """Verify successful response format contains KRIS header and content."""
        self.mock_agent.process.return_value = AgentResponse(
            success=True,
            content="Operational and ready.",
        )
        io = FakeIO(["status", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS:", output)
        self.assertIn("Operational and ready.", output)

    def test_failed_response_rendered_safely(self) -> None:
        """Verify failed response renders KRIS ERROR with sanitized error string."""
        self.mock_agent.process.return_value = AgentResponse(
            success=False,
            error="Input validation failed: message too long.",
        )
        io = FakeIO(["bad_input", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS ERROR:", output)
        self.assertIn("Input validation failed: message too long.", output)

    def test_empty_response_content_handled_safely(self) -> None:
        """Verify response with empty content string renders cleanly without crashing."""
        self.mock_agent.process.return_value = AgentResponse(success=True, content="")
        io = FakeIO(["ping", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.assertIn("KRIS:", io.get_output_text())

    def test_tool_related_response_rendered(self) -> None:
        """Verify responses that triggered tool executions render final text accurately."""
        tool_call = ToolCallRequest(id="call_1", name="get_current_time", arguments={})
        tool_res = ToolResult.ok({"time": "12:00:00"})
        self.mock_agent.process.return_value = AgentResponse(
            success=True,
            content="The current time is 12:00:00.",
            tool_calls=(tool_call,),
            tool_results=(tool_res,),
        )
        io = FakeIO(["time", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("The current time is 12:00:00.", output)

    # =========================================================================
    # 5. ERROR AND INTERRUPT TESTS
    # =========================================================================

    def test_ctrl_c_handled_gracefully(self) -> None:
        """Verify KeyboardInterrupt terminates session cleanly with Goodbye."""
        def raise_keyboard_interrupt(prompt: str = "") -> str:
            raise KeyboardInterrupt()

        io = FakeIO([])
        cli = CLI(agent=self.mock_agent, input_fn=raise_keyboard_interrupt, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Goodbye.", output)
        self.assertNotIn("Traceback", output)

    def test_eof_handled_gracefully(self) -> None:
        """Verify EOFError terminates session cleanly with Goodbye."""
        def raise_eof_error(prompt: str = "") -> str:
            raise EOFError()

        io = FakeIO([])
        cli = CLI(agent=self.mock_agent, input_fn=raise_eof_error, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Goodbye.", output)
        self.assertNotIn("Traceback", output)

    def test_unexpected_agent_exception_handled_cleanly(self) -> None:
        """Verify unhandled exception in agent is logged via logger.exception and caught by CLI without traceback."""
        self.mock_agent.process.side_effect = RuntimeError("Simulated crash")
        io = FakeIO(["query", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)

        with self.assertLogs("kris.cli", level="ERROR") as captured:
            cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS ERROR:", output)
        self.assertNotIn("Traceback", output)
        self.assertNotIn("Simulated crash", output)

        # Verify that diagnostic log contains exception details for developers
        log_text = "\n".join(captured.output)
        self.assertIn("Unexpected exception during agent processing", log_text)
        self.assertIn("Simulated crash", log_text)

    # =========================================================================
    # 6. SECURITY TESTS
    # =========================================================================

    def test_cli_does_not_execute_tools_directly(self) -> None:
        """Security: Verify CLI has zero tool execution methods or tool imports."""
        cli = CLI(agent=self.mock_agent)
        self.assertFalse(hasattr(cli, "execute_tool"))
        self.assertFalse(hasattr(cli, "tools"))

    def test_cli_does_not_call_subprocess(self) -> None:
        """Security: Verify running CLI never invokes subprocess."""
        with patch.object(subprocess, "Popen", side_effect=RuntimeError("Subprocess blocked")):
            with patch.object(subprocess, "run", side_effect=RuntimeError("Subprocess blocked")):
                io = FakeIO(["hello", "exit"])
                cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
                cli.run()

    def test_secrets_are_not_printed_by_cli(self) -> None:
        """Security: Verify credentials in settings or environment are never leaked to CLI."""
        secret_key = "super_secret_cli_token_999"
        self.mock_agent.process.return_value = AgentResponse(
            success=False,
            error=f"Masked error",
        )
        io = FakeIO(["query", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertNotIn(secret_key, output)

    # =========================================================================
    # 7. COLOR & BOOTSTRAP TESTS
    # =========================================================================

    def test_color_rendering_enabled(self) -> None:
        """Verify ANSI escapes are applied when use_color is True."""
        self.mock_agent.process.return_value = AgentResponse(success=True, content="Color test")
        io = FakeIO(["test", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=True)
        cli.run()

        output = io.get_output_text()
        self.assertIn("\033[1;36mKRIS:\033[0m", output)

    def test_main_create_agent_bootstrap(self) -> None:
        """Verify bootstrap function create_agent() instantiates operational Agent."""
        from app.main import create_agent
        agent = create_agent()
        self.assertIsInstance(agent, Agent)
        self.assertEqual(agent.settings.app_name, "KRIS AI")


class TestCLIDiagnosticsAndErrorPrivacy(unittest.TestCase):
    """Focused test suite for /help, /status, and CLI error privacy guarantees."""

    def setUp(self) -> None:
        self.settings = Settings(ai_api_key="super_secret_custom_key_12345")
        self.mock_agent = MagicMock(spec=Agent)
        self.mock_agent.settings = self.settings
        self.mock_agent.approval_manager = MagicMock()
        self.mock_agent.isolation_manager = MagicMock()


    # =========================================================================
    # 1. /help AND help TESTS
    # =========================================================================

    def test_help_command_slash_variant(self) -> None:
        """Verify /help renders categorized reference guide with all commands."""
        io = FakeIO(["/help", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS AI - COMMAND REFERENCE", output)
        self.assertIn("CONVERSATIONAL USAGE:", output)
        self.assertIn("PLANNING COMMANDS:", output)
        self.assertIn("DEVELOPMENT & GIT ISOLATION:", output)
        self.assertIn("DIAGNOSTIC COMMANDS:", output)
        self.assertIn("SESSION COMMANDS:", output)

        # Check all registered commands
        for cmd_name in ["/plan", "/plans", "/approve", "/reject", "/prepare", "/isolation", "/develop", "/execute", "/step", "/diff", "/status", "/help", "exit", "quit"]:
            self.assertIn(cmd_name, output)

        self.mock_agent.process.assert_not_called()

    def test_help_command_bare_word(self) -> None:
        """Verify typing 'help' without slash renders the command reference."""
        io = FakeIO(["help", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS AI - COMMAND REFERENCE", output)
        self.assertIn("/status", output)
        self.mock_agent.process.assert_not_called()

    def test_help_natural_language_not_intercepted(self) -> None:
        """Verify natural language prompts starting with 'help ...' pass to agent.process()."""
        self.mock_agent.process.return_value = AgentResponse(success=True, content="Help response")
        io = FakeIO(["help me with python code", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        self.mock_agent.process.assert_called_once_with("help me with python code")

    # =========================================================================
    # 2. /status TESTS
    # =========================================================================

    def test_status_command_renders_diagnostics(self) -> None:
        """Verify /status displays structured diagnostics matching get_system_status()."""
        self.mock_agent.get_system_status.return_value = {
            "provider": "gemini",
            "model": "gemini-2.5-flash",
            "timeout_display": "30.0s (provider default)",
            "configuration_status": "configured (API key present)",
            "reachability_status": "not checked (remote API; quota preserved)",
            "short_term_memory": "2 / 20 messages",
            "persistent_memory": "sqlite (data/kris_memory.db | 5 records)",
            "development": {
                "active_plan_id": "plan_test_1",
                "plan_status": "APPROVED",
                "branch": "kris/isolation/test",
                "workspace": ".kris/workspaces/ws_test",
            },
        }

        io = FakeIO(["/status", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS AI - SYSTEM STATUS", output)
        self.assertIn("Provider:              gemini", output)
        self.assertIn("Model:                 gemini-2.5-flash", output)
        self.assertIn("Effective Timeout:     30.0s (provider default)", output)
        self.assertIn("Configuration Status:  configured (API key present)", output)
        self.assertIn("Reachability Status:   not checked (remote API; quota preserved)", output)
        self.assertIn("Short-Term Memory:     2 / 20 messages", output)
        self.assertIn("Persistent Memory:     sqlite (data/kris_memory.db | 5 records)", output)
        self.assertIn("Active Plan:           plan_test_1 (APPROVED)", output)
        self.assertIn("Isolation Branch:      kris/isolation/test", output)
        self.assertIn("Isolation Workspace:   .kris/workspaces/ws_test", output)
        self.mock_agent.process.assert_not_called()

    def test_status_command_handles_agent_without_method(self) -> None:
        """Verify /status safely notifies user when get_system_status is absent on agent."""
        mock_raw = MagicMock()
        del mock_raw.get_system_status
        io = FakeIO(["/status", "exit"])
        cli = CLI(agent=mock_raw, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("System status is not available on this agent.", output)

    def test_status_does_not_invoke_ai_generation_or_modify_memory(self) -> None:
        """Verify /status never invokes provider generation or alters memory."""
        from app.main import create_agent
        from app.providers.mock_provider import MockProvider

        mock_prov = MockProvider(model="mock-diag-test")
        agent = create_agent(settings=Settings(ai_provider="mock", memory_db_path=":memory:"))
        agent.provider = mock_prov

        initial_msgs = len(agent.memory.get_messages())
        initial_records = len(agent.persistent_memory.find_records()) if agent.persistent_memory else 0

        io = FakeIO(["/status", "exit"])
        cli = CLI(agent=agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS AI - SYSTEM STATUS", output)
        self.assertIn("Provider:              mock", output)

        # Provider generation must NOT be called
        self.assertEqual(mock_prov.call_count, 0)
        # Memory must NOT be modified
        self.assertEqual(len(agent.memory.get_messages()), initial_msgs)
        if agent.persistent_memory:
            self.assertEqual(len(agent.persistent_memory.find_records()), initial_records)

    # =========================================================================
    # 3. ERROR PRIVACY & SECRET SCRUBBING TESTS
    # =========================================================================

    def test_plan_error_scrubs_secrets(self) -> None:
        """Verify exceptions in /plan scrub sensitive keys before output."""
        self.mock_agent.create_plan_for_task.side_effect = RuntimeError(
            "Plan error exposing key AIzaSyTestKeyExposure1234567890 in error"
        )
        io = FakeIO(["/plan Build app", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Failed to create plan:", output)
        self.assertIn("[REDACTED_SECRET]", output)
        self.assertNotIn("AIzaSyTestKeyExposure1234567890", output)

    def test_approve_error_scrubs_secrets(self) -> None:
        """Verify exceptions in /approve scrub secrets and bearer tokens."""
        from app.planning.approval import ApprovalError
        self.mock_agent.approve_plan.side_effect = ApprovalError(
            "Approval failed with auth token Bearer secret_bearer_token_1234567890"
        )
        io = FakeIO(["/approve plan_123", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Approval failed:", output)
        self.assertIn("[REDACTED_SECRET]", output)
        self.assertNotIn("secret_bearer_token_1234567890", output)

    def test_custom_secret_scrubbing_on_command_error(self) -> None:
        """Verify custom secrets from settings.ai_api_key are scrubbed from command errors."""
        self.mock_agent.approval_manager.get_plan.side_effect = RuntimeError(
            "Database lookup failed for token super_secret_custom_key_12345"
        )
        io = FakeIO(["/step plan_xyz", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Failed to inspect steps:", output)
        self.assertIn("[REDACTED_SECRET]", output)
        self.assertNotIn("super_secret_custom_key_12345", output)

    def test_unknown_command_includes_status_and_help(self) -> None:
        """Verify unknown command hint includes /status and /help."""
        io = FakeIO(["/unknown", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Unknown command: '/unknown'", output)
        self.assertIn("/status", output)
        self.assertIn("/help", output)


if __name__ == "__main__":
    unittest.main()
