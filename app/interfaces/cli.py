"""Command-Line Interface (CLI) presentation layer for KRIS AI.

Thin interactive interface coordinating user I/O with the Agent orchestrator.
Enforces strict separation of concerns: zero direct tool access, human approval
gates for autonomous plans, and graceful handling of termination interrupts.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any, Callable, Optional

from app.core.agent import Agent, AgentResponse
from app.core.logging import get_logger
from app.git.exceptions import (
    BranchExistsError,
    GitIsolationError,
    PlanNotApprovedError,
    RepositoryDirtyError,
    RepositoryNotFoundError,
)
from app.memory.base import scrub_secrets
from app.planning.approval import ApprovalError
from app.planning.models import Plan, PlanStatus



def _detect_color_support() -> bool:
    """Detect whether stdout supports ANSI escape codes."""
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("TERM") == "dumb":
        return False
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


logger = get_logger("cli")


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
        personal_store: Optional[Any] = None,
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
        self._personal = personal_store

    def notify_reminder(self, reminder: Any) -> None:
        """Deliver a due reminder in the terminal and as a desktop popup (which offers a snooze)."""
        from app.personal import format_due, show_reminder_popup

        header = "\033[1;33mREMINDER:\033[0m" if self._use_color else "REMINDER:"
        self._output_fn(f"\n{header} [{reminder.id}] {reminder.text}  (due {format_due(reminder.due_at)})"
                        f"  - /snooze {reminder.id} to be reminded again in 10 minutes\n")
        show_reminder_popup(self._personal, reminder)

    def notify_briefing(self) -> None:
        """Show the daily briefing in the terminal and as a desktop popup."""
        from app.personal import build_briefing, show_desktop_popup

        text = build_briefing(self._personal, digest_service=getattr(self._agent, "digest", None))
        self._output_fn("\n" + text + "\n")
        show_desktop_popup("KRIS - your day", text)

    def _handle_personal_command(self, cmd: str, arg: str) -> bool:
        """Direct, model-free commands for notes, to-dos and reminders."""
        from app.personal import TimeParseError, describe_repeat, format_due, parse_repeat, parse_when

        store = self._personal
        out = self._output_fn
        if store is None:
            out("\nNotes, to-dos and reminders are not available in this session.\n")
            return True

        def fmt_todos(todos: list[Any]) -> list[str]:
            return [
                f"  [{t.id}] {t.text}" + (f"  (due {format_due(t.due_at)})" if t.due_at else "")
                for t in todos
            ] or ["  (none)"]

        def fmt_reminders(reminders: list[Any]) -> list[str]:
            return [
                f"  [{r.id}] {format_due(r.due_at)} - {r.text}"
                + (f"  ({describe_repeat(r.repeat, r.due_at)})" if r.repeat else "")
                for r in reminders
            ] or ["  (none)"]

        try:
            if cmd == "/note":
                if not arg:
                    out("\nUsage: /note <text>\n")
                else:
                    note = store.add_note(arg)
                    out(f"\nSaved note [{note.id}].\n")
            elif cmd in {"/delnote", "/deltodo"}:
                if not arg.isdigit():
                    out(f"\nUsage: {cmd} <id>\n")
                else:
                    delete = store.delete_note if cmd == "/delnote" else store.delete_todo
                    label = "note" if cmd == "/delnote" else "to-do"
                    out(f"\nDeleted {label} [{arg}].\n" if delete(int(arg)) else f"\nNo {label} with id {arg}.\n")
            elif cmd == "/notes":
                notes = store.search_notes(arg)
                lines = [f"  [{n.id}] {n.text}" for n in notes] or ["  (none)"]
                out("\nNOTES" + (f" matching '{arg}'" if arg else "") + ":\n" + "\n".join(lines) + "\n")
            elif cmd == "/todo":
                if not arg:
                    out("\nUsage: /todo <text> [@ <when>]   e.g. /todo Pay rent @ friday 10am\n")
                else:
                    text, _, when = arg.partition("@")
                    due = parse_when(when) if when.strip() else None
                    todo = store.add_todo(text, due)
                    out(f"\nAdded to-do [{todo.id}]" + (f" due {format_due(todo.due_at)}" if due else "") + ".\n")
            elif cmd == "/todos":
                out("\nTO-DO:\n" + "\n".join(fmt_todos(store.list_todos())) + "\n")
            elif cmd == "/done":
                if not arg.isdigit():
                    out("\nUsage: /done <todo id>\n")
                else:
                    todo = store.complete_todo(int(arg))
                    out(f"\nDone: {todo.text}\n" if todo else f"\nNo to-do with id {arg}.\n")
            elif cmd == "/remind":
                text, sep, when = arg.partition("@")
                if not sep or not text.strip() or not when.strip():
                    out("\nUsage: /remind <text> @ <when>   e.g. /remind Call mom @ in 30 minutes"
                        "\n       /remind Take medicine @ every day 8am\n")
                else:
                    repeat = parse_repeat(when)
                    if repeat:
                        reminder = store.add_reminder(text, repeat[1], repeat=repeat[0])
                        out(f"\nReminder [{reminder.id}] set {describe_repeat(reminder.repeat, reminder.due_at)}"
                            f", first {format_due(reminder.due_at)}.\n")
                    else:
                        reminder = store.add_reminder(text, parse_when(when))
                        out(f"\nReminder [{reminder.id}] set for {format_due(reminder.due_at)}.\n")
            elif cmd == "/snooze":
                rid, _, minutes = arg.partition(" ")
                if not rid.isdigit() or (minutes.strip() and not minutes.strip().isdigit()):
                    out("\nUsage: /snooze <reminder id> [minutes]   (default 10 minutes)\n")
                else:
                    snoozed = store.snooze_reminder(int(rid), int(minutes.strip() or 10))
                    out(f"\nI'll remind you again {format_due(snoozed.due_at)}.\n" if snoozed
                        else f"\nNo reminder with id {rid} (or minutes not between 1 and 1440).\n")
            elif cmd == "/reminders":
                out("\nUPCOMING REMINDERS:\n" + "\n".join(fmt_reminders(store.list_reminders())) + "\n")
            elif cmd == "/cancel":
                if not arg.isdigit():
                    out("\nUsage: /cancel <reminder id>\n")
                else:
                    ok = store.cancel_reminder(int(arg))
                    out(f"\nCancelled reminder [{arg}].\n" if ok else f"\nNo pending reminder with id {arg}.\n")
            elif cmd in {"/allow", "/disallow", "/folders", "/docs"}:
                from app.personal import DocumentLibrary, normalize_folder
                from app.personal.documents import describe_folders, short_path

                library = DocumentLibrary(store)
                if cmd == "/allow":
                    folder = normalize_folder(arg)
                    store.add_folder(str(folder))
                    count = sum(1 for _ in library.iter_documents())
                    out(f"\nKris may now read documents in {folder} (read-only). Documents found: {count}.\n")
                elif cmd == "/disallow":
                    if not arg:
                        out("\nUsage: /disallow <folder>\n" + describe_folders(library) + "\n")
                    else:
                        target = arg.strip('" ')
                        removed = store.remove_folder(target) or store.remove_folder(str(os.path.realpath(target)))
                        out("\nRemoved.\n" if removed else "\nThat folder was not on the list.\n")
                elif cmd == "/folders":
                    out("\n" + describe_folders(library) + "\n")
                else:
                    roots = library.allowed_roots()
                    if not roots:
                        out("\n" + describe_folders(library) + "\n")
                    else:
                        docs = library.list_documents(arg, limit=60)
                        lines = [f"  {short_path(d.path, roots)}  ({d.size_kb} KB)" for d in docs] or ["  (none)"]
                        out("\nDOCUMENTS" + (f" matching '{arg}'" if arg else "") + ":\n" + "\n".join(lines) + "\n")
            elif cmd == "/backup":
                from app.core.config import resolve_data_dir
                from app.personal.backup import BackupError, create_backup

                uploads = getattr(self._agent, "uploads_dir", None)
                base_dir = getattr(self._agent, "data_dir", None) or (
                    Path(uploads).parent if uploads else resolve_data_dir()
                )
                default_dir = Path(base_dir) / "backups"
                try:
                    path = create_backup(Path(arg.strip('" ')) if arg else default_dir, store,
                                         getattr(self._agent, "persistent_memory", None), uploads)
                except (BackupError, OSError) as exc:
                    out(f"\nBackup failed: {exc}\n")
                else:
                    out(f"\nBackup saved: {path}  ({max(1, path.stat().st_size // 1024)} KB)\n"
                        "It contains your chats, notes, reminders and uploads, unencrypted - keep it somewhere private.\n")
            elif cmd == "/forget":
                if arg.lower() != "confirm":
                    out("\nThis permanently deletes ALL saved conversations (notes, to-dos and reminders are kept)."
                        "\nType /forget confirm to do it.\n")
                else:
                    from app.memory.conversations import forget_conversations

                    removed = forget_conversations(getattr(self._agent, "persistent_memory", None), self._agent.memory)
                    out(f"\nDeleted {removed} saved conversation turns. Kris starts fresh.\n")
            elif cmd == "/today":
                from app.personal import build_briefing

                briefing = build_briefing(store, digest_service=getattr(self._agent, "digest", None))
                out("\n" + briefing + "\n\nOpen to-dos:\n" + "\n".join(fmt_todos(store.list_todos())) + "\n")
            elif cmd == "/pc":
                if sys.platform != "win32":
                    out("\n/pc works on Windows only.\n")
                else:
                    from app.personal.pc import format_status, pc_status

                    out("\n" + format_status(pc_status()) + "\n")
            else:
                return False
        except (TimeParseError, ValueError) as exc:
            out(f"\n{exc}\n")
        return True

    def _handle_research_command(self, cmd: str, arg: str) -> bool:
        """/sources [id] and /research_history: show what Research Mode looked at (no model, no network)."""
        import sqlite3

        out = self._output_fn
        store = getattr(getattr(self._agent, "research_ledger", None), "store", None)
        if store is None:
            out("\nResearch Mode is off, so there are no saved sources. To turn it on, add "
                "KRIS_RESEARCH_ENABLED=true to the .env file and restart Kris.\n")
            return True

        def when(iso: Optional[str]) -> str:
            return (iso or "").replace("T", " ")[:16]

        try:
            if cmd == "/sources":
                if arg:
                    if not arg.lstrip("#").isdigit():
                        out("\nUsage: /sources [research id]  (see /research_history for the ids)\n")
                        return True
                    session = store.get_session(int(arg.lstrip("#")))
                    if session is None:
                        out(f"\nNo research session #{arg.lstrip('#')}. See /research_history.\n")
                        return True
                else:
                    session = store.last_session()
                    if session is None:
                        out("\nNo research answers yet. Ask Kris something that needs a search first.\n")
                        return True
                from app.research.citations import format_source_line

                lines = [f"Sources for research #{session.id} ({when(session.started_at)}, {session.status}):",
                         f"  Question: {session.question[:200]}"]
                lines += ["  " + format_source_line(src).replace("\n", "\n  ")
                          for src in store.sources(session.id)] or ["  (none)"]
                out("\n" + "\n".join(lines) + "\n")
            else:
                sessions = store.recent_sessions(15)
                if not sessions:
                    out("\nNo research sessions yet.\n")
                    return True
                lines = ["Recent research (newest first). Use /sources <id> to see the sources:"]
                for session in sessions:
                    question = session.question if len(session.question) <= 70 else session.question[:69] + "..."
                    lines.append(f"  #{session.id}  {when(session.started_at)}  {session.status:<7} "
                                 f"{session.source_count:>2} sources  {question}")
                out("\n" + "\n".join(lines) + "\n")
        except sqlite3.Error as exc:
            out(f"\nCould not read the research database: {exc}\n")
        return True

    def _handle_cloud_command(self, cmd: str, arg: str) -> bool:
        """/deep <question> and /cloud: explicit confirmation-gated cloud queries and status."""
        from app.cloud import CLOUD_ENABLE_INSTRUCTIONS, CloudConfig, CloudLog, default_cloud_log_path, record_cloud_turn
        from app.providers.base import InvalidRequestError

        out = self._output_fn
        cloud = getattr(self._agent, "cloud", None)

        if cmd == "/cloud":
            if cloud is not None:
                fallbacks = getattr(cloud.config, "fallback_models", ()) or ()
                fb_display = ", ".join(fallbacks) if fallbacks else "(none)"
                lines = [
                    "CLOUD BRAIN STATUS:",
                    "  Status:   enabled",
                    f"  Label:    {cloud.config.name}",
                    f"  Model:    {cloud.config.model}",
                    f"  Fallback: {fb_display}",
                    f"  Base URL: {cloud.config.base_url}",
                    f"  Timeout:  {cloud.config.timeout:g}s",
                    f"  History:  up to {cloud.config.history_messages} recent chat messages",
                ]
                entries = cloud.log.recent(10)
            else:
                _, env_reason, summary = CloudConfig.inspect_env()
                reason = getattr(self._agent, "cloud_reason", None) or env_reason
                fallbacks = summary.get("fallback_models") or []
                fb_display = ", ".join(fallbacks) if fallbacks else "(none)"
                lines = [
                    "CLOUD BRAIN STATUS:",
                    f"  Status:   {reason}",
                    f"  Label:    {summary['label']}",
                    f"  Model:    {summary['model']}",
                    f"  Fallback: {fb_display}",
                    f"  Base URL: {summary['base_url']}",
                ]
                entries = CloudLog(default_cloud_log_path(getattr(self._agent, "data_dir", None))).recent(10)

            lines.append("\nRecent cloud sends (last 10):")
            if not entries:
                lines.append("  (none)")
            else:
                for e in entries:
                    status = "ok" if e.get("ok") else f"error: {e.get('error', 'failed')}"
                    lines.append(
                        f"  {e.get('time', '')}  {e.get('label', '')}/{e.get('model', '')}  "
                        f"{e.get('purpose', 'deep')}  {e.get('chars', 0)} chars  "
                        f"hist={e.get('history', 0)}  {status}"
                    )
            out("\n" + "\n".join(lines) + "\n")
            return True

        # /deep <question>
        if cloud is None:
            reason = getattr(self._agent, "cloud_reason", None)
            msg = CLOUD_ENABLE_INSTRUCTIONS
            if reason and "KRIS_CLOUD_ENABLED=false" not in reason:
                msg = f"Cloud brain is off ({reason}).\n\n{CLOUD_ENABLE_INSTRUCTIONS}"
            out(f"\n{msg}\n")
            return True

        if not arg:
            out("\nUsage: /deep <question>   e.g. /deep compare two SQLite indexing strategies\n")
            return True

        try:
            from app.profile import load_profile

            prof = load_profile(self._personal or getattr(self._agent, "personal_store", None))
            req_id, _msgs, preview = cloud.prepare_deep(arg, self._agent.memory.get_messages(), profile=prof)
        except InvalidRequestError as exc:
            out(f"\n{exc}\n")
            return True

        out("\n" + preview.format_text())
        try:
            reply_choice = self._input_fn("Send to cloud? [y/N]: ")
        except (EOFError, KeyboardInterrupt):
            reply_choice = "n"

        if reply_choice.strip().lower() not in {"y", "yes"}:
            cloud.pending.cancel(req_id)
            out("\nCancelled.\n")
            return True

        ok, content, used_preview, orig_q = cloud.execute_pending(req_id)
        if ok and used_preview is not None:
            prefixed = record_cloud_turn(
                self._agent, orig_q, content, used_preview.label, used_preview.model
            )
            out(f"\n{prefixed}\n")
        else:
            out(f"\nCloud error: {content}\n")
        return True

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
            # With two models configured, show which one answered
            routed = getattr(getattr(self._agent, "provider", None), "last_model", None)
            label = f"KRIS [{routed}]:" if isinstance(routed, str) else "KRIS:"
            header = f"\033[1;36m{label}\033[0m" if self._use_color else label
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

    @classmethod
    def format_status_display(cls, status: dict[str, Any]) -> str:
        """Format system diagnostics dictionary for clean terminal presentation."""
        divider = "=" * 40
        lines = [
            divider,
            "KRIS AI - SYSTEM STATUS",
            divider,
            "",
            "AI PROVIDER & MODEL:",
            f"  Provider:              {status.get('provider', 'unknown')}",
            f"  Model:                 {status.get('model', 'unknown')}",
            f"  Effective Timeout:     {status.get('timeout_display', 'unknown')}",
            f"  Configuration Status:  {status.get('configuration_status', 'unknown')}",
            f"  Reachability Status:   {status.get('reachability_status', 'unknown')}",
            "",
            "MEMORY SUBSYSTEMS:",
            f"  Short-Term Memory:     {status.get('short_term_memory', 'unknown')}",
            f"  Persistent Memory:     {status.get('persistent_memory', 'unknown')}",
            "",
            "DEVELOPMENT & GIT ISOLATION:",
        ]
        dev_status = status.get("development", {})
        if dev_status and dev_status.get("active_plan_id"):
            lines.append(f"  Active Plan:           {dev_status['active_plan_id']} ({dev_status.get('plan_status', 'UNKNOWN')})")
            if dev_status.get("branch"):
                lines.append(f"  Isolation Branch:      {dev_status['branch']}")
            if dev_status.get("workspace"):
                lines.append(f"  Isolation Workspace:   {dev_status['workspace']}")
        else:
            lines.append("  Active Plan:           none (no active plan)")

        lines.extend(["", divider])
        return "\n".join(lines)

    @classmethod
    def format_workspaces_display(cls, items: list[dict[str, Any]]) -> str:
        """Format disposable workspace inventory into a structured table."""
        divider = "=" * 80
        thin_divider = "-" * 80
        lines = [
            divider,
            "DISPOSABLE WORKSPACES INVENTORY",
            divider,
        ]

        if not items:
            lines.append("No disposable workspaces found.")
            lines.append(divider)
            return "\n".join(lines)

        lines.append(
            f"{'Workspace ID':<36} {'Plan ID':<18} {'Status':<10} {'Active':<8} {'Files':<6} {'Size':<10} {'Eligibility'}"
        )
        lines.append(thin_divider)

        eligible_count = 0
        protected_count = 0
        unknown_count = 0

        for item in items:
            ws_id = item.get("workspace_id", "")
            plan = item.get("plan_id") or "none"
            status = str(item.get("lifecycle_state", "unknown")).upper()
            active = "[YES]" if item.get("is_active") else "no"
            files = str(item.get("file_count") if item.get("file_count") is not None else "-")
            size = str(item.get("size_display", "unknown"))
            eligibility = str(item.get("eligibility", "unknown"))

            if eligibility == "eligible":
                eligible_count += 1
            elif eligibility == "protected":
                protected_count += 1
            else:
                unknown_count += 1

            lines.append(
                f"{ws_id:<36} {plan:<18} {status:<10} {active:<8} {files:<6} {size:<10} {eligibility}"
            )

        lines.append(divider)
        lines.append(
            f"Total: {len(items)} | Eligible: {eligible_count} | Protected: {protected_count} | Unknown: {unknown_count}"
        )
        lines.append("Use /cleanup <target> or /cleanup --orphans to clean eligible workspaces.")
        lines.append(divider)
        return "\n".join(lines)

    @classmethod
    def format_help_display(cls) -> str:
        """Format comprehensive command reference for terminal presentation."""
        divider = "=" * 40
        lines = [
            divider,
            "KRIS AI - COMMAND REFERENCE",
            divider,
            "",
            "CONVERSATIONAL USAGE:",
            "  Type any query or prompt to interact with the assistant.",
            "  e.g. 'remind me to drink water in 30 minutes', 'add buy milk to my todo list'",
            "",
            "DAILY LIFE (works without the AI model):",
            "  /today                    - Your day: today's reminders, overdue and open to-dos",
            "  /pc                       - This PC: battery, free disk space, memory",
            "  /note <text>              - Save a note",
            "  /notes [keyword]          - List or search notes",
            "  /delnote <id>             - Delete a note",
            "  /todo <text> [@ <when>]   - Add a to-do, optionally with a due time",
            "  /todos                    - List open to-dos",
            "  /done <id>                - Mark a to-do as done",
            "  /deltodo <id>             - Delete a to-do",
            "  /remind <text> @ <when>   - Set a reminder (e.g. @ in 20 minutes, @ tomorrow 9am)",
            "                              or a repeating one (@ every day 8am, @ every monday 9am,",
            "                              @ every month on the 1st, @ every 2 hours)",
            "  /reminders                - List upcoming reminders",
            "  /snooze <id> [minutes]    - Remind again later (default 10 minutes)",
            "  /cancel <id>              - Cancel a reminder (stops a repeating one)",
            "",
            "MEMORY & BACKUP:",
            "  Ask 'what did I tell you about ...?' to search earlier conversations",
            "  /backup [folder]          - Save chats, notes, reminders and uploads to one zip file",
            "  /forget                   - Delete all saved conversations (asks to confirm)",
            "",
            "DOCUMENTS (read-only, only folders you allow):",
            "  /allow <folder>           - Let Kris read PDF, Word and text files in a folder",
            "  /folders                  - Show allowed folders",
            "  /disallow <folder>        - Remove a folder from the list",
            "  /docs [name]              - List documents Kris can read",
            "  Then ask e.g. 'summarise my rental agreement' or 'which document mentions insurance?'",
            "",
            "DAILY DIGEST (when KRIS_DIGEST_ENABLED=true):",
            "  /digest                   - Show today's digest (uses cache if fresh)",
            "  /digest refresh           - Fetch latest news and market updates immediately",
            "  /digest <n>               - View full summary and link for item number <n>",
            "  /research <n>             - Run deep research on digest item number <n>",
            "",
            "RESEARCH (when KRIS_RESEARCH_ENABLED=true):",
            "  Ask e.g. 'find research papers on ...' - answers cite sources as [1], [2] with links",
            "  /research <question>      - Deep research: plans searches, reads sources, cited answer",
            "  /now <topic>              - Recent news on a topic (past 7 days, dates & predictions marked)",
            "  /sources [id]             - Sources of the last research answer (or of research #id)",
            "  /research_history         - Recent research questions and their ids",
            "",
            "ANSWER PROFILE & PRACTICE:",
            "  /profile                  - View or update language (en|ml|both), level, length, interests, scenarios",
            "  /practice <topic>         - 3 real-world scenario questions fitted to your profile",
            "",
            "CLOUD BRAIN (when KRIS_CLOUD_ENABLED=true):",
            "  /deep <question>          - Preview and confirm sending one question to the cloud model",
            "  /cloud                    - Show cloud status and last 10 cloud send log entries",
            "",
            "LIVE MODE:",
            "  /live_history             - List recent Live mode voice/text sessions",
            "",
            "PLANNING COMMANDS:",
            "  /plan <task description>  - Create and preview a new development plan",
            "  /plans                    - List all active plans and their statuses",
            "  /approve <plan_id>        - Authorize a ready plan (No execution occurs)",
            "  /reject <plan_id> [reason]- Reject a proposed plan",
            "",
            "DEVELOPMENT & GIT ISOLATION:",
            "  /prepare <plan_id>        - Prepare Git branch and disposable worktree isolation",
            "  /isolation <plan_id>      - View Git isolation details for a plan",
            "  /develop [plan_id]        - Set or view active development context",
            "  /execute <plan_id> [step] - Execute approved plan step with human confirmation",
            "  /step <plan_id>           - View plan steps and lifecycle states",
            "  /diff [plan_id]           - Inspect worktree diff of changes made by KRIS",
            "  /workspaces               - Inventory disposable workspaces, sizes, and cleanup eligibility",
            "  /cleanup <target|--orphans> - Safely clean up eligible disposable workspaces",
            "",
            "DIAGNOSTIC COMMANDS:",
            "  /status                   - Inspect runtime configuration, provider status, and memory",
            "  /help                     - Display this command reference guide",
            "",
            "SESSION COMMANDS:",
            "  exit, quit                - Terminate the interactive CLI session",
            divider,
        ]
        return "\n".join(lines)

    def _get_custom_secrets(self) -> list[str]:
        """Safely extract custom secret values to scrub from error outputs."""
        secrets: list[str] = []
        try:
            api_key = getattr(self._agent.settings, "ai_api_key", None)
            if api_key and isinstance(api_key, str) and len(api_key.strip()) >= 6:
                secrets.append(api_key.strip())
        except Exception:
            pass
        try:
            cloud_key = getattr(getattr(getattr(self._agent, "cloud", None), "config", None), "api_key", None)
            if cloud_key and isinstance(cloud_key, str) and len(cloud_key.strip()) >= 6:
                secrets.append(cloud_key.strip())
        except Exception:
            pass
        return secrets

    def _format_command_error(self, prefix: str, exc: Any) -> None:
        """Render scrubbed exception diagnostics to the output stream."""
        custom_secrets = self._get_custom_secrets()
        clean_msg = scrub_secrets(str(exc), custom_secrets=custom_secrets)
        self._output_fn(f"\n{prefix}: {clean_msg}\n")

    def handle_command(self, command_line: str) -> bool:
        """Parse and execute slash commands for planning, isolation, and diagnostics.
        
        Returns:
            bool: True if command was handled, False if input is standard conversation.
        """
        trimmed = command_line.strip()
        if not (trimmed.startswith("/") or trimmed.lower() == "help"):
            return False

        parts = trimmed.split(maxsplit=1)
        raw_cmd = parts[0].lower()
        cmd = "/help" if raw_cmd == "help" else raw_cmd
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in {"/help", "help"}:
            self._output_fn("\n" + self.format_help_display() + "\n")
            return True

        if cmd in {"/note", "/notes", "/delnote", "/todo", "/todos", "/done", "/deltodo", "/remind", "/reminders",
                   "/cancel", "/snooze", "/today", "/pc", "/allow", "/disallow", "/folders", "/docs", "/backup", "/forget"}:
            return self._handle_personal_command(cmd, arg)

        elif cmd in {"/sources", "/research_history"}:
            return self._handle_research_command(cmd, arg)

        elif cmd in {"/deep", "/cloud"}:
            return self._handle_cloud_command(cmd, arg)

        elif cmd == "/live_history":
            live = getattr(self._agent, "live", None)
            if live is None:
                self._output_fn("\nLive mode is not available in this session.\n")
                return True
            sessions = live.list_sessions(limit=15)
            if not sessions:
                self._output_fn("\nNo live sessions yet.\n")
                return True
            lines = ["Recent live sessions (newest first):"]
            for s in sessions:
                when = (s.started_at or "").replace("T", " ")[:16]
                title = s.title or "(untitled)"
                if len(title) > 55:
                    title = title[:54] + "..."
                lines.append(
                    f"  #{s.id}  {when}  {s.brain:<5}  {s.model:<20}  {s.turn_count:>2} msgs  {title}"
                )
            self._output_fn("\n" + "\n".join(lines) + "\n")
            return True

        elif cmd == "/digest":
            digest_service = getattr(self._agent, "digest", None)
            if digest_service is None or not getattr(digest_service, "config", None) or not digest_service.config.enabled:
                self._output_fn("\nDaily Digest is off. Add KRIS_DIGEST_ENABLED=true to the .env file and restart Kris.\n")
                return True
            if not arg:
                text = digest_service.get_digest(force_refresh=False)
                self._output_fn("\n" + text + "\n")
            elif arg.lower() == "refresh":
                self._output_fn("\nRefreshing Daily Digest...\n")
                text = digest_service.get_digest(force_refresh=True)
                self._output_fn("\n" + text + "\n")
            elif arg.isdigit():
                item = digest_service.get_item(int(arg))
                if item is None:
                    self._output_fn(f"\nItem {arg} not found in the current digest.\n")
                else:
                    lines = [
                        f"\nItem {item.number}. {item.title}",
                        f"Source: {item.source_name}",
                        f"Link:   {item.url}",
                    ]
                    if item.summary:
                        lines.append(f"\n{item.summary}")
                    lines.append(f"\nTip: type /research {item.number} to research this topic.\n")
                    self._output_fn("\n".join(lines))
            else:
                self._output_fn("\nUsage: /digest | /digest refresh | /digest <item_number>\n")
            return True

        elif cmd == "/research":
            if not arg:
                self._output_fn("\nUsage: /research <question>   e.g. /research how do solid-state batteries work\n"
                                "       /research <n>          e.g. /research 3 (researches digest item 3)\n")
                return True
            target_question = arg
            if arg.isdigit():
                digest_service = getattr(self._agent, "digest", None)
                if digest_service is not None:
                    item = digest_service.get_item(int(arg))
                    if item is not None:
                        clean_title = " ".join(item.title.split())[:200]
                        target_question = f"News headline from digest item {arg} (from a news feed): {clean_title}"
                        self._output_fn(f"\nResearching digest item {arg}: {clean_title}\n")
                    else:
                        self._output_fn(f"\nItem {arg} not found in the current digest.\n")
                        return True
            response = self._agent.run_research(target_question, progress=lambda line: self._output_fn(f"  ... {line}"))
            if response.success:
                self._output_fn("\n" + response.content + "\n")
            else:
                self._output_fn(f"\n{response.error}\n")
            return True

        elif cmd == "/now":
            if not arg:
                self._output_fn("\nUsage: /now <topic>   e.g. /now RBI interest rates\n")
                return True
            response = self._agent.run_now(arg, progress=lambda line: self._output_fn(f"  ... {line}"))
            if response.success:
                self._output_fn("\n" + response.content + "\n")
            else:
                self._output_fn(f"\n{response.error}\n")
            return True

        elif cmd == "/practice":
            if not arg:
                self._output_fn("\nUsage: /practice <topic>   e.g. /practice Python async/await\n")
                return True
            res = self._agent.run_practice(arg)
            if res.get("ok"):
                self._output_fn("\n" + res["text"] + "\n")
            else:
                self._output_fn(f"\n{res.get('error', 'Could not generate practice questions.')}\n")
            return True

        elif cmd == "/profile":
            from app.profile import format_profile_display, load_profile, parse_interests_text, save_profile

            store = self._personal or getattr(self._agent, "personal_store", None)
            if not arg:
                self._output_fn("\n" + format_profile_display(load_profile(store)) + "\n")
                return True
            sub = arg.split(maxsplit=1)
            field = sub[0].lower()
            val = sub[1].strip() if len(sub) > 1 else ""
            try:
                if field in {"language", "lang"} and val:
                    updated = save_profile(store, {"language": val})
                elif field == "level" and val:
                    updated = save_profile(store, {"level": val})
                elif field == "length" and val:
                    updated = save_profile(store, {"length": val})
                elif field == "interests":
                    if not val:
                        self._output_fn("\nUsage: /profile interests video editing, AI engineering   (or: /profile interests clear)\n")
                        return True
                    updated = save_profile(store, {"interests": parse_interests_text(val)})
                elif field == "scenarios" and val:
                    low = val.lower()
                    if low in {"on", "true", "yes", "1"}:
                        flag = True
                    elif low in {"off", "false", "no", "0"}:
                        flag = False
                    else:
                        raise ValueError("Invalid scenarios setting. Choose 'on' or 'off'.")
                    updated = save_profile(store, {"scenarios": flag})
                else:
                    self._output_fn("\n" + format_profile_display(load_profile(store)) + "\n")
                    return True
            except ValueError as exc:
                self._output_fn(f"\n{exc}\n")
                return True
            self._output_fn("\nProfile updated.\n" + format_profile_display(updated) + "\n")
            return True

        elif cmd == "/status":
            try:
                if hasattr(self._agent, "get_system_status") and callable(self._agent.get_system_status):
                    status_data = self._agent.get_system_status()
                    self._output_fn("\n" + self.format_status_display(status_data) + "\n")
                else:
                    self._output_fn("\nSystem status is not available on this agent.\n")
            except Exception as exc:
                self._format_command_error("Failed to retrieve system status", exc)
            return True

        elif cmd == "/plan":
            if not arg:
                self._output_fn("\nUsage: /plan <task description>\nExample: /plan Add authentication to the project\n")
                return True

            try:
                plan = self._agent.create_plan_for_task(arg)
                rendered = self.format_plan_display(plan)
                self._output_fn(f"\n{rendered}\n")
            except Exception as exc:
                self._format_command_error("Failed to create plan", exc)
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
                self._format_command_error("Approval failed", exc)
            except Exception as exc:
                self._format_command_error("Unexpected approval error", exc)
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
                self._format_command_error("Rejection failed", exc)
            except Exception as exc:
                self._format_command_error("Unexpected rejection error", exc)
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
                self._format_command_error("Isolation failed", exc)
            except Exception as exc:
                self._format_command_error("Unexpected isolation error", exc)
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

        elif cmd == "/develop":
            if not arg:
                active_plan = self._agent.get_active_plan()
                if not active_plan:
                    self._output_fn("\nNo plan is currently active for development.\nUse: /develop <plan_id> or /prepare <plan_id>\n")
                    return True
                ctx = self._agent.get_isolation_context(active_plan.id)
                ws_path = ctx.workspace_path if ctx else "Unknown"
                self._output_fn(
                    f"\nActive Development Context:\n"
                    f"Plan ID: {active_plan.id}\n"
                    f"Goal: {active_plan.goal}\n"
                    f"Workspace: {ws_path}\n"
                )
                return True

            try:
                self._agent.set_active_plan(arg)
                plan = self._agent.get_active_plan()
                goal_str = f": {plan.goal}" if plan else ""
                self._output_fn(f"\nActive development context set to plan '{arg}'{goal_str}\n")
            except Exception as exc:
                self._format_command_error("Failed to set active development plan", exc)
            return True

        elif cmd == "/execute":
            if not arg:
                self._output_fn("\nUsage: /execute <plan_id> [step_id]\n")
                return True

            parts = arg.split(maxsplit=1)
            target_plan_id = parts[0].strip()
            target_step_id = parts[1].strip() if len(parts) > 1 else None

            orchestrator = getattr(self._agent, "orchestrator", None)
            if not orchestrator:
                self._output_fn("\nError: Development orchestrator is not initialized.\n")
                return True

            def cli_confirmation_callback(conf: Any) -> bool:
                self._output_fn(
                    f"\n[ACTION CONFIRMATION REQUIRED]\n"
                    f"Plan ID: {conf.plan_id}\n"
                    f"Step ID: {conf.step_id}\n"
                    f"Tool:    {conf.tool_name}\n"
                    f"Path:    {conf.target_path}\n"
                    f"Summary: {conf.summary}\n"
                )
                try:
                    reply = self._input_fn("Authorize this development action? [y/N]: ").strip().lower()
                    return reply in {"y", "yes"}
                except Exception:
                    return False

            try:
                result = orchestrator.execute_step(
                    plan_id=target_plan_id,
                    step_id=target_step_id,
                    confirmation_callback=cli_confirmation_callback,
                )
                status_str = result.status.value.upper() if hasattr(result.status, "value") else str(result.status)
                if result.success:
                    self._output_fn(
                        f"\nStep '{result.step_id}' executed successfully.\n"
                        f"Status: {status_str}\n"
                        f"Actions Executed: {len(result.actions_executed)}\n"
                    )
                    if result.diff_summary:
                        diff_sum = scrub_secrets(str(result.diff_summary.get("summary", "Clean")), custom_secrets=self._get_custom_secrets())
                        self._output_fn(f"Worktree Changes: {diff_sum}\n")
                else:
                    error_msg = scrub_secrets(str(result.error), custom_secrets=self._get_custom_secrets())
                    self._output_fn(
                        f"\nStep '{result.step_id}' execution halted.\n"
                        f"Status: {status_str}\n"
                        f"Reason: {error_msg}\n"
                    )
            except Exception as exc:
                self._format_command_error("Execution error", exc)
            return True

        elif cmd == "/diff":
            target_plan_id = arg.strip() if arg else None
            if not target_plan_id:
                active_plan = self._agent.get_active_plan()
                if active_plan:
                    target_plan_id = active_plan.id

            if not target_plan_id:
                self._output_fn("\nNo active plan. Usage: /diff <plan_id>\n")
                return True

            try:
                ctx = self._agent.get_isolation_context(target_plan_id)
                if not ctx or not ctx.workspace_path:
                    self._output_fn(f"\nNo isolation workspace found for plan '{target_plan_id}'.\n")
                    return True

                git_mgr = getattr(self._agent, "isolation_manager", None)
                if git_mgr and hasattr(git_mgr, "git_manager"):
                    diff_data = git_mgr.git_manager.get_worktree_diff(ctx.workspace_path)
                else:
                    diff_data = {"summary": "Git manager not available", "diff": ""}

                diff_summary = scrub_secrets(diff_data.get("summary", ""), custom_secrets=self._get_custom_secrets())
                self._output_fn(f"\nWorktree Diff ({target_plan_id}):\n{diff_summary}\n")
                diff_text = scrub_secrets(diff_data.get("diff", "").strip(), custom_secrets=self._get_custom_secrets())
                if diff_text:
                    self._output_fn(f"\n{diff_text}\n")
            except Exception as exc:
                self._format_command_error("Failed to inspect diff", exc)
            return True

        elif cmd == "/step":
            if not arg:
                self._output_fn("\nUsage: /step <plan_id>\n")
                return True

            try:
                plan = self._agent.approval_manager.get_plan(arg.strip())
                if not plan:
                    self._output_fn(f"\nPlan '{arg}' not found.\n")
                    return True

                divider = "-" * 60
                lines = [divider, f"STEPS FOR PLAN: {plan.id}", f"Goal: {plan.goal}", divider]
                for step in plan.tasks:
                    status_val = step.status.value.upper() if hasattr(step.status, "value") else str(step.status)
                    deps_str = f" [Dependencies: {', '.join(step.dependencies)}]" if step.dependencies else ""
                    lines.append(f"  [{status_val}] {step.id}: {step.title}{deps_str}")
                lines.append(divider)
                self._output_fn("\n" + "\n".join(lines) + "\n")
            except Exception as exc:
                self._format_command_error("Failed to inspect steps", exc)
            return True

        elif cmd == "/workspaces":
            try:
                if hasattr(self._agent, "get_workspaces_audit") and callable(self._agent.get_workspaces_audit):
                    items = self._agent.get_workspaces_audit()
                    rendered = self.format_workspaces_display(items)
                    self._output_fn("\n" + rendered + "\n")
                else:
                    self._output_fn("\nWorkspace audit is not available on this agent.\n")
            except Exception as exc:
                self._format_command_error("Failed to inspect disposable workspaces", exc)
            return True

        elif cmd == "/cleanup":
            if not arg:
                self._output_fn(
                    "\nUsage: /cleanup <plan_id | workspace_id | --orphans> [--force]\n"
                    "Examples:\n"
                    "  /cleanup plan_123\n"
                    "  /cleanup ws_task_task-001_abcd1234\n"
                    "  /cleanup --orphans\n"
                )
                return True

            arg_tokens = arg.split()
            is_force = "--force" in arg_tokens
            clean_tokens = [t for t in arg_tokens if t != "--force"]

            if not clean_tokens:
                self._output_fn("\nError: Missing cleanup target. Specify a workspace ID, plan ID, or --orphans.\n")
                return True

            target = clean_tokens[0]
            if target == "--orphans":
                self._handle_cleanup_orphans(force=is_force)
            else:
                self._handle_cleanup_target(target, force=is_force)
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
                "  /develop <plan_id>        - Set or view active development context\n"
                "  /execute <plan_id> [step] - Execute approved plan step with human confirmation\n"
                "  /step <plan_id>           - View plan steps and lifecycle states\n"
                "  /diff [plan_id]           - Inspect worktree diff of changes made by KRIS\n"
                "  /workspaces               - Inventory disposable workspaces, sizes, and cleanup eligibility\n"
                "  /cleanup <target|--orphans> - Safely clean up eligible disposable workspaces\n"
                "  /status                   - Inspect runtime configuration, provider status, and memory\n"
                "  /help                     - Display command reference guide\n"
            )
            return True

    def _handle_cleanup_orphans(self, force: bool = False) -> None:
        """Present candidates, preserve ambiguous orphans, prompt confirmation, and clean eligible orphans."""
        try:
            if not hasattr(self._agent, "get_workspaces_audit"):
                self._output_fn("\nWorkspace audit is not available on this agent.\n")
                return

            audit = self._agent.get_workspaces_audit()
            eligible = [w for w in audit if w.get("eligibility") == "eligible"]
            unknown = [w for w in audit if w.get("eligibility") == "unknown"]

            # Explicitly report and preserve unknown or ambiguous workspaces
            if unknown:
                self._output_fn(
                    f"\nNotice: Preserving {len(unknown)} unknown/ambiguous workspace(s) (plan record missing or unverified):\n"
                )
                for u in unknown:
                    ws_id = scrub_secrets(u.get("workspace_id", "unknown"), custom_secrets=self._get_custom_secrets())
                    reason = scrub_secrets(u.get("eligibility_reason", "unverified"), custom_secrets=self._get_custom_secrets())
                    self._output_fn(f"  - {ws_id} (Reason: {reason})\n")

            if not eligible:
                self._output_fn("\nNo eligible orphan workspaces found for cleanup.\n")
                return

            self._output_fn(f"\nEligible orphan workspace(s) for cleanup ({len(eligible)}):\n")
            for e in eligible:
                ws_id = scrub_secrets(e.get("workspace_id", "unknown"), custom_secrets=self._get_custom_secrets())
                plan = scrub_secrets(str(e.get("plan_id") or "none"), custom_secrets=self._get_custom_secrets())
                size = e.get("size_display", "unknown")
                files = e.get("file_count", 0)
                reason = scrub_secrets(e.get("eligibility_reason", ""), custom_secrets=self._get_custom_secrets())
                self._output_fn(f"  - {ws_id} (Plan: {plan}, Size: {size}, Files: {files}, Reason: {reason})\n")

            try:
                reply = self._input_fn(
                    f"\nAuthorize cleanup of {len(eligible)} eligible orphan workspace(s)? [y/N]: "
                ).strip().lower()
            except Exception:
                reply = "n"

            if reply not in {"y", "yes"}:
                self._output_fn("\nOrphan cleanup cancelled by user.\n")
                return

            self._output_fn("\nExecuting cleanup...\n")
            for e in eligible:
                target_id = e.get("workspace_id")
                try:
                    res = self._agent.cleanup_workspace(target_id, force=force)
                    clean_id = scrub_secrets(str(res.get("workspace_id", target_id)), custom_secrets=self._get_custom_secrets())
                    if res.get("success"):
                        self._output_fn(f"Cleaned up workspace '{clean_id}'.\n")
                    elif res.get("partial"):
                        fs_msg = "Removed" if res.get("fs_cleaned") else f"Failed ({res.get('fs_error')})"
                        git_msg = "Removed" if res.get("git_cleaned") else f"Failed ({res.get('git_error')})"
                        self._output_fn(
                            f"Partial cleanup for workspace '{clean_id}': Filesystem: {fs_msg}, Git worktree: {git_msg}.\n"
                        )
                    else:
                        err = scrub_secrets(str(res.get("fs_error") or res.get("git_error")), custom_secrets=self._get_custom_secrets())
                        self._output_fn(f"Failed to clean workspace '{clean_id}': {err}\n")
                except Exception as exc:
                    self._format_command_error(f"Error cleaning workspace '{target_id}'", exc)
        except Exception as exc:
            self._format_command_error("Failed to inspect orphan workspaces", exc)

    def _handle_cleanup_target(self, target: str, force: bool = False) -> None:
        """Resolve single target, validate protection, prompt confirmation, and execute cleanup."""
        try:
            if not hasattr(self._agent, "get_workspaces_audit"):
                self._output_fn("\nWorkspace audit is not available on this agent.\n")
                return

            audit = self._agent.get_workspaces_audit()
            matching = [w for w in audit if w.get("workspace_id") == target or w.get("plan_id") == target]
            if not matching:
                clean_target = scrub_secrets(target, custom_secrets=self._get_custom_secrets())
                self._output_fn(f"\nWorkspace target '{clean_target}' not found.\n")
                return

            item = matching[0]
            ws_id = scrub_secrets(item.get("workspace_id", target), custom_secrets=self._get_custom_secrets())

            # Non-negotiable safety rule: Never delete active workspace
            if item.get("is_active"):
                self._output_fn(
                    f"\nCannot clean up active development workspace '{ws_id}'. "
                    "Switch active plan or clear active context first.\n"
                )
                return

            if item.get("eligibility") == "protected" and not force:
                reason = scrub_secrets(item.get("eligibility_reason", "protected"), custom_secrets=self._get_custom_secrets())
                self._output_fn(
                    f"\nWorkspace '{ws_id}' is protected ({reason}). "
                    "Pass --force to authorize deletion if appropriate.\n"
                )
                return

            plan_str = scrub_secrets(str(item.get("plan_id") or "none"), custom_secrets=self._get_custom_secrets())
            status_str = scrub_secrets(str(item.get("lifecycle_state", "unknown")), custom_secrets=self._get_custom_secrets())
            elig_str = scrub_secrets(str(item.get("eligibility", "unknown")), custom_secrets=self._get_custom_secrets())
            reason_str = scrub_secrets(str(item.get("eligibility_reason", "")), custom_secrets=self._get_custom_secrets())

            self._output_fn(
                f"\nTarget Workspace:   {ws_id}\n"
                f"Plan ID:            {plan_str}\n"
                f"Status:             {status_str}\n"
                f"Git Worktree:       {'Yes' if item.get('is_git_worktree') else 'No'}\n"
                f"Size:               {item.get('size_display', 'unknown')} ({item.get('file_count', 0)} files)\n"
                f"Eligibility:        {elig_str} ({reason_str})\n"
            )

            try:
                reply = self._input_fn(f"Authorize deletion of workspace '{ws_id}'? [y/N]: ").strip().lower()
            except Exception:
                reply = "n"

            if reply not in {"y", "yes"}:
                self._output_fn("\nCleanup cancelled by user.\n")
                return

            res = self._agent.cleanup_workspace(target, force=force)
            if res.get("success"):
                self._output_fn(f"\nWorkspace '{ws_id}' cleaned up successfully.\n")
            elif res.get("partial"):
                fs_msg = "Removed" if res.get("fs_cleaned") else f"Failed ({res.get('fs_error')})"
                git_msg = "Removed" if res.get("git_cleaned") else f"Failed ({res.get('git_error')})"
                self._output_fn(
                    f"\nPartial cleanup for workspace '{ws_id}':\n"
                    f"  Filesystem directory: {fs_msg}\n"
                    f"  Git worktree:         {git_msg}\n"
                )
            else:
                err = scrub_secrets(str(res.get("fs_error") or res.get("git_error")), custom_secrets=self._get_custom_secrets())
                self._output_fn(f"\nFailed to clean workspace '{ws_id}': {err}\n")
        except Exception as exc:
            self._format_command_error(f"Cleanup error for '{target}'", exc)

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

            # Handle slash commands and help keyword
            if cleaned_input.startswith("/") or cleaned_input.lower() == "help":
                self.handle_command(cleaned_input)
                continue


            # Dispatch standard conversational input to core Agent orchestrator
            try:
                response = self._agent.process(cleaned_input)
                self.render_response(response)
            except Exception as exc:
                # Catch-all safety boundary: log full diagnostic traceback while preserving safe user error message
                logger.exception("Unexpected exception during agent processing: %s", exc)
                header = "\033[1;31mKRIS ERROR:\033[0m" if self._use_color else "KRIS ERROR:"
                self._output_fn(f"\n{header}\nAn unexpected internal error occurred. Execution preserved.\n")
