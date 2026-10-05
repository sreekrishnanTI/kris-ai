"""Command-Line Interface (CLI) presentation layer for KRIS AI.

Thin interactive interface coordinating user I/O with the Agent orchestrator.
Enforces strict separation of concerns: zero direct tool access, human approval
gates for autonomous plans, and graceful handling of termination interrupts.
"""

from __future__ import annotations

import os
import sys
from typing import Callable, Optional

from app.core.agent import Agent, AgentResponse
from app.git.exceptions import (
    BranchExistsError,
    GitIsolationError,
    PlanNotApprovedError,
    RepositoryDirtyError,
    RepositoryNotFoundError,
)
from app.planning.approval import ApprovalError
from app.planning.models import Plan, PlanStatus


def _detect_color_support() -> bool:
    """Detect whether stdout supports ANSI escape codes."""
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("TERM") == "dumb":
        return False
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


class CLI:
    """Interactive command-line interface for KRIS AI.
    
    Security & Architecture Rules:
    - Thin Presentation Layer: Communicates exclusively with Agent and human approval workflows.
    - Zero Tool Authority: Cannot execute, inspect, or authorize tools directly.
    - Zero Execution Vulnerabilities: Never passes input to eval, exec, or shell.
    - Explicit Approval Boundary: /approve only authorizes a plan; it never triggers execution.
    - Defensive Redaction: Never renders raw Python exception tracebacks or secrets.
    """

    BANNER: str = (
        "========================================\n"
        "              KRIS AI\n"
        "       Personal AI Assistant\n"
        "             v0.1.0\n"
        "========================================\n\n"
        "Type 'exit' or 'quit' to close."
    )

    EXIT_COMMANDS: frozenset[str] = frozenset({"exit", "quit"})

    def __init__(
        self,
        agent: Agent,
        input_fn: Optional[Callable[[str], str]] = None,
        output_fn: Optional[Callable[[str], None]] = None,
        use_color: Optional[bool] = None,
    ) -> None:
        """Initialize the CLI with dependency-injected I/O hooks.
        
        Args:
            agent: The core Agent orchestrator instance.
            input_fn: Input provider callable. Defaults to built-in input().
            output_fn: Output consumer callable. Defaults to built-in print().
            use_color: Optional boolean override for ANSI terminal colors.
        """
        self._agent: Agent = agent
        self._input_fn: Callable[[str], str] = input_fn if input_fn is not None else input
        self._output_fn: Callable[[str], None] = output_fn if output_fn is not None else print
        self._use_color: bool = use_color if use_color is not None else _detect_color_support()
        self._running: bool = False

    @property
    def agent(self) -> Agent:
        """Read-only access to the orchestrated Agent instance."""
        return self._agent

    def display_banner(self) -> None:
        """Render the application startup banner."""
        self._output_fn(self.BANNER)

    def render_response(self, response: AgentResponse) -> None:
        """Render the structured AgentResponse to the user output stream."""
        if response.success:
            header = "\033[1;36mKRIS:\033[0m" if self._use_color else "KRIS:"
            self._output_fn(f"\n{header}\n{response.content}\n")
        else:
            header = "\033[1;31mKRIS ERROR:\033[0m" if self._use_color else "KRIS ERROR:"
            error_msg = response.error or "Unknown processing failure."
            self._output_fn(f"\n{header}\n{error_msg}\n")

    @classmethod
    def format_plan_display(cls, plan: Plan) -> str:
        """Format a Plan instance for clean, human-readable terminal presentation."""
        divider = "=" * 40
        lines = [
            divider,
            "KRIS PLAN",
            divider,
            "",
            "Task:",
            plan.goal,
            "",
            "Plan ID:",
            plan.id,
            "",
            "Status:",
            plan.status.value.upper(),
            "",
            "Steps:",
        ]

        for idx, step in enumerate(plan.tasks, start=1):
            deps_str = ", ".join(step.dependencies) if step.dependencies else "none"
            lines.append(f"[{idx}] {step.title}")
            lines.append(f"    Dependencies: {deps_str}")
            if step.description and step.description != step.title:
                lines.append(f"    Details: {step.description}")

        if plan.status == PlanStatus.READY_FOR_APPROVAL:
            lines.extend([
                "",
                divider,
                "APPROVAL REQUIRED",
                divider,
                "",
                f"/approve {plan.id}",
                f"/reject {plan.id}",
            ])

        return "\n".join(lines)

    def handle_command(self, command_line: str) -> bool:
        """Parse and execute slash commands for planning and human authorization.
        
        Returns:
            bool: True if command was handled, False if input is standard conversation.
        """
        trimmed = command_line.strip()
        if not trimmed.startswith("/"):
            return False

        parts = trimmed.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/plan":
            if not arg:
                self._output_fn("\nUsage: /plan <task description>\nExample: /plan Add authentication to the project\n")
                return True

            try:
                plan = self._agent.create_plan_for_task(arg)
                rendered = self.format_plan_display(plan)
                self._output_fn(f"\n{rendered}\n")
            except Exception as exc:
                self._output_fn(f"\nFailed to create plan: {exc}\n")
            return True

        elif cmd == "/plans":
            plans = self._agent.list_plans()
            if not plans:
                self._output_fn("\nNo plans currently registered.\n")
                return True

            divider = "=" * 40
            lines = [
                divider,
                "ACTIVE PLANS",
                divider,
            ]
            for p in plans:
                lines.append(f"[{p.id}] {p.goal[:40]} | Status: {p.status.value.upper()} | Steps: {len(p.tasks)}")
            self._output_fn("\n" + "\n".join(lines) + "\n")
            return True

        elif cmd == "/approve":
            if not arg:
                self._output_fn("\nUsage: /approve <plan_id>\nExample: /approve plan_123\n")
                return True

            try:
                approved_plan = self._agent.approve_plan(arg, approver="human_user")
                self._output_fn(f"\nPlan {approved_plan.id} approved.\n\nNo execution has occurred yet.\n")
            except ApprovalError as exc:
                self._output_fn(f"\nApproval failed: {exc}\n")
            except Exception as exc:
                self._output_fn(f"\nUnexpected approval error: {exc}\n")
            return True

        elif cmd == "/reject":
            if not arg:
                self._output_fn("\nUsage: /reject <plan_id>\nExample: /reject plan_123\n")
                return True

            # Check if optional reason is provided: /reject plan_123 <reason>
            arg_parts = arg.split(maxsplit=1)
            plan_id = arg_parts[0]
            reason = arg_parts[1] if len(arg_parts) > 1 else "Rejected by human user."

            try:
                rejected_plan = self._agent.reject_plan(plan_id, reason=reason, rejecter="human_user")
                self._output_fn(f"\nPlan {rejected_plan.id} rejected.\nNo execution occurred.\n")
            except ApprovalError as exc:
                self._output_fn(f"\nRejection failed: {exc}\n")
            except Exception as exc:
                self._output_fn(f"\nUnexpected rejection error: {exc}\n")
            return True

        elif cmd == "/prepare":
            if not arg:
                self._output_fn("\nUsage: /prepare <plan_id>\nExample: /prepare plan_123\n")
                return True

            try:
                ctx = self._agent.prepare_isolation(arg)
                task_label = ctx.metadata.get("goal") or ctx.task_id
                lines = [
                    "Git isolation prepared.",
                    "",
                    f"Plan: {ctx.plan_id}",
                    f"Task: {task_label}",
                    f"Branch: {ctx.branch_name}",
                    f"Workspace: {ctx.workspace_path}",
                    f"Status: {ctx.isolation_status.value.upper()}",
                ]
                self._output_fn("\n" + "\n".join(lines) + "\n")
            except (PlanNotApprovedError, RepositoryDirtyError, RepositoryNotFoundError, BranchExistsError, GitIsolationError) as exc:
                self._output_fn(f"\nIsolation failed: {exc}\n")
            except Exception as exc:
                self._output_fn(f"\nUnexpected isolation error: {exc}\n")
            return True

        elif cmd == "/isolation":
            if not arg:
                self._output_fn("\nUsage: /isolation <plan_id>\nExample: /isolation plan_123\n")
                return True

            ctx = self._agent.get_isolation_context(arg)
            if not ctx:
                self._output_fn(f"\nNo isolation context found for plan '{arg}'.\n")
                return True

            divider = "=" * 40
            lines = [
                divider,
                "GIT ISOLATION DETAILS",
                divider,
                "",
                f"Plan ID: {ctx.plan_id}",
                f"Task ID: {ctx.task_id}",
                f"Branch: {ctx.branch_name}",
                f"Workspace ID: {ctx.workspace_id}",
                f"Workspace Path: {ctx.workspace_path}",
                f"Status: {ctx.isolation_status.value.upper()}",
                f"Created: {ctx.created_at}",
                divider,
            ]
            self._output_fn("\n" + "\n".join(lines) + "\n")
            return True

        else:
            self._output_fn(
                f"\nUnknown command: '{cmd}'. Available commands:\n"
                "  /plan <task description>  - Create and view a new development plan\n"
                "  /plans                    - List all active plans\n"
                "  /approve <plan_id>        - Authorize a ready plan (No execution occurs)\n"
                "  /reject <plan_id>         - Reject a proposed plan\n"
                "  /prepare <plan_id>        - Prepare Git isolation for an approved plan\n"
                "  /isolation <plan_id>      - View Git isolation details for a plan\n"
            )
            return True

    def run(self) -> None:
        """Start the interactive command-line session loop."""
        self.display_banner()
        self._running = True

        prompt = "\033[1;32mYou:\033[0m " if self._use_color else "You: "

        while self._running:
            try:
                raw_input = self._input_fn(f"\n{prompt}")
            except KeyboardInterrupt:
                self._output_fn("\nGoodbye.")
                self._running = False
                break
            except EOFError:
                self._output_fn("\nGoodbye.")
                self._running = False
                break

            cleaned_input = raw_input.strip()

            # Ignore empty or whitespace-only inputs without querying agent
            if not cleaned_input:
                continue

            # Intercept exit commands before agent invocation
            if cleaned_input.lower() in self.EXIT_COMMANDS:
                self._output_fn("Goodbye.")
                self._running = False
                break

            # Handle slash commands for planning and approval
            if cleaned_input.startswith("/"):
                self.handle_command(cleaned_input)
                continue

            # Dispatch standard conversational input to core Agent orchestrator
            try:
                response = self._agent.process(cleaned_input)
                self.render_response(response)
            except Exception:
                # Catch-all safety boundary ensuring no internal traceback ever leaks to CLI
                header = "\033[1;31mKRIS ERROR:\033[0m" if self._use_color else "KRIS ERROR:"
                self._output_fn(f"\n{header}\nAn unexpected internal error occurred. Execution preserved.\n")
