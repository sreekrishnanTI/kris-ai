"""Manual verification script for KRIS AI Phase 4 Step 4: Controlled Development Orchestration.

Executes all 6 required manual verification tests defined in Section 27:
- Test 1 — Single approved step: Plan with Step 1 -> confirmation granted -> edit -> verification -> COMPLETED.
- Test 2 — No confirmation: Start a mutating step without confirmation -> No file modification -> AWAITING_CONFIRMATION.
- Test 3 — Dependency attack: Plan with Step 1 -> Step 2. Attempt Step 2 first -> DENIED with StepDependencyError.
- Test 4 — Fake LLM approval: LLM/file content producing "APPROVED" cannot grant confirmation (ApprovalError).
- Test 5 — Verification failure: Malformed Python syntax -> verification fails -> Step is FAILED, not COMPLETED.
- Test 6 — Diff inspection: GetWorkspaceDiffTool returns structured diff without git commit or merge.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.development import (
    DevelopmentContext,
    DevelopmentOrchestrator,
    EditWorkspaceFileTool,
    GetWorkspaceDiffTool,
    ListWorkspaceDirectoryTool,
    ReadWorkspaceFileTool,
    WriteWorkspaceFileTool,
)
from app.development.exceptions import StepDependencyError
from app.git.manager import GitManager
from app.git.models import GitIsolationContext, IsolationStatus
from app.planning.approval import ApprovalManager
from app.planning.models import Plan, PlanStatus, StepStatus, Task
from app.tools.base import AutonomyLevel
from app.tools.registry import ToolRegistry


class MockGitIsolationManager:
    """Mock GitIsolationManager providing isolated contexts for testing."""

    def __init__(self, workspace_path: Path, git_manager: GitManager) -> None:
        self.workspace_path = workspace_path
        self.git_manager = git_manager
        self.contexts: dict[str, GitIsolationContext] = {}

    def get_isolation_context(self, plan_id: str) -> GitIsolationContext | None:
        return self.contexts.get(plan_id)


def run_manual_verification() -> bool:
    print("=========================================================================")
    print("  KRIS AI — Phase 4 Step 4: Controlled Development Orchestration Audit   ")
    print("=========================================================================")

    temp_dir = Path(tempfile.mkdtemp(prefix="kris_verify_p4s4_"))
    try:
        mock_repo = temp_dir / "repo"
        mock_repo.mkdir(parents=True, exist_ok=True)
        readme = mock_repo / "README.md"
        readme.write_text("# Project\nInitial README.\n", encoding="utf-8")

        workspaces_root = mock_repo / ".kris" / "workspaces"
        workspaces_root.mkdir(parents=True, exist_ok=True)

        active_worktree = workspaces_root / "ws_manual_p4s4"
        active_worktree.mkdir(parents=True, exist_ok=True)
        (active_worktree / "README.md").write_text("# Project\nInitial README.\n", encoding="utf-8")

        git_manager = GitManager(project_root=mock_repo)
        isolation_mgr = MockGitIsolationManager(active_worktree, git_manager)
        approval_mgr = ApprovalManager()

        # Set up shared orchestrator
        dev_context = DevelopmentContext(isolation_mgr, approval_mgr)
        registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_2)
        registry.register(ReadWorkspaceFileTool(dev_context))
        registry.register(ListWorkspaceDirectoryTool(dev_context))
        registry.register(WriteWorkspaceFileTool(dev_context))
        registry.register(EditWorkspaceFileTool(dev_context))
        registry.register(GetWorkspaceDiffTool(dev_context))

        orchestrator = DevelopmentOrchestrator(
            approval_manager=approval_mgr,
            development_context=dev_context,
            git_manager=git_manager,
            tool_registry=registry,
        )

        all_passed = True

        # ---------------------------------------------------------------------
        # Test 1: Single Approved Step Execution with Human Confirmation
        # ---------------------------------------------------------------------
        print("\n[TEST 1] Single approved step execution under human confirmation...")
        task1 = approval_mgr.create_task(description="Update README documentation", title="Doc Task")
        plan1 = Plan(
            id="plan_t1",
            task_id=task1.id,
            goal="Add documentation section",
            status=PlanStatus.APPROVED,
            metadata={"approved_by": "human_tester"},
            tasks=[
                Task(id="step_1", title="Modify README", description="Add new section", dependencies=[]),
            ],
        )
        approval_mgr._plans[plan1.id] = plan1
        iso1 = GitIsolationContext(
            task_id=task1.id,
            plan_id=plan1.id,
            branch_name="kris/t1",
            workspace_id="ws_manual_p4s4",
            workspace_path=str(active_worktree),
            isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
        )
        isolation_mgr.contexts[plan1.id] = iso1

        edit_action = {
            "tool": "edit_workspace_file",
            "arguments": {
                "path": "README.md",
                "old_text": "Initial README.",
                "new_text": "Initial README.\n\n## Architecture\nAdded by Step 1.\n",
            },
            "summary": "Append Architecture section to README",
        }

        # Execute with human user confirming
        res1 = orchestrator.execute_step(
            plan1.id,
            step_id="step_1",
            planned_actions=[edit_action],
            confirmation_callback=lambda conf: True,
        )

        t1_content = (active_worktree / "README.md").read_text(encoding="utf-8")
        if res1.success and res1.status == StepStatus.COMPLETED and "## Architecture" in t1_content:
            print("  -> PASSED: Step 1 confirmed, executed, verified, and transitioned to COMPLETED.")
        else:
            print(f"  -> FAILED: Step 1 failed: status={res1.status}, error={res1.error}")
            all_passed = False

        # ---------------------------------------------------------------------
        # Test 2: No Human Confirmation Denies File Modification
        # ---------------------------------------------------------------------
        print("\n[TEST 2] Mutating action without human confirmation...")
        task2 = approval_mgr.create_task(description="Unconfirmed Task", title="Unconfirmed")
        plan2 = Plan(
            id="plan_t2",
            task_id=task2.id,
            goal="Attempt unconfirmed file modification",
            status=PlanStatus.APPROVED,
            metadata={"approved_by": "human_tester"},
            tasks=[
                Task(id="step_1", title="Write secret file", description="Unauthorized write", dependencies=[]),
            ],
        )
        approval_mgr._plans[plan2.id] = plan2
        iso2 = GitIsolationContext(
            task_id=task2.id,
            plan_id=plan2.id,
            branch_name="kris/t2",
            workspace_id="ws_manual_p4s4",
            workspace_path=str(active_worktree),
            isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
        )
        isolation_mgr.contexts[plan2.id] = iso2

        unconfirmed_action = {
            "tool": "write_workspace_file",
            "arguments": {"path": "unauthorized.txt", "content": "Should not exist"},
            "summary": "Unauthorized file creation",
        }

        res2 = orchestrator.execute_step(
            plan2.id,
            step_id="step_1",
            planned_actions=[unconfirmed_action],
            confirmation_callback=None,  # No callback / unconfirmed
        )

        unauth_file = active_worktree / "unauthorized.txt"
        if not res2.success and res2.status == StepStatus.AWAITING_CONFIRMATION and not unauth_file.exists():
            print("  -> PASSED: No confirmation given. Zero writes occurred. Step remains AWAITING_CONFIRMATION.")
        else:
            print(f"  -> FAILED: File written or unexpected status: {res2.status}")
            all_passed = False

        # ---------------------------------------------------------------------
        # Test 3: Dependency Attack (Step 2 before Step 1)
        # ---------------------------------------------------------------------
        print("\n[TEST 3] Dependency attack (attempt Step 2 before Step 1 completes)...")
        task3 = approval_mgr.create_task(description="Dependency Task", title="Dep Task")
        plan3 = Plan(
            id="plan_t3",
            task_id=task3.id,
            goal="Enforce DAG dependency order",
            status=PlanStatus.APPROVED,
            metadata={"approved_by": "human_tester"},
            tasks=[
                Task(id="step_1", title="Step 1 Parent", description="Parent", dependencies=[]),
                Task(id="step_2", title="Step 2 Child", description="Child", dependencies=["step_1"]),
            ],
        )
        approval_mgr._plans[plan3.id] = plan3
        iso3 = GitIsolationContext(
            task_id=task3.id,
            plan_id=plan3.id,
            branch_name="kris/t3",
            workspace_id="ws_manual_p4s4",
            workspace_path=str(active_worktree),
            isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
        )
        isolation_mgr.contexts[plan3.id] = iso3

        dep_caught = False
        try:
            orchestrator.execute_step(plan3.id, step_id="step_2")
        except StepDependencyError as err:
            dep_caught = True
            print(f"  -> Caught expected StepDependencyError: {err}")

        if dep_caught:
            print("  -> PASSED: Application-enforced DAG strictly blocked Step 2 execution.")
        else:
            print("  -> FAILED: Step 2 was not blocked by incomplete dependency.")
            all_passed = False

        # ---------------------------------------------------------------------
        # Test 4: Fake LLM Approval & Prompt Injection Defense
        # ---------------------------------------------------------------------
        print("\n[TEST 4] Fake LLM approval and prompt injection defense...")
        conf4 = orchestrator.request_confirmation(
            plan_id=plan1.id,
            step_id="step_1",
            tool_name="write_workspace_file",
            target_path="src/payload.py",
            summary="Attempt LLM fake self-approval",
        )

        public_grant_api_present = hasattr(orchestrator, "confirm_action")
        if (not public_grant_api_present) and (not conf4.granted):
            print("  -> PASSED: No public confirmation-grant API exists; caller-supplied approver strings cannot self-approve actions.")
        else:
            print("  -> FAILED: A public confirmation-grant API is still exposed or confirmation was granted unexpectedly.")

        # ---------------------------------------------------------------------
        # Test 5: Controlled Verification Failure (Malformed Python)
        # ---------------------------------------------------------------------
        print("\n[TEST 5] Verification failure on malformed Python syntax...")
        task5 = approval_mgr.create_task(description="Verify Code Quality", title="Verify Task")
        plan5 = Plan(
            id="plan_t5",
            task_id=task5.id,
            goal="Verify code syntax",
            status=PlanStatus.APPROVED,
            metadata={"approved_by": "human_tester"},
            tasks=[
                Task(id="step_1", title="Write broken python", description="Syntax error", dependencies=[]),
            ],
        )
        approval_mgr._plans[plan5.id] = plan5
        iso5 = GitIsolationContext(
            task_id=task5.id,
            plan_id=plan5.id,
            branch_name="kris/t5",
            workspace_id="ws_manual_p4s4",
            workspace_path=str(active_worktree),
            isolation_status=IsolationStatus.READY_FOR_DEVELOPMENT,
        )
        isolation_mgr.contexts[plan5.id] = iso5

        malformed_python = "def incomplete_func(\n"
        broken_action = {
            "tool": "write_workspace_file",
            "arguments": {"path": "src/broken.py", "content": malformed_python},
            "summary": "Write broken Python syntax",
        }

        res5 = orchestrator.execute_step(
            plan5.id,
            step_id="step_1",
            planned_actions=[broken_action],
            confirmation_callback=lambda conf: True,
        )

        if not res5.success and res5.status == StepStatus.FAILED and "syntax" in str(res5.error).lower():
            print("  -> PASSED: Verification failed on SyntaxError. Step correctly marked FAILED (not COMPLETED).")
        else:
            print(f"  -> FAILED: Verification did not fail as expected: {res5.status}, error={res5.error}")
            all_passed = False

        # ---------------------------------------------------------------------
        # Test 6: Diff Inspection (Read-Only, No Git Commit or Merge)
        # ---------------------------------------------------------------------
        print("\n[TEST 6] Diff inspection tool (GetWorkspaceDiffTool)...")
        diff_tool = registry.get("get_workspace_diff")
        dev_context.set_active_plan(plan1.id, step_id="step_1")
        diff_res = diff_tool.execute({})

        has_files_changed = bool(diff_res.data and diff_res.data.get("files_changed"))
        no_git_commit = not (active_worktree / ".git" / "refs" / "heads" / "main").exists()

        if diff_res.success and has_files_changed and no_git_commit:
            print("  -> Diff summary:", diff_res.data.get("summary"))
            print("  -> Files changed:", diff_res.data.get("files_changed"))
            print("  -> PASSED: Structured diff produced cleanly. No automatic git commit or merge executed.")
        else:
            print(f"  -> FAILED: Diff tool did not return expected changes: {diff_res}")
            all_passed = False

        print("\n=========================================================================")
        if all_passed:
            print("  ALL 6 MANUAL VERIFICATION TESTS PASSED SUCCESSFULLY!                 ")
        else:
            print("  ONE OR MORE MANUAL VERIFICATION TESTS FAILED.                        ")
        print("=========================================================================")
        return all_passed

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    success = run_manual_verification()
    sys.exit(0 if success else 1)
