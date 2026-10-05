"""Planning Engine for KRIS AI.

Provides safe validation, lifecycle management, and dependency analysis for plans.
Crucially, the Planning Engine does NOT execute tasks or interact directly with the OS;
planning, authorization, and execution are strictly segregated.
"""

from __future__ import annotations

from typing import Any, Optional

from app.planning.models import Plan, PlanStatus, Task, TaskStatus


class PlanningError(Exception):
    """Raised when plan structure, dependencies, or validation fails."""
    pass


class PlanEngine:
    """Validator and state coordinator for task plans.
    
    Security & Architecture Guarantees:
    - Pure State Coordinator: Never executes shell commands, code, or OS operations.
    - Cycle Detection: Enforces Directed Acyclic Graph (DAG) constraints to prevent infinite loops.
    - Strict Validation: Enforces unique task identifiers, non-empty goals, and valid dependency references.
    """

    @classmethod
    def create_plan(
        cls,
        goal: str,
        tasks_data: list[dict[str, Any] | Task],
        task_id: Optional[str] = None,
        initial_status: Optional[PlanStatus] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> Plan:
        """Validate and construct a new structured Plan.
        
        Args:
            goal: The high-level objective of the plan.
            tasks_data: List of task definitions or Task instances.
            task_id: Optional parent UserTask identifier.
            initial_status: Initial plan status (defaults to PENDING for backward compatibility).
            metadata: Optional dictionary of plan metadata.
            
        Returns:
            Plan: Validated Plan instance.
            
        Raises:
            PlanningError: On empty goals, missing tasks, duplicate IDs, missing dependencies, or cycles.
        """
        if not goal or not isinstance(goal, str) or not goal.strip():
            raise PlanningError("Plan goal cannot be empty or purely whitespace.")

        if not tasks_data or not isinstance(tasks_data, list):
            raise PlanningError("Plan must contain at least one task.")

        # Convert dict items to Task instances
        tasks: list[Task] = []
        task_ids: set[str] = set()

        for idx, item in enumerate(tasks_data):
            if isinstance(item, Task):
                task = item
            elif isinstance(item, dict):
                tid = item.get("id") or item.get("step_id")
                title = item.get("title")
                if not tid or not str(tid).strip():
                    raise PlanningError(f"Task at index {idx} is missing an 'id'.")
                if not title or not str(title).strip():
                    raise PlanningError(f"Task at index {idx} is missing a 'title'.")

                task = Task(
                    id=str(tid).strip(),
                    title=str(title).strip(),
                    description=str(item.get("description", "")).strip(),
                    dependencies=[str(d).strip() for d in item.get("dependencies", [])],
                    workspace_id=str(item.get("workspace_id")).strip() if item.get("workspace_id") else None,
                    plan_id=str(item.get("plan_id")).strip() if item.get("plan_id") else None,
                    metadata=dict(item.get("metadata", {})),
                )
            else:
                raise PlanningError(f"Task item at index {idx} must be a dictionary or Task instance.")

            if task.id in task_ids:
                raise PlanningError(f"Duplicate task id '{task.id}' detected in plan.")

            task_ids.add(task.id)
            tasks.append(task)

        # Validate dependency references
        for task in tasks:
            for dep_id in task.dependencies:
                if dep_id not in task_ids:
                    raise PlanningError(
                        f"Task '{task.id}' depends on non-existent task '{dep_id}'."
                    )
                if dep_id == task.id:
                    raise PlanningError(
                        f"Self-referencing dependency detected: Task '{task.id}' depends on itself."
                    )

        # Detect circular dependencies (DAG cycle detection)
        cls._detect_cycles(tasks)

        plan = Plan(
            goal=goal.strip(),
            tasks=tasks,
            task_id=task_id.strip() if task_id else None,
            status=initial_status if initial_status is not None else PlanStatus.PENDING,
            metadata=metadata or {},
        )

        # Propagate plan_id to all tasks
        for t in plan.tasks:
            t.plan_id = plan.id

        return plan

    @classmethod
    def validate_plan(
        cls,
        plan: Plan,
        allowed_tasks: Optional[set[str]] = None,
    ) -> bool:
        """Thoroughly validate a Plan instance against structure, integrity, and DAG rules.
        
        Args:
            plan: The Plan instance to validate.
            allowed_tasks: Optional set of valid UserTask IDs to verify plan.task_id reference.
            
        Returns:
            bool: True if valid.
            
        Raises:
            PlanningError: On invalid structure, missing steps, duplicate IDs, missing deps, or cycles.
        """
        if not isinstance(plan, Plan):
            raise PlanningError(f"Expected Plan instance, got {type(plan).__name__}.")

        if not plan.goal or not isinstance(plan.goal, str) or not plan.goal.strip():
            raise PlanningError("Plan goal cannot be empty or purely whitespace.")

        if not plan.tasks:
            raise PlanningError("Plan contains zero steps. An executable plan must contain at least one step.")

        step_ids: set[str] = set()
        for idx, step in enumerate(plan.tasks):
            if not isinstance(step, Task):
                raise PlanningError(f"Step at index {idx} must be a Task instance, got {type(step).__name__}.")

            if not step.id or not str(step.id).strip():
                raise PlanningError(f"Step at index {idx} has an empty or invalid identifier.")

            if step.id in step_ids:
                raise PlanningError(f"Duplicate step ID '{step.id}' detected in plan.")

            step_ids.add(step.id)

        # Validate dependency existence and self-dependency
        for step in plan.tasks:
            for dep_id in step.dependencies:
                if dep_id not in step_ids:
                    raise PlanningError(
                        f"Step '{step.id}' references non-existent dependency '{dep_id}'."
                    )
                if dep_id == step.id:
                    raise PlanningError(
                        f"Self-referencing dependency detected: Step '{step.id}' depends on itself."
                    )

        # DAG cycle detection
        cls._detect_cycles(plan.tasks)

        # Task ID reference validation
        if plan.task_id is not None and allowed_tasks is not None:
            if plan.task_id not in allowed_tasks:
                raise PlanningError(
                    f"Plan references invalid or non-existent task '{plan.task_id}'."
                )

        return True

    @classmethod
    def generate_plan(
        cls,
        goal: str,
        task_id: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> Plan:
        """Generate a standard, dependency-ordered engineering plan for a given goal.
        
        Creates a sequential DAG covering inspection, requirements, design,
        implementation, testing, and verification.
        
        Args:
            goal: The task objective or work description.
            task_id: Optional linked UserTask identifier.
            metadata: Optional plan metadata.
            
        Returns:
            Plan: Newly constructed Plan in DRAFT state.
        """
        clean_goal = (goal or "").strip()
        if not clean_goal:
            raise PlanningError("Cannot generate a plan for an empty or missing goal.")

        steps_data = [
            {
                "id": "step_1",
                "title": "Inspect architecture and dependencies",
                "description": f"Analyze existing codebase structure and dependency boundaries for: {clean_goal}",
                "dependencies": [],
            },
            {
                "id": "step_2",
                "title": "Identify requirements and constraints",
                "description": f"Define functional requirements and security constraints for: {clean_goal}",
                "dependencies": ["step_1"],
            },
            {
                "id": "step_3",
                "title": "Design components and interfaces",
                "description": f"Specify component signatures, models, and interfaces for: {clean_goal}",
                "dependencies": ["step_2"],
            },
            {
                "id": "step_4",
                "title": "Implement core functionality",
                "description": f"Draft the implementation in an isolated workspace for: {clean_goal}",
                "dependencies": ["step_3"],
            },
            {
                "id": "step_5",
                "title": "Add test coverage and regression tests",
                "description": f"Create automated unit and security test suites for: {clean_goal}",
                "dependencies": ["step_4"],
            },
            {
                "id": "step_6",
                "title": "Run verification and integrity checks",
                "description": f"Execute AST syntax validation and file integrity checks for: {clean_goal}",
                "dependencies": ["step_5"],
            },
        ]

        return cls.create_plan(
            goal=clean_goal,
            tasks_data=steps_data,
            task_id=task_id,
            initial_status=PlanStatus.DRAFT,
            metadata=metadata,
        )

    @classmethod
    def _detect_cycles(cls, tasks: list[Task]) -> None:
        """Detect cycles in the dependency graph using Depth-First Search (DFS)."""
        adj_list: dict[str, list[str]] = {t.id: list(t.dependencies) for t in tasks}
        visited: dict[str, int] = {t.id: 0 for t in tasks}  # 0=unvisited, 1=visiting, 2=visited

        def dfs(node: str, path: list[str]) -> None:
            visited[node] = 1  # Gray (currently exploring this branch)
            path.append(node)

            for dep in adj_list.get(node, []):
                if visited[dep] == 1:
                    cycle = path[path.index(dep):] + [dep]
                    raise PlanningError(
                        f"Circular dependency detected in plan: {' -> '.join(cycle)}"
                    )
                if visited[dep] == 0:
                    dfs(dep, path)

            path.pop()
            visited[node] = 2  # Black (branch completely explored)

        for task in tasks:
            if visited[task.id] == 0:
                dfs(task.id, [])

    @classmethod
    def cancel_plan(cls, plan: Plan, reason: str = "") -> Plan:
        """Safely cancel an active plan and all non-completed tasks."""
        for task in plan.tasks:
            if task.status in {TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.BLOCKED, TaskStatus.DRAFT, TaskStatus.READY_FOR_APPROVAL}:
                task.status = TaskStatus.CANCELLED
                task.error = reason or "Plan cancelled by user or coordinator."

        plan.status = PlanStatus.CANCELLED
        return plan
