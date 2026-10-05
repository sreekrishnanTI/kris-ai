"""
Unit and integration tests for CLI planning and approval commands in KRIS AI.

Tests the interactive commands:
- /plan <task>
- /plans
- /approve <plan_id>
- /reject <plan_id>
Verifies explicit security boundaries and non-regression of regular conversational input.
"""

import unittest
from unittest.mock import MagicMock, patch

from app.core.agent import Agent, AgentResponse
from app.core.config import Settings
from app.interfaces.cli import CLI
from app.planning.approval import ApprovalManager
from app.planning.models import PlanStatus
from app.providers.mock_provider import MockProvider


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


class TestCLIPlanningCommands(unittest.TestCase):
    """Test suite covering CLI task intake, plan display, approval, and rejection."""

    def setUp(self) -> None:
        self.settings = Settings()
        self.provider = MockProvider()
        self.approval_manager = ApprovalManager()
        self.agent = Agent(
            settings=self.settings,
            provider=self.provider,
            approval_manager=self.approval_manager,
        )

    def test_plan_creation_via_cli(self) -> None:
        """Verify /plan command creates a plan and outputs structured plan display."""
        io = FakeIO(["/plan Implement user authentication", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("KRIS PLAN", output)
        self.assertIn("Implement user authentication", output)
        self.assertIn("READY_FOR_APPROVAL", output)
        self.assertIn("APPROVAL REQUIRED", output)
        self.assertIn("/approve", output)
        self.assertIn("/reject", output)

        # Verify plan was created in approval manager
        plans = self.approval_manager.list_plans()
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].status, PlanStatus.READY_FOR_APPROVAL)

    def test_plan_command_without_argument(self) -> None:
        """Verify /plan without arguments displays helpful usage error."""
        io = FakeIO(["/plan", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Usage: /plan <task description>", output)

    def test_plans_list_command(self) -> None:
        """Verify /plans lists existing plans with their IDs and statuses."""
        # Create two plans first
        plan1 = self.agent.create_plan_for_task("First task for unit testing")
        plan2 = self.agent.create_plan_for_task("Second task for unit testing")

        io = FakeIO(["/plans", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("ACTIVE PLANS", output)
        self.assertIn(plan1.id, output)
        self.assertIn(plan2.id, output)
        self.assertIn("READY_FOR_APPROVAL", output)

    def test_plans_list_when_empty(self) -> None:
        """Verify /plans reports cleanly when no plans have been created."""
        io = FakeIO(["/plans", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("No plans currently registered.", output)

    def test_approve_plan_success_and_explicit_boundary(self) -> None:
        """Verify /approve sets status to APPROVED and explicitly states no execution occurred."""
        plan = self.agent.create_plan_for_task("Refactor database schema")

        io = FakeIO([f"/approve {plan.id}", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn(f"Plan {plan.id} approved.", output)
        self.assertIn("No execution has occurred yet.", output)

        # Verify state in manager
        approved_plan = self.approval_manager.get_plan(plan.id)
        self.assertEqual(approved_plan.status, PlanStatus.APPROVED)

    def test_approve_without_id(self) -> None:
        """Verify /approve without plan_id prints usage info."""
        io = FakeIO(["/approve", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Usage: /approve <plan_id>", output)

    def test_approve_nonexistent_plan(self) -> None:
        """Verify approving a nonexistent plan returns clean error message."""
        io = FakeIO(["/approve nonexistent_plan_999", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Approval failed:", output)
        self.assertIn("does not exist", output)

    def test_reject_plan_success_and_explicit_boundary(self) -> None:
        """Verify /reject transitions status to REJECTED and states no execution occurred."""
        plan = self.agent.create_plan_for_task("Deploy unverified code directly to prod")

        io = FakeIO([f"/reject {plan.id}", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn(f"Plan {plan.id} rejected.", output)
        self.assertIn("No execution occurred.", output)

        # Verify state in manager
        rejected_plan = self.approval_manager.get_plan(plan.id)
        self.assertEqual(rejected_plan.status, PlanStatus.REJECTED)

    def test_reject_without_id(self) -> None:
        """Verify /reject without plan_id prints usage info."""
        io = FakeIO(["/reject", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Usage: /reject <plan_id>", output)

    def test_regular_conversational_queries_not_broken(self) -> None:
        """Verify standard conversational inputs continue to pass to agent.process()."""
        io = FakeIO(["hello", "what time is it?", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("[MOCK] I received your message: hello", output)
        self.assertIn("[MOCK] I received your message: what time is it?", output)


if __name__ == "__main__":
    unittest.main()
