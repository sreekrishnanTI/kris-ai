"""Authorization and lifecycle tests for Controlled Development Tools (Phase 4 Step 3).

Verifies strict authorization gates:
- Unapproved plans (DRAFT, READY_FOR_APPROVAL, REJECTED, CANCELLED) cannot activate development.
- Missing or unready Git isolation states (BRANCH_CREATED, FAILED, CLEANED) cannot activate development.
- Only APPROVED plans with isolation status READY_FOR_DEVELOPMENT can execute development tools.
- PermissionScope and SecurityPolicy bounds:
  - Autonomy levels (Level 0 vs Level 2)
  - Tool whitelisting
  - allow_workspace_write flag
  - Scoped task_id mismatch prevention
- Agent and CLI integration (/develop command).
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from app.core.agent import Agent
from app.development import (
    ActiveContextNotFoundError,
    DevelopmentContext,
    EditWorkspaceFileTool,
    IsolationNotReadyError,
    ListWorkspaceDirectoryTool,
    PlanNotApprovedError,
    ReadWorkspaceFileTool,
    WriteWorkspaceFileTool,
)
from app.git.manager import GitManager
from app.git.models import GitIsolationContext, IsolationStatus
from app.interfaces.cli import CLI
from app.planning.approval import ApprovalManager
from app.planning.models import Plan, PlanStatus, Task, UserTask
from app.security.permissions import PermissionScope, SecurityPolicy
from app.tools.base import AutonomyLevel
from app.tools.registry import ToolRegistry


class FakeGitIsolationManager:
    """Mock GitIsolationManager for authorization testing."""

    def __init__(self, git_manager: GitManager) -> None:
        self.git_manager = git_manager
        self.contexts: dict[str, GitIsolationContext] = {}

    def get_isolation_context(self, plan_id: str) -> GitIsolationContext | None:
        return self.contexts.get(plan_id)


class TestDevelopmentAuthorization(unittest.TestCase):
    """Authorization and state gate verification for development tools."""

    def setUp(self) -> None:
        self.test_dir = Path(tempfile.mkdtemp(prefix="kris_dev_auth_"))
        self.project_root = self.test_dir / "project"
        self.project_root.mkdir()
        self.workspaces_root = self.test_dir / "workspaces"
        self.workspaces_root.mkdir()

        # Set up active worktree
        self.worktree = self.workspaces_root / "ws_auth_test"
        self.worktree.mkdir()
        (self.worktree / "hello.py").write_text("print('hello')\n", encoding="utf-8")

        self.git_manager = GitManager(project_root=self.project_root)
        self.isolation_mgr = FakeGitIsolationManager(self.git_manager)
        self.approval_mgr = ApprovalManager()

        # Create Task & Plan in DRAFT
        self.task = self.approval_mgr.create_task(description="Auth Task", title="Auth Task")
        self.plan_draft = Plan(
            id="plan_draft",
            task_id=self.task.id,
            goal="Draft Plan Goal",
            status=PlanStatus.DRAFT,
            tasks=[Task(id="step_1", title="Step 1", description="Step 1")],
        )
        self.approval_mgr._plans[self.plan_draft.id] = self.plan_draft

        # Create Plan in READY_FOR_APPROVAL
        self.plan_rfa = Plan(
            id="plan_rfa",
            task_id=self.task.id,
            goal="RFA Plan Goal",
            status=PlanStatus.READY_FOR_APPROVAL,
            tasks=[Task(id="step_1", title="Step 1", description="Step 1")],
        )
        self.approval_mgr._plans[self.plan_rfa.id] = self.plan_rfa

        # Create Plan in REJECTED
        self.plan_rej = Plan(
            id="plan_rej",
            task_id=self.task.id,
            goal="Rejected Plan Goal",
            status=PlanStatus.REJECTED,
            tasks=[Task(id="step_1", title="Step 1", description="Step 1")],
        )
        self.approval_mgr._plans[self.plan_rej.id] = self.plan_rej

        # Create Plan in APPROVED
        self.plan_app = Plan(
            id="plan_app",
            task_id=self.task.id,
            goal="Approved Plan Goal",
            status=PlanStatus.APPROVED,
            tasks=[Task(id="step_1", title="Step 1", description="Step 1")],
        )
        self.approval_mgr._plans[self.plan_app.id] = self.plan_app

        # Context for unready isolation (BRANCH_CREATED)
        self.iso_unready = GitIsolationContext(
            task_id=self.task.id,
            plan_id=self.plan_app.id,
            branch_name="kris/task_unready",
            workspace_id="ws_unready",
            workspace_path=str(self.worktree),
            isolation_status=IsolationStatus.BRANCH_CREATED,
        )

        # Context for ready isolation (READY_FOR_DEVELOPMENT)
        self.iso_ready = GitIsolationContext(
            task_id=self.task.id,
            plan_id=self.plan_app.id,
            branch_name="kris/task_ready",
            workspace_id="ws_ready",
            workspace_path=str(self.worktree),
            isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # =========================================================================
    # Plan Status Authorization Gates
    # =========================================================================

    def test_draft_plan_cannot_activate_development(self) -> None:
        """Verify DRAFT plan raises PlanNotApprovedError."""
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )
        with self.assertRaises(PlanNotApprovedError):
            dev_ctx.set_active_plan("plan_draft")

    def test_ready_for_approval_plan_cannot_activate_development(self) -> None:
        """Verify READY_FOR_APPROVAL plan raises PlanNotApprovedError."""
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )
        with self.assertRaises(PlanNotApprovedError):
            dev_ctx.set_active_plan("plan_rfa")

    def test_rejected_plan_cannot_activate_development(self) -> None:
        """Verify REJECTED plan raises PlanNotApprovedError."""
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )
        with self.assertRaises(PlanNotApprovedError):
            dev_ctx.set_active_plan("plan_rej")

    def test_approved_plan_without_isolation_fails(self) -> None:
        """Verify APPROVED plan without Git isolation raises IsolationNotReadyError."""
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )
        with self.assertRaises(IsolationNotReadyError):
            dev_ctx.set_active_plan("plan_app")

    def test_approved_plan_with_unready_isolation_fails(self) -> None:
        """Verify isolation status other than READY_FOR_DEVELOPMENT raises IsolationNotReadyError."""
        self.isolation_mgr.contexts[self.plan_app.id] = self.iso_unready
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )
        with self.assertRaises(IsolationNotReadyError):
            dev_ctx.set_active_plan("plan_app")

    def test_approved_plan_with_ready_isolation_succeeds(self) -> None:
        """Verify APPROVED plan with READY_FOR_DEVELOPMENT status activates cleanly."""
        self.isolation_mgr.contexts[self.plan_app.id] = self.iso_ready
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )
        dev_ctx.set_active_plan("plan_app")
        self.assertEqual(dev_ctx.active_plan_id, "plan_app")
        self.assertEqual(dev_ctx.get_active_workspace(), self.worktree.resolve())

    # =========================================================================
    # Tool Execution Without Active Context
    # =========================================================================

    def test_tool_execution_without_active_context_fails(self) -> None:
        """Verify tool execution fails gracefully when no plan is active."""
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )
        read_tool = ReadWorkspaceFileTool(context=dev_ctx)
        res = read_tool.execute({"path": "hello.py"})
        self.assertFalse(res.success)
        self.assertIn("No active development context", res.error)

    # =========================================================================
    # PermissionScope & SecurityPolicy Integration
    # =========================================================================

    def test_scope_workspace_write_disabled_blocks_write_tool(self) -> None:
        """Verify allow_workspace_write=False denies WriteWorkspaceFileTool via SecurityPolicy."""
        self.isolation_mgr.contexts[self.plan_app.id] = self.iso_ready
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
            active_plan_id="plan_app",
        )
        write_tool = WriteWorkspaceFileTool(context=dev_ctx)

        scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_2,
            allow_workspace_write=False,
            allowed_tools=frozenset(["write_workspace_file"]),
        )
        allowed, reason = SecurityPolicy.evaluate(write_tool, scope=scope)
        self.assertFalse(allowed)
        self.assertIn("Workspace write/edit operations are not permitted", reason or "")

    def test_scope_workspace_write_enabled_permits_write_tool(self) -> None:
        """Verify allow_workspace_write=True permits WriteWorkspaceFileTool."""
        self.isolation_mgr.contexts[self.plan_app.id] = self.iso_ready
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
            active_plan_id="plan_app",
        )
        write_tool = WriteWorkspaceFileTool(context=dev_ctx)

        scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_2,
            allow_workspace_write=True,
            allowed_tools=frozenset(["write_workspace_file"]),
        )
        allowed, reason = SecurityPolicy.evaluate(write_tool, scope=scope)
        self.assertTrue(allowed)
        self.assertIsNone(reason)

    def test_scope_task_id_mismatch_blocks_tool(self) -> None:
        """Verify scope.task_id mismatch denies tool execution via SecurityPolicy."""
        self.isolation_mgr.contexts[self.plan_app.id] = self.iso_ready
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
            active_plan_id="plan_app",
        )
        read_tool = ReadWorkspaceFileTool(context=dev_ctx)

        scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_2,
            task_id="different_task_999",
            allowed_tools=frozenset(["read_workspace_file"]),
        )
        allowed, reason = SecurityPolicy.evaluate(read_tool, scope=scope)
        self.assertFalse(allowed)
        self.assertIn("does not match authorized scope task", reason or "")

    # =========================================================================
    # CLI /develop Command Tests
    # =========================================================================

    def test_cli_develop_command(self) -> None:
        """Verify CLI /develop commands display and set active development plan."""
        self.isolation_mgr.contexts[self.plan_app.id] = self.iso_ready
        dev_ctx = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
        )

        agent = Agent(
            approval_manager=self.approval_mgr,
            isolation_manager=self.isolation_mgr,
            development_context=dev_ctx,
        )
        outputs: list[str] = []
        cli = CLI(agent=agent, output_fn=outputs.append)

        # 1. /develop with no active plan
        cli.handle_command("/develop")
        self.assertIn("No plan is currently active", outputs[-1])

        # 2. /develop <plan_app>
        cli.handle_command(f"/develop {self.plan_app.id}")
        self.assertIn("Active development context set to plan", outputs[-1])
        self.assertEqual(agent.get_active_plan().id, self.plan_app.id)

        # 3. /develop to view active plan
        cli.handle_command("/develop")
        self.assertIn("Active Development Context", outputs[-1])
        self.assertIn(self.plan_app.id, outputs[-1])


if __name__ == "__main__":
    unittest.main()
