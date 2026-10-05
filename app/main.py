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
from app.core.config import Settings, get_settings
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

    # 1. Provider Router
    provider = ProviderRouter.create_provider(settings=settings)

    # 2. Persistent Memory (Durable store: default SQLite)
    persistent_memory = None
    if settings.memory_backend.lower() == "sqlite":
        db_path = settings.memory_db_path
        if not db_path:
            db_dir = PROJECT_ROOT / "data"
            db_dir.mkdir(parents=True, exist_ok=True)
            db_path = str(db_dir / "kris_memory.db")
        else:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        persistent_memory = SQLitePersistentMemory(db_path=db_path)

    # 3. Short-Term Memory (In-process conversation window)
    memory = ShortTermMemory(settings=settings)

    # 4. Security Policy & Permission Scope (Bounded autonomy boundary)
    scope = PermissionScope(
        project_name=settings.app_name,
        workspace_root=PROJECT_ROOT,
        max_autonomy_level=AutonomyLevel.LEVEL_1,
        allowed_tools=frozenset([
            "get_current_time",
            "get_project_info",
            "set_user_preference",
            "recall_memory",
        ]),
    )

    # 5. Tool Registry
    tool_registry = create_default_registry(
        settings=settings,
        persistent_memory=persistent_memory,
    )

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

    # 8. Agent Orchestrator
    return Agent(
        provider=provider,
        memory=memory,
        tool_registry=tool_registry,
        settings=settings,
        persistent_memory=persistent_memory,
        scope=scope,
        approval_manager=approval_manager,
        isolation_manager=isolation_manager,
    )


def main() -> None:
    """Initialize subsystems and run the interactive CLI loop."""
    agent = create_agent()
    try:
        cli = CLI(agent=agent)
        cli.run()
    finally:
        agent.close()



if __name__ == "__main__":
    main()
