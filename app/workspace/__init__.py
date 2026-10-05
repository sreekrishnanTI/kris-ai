"""Workspace subsystem for KRIS AI.

Exports the WorkspaceManager and safe workspace tools with path-jail containment.
"""

from app.workspace.disposable import (
    DisposableWorkspace,
    DisposableWorkspaceManager,
    WorkspaceLifecycleState,
)
from app.workspace.manager import (
    WorkspaceManager,
    WorkspacePermissionError,
    WorkspaceSecurityError,
)
from app.workspace.tools import (
    ListWorkspaceDirTool,
    ReadWorkspaceFileTool,
    WriteWorkspaceFileTool,
)

__all__ = [
    "DisposableWorkspace",
    "DisposableWorkspaceManager",
    "ListWorkspaceDirTool",
    "ReadWorkspaceFileTool",
    "WorkspaceLifecycleState",
    "WorkspaceManager",
    "WorkspacePermissionError",
    "WorkspaceSecurityError",
    "WriteWorkspaceFileTool",
]

