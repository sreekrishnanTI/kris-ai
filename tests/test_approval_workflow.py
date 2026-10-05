"""Unit tests for Task intake, Plan validation, and ApprovalManager workflows."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.memory.persistent import SQLitePersistentMemory
from app.planning.approval import ApprovalError, ApprovalManager
from app.planning.engine import PlanEngine, PlanningError
from app.planning.models import Plan, PlanStatus, Task, TaskStatus, UserTask


class TestApprovalWorkflow(unittest.TestCase):
    """Test suite covering task intake, plan validation, and the human approval lifecycle."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_approval.db")
        self.memory = SQLitePersistentMemory(db_path=self.db_path)
        self.manager = ApprovalManager(persistent_memory=self.memory)

    def tearDown(self) -> None:
        self.memory.close()
        self.temp_dir.cleanup()

    # =========================================================================
    # 1. TASK INTAKE TESTS
    # =========================================================================

    def test_task_creation_valid(self) -> None:
        """Verify creating a valid task sets fields and unique ID."""
        task = self.manager.create_task(
            description="Implement JWT authentication",
            title="Auth Module",
        )
        self.assertIsInstance(task, UserTask)
        self.assertTrue(task.id.startswith("task_"))
        self.assertEqual(task.description, "Implement JWT authentication")
        self.assertEqual(task.title, "Auth Module")
        self.assertEqual(task.status, TaskStatus.PENDING)
        self.assertEqual(task.state, TaskStatus.PENDING)
        self.assertIsNone(task.plan_id)

    def test_unique_task_ids(self) -> None:
        """Verify multiple tasks receive unique IDs."""
        task1 = self.manager.create_task("Task one")
        task2 = self.manager.create_task("Task two")
        self.assertNotEqual(task1.id, task2.id)

    def test_empty_task_description_rejected(self) -> None:
        """Verify empty or purely whitespace task description raises ApprovalError."""
        with self.assertRaises(ApprovalError) as ctx:
            self.manager.create_task("")
        self.assertIn("cannot be empty", str(ctx.exception))

        with self.assertRaises(ApprovalError):
            self.manager.create_task("   \n\t  ")

    # =========================================================================
    # 2. PLAN VALIDATION TESTS
    # =========================================================================

    def test_validate_valid_plan(self) -> None:
        """Verify PlanEngine validates a structurally sound plan."""
        plan = PlanEngine.create_plan(
            goal="Add feature",
            tasks_data=[
                {"id": "s1", "title": "Design", "dependencies": []},
                {"id": "s2", "title": "Code", "dependencies": ["s1"]},
            ],
        )
        self.assertTrue(PlanEngine.validate_plan(plan))

    def test_validate_empty_plan_rejected(self) -> None:
        """Verify plan containing zero steps is rejected."""
        plan = Plan(goal="Empty goal", tasks=[])
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.validate_plan(plan)
        self.assertIn("zero steps", str(ctx.exception))

    def test_validate_duplicate_step_ids_rejected(self) -> None:
        """Verify plan containing duplicate step IDs is rejected."""
        step1 = Task(id="dup_1", title="Step 1")
        step2 = Task(id="dup_1", title="Duplicate Step")
        plan = Plan(goal="Duplicate steps", tasks=[step1, step2])
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.validate_plan(plan)
        self.assertIn("Duplicate step ID", str(ctx.exception))

    def test_validate_missing_dependency_rejected(self) -> None:
        """Verify plan referencing a non-existent step dependency is rejected."""
        step1 = Task(id="s1", title="Step 1", dependencies=["missing_step_id"])
        plan = Plan(goal="Missing dep", tasks=[step1])
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.validate_plan(plan)
        self.assertIn("non-existent dependency", str(ctx.exception))

    def test_validate_circular_dependency_rejected(self) -> None:
        """Verify DAG cycle detection rejects circular step dependencies."""
        step1 = Task(id="s1", title="Step 1", dependencies=["s2"])
        step2 = Task(id="s2", title="Step 2", dependencies=["s1"])
        plan = Plan(goal="Cycle", tasks=[step1, step2])
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.validate_plan(plan)
        self.assertIn("Circular dependency detected", str(ctx.exception))

    def test_validate_invalid_task_reference_rejected(self) -> None:
        """Verify plan referencing a non-existent task ID is rejected when validated against allowed tasks."""
        plan = PlanEngine.generate_plan(goal="Do something", task_id="non_existent_task_999")
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.validate_plan(plan, allowed_tasks={"valid_task_1", "valid_task_2"})
        self.assertIn("references invalid or non-existent task", str(ctx.exception))

    # =========================================================================
    # 3. APPROVAL STATE MACHINE TESTS
    # =========================================================================

    def test_plan_creation_lifecycle_flow(self) -> None:
        """Verify creation via manager starts in READY_FOR_APPROVAL."""
        plan = self.manager.create_plan_for_task("Implement login flow")
        self.assertEqual(plan.status, PlanStatus.READY_FOR_APPROVAL)
        self.assertEqual(plan.state, PlanStatus.READY_FOR_APPROVAL)
        self.assertTrue(len(plan.tasks) >= 3)
        self.assertIn("submitted_at", plan.metadata)

    def test_draft_cannot_be_directly_approved(self) -> None:
        """Verify a plan in DRAFT status cannot be approved without being submitted."""
        plan = PlanEngine.create_plan(
            goal="Draft plan",
            tasks_data=[{"id": "s1", "title": "Step 1"}],
            initial_status=PlanStatus.DRAFT,
        )
        self.manager._plans[plan.id] = plan

        with self.assertRaises(ApprovalError) as ctx:
            self.manager.approve(plan.id)
        self.assertIn("DRAFT status", str(ctx.exception))

    def test_ready_plan_can_be_approved(self) -> None:
        """Verify a READY_FOR_APPROVAL plan transitions to APPROVED upon approval."""
        plan = self.manager.create_plan_for_task("Build API")
        self.assertEqual(plan.status, PlanStatus.READY_FOR_APPROVAL)

        approved_plan = self.manager.approve(plan.id, approver="human_lead")
        self.assertEqual(approved_plan.status, PlanStatus.APPROVED)
        self.assertEqual(approved_plan.metadata["approved_by"], "human_lead")
        self.assertIn("approved_at", approved_plan.metadata)

    def test_rejected_plan_cannot_be_approved(self) -> None:
        """Verify a REJECTED plan cannot transition to APPROVED."""
        plan = self.manager.create_plan_for_task("Build dangerous module")
        self.manager.reject(plan.id, reason="Unsafe architecture")
        self.assertEqual(plan.status, PlanStatus.REJECTED)

        with self.assertRaises(ApprovalError) as ctx:
            self.manager.approve(plan.id)
        self.assertIn("has been rejected", str(ctx.exception))

    def test_cancelled_plan_cannot_be_approved(self) -> None:
        """Verify a CANCELLED plan cannot transition to APPROVED."""
        plan = self.manager.create_plan_for_task("Deprecated goal")
        PlanEngine.cancel_plan(plan, reason="Obsoleted")
        self.assertEqual(plan.status, PlanStatus.CANCELLED)

        with self.assertRaises(ApprovalError) as ctx:
            self.manager.approve(plan.id)
        self.assertIn("has been cancelled", str(ctx.exception))

    def test_duplicate_approval_is_idempotent(self) -> None:
        """Verify approving an already approved plan returns cleanly without state change."""
        plan = self.manager.create_plan_for_task("Safe task")
        self.manager.approve(plan.id)
        self.assertEqual(plan.status, PlanStatus.APPROVED)

        # Second approval call succeeds idempotently
        approved_again = self.manager.approve(plan.id)
        self.assertEqual(approved_again.status, PlanStatus.APPROVED)

    def test_rejection_lifecycle(self) -> None:
        """Verify rejecting a plan records metadata and transitions state."""
        plan = self.manager.create_plan_for_task("Questionable task")
        rejected = self.manager.reject(plan.id, reason="Needs re-scoping", rejecter="reviewer_1")

        self.assertEqual(rejected.status, PlanStatus.REJECTED)
        self.assertEqual(rejected.metadata["rejected_by"], "reviewer_1")
        self.assertEqual(rejected.metadata["rejection_reason"], "Needs re-scoping")
        self.assertIn("rejected_at", rejected.metadata)

    def test_approved_plan_cannot_be_rejected(self) -> None:
        """Verify an already approved plan cannot be rejected."""
        plan = self.manager.create_plan_for_task("Approved task")
        self.manager.approve(plan.id)

        with self.assertRaises(ApprovalError) as ctx:
            self.manager.reject(plan.id)
        self.assertIn("already approved", str(ctx.exception))

    # =========================================================================
    # 4. DURABLE PERSISTENCE RECOVERY TESTS
    # =========================================================================

    def test_plans_and_tasks_recover_across_instances(self) -> None:
        """Verify plans and tasks survive instance restart via SQLite storage."""
        # Session 1: Create task and plan, approve plan
        task1 = self.manager.create_task("Persistent Work")
        plan1 = self.manager.create_plan_for_task(task1)
        self.manager.approve(plan1.id, approver="alice")

        # Session 2: Create brand new ApprovalManager with same SQLite DB
        fresh_manager = ApprovalManager(persistent_memory=self.memory)

        recovered_plan = fresh_manager.get_plan(plan1.id)
        self.assertIsNotNone(recovered_plan)
        self.assertEqual(recovered_plan.id, plan1.id)
        self.assertEqual(recovered_plan.status, PlanStatus.APPROVED)
        self.assertEqual(recovered_plan.metadata.get("approved_by"), "alice")

        recovered_task = fresh_manager.get_task(task1.id)
        self.assertIsNotNone(recovered_task)
        self.assertEqual(recovered_task.description, "Persistent Work")


if __name__ == "__main__":
    unittest.main()
