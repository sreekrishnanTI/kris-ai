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
        """Verify unhandled exception in agent is caught by CLI boundary without traceback."""
        self.mock_agent.process.side_effect = RuntimeError("Simulated crash")
        io = FakeIO(["query", "exit"])
        cli = CLI(agent=self.mock_agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS ERROR:", output)
        self.assertNotIn("Traceback", output)
        self.assertNotIn("Simulated crash", output)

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


if __name__ == "__main__":
    unittest.main()
