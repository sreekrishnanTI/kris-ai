"""Controlled workspace tools for KRIS AI.

Integrates WorkspaceManager with the BaseTool autonomy hierarchy:
- ReadWorkspaceFileTool: Level 0 (Read-Only)
- ListWorkspaceDirTool: Level 0 (Read-Only)
- WriteWorkspaceFileTool: Level 2 (Confirmation Required)
"""

from __future__ import annotations

from typing import Any

from app.tools.base import AutonomyLevel, BaseTool, ToolValidationError
from app.workspace.manager import (
    WorkspaceManager,
    WorkspacePermissionError,
    WorkspaceSecurityError,
)


class ReadWorkspaceFileTool(BaseTool):
    """Level 0 Tool: Safely reads a text file inside the authorized workspace."""

    def __init__(self, workspace: WorkspaceManager) -> None:
        super().__init__(
            name="read_workspace_file",
            description="Read the contents of a UTF-8 text file inside the authorized workspace directory.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "maxLength": 260},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        )
        self.workspace = workspace

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        file_path = arguments.get("path", "").strip()
        try:
            content = self.workspace.read_file(file_path)
            return {
                "path": file_path,
                "content": content,
                "lines": len(content.splitlines()),
            }
        except (WorkspaceSecurityError, FileNotFoundError, IsADirectoryError) as exc:
            raise ToolValidationError(str(exc)) from exc


class ListWorkspaceDirTool(BaseTool):
    """Level 0 Tool: Lists files and subdirectories inside the authorized workspace."""

    def __init__(self, workspace: WorkspaceManager) -> None:
        super().__init__(
            name="list_workspace_dir",
            description="List directory entries inside the authorized workspace directory.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "maxLength": 260},
                },
                "required": [],
                "additionalProperties": False,
            },
        )
        self.workspace = workspace

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        dir_path = arguments.get("path", "")
        try:
            entries = self.workspace.list_directory(dir_path)
            return {
                "path": dir_path or ".",
                "entries": entries,
                "count": len(entries),
            }
        except (WorkspaceSecurityError, FileNotFoundError, NotADirectoryError) as exc:
            raise ToolValidationError(str(exc)) from exc


class WriteWorkspaceFileTool(BaseTool):
    """Level 2 Tool: Writes content to a file inside the authorized workspace (Requires Approval)."""

    def __init__(self, workspace: WorkspaceManager) -> None:
        super().__init__(
            name="write_workspace_file",
            description="Write text content to a file within the authorized workspace. Requires Level 2 permission.",
            autonomy_level=AutonomyLevel.LEVEL_2,
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "maxLength": 260},
                    "content": {"type": "string"},
                    "overwrite": {"type": "boolean"},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        )
        self.workspace = workspace

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        path_str = arguments.get("path", "").strip()
        content = arguments.get("content", "")
        overwrite = bool(arguments.get("overwrite", False))

        try:
            bytes_written = self.workspace.write_file(path_str, content, overwrite=overwrite)
            return {
                "path": path_str,
                "bytes_written": bytes_written,
                "status": "written",
            }
        except (WorkspaceSecurityError, WorkspacePermissionError) as exc:
            raise ToolValidationError(str(exc)) from exc
