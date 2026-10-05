"""Unit and integration tests for CLI Git isolation commands in KRIS AI (Phase 4 Step 2).

Tests interactive commands:
- /prepare <plan_id>
- /isolation <plan_id>
Verifies approval gate enforcement and output presentation.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

import git

from app.core.agent import Agent
from app.core.config import Settings
from app.git.isolation import GitIsolationManager
from app.git.manager import GitManager
from app.interfaces.cli import CLI
from app.memory.persistent import SQLitePersistentMemory
from app.planning.approval import ApprovalManager
from app.providers.mock_provider import MockProvider
from app.workspace.disposable import DisposableWorkspaceManager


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


class TestCLIIsolationCommands(unittest.TestCase):
    """Test suite covering CLI /prepare and /isolation commands."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="kris_cli_iso_test_")
        self.project_root = Path(self.temp_dir) / "project"
        self.project_root.mkdir(parents=True, exist_ok=True)

        self.repo = git.Repo.init(self.project_root)
        readme = self.project_root / "README.md"
        readme.write_text("# Test CLI Isolation\n", encoding="utf-8")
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

        self.agent = Agent(
            settings=Settings(),
            provider=MockProvider(),
            approval_manager=self.approval_manager,
            isolation_manager=self.isolation_manager,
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

    def test_prepare_approved_plan_success(self) -> None:
        """Verify /prepare successfully isolates an approved plan and prints details."""
        plan = self.agent.create_plan_for_task("Implement password reset")
        self.agent.approve_plan(plan.id)

        io = FakeIO([f"/prepare {plan.id}", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Git isolation prepared.", output)
        self.assertIn(f"Plan: {plan.id}", output)
        self.assertIn("Branch: kris/task_", output)
        self.assertIn("Workspace: ", output)
        self.assertIn("Status: READY_FOR_DEVELOPMENT", output)

    def test_prepare_without_plan_id(self) -> None:
        """Verify /prepare without arguments outputs usage information."""
        io = FakeIO(["/prepare", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Usage: /prepare <plan_id>", output)

    def test_prepare_unapproved_plan_fails(self) -> None:
        """Verify /prepare on unapproved plan displays failure message without creating branch."""
        plan = self.agent.create_plan_for_task("Unapproved feature")
        # Plan is in READY_FOR_APPROVAL, not APPROVED

        io = FakeIO([f"/prepare {plan.id}", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Isolation failed:", output)
        self.assertIn("must be APPROVED first", output)

    def test_prepare_nonexistent_plan_fails(self) -> None:
        """Verify /prepare on unknown plan displays failure message."""
        io = FakeIO(["/prepare nonexistent_999", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Isolation failed:", output)
        self.assertIn("does not exist", output)

    def test_isolation_command_details_display(self) -> None:
        """Verify /isolation command outputs details of prepared isolation."""
        plan = self.agent.create_plan_for_task("Implement email verification")
        self.agent.approve_plan(plan.id)
        self.agent.prepare_isolation(plan.id)

        io = FakeIO([f"/isolation {plan.id}", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("GIT ISOLATION DETAILS", output)
        self.assertIn(f"Plan ID: {plan.id}", output)
        self.assertIn("Branch: kris/task_", output)
        self.assertIn("Status: READY_FOR_DEVELOPMENT", output)

    def test_isolation_command_when_not_isolated(self) -> None:
        """Verify /isolation outputs clean notice when plan has not been isolated."""
        plan = self.agent.create_plan_for_task("Feature without isolation")

        io = FakeIO([f"/isolation {plan.id}", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("No isolation context found for plan", output)

    def test_isolation_command_without_arguments(self) -> None:
        """Verify /isolation without arguments outputs usage information."""
        io = FakeIO(["/isolation", "exit"])
        cli = CLI(agent=self.agent, input_fn=io.input_fn, output_fn=io.output_fn, use_color=False)
        cli.run()

        output = io.get_output_text()
        self.assertIn("Usage: /isolation <plan_id>", output)


if __name__ == "__main__":
    unittest.main()
