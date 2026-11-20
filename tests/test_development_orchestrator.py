"""Unit tests for Development Orchestrator & Plan Step Association (Phase 4 Step 4).

Tests:
- Step lifecycle state transitions and illegal transition rejection.
- DAG step dependency enforcement (cannot run child before parent step completes).
- Human confirmation boundary (actions require specific, non-permanent confirmation).
- Confirmation binding (plan/step/tool/path matching; no cross-scope reuse).
- Single-use confirmation consumption.
- Action and retry boundaries (max actions per step, max retries -> BLOCKED).
- Verification after step (AST syntax validation failure -> FAILED -> retry).
- Plan immutability during execution.
- Worktree diff inspection (GetWorkspaceDiffTool).
- Comprehensive audit trail event logging.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from app.development import (
    ActionConfirmation,
    ActionLimitExceededError,
    DevelopmentContext,
    DevelopmentOrchestrator,
    EditWorkspaceFileTool,
    ExecutionMode,
    GetWorkspaceDiffTool,
    InvalidStepTransitionError,
    ListWorkspaceDirectoryTool,
    PlanImmutableError,
    ReadWorkspaceFileTool,
    StepDependencyError,
    StepExecutionResult,
    StepNotExecutableError,
    WriteWorkspaceFileTool,
)
from app.development.exceptions import ConfirmationRequiredError
from app.git.manager import GitManager
from app.git.models import GitIsolationContext, IsolationStatus
from app.planning.approval import ApprovalManager
from app.planning.models import Plan, PlanStatus, StepStatus, Task, UserTask
from app.tools.base import AutonomyLevel
from app.tools.registry import ToolRegistry


class FakeGitIsolationManager:
    """Mock GitIsolationManager providing isolated contexts for testing."""

    def __init__(self, workspace_path: Path, git_manager: GitManager) -> None:
        self.workspace_path = workspace_path
        self.git_manager = git_manager
        self.contexts: dict[str, GitIsolationContext] = {}

    def get_isolation_context(self, plan_id: str) -> GitIsolationContext | None:
        return self.contexts.get(plan_id)


class TestDevelopmentOrchestrator(unittest.TestCase):
    """Test suite for controlled development orchestration."""

    def setUp(self) -> None:
        self.test_dir = Path(tempfile.mkdtemp(prefix="kris_orch_test_"))
        self.project_root = self.test_dir / "project"
        self.project_root.mkdir()
        self.workspaces_root = self.test_dir / "workspaces"
        self.workspaces_root.mkdir()

        # Initialize mock workspace
        self.active_worktree = self.workspaces_root / "ws_task_orch_123"
        self.active_worktree.mkdir()
        (self.active_worktree / "README.md").write_text("# Project\nInitial\n", encoding="utf-8")

        self.git_manager = GitManager(project_root=self.project_root)
        self.isolation_mgr = FakeGitIsolationManager(self.active_worktree, self.git_manager)
        self.approval_mgr = ApprovalManager()

        # Create multi-step DAG plan
        self.task = self.approval_mgr.create_task(description="Build auth subsystem", title="Auth")
        self.plan = Plan(
            id="plan_orch_abc",
            task_id=self.task.id,
            goal="Build auth subsystem",
            status=PlanStatus.APPROVED,
            tasks=[
                Task(id="step_1", title="Create auth model", description="Create model", dependencies=[]),
                Task(id="step_2", title="Create auth service", description="Create service", dependencies=["step_1"]),
                Task(id="step_3", title="Add auth routes", description="Add routes", dependencies=["step_2"]),
            ],
        )
        self.approval_mgr._plans[self.plan.id] = self.plan

        # Isolation context
        self.iso_ctx = GitIsolationContext(
            task_id=self.task.id,
            plan_id=self.plan.id,
            branch_name="kris/task_orch_123",
            workspace_id="ws_task_orch_123",
            workspace_path=str(self.active_worktree),
            isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
            created_by_kris=True,
        )
        self.isolation_mgr.contexts[self.plan.id] = self.iso_ctx

        # Development context & Tool registry
        self.dev_context = DevelopmentContext(
            isolation_manager=self.isolation_mgr,
            approval_manager=self.approval_mgr,
            active_plan_id=self.plan.id,
        )

        self.tool_registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_2)
        self.tool_registry.register(ReadWorkspaceFileTool(context=self.dev_context))
        self.tool_registry.register(ListWorkspaceDirectoryTool(context=self.dev_context))
        self.tool_registry.register(WriteWorkspaceFileTool(context=self.dev_context))
        self.tool_registry.register(EditWorkspaceFileTool(context=self.dev_context))
        self.tool_registry.register(GetWorkspaceDiffTool(context=self.dev_context))

        # Instantiate Orchestrator
        self.orchestrator = DevelopmentOrchestrator(
            approval_manager=self.approval_mgr,
            development_context=self.dev_context,
            tool_registry=self.tool_registry,
            git_manager=self.git_manager,
            execution_mode=ExecutionMode.MANUAL_STEP,
            max_actions_per_step=5,
            max_total_actions_per_plan=20,
            max_retries_per_step=2,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # -------------------------------------------------------------------------
    # Lifecycle & Transition Tests
    # -------------------------------------------------------------------------

    def test_valid_step_lifecycle_progression(self) -> None:
        """Verify full valid progression: PENDING -> READY -> AWAITING -> APPROVED -> IN_PROGRESS -> VERIFYING -> COMPLETED."""
        step = self.plan.get_task("step_1")
        self.assertIsNotNone(step)
        self.assertEqual(step.status, StepStatus.PENDING)

        self.orchestrator.transition_step_status(self.plan, step, StepStatus.READY)
        self.assertEqual(step.status, StepStatus.READY)

        self.orchestrator.transition_step_status(self.plan, step, StepStatus.AWAITING_CONFIRMATION)
        self.assertEqual(step.status, StepStatus.AWAITING_CONFIRMATION)

        self.orchestrator.transition_step_status(self.plan, step, StepStatus.APPROVED_FOR_EXECUTION)
        self.assertEqual(step.status, StepStatus.APPROVED_FOR_EXECUTION)

        self.orchestrator.transition_step_status(self.plan, step, StepStatus.IN_PROGRESS)
        self.assertEqual(step.status, StepStatus.IN_PROGRESS)

        self.orchestrator.transition_step_status(self.plan, step, StepStatus.VERIFYING)
        self.assertEqual(step.status, StepStatus.VERIFYING)

        self.orchestrator.transition_step_status(self.plan, step, StepStatus.COMPLETED)
        self.assertEqual(step.status, StepStatus.COMPLETED)

    def test_invalid_step_transition_rejected(self) -> None:
        """Verify illegal jumps like PENDING -> COMPLETED raise InvalidStepTransitionError."""
        step = self.plan.get_task("step_1")
        with self.assertRaises(InvalidStepTransitionError):
            self.orchestrator.transition_step_status(self.plan, step, StepStatus.COMPLETED)

        # Transition to AWAITING_CONFIRMATION
        self.orchestrator.transition_step_status(self.plan, step, StepStatus.READY)
        self.orchestrator.transition_step_status(self.plan, step, StepStatus.AWAITING_CONFIRMATION)

        # Illegal jump: AWAITING_CONFIRMATION -> COMPLETED
        with self.assertRaises(InvalidStepTransitionError):
            self.orchestrator.transition_step_status(self.plan, step, StepStatus.COMPLETED)

    # -------------------------------------------------------------------------
    # DAG Dependency Enforcement Tests
    # -------------------------------------------------------------------------

    def test_step_dependency_enforcement_blocks_premature_child(self) -> None:
        """Verify Step 2 cannot execute before Step 1 is COMPLETED."""
        step2 = self.plan.get_task("step_2")
        self.assertEqual(step2.dependencies, ["step_1"])

        with self.assertRaises(StepDependencyError):
            self.orchestrator.execute_step(self.plan.id, step_id="step_2")

    def test_step_dependency_resolution_allows_child_after_parent_completed(self) -> None:
        """Verify Step 2 is eligible once Step 1 is COMPLETED."""
        step1 = self.plan.get_task("step_1")
        step1.status = StepStatus.COMPLETED
        self.approval_mgr.save_plan(self.plan)

        # Next executable step should now be step_2
        next_step = self.orchestrator.get_next_executable_step(self.plan.id)
        self.assertIsNotNone(next_step)
        self.assertEqual(next_step.id, "step_2")

    # -------------------------------------------------------------------------
    # Confirmation Boundary & Binding Tests
    # -------------------------------------------------------------------------

    def test_mutating_action_requires_confirmation(self) -> None:
        """Verify write_workspace_file halts at AWAITING_CONFIRMATION when no confirmation is provided."""
        action = {
            "tool": "write_workspace_file",
            "arguments": {"path": "src/auth.py", "content": "class AuthModel:\n    pass\n"},
            "summary": "Create auth model",
        }

        # Execute without confirmation callback
        result = self.orchestrator.execute_step(
            self.plan.id,
            step_id="step_1",
            planned_actions=[action],
            confirmation_callback=None,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.status, StepStatus.AWAITING_CONFIRMATION)
        self.assertIn("Confirmation required", str(result.error))

        # Verify file was NOT written
        self.assertFalse((self.active_worktree / "src" / "auth.py").exists())

    def test_confirmed_action_executes_successfully(self) -> None:
        """Verify action executes cleanly when human confirmation is granted."""
        action = {
            "tool": "write_workspace_file",
            "arguments": {"path": "src/auth.py", "content": "class AuthModel:\n    pass\n"},
            "summary": "Create auth model",
        }

        # Auto-grant in callback
        result = self.orchestrator.execute_step(
            self.plan.id,
            step_id="step_1",
            planned_actions=[action],
            confirmation_callback=lambda conf: True,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.status, StepStatus.COMPLETED)
        self.assertTrue((self.active_worktree / "src" / "auth.py").exists())

    def test_rejected_confirmation_halts_step(self) -> None:
        """Verify user rejecting confirmation transitions step to FAILED and prevents writes."""
        action = {
            "tool": "write_workspace_file",
            "arguments": {"path": "src/auth.py", "content": "class AuthModel:\n    pass\n"},
            "summary": "Create auth model",
        }

        # User rejects
        result = self.orchestrator.execute_step(
            self.plan.id,
            step_id="step_1",
            planned_actions=[action],
            confirmation_callback=lambda conf: False,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.status, StepStatus.FAILED)
        self.assertFalse((self.active_worktree / "src" / "auth.py").exists())

    def test_confirmation_cannot_be_reused_or_cross_applied(self) -> None:
        """Verify confirmation is single-use and bound to exact plan/step/tool/path."""
        conf = self.orchestrator.request_confirmation(
            plan_id="plan_orch_abc",
            step_id="step_1",
            tool_name="write_workspace_file",
            target_path="src/fileA.py",
            summary="Write fileA",
        )
        # Grant only through the internal application path; caller-supplied approver identity is impossible.
        with self.assertRaises(TypeError):
            self.orchestrator._grant_confirmation(conf.confirmation_id, approver="human")
        self.orchestrator._grant_confirmation(conf.confirmation_id)

        # 1. Consuming for fileB must fail
        self.assertFalse(
            self.orchestrator.validate_and_consume_confirmation(
                plan_id="plan_orch_abc",
                step_id="step_1",
                tool_name="write_workspace_file",
                target_path="src/fileB.py",
            )
        )

        # 2. Consuming for step_2 must fail
        self.assertFalse(
            self.orchestrator.validate_and_consume_confirmation(
                plan_id="plan_orch_abc",
                step_id="step_2",
                tool_name="write_workspace_file",
                target_path="src/fileA.py",
            )
        )

        # 3. Valid consumption succeeds
        self.assertTrue(
            self.orchestrator.validate_and_consume_confirmation(
                plan_id="plan_orch_abc",
                step_id="step_1",
                tool_name="write_workspace_file",
                target_path="src/fileA.py",
            )
        )

        # 4. Second consumption of the same confirmation must fail (single-use)
        self.assertFalse(
            self.orchestrator.validate_and_consume_confirmation(
                plan_id="plan_orch_abc",
                step_id="step_1",
                tool_name="write_workspace_file",
                target_path="src/fileA.py",
            )
        )

    # -------------------------------------------------------------------------
    # Verification & Retry Limits
    # -------------------------------------------------------------------------

    def test_step_verification_failure_marks_step_failed(self) -> None:
        """Verify malformed Python syntax written during a step causes verification failure."""
        malformed_python = "def broken(\n"  # Syntax error
        action = {
            "tool": "write_workspace_file",
            "arguments": {"path": "src/broken.py", "content": malformed_python},
            "summary": "Write broken Python",
        }

        result = self.orchestrator.execute_step(
            self.plan.id,
            step_id="step_1",
            planned_actions=[action],
            confirmation_callback=lambda conf: True,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.status, StepStatus.FAILED)
        self.assertTrue("syntax" in str(result.error).lower())

    def test_max_retries_exceeded_transitions_step_to_blocked(self) -> None:
        """Verify repeated verification failures exceed max_retries and transition to BLOCKED."""
        malformed = "def broken(\n"
        action = {
            "tool": "write_workspace_file",
            "arguments": {"path": "src/broken.py", "content": malformed},
        }

        # Attempt 1 -> FAILED
        r1 = self.orchestrator.execute_step(
            self.plan.id, step_id="step_1", planned_actions=[action], confirmation_callback=lambda c: True
        )
        self.assertEqual(r1.status, StepStatus.FAILED)

        # Attempt 2 -> FAILED
        r2 = self.orchestrator.execute_step(
            self.plan.id, step_id="step_1", planned_actions=[action], confirmation_callback=lambda c: True
        )
        self.assertEqual(r2.status, StepStatus.FAILED)

        # Attempt 3 -> Exceeds max_retries (2) -> BLOCKED
        r3 = self.orchestrator.execute_step(
            self.plan.id, step_id="step_1", planned_actions=[action], confirmation_callback=lambda c: True
        )
        self.assertEqual(r3.status, StepStatus.BLOCKED)

    # -------------------------------------------------------------------------
    # Action Limits & Plan Immutability
    # -------------------------------------------------------------------------

    def test_actions_per_step_limit_enforced(self) -> None:
        """Verify exceeding max_actions_per_step raises ActionLimitExceededError."""
        # max_actions_per_step is 5
        excessive_actions = [
            {"tool": "read_workspace_file", "arguments": {"path": "README.md"}}
            for _ in range(6)
        ]

        with self.assertRaises(ActionLimitExceededError):
            self.orchestrator.execute_step(
                self.plan.id, step_id="step_1", planned_actions=excessive_actions
            )

    def test_plan_immutability_enforced(self) -> None:
        """Verify approved plans cannot be modified during execution."""
        with self.assertRaises(PlanImmutableError):
            self.orchestrator.modify_plan(self.plan.id, {"goal": "Sneak new goal"})

    # -------------------------------------------------------------------------
    # Diff Inspection Tool Tests
    # -------------------------------------------------------------------------

    def test_get_workspace_diff_tool_reports_changes(self) -> None:
        """Verify GetWorkspaceDiffTool returns structured report of modified files."""
        # Create a new file in worktree
        (self.active_worktree / "new_file.py").write_text("print('hello')\n", encoding="utf-8")

        diff_tool = self.tool_registry.get("get_workspace_diff")
        self.assertIsNotNone(diff_tool)

        res = diff_tool.execute({})
        self.assertTrue(res.success)
        self.assertIn("new_file.py", res.data["files_changed"])
        self.assertGreater(res.data["lines_added"], 0)

    # -------------------------------------------------------------------------
    # Audit Trail Tests
    # -------------------------------------------------------------------------

    def test_audit_trail_records_events(self) -> None:
        """Verify orchestrator logs structured audit events throughout execution."""
        action = {
            "tool": "read_workspace_file",
            "arguments": {"path": "README.md"},
        }
        self.orchestrator.execute_step(self.plan.id, step_id="step_1", planned_actions=[action])

        trail = self.orchestrator.get_audit_trail(plan_id=self.plan.id)
        self.assertGreater(len(trail), 0)

        event_types = {e.event_type for e in trail}
        self.assertIn("STEP_TRANSITION_READY", event_types)
        self.assertIn("TOOL_ACTION_EXECUTED", event_types)
        self.assertIn("STEP_TRANSITION_COMPLETED", event_types)


if __name__ == "__main__":
    unittest.main()
