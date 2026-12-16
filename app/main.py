"""Application entry point and bootstrap coordinator for KRIS AI.

Assembles application configuration, offline AI provider, memory buffer,
tool registry, and agent orchestrator into an interactive CLI session.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure project root is available on sys.path for direct script execution
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from typing import Optional

from app.core.agent import Agent
from app.core.config import Settings, get_settings, resolve_data_dir
from app.interfaces.cli import CLI
from app.memory.short_term import ShortTermMemory
from app.memory.persistent import SQLitePersistentMemory
from app.providers.router import ProviderRouter
from app.security.permissions import PermissionScope
from app.tools.base import AutonomyLevel
from app.tools.registry import create_default_registry


def create_agent(settings: Optional[Settings] = None) -> Agent:
    """Bootstrap and wire the application components into the Agent orchestrator.
    
    Pipeline:
        Settings
          ↓
        PersistentMemory
          ↓
        ShortTermMemory
          ↓
        ProviderRouter
          ↓
        SecurityPolicy / PermissionScope
          ↓
        ToolRegistry
          ↓
        Agent
    """
    if settings is None:
        settings = get_settings()

    # 0. Centralized Logging (Idempotent safe initialization)
    from app.core.logging import setup_logging
    setup_logging(settings)

    # 1. Provider Router
    provider = ProviderRouter.create_provider(settings=settings)

    # 2. Persistent Memory (Durable store: default SQLite)
    import os

    explicit_data_dir = getattr(settings, "data_dir", None) or (os.getenv("KRIS_DATA_DIR") or "").strip() or None
    if explicit_data_dir:
        data_dir = resolve_data_dir(explicit_data_dir)
    elif settings.memory_backend.lower() == "sqlite" and settings.memory_db_path and settings.memory_db_path != ":memory:":
        data_dir = Path(settings.memory_db_path).parent
    else:
        data_dir = PROJECT_ROOT / "data"

    persistent_memory = None
    db_path = None
    if settings.memory_backend.lower() == "sqlite":
        data_dir.mkdir(parents=True, exist_ok=True)
        db_path = settings.memory_db_path
        if not db_path:
            db_path = str(data_dir / "kris_memory.db")
        else:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        persistent_memory = SQLitePersistentMemory(db_path=db_path)

    # 2b. Personal store (notes, to-dos, reminders) lives under KRIS_DATA_DIR
    from app.personal import (
        DOCUMENT_TOOL_NAMES,
        PC_TOOL_NAMES,
        PERSONAL_TOOL_NAMES,
        DocumentLibrary,
        PersonalStore,
        create_document_tools,
        create_pc_tools,
        create_personal_tools,
    )
    uploads_dir = None
    if settings.memory_backend.lower() == "sqlite":
        personal_store = PersonalStore(str(data_dir / "kris_personal.db"))
        uploads_dir = data_dir / "uploads"  # files added via the web page's upload button
    else:
        personal_store = PersonalStore(":memory:")
    # Document text must never leave this PC, so document tools exist only with local models
    documents_enabled = settings.ai_provider.lower() in {"ollama", "mock"}
    # Same for file names and PC details, and opening apps needs a real Windows PC
    pc_enabled = documents_enabled and sys.platform == "win32"
    vision = None
    if settings.ai_provider.lower() == "ollama":
        from app.personal.vision import VisionReader
        vision = VisionReader(
            model=settings.ai_tool_model or settings.ai_model,
            timeout=max(240.0, settings.ai_timeout_seconds or 0),
        )

    # Research tools read the public internet, so they are off unless KRIS_RESEARCH_ENABLED=true
    from app.research import RESEARCH_TOOL_NAMES, create_research_tools, research_enabled
    research_on = research_enabled()

    # 3. Short-Term Memory (In-process conversation window)
    memory = ShortTermMemory(settings=settings)

    # 4. Security Policy & Permission Scope (Bounded autonomy boundary)
    scope = PermissionScope(
        project_name=settings.app_name,
        workspace_root=PROJECT_ROOT,
        max_autonomy_level=AutonomyLevel.LEVEL_2,
        allow_workspace_write=True,
        allowed_tools=frozenset([
            "get_current_time",
            "get_project_info",
            "set_user_preference",
            "recall_memory",
            "read_workspace_file",
            "list_workspace_directory",
            "write_workspace_file",
            "edit_workspace_file",
            "get_workspace_diff",
            *PERSONAL_TOOL_NAMES,
            *(DOCUMENT_TOOL_NAMES if documents_enabled else ()),
            *(PC_TOOL_NAMES if pc_enabled else ()),
            *(RESEARCH_TOOL_NAMES if research_on else ()),
        ]),
    )

    # 5. Tool Registry
    tool_registry = create_default_registry(
        settings=settings,
        persistent_memory=persistent_memory,
    )
    for personal_tool in create_personal_tools(personal_store):
        tool_registry.register(personal_tool)
    if documents_enabled:
        library = DocumentLibrary(
            personal_store, vision=vision, extra_roots=(uploads_dir,) if uploads_dir else ()
        )
        name_search = None
        if pc_enabled:
            from app.personal.pc import find_files, user_folders
            name_search = lambda query: find_files(query, user_folders())  # noqa: E731
        for document_tool in create_document_tools(library, name_search):
            tool_registry.register(document_tool)
    if pc_enabled:
        for pc_tool in create_pc_tools():
            tool_registry.register(pc_tool)
    research_ledger = None
    if research_on:
        # Every source a research tool returns is numbered for its turn and saved in kris_research.db
        from app.research import ResearchStore, SourceLedger
        if settings.memory_backend.lower() == "sqlite":
            research_store = ResearchStore(str(data_dir / "kris_research.db"))
        else:
            research_store = ResearchStore(":memory:")
        research_ledger = SourceLedger(research_store)
        for research_tool in create_research_tools(ledger=research_ledger):
            tool_registry.register(research_tool)

    # 6. Planning & Human Approval Manager
    from app.planning.approval import ApprovalManager
    approval_manager = ApprovalManager(persistent_memory=persistent_memory)

    # 7. Git Abstraction & Workspace Isolation
    from app.git import GitManager, GitIsolationManager
    from app.workspace.disposable import DisposableWorkspaceManager

    git_manager = GitManager(project_root=PROJECT_ROOT)
    workspace_manager = DisposableWorkspaceManager(parent_root=PROJECT_ROOT)
    isolation_manager = GitIsolationManager(
        git_manager=git_manager,
        workspace_manager=workspace_manager,
        approval_manager=approval_manager,
        persistent_memory=persistent_memory,
    )

    # 8. Controlled Development Subsystem
    from app.development import (
        DevelopmentContext,
        DevelopmentOrchestrator,
        EditWorkspaceFileTool,
        GetWorkspaceDiffTool,
        ListWorkspaceDirectoryTool,
        ReadWorkspaceFileTool,
        WriteWorkspaceFileTool,
    )

    dev_context = DevelopmentContext(
        isolation_manager=isolation_manager,
        approval_manager=approval_manager,
    )
    tool_registry.register(ReadWorkspaceFileTool(context=dev_context))
    tool_registry.register(ListWorkspaceDirectoryTool(context=dev_context))
    tool_registry.register(WriteWorkspaceFileTool(context=dev_context))
    tool_registry.register(EditWorkspaceFileTool(context=dev_context))
    tool_registry.register(GetWorkspaceDiffTool(context=dev_context))

    # 9. Development Orchestrator
    orchestrator = DevelopmentOrchestrator(
        approval_manager=approval_manager,
        development_context=dev_context,
        tool_registry=tool_registry,
        git_manager=git_manager,
    )

    # 10. Agent Orchestrator
    agent = Agent(
        provider=provider,
        memory=memory,
        tool_registry=tool_registry,
        settings=settings,
        persistent_memory=persistent_memory,
        scope=scope,
        approval_manager=approval_manager,
        isolation_manager=isolation_manager,
        development_context=dev_context,
        orchestrator=orchestrator,
        workspace_manager=workspace_manager,
        personal_store=personal_store,
        research_ledger=research_ledger,
    )
    # Pick up recent conversation from before a restart
    from app.memory.conversations import parse_time, restore_context
    # After "New chat" (web page), older turns stay saved but are not put back into the model's context
    restore_context(memory, persistent_memory, since=parse_time(personal_store.get_meta("new_chat_at")))
    # Reminder and app tools check the model's arguments against the user's own words
    for name in ("add_reminder", "update_reminder", "open_app"):
        reminder_tool = tool_registry.get(name)
        if reminder_tool is not None:
            reminder_tool.user_message = lambda: agent.current_input
    # /research <question>: a bounded, Python-driven research pipeline that uses only the research tools
    if research_ledger is not None:
        import os

        from app.research.orchestrator import ResearchLimits, ResearchOrchestrator, research_provider
        agent.research_orchestrator = ResearchOrchestrator(
            registry=tool_registry,
            scope=scope,
            ledger=research_ledger,
            provider=research_provider(provider, os.getenv("KRIS_RESEARCH_MODEL", "").strip()),
            limits=ResearchLimits.from_env(),
            personal_store=personal_store,
        )
    # Daily Digest: morning and on-demand curated digest (market, tech, AI, education, custom topics)
    from app.digest import DigestConfig, DigestOrchestrator, DigestStore

    digest_config = DigestConfig.from_env()
    if digest_config.enabled:
        if settings.memory_backend.lower() == "sqlite":
            digest_db = str(data_dir / "kris_digest.db")
        else:
            digest_db = ":memory:"
        digest_store = DigestStore(db_path=digest_db)
        agent.digest = DigestOrchestrator(config=digest_config, store=digest_store)
        agent.digest.trigger_background_preparation()
    else:
        agent.digest = None

    # Optional Cloud Brain (/deep): only built when KRIS_CLOUD_ENABLED=true and config is valid
    from app.cloud import create_cloud_service
    agent.data_dir = data_dir
    agent.cloud, agent.cloud_reason = create_cloud_service(
        settings=settings,
        data_dir=data_dir if explicit_data_dir else None,
        personal_store=personal_store,
    )

    # Live Mode: real-time spoken conversations stored separately in <KRIS_DATA_DIR>/kris_live.db
    from app.live import LiveService, LiveStore, live_save_history_from_env

    live_save = live_save_history_from_env()
    if settings.memory_backend.lower() == "sqlite" and live_save:
        live_db = str(data_dir / "kris_live.db")
    else:
        live_db = ":memory:"
    live_store = LiveStore(db_path=live_db)
    agent.live = LiveService(
        store=live_store,
        local_provider=provider,
        cloud_service=agent.cloud,
        save_history=live_save,
        personal_store=personal_store,
    )

    # Uploads only make sense when the document tools that read them exist
    agent.uploads_dir = uploads_dir if documents_enabled else None
    return agent


def main() -> None:
    """Initialize subsystems and run the interactive CLI loop."""
    from app.personal import ReminderNotifier, briefing_time_from_env

    agent = create_agent()
    notifier = None
    try:
        cli = CLI(agent=agent, personal_store=agent.personal_store)
        notifier = ReminderNotifier(agent.personal_store, on_due=cli.notify_reminder,
                                    on_briefing=cli.notify_briefing, briefing_time=briefing_time_from_env())
        notifier.start()
        cli.run()
    finally:
        if notifier is not None:
            notifier.stop()
        agent.close()



if __name__ == "__main__":
    main()
