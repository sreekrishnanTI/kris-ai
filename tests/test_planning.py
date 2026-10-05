"""Unit and safety tests for the Task and Planning subsystem."""

from __future__ import annotations

import unittest

from app.planning.engine import PlanEngine, PlanningError
from app.planning.models import Plan, Task, TaskStatus


class TestPlanningEngine(unittest.TestCase):
    """Test suite covering plan creation, topological dependency resolution, cycle detection, and cancellation."""

    def test_create_valid_linear_plan(self) -> None:
        """Verify constructing a valid plan with sequential dependencies."""
        tasks_data = [
            {"id": "t1", "title": "Initialize repository", "dependencies": []},
            {"id": "t2", "title": "Create database schema", "dependencies": ["t1"]},
            {"id": "t3", "title": "Run test suite", "dependencies": ["t2"]},
        ]
        plan = PlanEngine.create_plan(goal="Setup core project", tasks_data=tasks_data)
        self.assertEqual(plan.goal, "Setup core project")
        self.assertEqual(len(plan.tasks), 3)
        self.assertEqual(plan.status, TaskStatus.PENDING)

    def test_empty_goal_rejected(self) -> None:
        """Verify empty or purely whitespace goal raises PlanningError."""
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.create_plan(goal="", tasks_data=[{"id": "t1", "title": "Task 1"}])
        self.assertIn("goal cannot be empty", str(ctx.exception))

    def test_empty_tasks_rejected(self) -> None:
        """Verify plan without tasks raises PlanningError."""
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.create_plan(goal="Some goal", tasks_data=[])
        self.assertIn("must contain at least one task", str(ctx.exception))

    def test_duplicate_task_ids_rejected(self) -> None:
        """Verify duplicate task ids raise PlanningError."""
        tasks_data = [
            {"id": "t1", "title": "Task 1"},
            {"id": "t1", "title": "Duplicate Task 1"},
        ]
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.create_plan(goal="Goal", tasks_data=tasks_data)
        self.assertIn("Duplicate task id", str(ctx.exception))

    def test_missing_dependency_rejected(self) -> None:
        """Verify referencing non-existent dependency ID raises PlanningError."""
        tasks_data = [
            {"id": "t1", "title": "Task 1", "dependencies": ["non_existent_t99"]},
        ]
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.create_plan(goal="Goal", tasks_data=tasks_data)
        self.assertIn("depends on non-existent task", str(ctx.exception))

    def test_self_dependency_rejected(self) -> None:
        """Verify self-referencing dependency raises PlanningError."""
        tasks_data = [
            {"id": "t1", "title": "Task 1", "dependencies": ["t1"]},
        ]
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.create_plan(goal="Goal", tasks_data=tasks_data)
        self.assertIn("depends on itself", str(ctx.exception))

    def test_circular_dependency_detected_and_rejected(self) -> None:
        """Security: Verify circular dependencies (deadlocks) are detected and rejected."""
        # Cycle: t1 -> t2 -> t3 -> t1
        tasks_data = [
            {"id": "t1", "title": "Task 1", "dependencies": ["t3"]},
            {"id": "t2", "title": "Task 2", "dependencies": ["t1"]},
            {"id": "t3", "title": "Task 3", "dependencies": ["t2"]},
        ]
        with self.assertRaises(PlanningError) as ctx:
            PlanEngine.create_plan(goal="Cyclic Goal", tasks_data=tasks_data)
        self.assertIn("Circular dependency detected", str(ctx.exception))

    def test_get_next_runnable_task_resolution(self) -> None:
        """Verify next runnable task adheres strictly to dependency completion."""
        tasks_data = [
            {"id": "t1", "title": "Step 1", "dependencies": []},
            {"id": "t2", "title": "Step 2", "dependencies": ["t1"]},
        ]
        plan = PlanEngine.create_plan(goal="Sequential plan", tasks_data=tasks_data)

        # Initially, t1 is runnable (0 dependencies), t2 is not
        next_task = plan.get_next_runnable_task()
        self.assertIsNotNone(next_task)
        self.assertEqual(next_task.id, "t1")

        # Mark t1 running
        plan.update_task_status("t1", TaskStatus.RUNNING)
        self.assertIsNone(plan.get_next_runnable_task())

        # Complete t1
        plan.update_task_status("t1", TaskStatus.COMPLETED, result="Done Step 1")
        self.assertEqual(plan.status, TaskStatus.RUNNING)

        # Now t2 becomes runnable
        next_task = plan.get_next_runnable_task()
        self.assertIsNotNone(next_task)
        self.assertEqual(next_task.id, "t2")

        # Complete t2
        plan.update_task_status("t2", TaskStatus.COMPLETED, result="Done Step 2")
        self.assertTrue(plan.is_complete)
        self.assertEqual(plan.status, TaskStatus.COMPLETED)

    def test_failed_dependency_blocks_subsequent_tasks(self) -> None:
        """Verify failure in a parent task marks downstream dependents as BLOCKED."""
        tasks_data = [
            {"id": "t1", "title": "Compile code", "dependencies": []},
            {"id": "t2", "title": "Run tests", "dependencies": ["t1"]},
        ]
        plan = PlanEngine.create_plan(goal="Build plan", tasks_data=tasks_data)
        plan.update_task_status("t1", TaskStatus.FAILED, error="Compilation error")

        # Checking runnable task should notice t1 failed and mark t2 BLOCKED
        self.assertIsNone(plan.get_next_runnable_task())
        t2 = plan.get_task("t2")
        self.assertEqual(t2.status, TaskStatus.BLOCKED)
        self.assertEqual(plan.status, TaskStatus.FAILED)
        self.assertTrue(plan.is_failed)

    def test_cancel_plan(self) -> None:
        """Verify cancelling a plan marks pending/running tasks as CANCELLED."""
        tasks_data = [
            {"id": "t1", "title": "Task 1", "dependencies": []},
            {"id": "t2", "title": "Task 2", "dependencies": ["t1"]},
        ]
        plan = PlanEngine.create_plan(goal="Plan to cancel", tasks_data=tasks_data)
        PlanEngine.cancel_plan(plan, reason="User interrupted")

        self.assertEqual(plan.status, TaskStatus.CANCELLED)
        for t in plan.tasks:
            self.assertEqual(t.status, TaskStatus.CANCELLED)
            self.assertIn("User interrupted", str(t.error))


if __name__ == "__main__":
    unittest.main()
