"""Controlled Development Tools for KRIS AI (Phase 4 Step 3).

Exposes bounded, path-jailed development operations strictly within an authorized Git worktree:
- ReadWorkspaceFileTool: Level 0 (OBSERVE)
- ListWorkspaceDirectoryTool: Level 0 (OBSERVE)
- WriteWorkspaceFileTool: Level 2 (CONFIRMATION_REQUIRED)
- EditWorkspaceFileTool: Level 2 (CONFIRMATION_REQUIRED)

Security Guarantees:
- Enforces active Git isolation context with status READY_FOR_DEVELOPMENT.
- Dynamic workspace resolution: The model cannot provide an arbitrary workspace ID.
- Strict path jailing: Resolves canonical paths, rejects traversal, symlink escapes, and null bytes.
- Atomic writes: Writes to isolated temporary files within the worktree before atomic replacement.
- Git administrative metadata (.git) is permanently protected from reading, writing, and editing.
- Verification hooks: Runs AST syntax checks (.py) and JSON validation (.json) without code execution.
- Tool output is strictly treated as untrusted data.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any, Optional

from app.development.context import DevelopmentContext
from app.development.exceptions import (
    ActiveContextNotFoundError,
    CrossTaskAccessError,
    DevelopmentError,
    EditConflictError,
    FileLimitExceededError,
    GitMetadataAccessError,
    IsolationNotReadyError,
    PlanNotApprovedError,
    VerificationFailedError,
)
from app.tools.base import AutonomyLevel, BaseTool, ToolResult, ToolValidationError
from app.verification.verifiers import VerificationEngine
from app.workspace.manager import WorkspaceSecurityError

# Configurable Safety Boundaries
MAX_READ_FILE_BYTES: int = 2_000_000      # 2 MB
MAX_WRITE_FILE_BYTES: int = 2_000_000     # 2 MB
MAX_EDIT_INPUT_BYTES: int = 500_000       # 500 KB
MAX_DIRECTORY_ENTRIES: int = 200          # 200 entries per listing


class ReadWorkspaceFileTool(BaseTool):
    """Level 0 Tool: Safely reads a UTF-8 text file within the authorized worktree."""

    def __init__(self, context: DevelopmentContext) -> None:
        super().__init__(
            name="read_workspace_file",
            description="Read the contents of a text file inside the currently authorized isolated worktree.",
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
        self.context: DevelopmentContext = context

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        path_str = arguments.get("path", "").strip()
        try:
            target = self.context.validate_path_access(path_str)

            if not target.exists():
                raise FileNotFoundError(f"File not found within worktree: '{path_str}'.")

            if not target.is_file():
                raise IsADirectoryError(f"Target is a directory, not a regular file: '{path_str}'.")

            size = target.stat().st_size
            if size > MAX_READ_FILE_BYTES:
                raise FileLimitExceededError(
                    f"File '{path_str}' ({size} bytes) exceeds maximum read limit ({MAX_READ_FILE_BYTES} bytes)."
                )

            content = target.read_text(encoding="utf-8", errors="replace")
            return {
                "success": True,
                "path": path_str,
                "content": content,
                "size": len(content.encode("utf-8")),
                "lines": len(content.splitlines()),
            }

        except (
            WorkspaceSecurityError,
            DevelopmentError,
            FileNotFoundError,
            IsADirectoryError,
            FileLimitExceededError,
            GitMetadataAccessError,
        ) as exc:
            raise ToolValidationError(str(exc)) from exc


class ListWorkspaceDirectoryTool(BaseTool):
    """Level 0 Tool: Safely lists entries inside a directory within the authorized worktree."""

    def __init__(self, context: DevelopmentContext) -> None:
        super().__init__(
            name="list_workspace_directory",
            description="List directory contents inside the authorized worktree.",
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
        self.context: DevelopmentContext = context

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        path_str = arguments.get("path", "").strip()
        try:
            target = self.context.validate_path_access(path_str or ".", allow_root=True)

            if not target.exists():
                raise FileNotFoundError(f"Directory not found within worktree: '{path_str}'.")

            if not target.is_dir():
                raise NotADirectoryError(f"Target is not a directory: '{path_str}'.")

            entries: list[dict[str, Any]] = []
            with os.scandir(target) as it:
                for entry in it:
                    if len(entries) >= MAX_DIRECTORY_ENTRIES:
                        break
                    # Exclude internal Git metadata from listings
                    if entry.name.lower() == ".git":
                        continue
                    try:
                        stat_info = entry.stat()
                        entries.append({
                            "name": entry.name,
                            "type": "directory" if entry.is_dir() else "file",
                            "size_bytes": stat_info.st_size if entry.is_file() else None,
                        })
                    except OSError:
                        continue

            # Sort entries: directories first, then alphabetically
            entries.sort(key=lambda x: (x["type"] != "directory", x["name"].lower()))

            return {
                "success": True,
                "path": path_str or ".",
                "entries": entries,
                "count": len(entries),
            }

        except (
            WorkspaceSecurityError,
            DevelopmentError,
            FileNotFoundError,
            NotADirectoryError,
            GitMetadataAccessError,
        ) as exc:
            raise ToolValidationError(str(exc)) from exc


class WriteWorkspaceFileTool(BaseTool):
    """Level 2 Tool: Atomically writes content to a file inside the authorized worktree."""

    def __init__(
        self,
        context: DevelopmentContext,
        verification_engine: Optional[VerificationEngine] = None,
    ) -> None:
        super().__init__(
            name="write_workspace_file",
            description="Write text content to a file in the active isolated worktree. Requires Level 2 permission.",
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
        self.context: DevelopmentContext = context
        self.verification_engine: VerificationEngine = (
            verification_engine if verification_engine is not None else VerificationEngine()
        )

    def validate_input(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Validate input arguments allowing content up to MAX_WRITE_FILE_BYTES."""
        if not isinstance(arguments, dict):
            raise ToolValidationError(f"Tool arguments must be a dictionary, got {type(arguments).__name__}.")
        for k in ["path", "content"]:
            if k not in arguments:
                raise ToolValidationError(f"Missing required argument: '{k}'.")
        path_val = arguments.get("path")
        if not isinstance(path_val, str) or len(path_val) > 260:
            raise ToolValidationError("Argument 'path' must be a string <= 260 chars.")
        content_val = arguments.get("content")
        if not isinstance(content_val, str):
            raise ToolValidationError("Argument 'content' must be a string.")
        encoded_len = len(content_val.encode("utf-8"))
        if encoded_len > MAX_WRITE_FILE_BYTES:
            raise ToolValidationError(
                f"File content ({encoded_len} bytes) exceeds maximum write limit ({MAX_WRITE_FILE_BYTES} bytes)."
            )
        return arguments

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        path_str = arguments.get("path", "").strip()
        content = arguments.get("content", "")
        overwrite = bool(arguments.get("overwrite", True))

        if not isinstance(content, str):
            raise ToolValidationError("File content must be a string.")

        encoded_len = len(content.encode("utf-8"))
        if encoded_len > MAX_WRITE_FILE_BYTES:
            raise ToolValidationError(
                f"File content ({encoded_len} bytes) exceeds maximum write limit ({MAX_WRITE_FILE_BYTES} bytes)."
            )

        try:
            target = self.context.validate_path_access(path_str)
            self.context.validate_action_confirmation(self.name, path_str)

            active_plan = self.context.get_active_plan()
            if active_plan:
                p_status = str(
                    active_plan.status.value if hasattr(active_plan.status, "value") else active_plan.status
                ).lower()
                if p_status == "completed":
                    raise PlanNotApprovedError(
                        f"Cannot mutate workspace: Plan '{active_plan.id}' is COMPLETED. "
                        "Mutating tools are not permitted on completed plans."
                    )

            if target.exists() and not overwrite:
                raise WorkspaceSecurityError(
                    f"File '{path_str}' already exists and overwrite is set to False."
                )

            # Ensure parent directories exist within the worktree
            target.parent.mkdir(parents=True, exist_ok=True)

            # Atomic write pattern inside the authorized worktree
            temp_file = target.parent / f".tmp_{uuid.uuid4().hex[:8]}_{target.name}"
            try:
                with open(temp_file, "w", encoding="utf-8", newline="\n") as f:
                    f.write(content)
                    f.flush()
                    os.fsync(f.fileno())

                # Atomic replace
                temp_file.replace(target)
            finally:
                if temp_file.exists():
                    temp_file.unlink(missing_ok=True)

            # Run non-executing verification hook
            verification_data = self._run_verification(target, content)

            if verification_data.get("status") == "failed":
                return ToolResult.fail(
                    error=f"Verification failed: {verification_data.get('summary', 'Verification check failed.')}",
                    data={
                        "path": path_str,
                        "bytes_written": encoded_len,
                        "status": "verification_failed",
                        "verification": verification_data,
                    },
                )

            return {
                "success": True,
                "path": path_str,
                "bytes_written": encoded_len,
                "status": "written",
                "verification": verification_data,
            }

        except (
            WorkspaceSecurityError,
            DevelopmentError,
            FileLimitExceededError,
            GitMetadataAccessError,
        ) as exc:
            raise ToolValidationError(str(exc)) from exc

    def _run_verification(self, target_path: Path, content: str) -> dict[str, Any]:
        """Perform lightweight, non-executing verification on modified files."""
        ext = target_path.suffix.lower()
        if ext == ".py":
            res = self.verification_engine.run_verification(
                "python_syntax", content, context={"filename": str(target_path)}
            )
            return {
                "status": "passed" if res.passed else "failed",
                "verifier": "python_syntax",
                "summary": res.summary,
                "message": res.summary,
                "details": res.details,
            }
        elif ext == ".json":
            res = self.verification_engine.run_verification(
                "json_format", content, context={"filename": str(target_path)}
            )
            return {
                "status": "passed" if res.passed else "failed",
                "verifier": "json_format",
                "summary": res.summary,
                "message": res.summary,
                "details": res.details,
            }

        # Baseline file integrity check for other file types
        res = self.verification_engine.run_verification(
            "file_integrity", target_path, context={"filename": str(target_path)}
        )
        return {
            "status": "passed" if res.passed else "failed",
            "verifier": "file_integrity",
            "summary": res.summary,
            "message": res.summary,
            "details": res.details,
        }


class EditWorkspaceFileTool(BaseTool):
    """Level 2 Tool: Deterministically edits a file via exact match substitution."""

    def __init__(
        self,
        context: DevelopmentContext,
        verification_engine: Optional[VerificationEngine] = None,
    ) -> None:
        super().__init__(
            name="edit_workspace_file",
            description=(
                "Perform exact text replacement in a file within the active isolated worktree. "
                "Requires expected_replacements match count."
            ),
            autonomy_level=AutonomyLevel.LEVEL_2,
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "maxLength": 260},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                    "expected_replacements": {"type": "integer", "minimum": 1},
                },
                "required": ["path", "old_text", "new_text"],
                "additionalProperties": False,
            },
        )
        self.context: DevelopmentContext = context
        self.verification_engine: VerificationEngine = (
            verification_engine if verification_engine is not None else VerificationEngine()
        )

    def validate_input(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Validate edit arguments allowing strings up to MAX_EDIT_INPUT_BYTES."""
        if not isinstance(arguments, dict):
            raise ToolValidationError(f"Tool arguments must be a dictionary, got {type(arguments).__name__}.")
        for k in ["path", "old_text", "new_text"]:
            if k not in arguments:
                raise ToolValidationError(f"Missing required argument: '{k}'.")
        path_val = arguments.get("path")
        if not isinstance(path_val, str) or len(path_val) > 260:
            raise ToolValidationError("Argument 'path' must be a string <= 260 chars.")
        old_val = arguments.get("old_text")
        if not isinstance(old_val, str) or not old_val:
            raise ToolValidationError("Argument 'old_text' must be a non-empty string.")
        if len(old_val.encode("utf-8")) > MAX_EDIT_INPUT_BYTES:
            raise ToolValidationError(
                f"Argument 'old_text' exceeds maximum edit input limit ({MAX_EDIT_INPUT_BYTES} bytes)."
            )
        new_val = arguments.get("new_text")
        if not isinstance(new_val, str):
            raise ToolValidationError("Argument 'new_text' must be a string.")
        if len(new_val.encode("utf-8")) > MAX_EDIT_INPUT_BYTES:
            raise ToolValidationError(
                f"Argument 'new_text' exceeds maximum edit input limit ({MAX_EDIT_INPUT_BYTES} bytes)."
            )
        return arguments

    def _run(self, arguments: dict[str, Any]) -> dict[str, Any]:
        path_str = arguments.get("path", "").strip()
        old_text = arguments.get("old_text", "")
        new_text = arguments.get("new_text", "")
        expected_replacements = int(arguments.get("expected_replacements", 1))

        if not isinstance(old_text, str) or not old_text:
            raise ToolValidationError("'old_text' must be a non-empty string.")

        if not isinstance(new_text, str):
            raise ToolValidationError("'new_text' must be a string.")

        if expected_replacements < 1:
            raise ToolValidationError("'expected_replacements' must be >= 1.")

        if len(old_text.encode("utf-8")) > MAX_EDIT_INPUT_BYTES:
            raise ToolValidationError(
                f"'old_text' exceeds maximum edit input limit ({MAX_EDIT_INPUT_BYTES} bytes)."
            )

        if len(new_text.encode("utf-8")) > MAX_EDIT_INPUT_BYTES:
            raise ToolValidationError(
                f"'new_text' exceeds maximum edit input limit ({MAX_EDIT_INPUT_BYTES} bytes)."
            )

        try:
            target = self.context.validate_path_access(path_str)
            self.context.validate_action_confirmation(self.name, path_str)

            active_plan = self.context.get_active_plan()
            if active_plan:
                p_status = str(
                    active_plan.status.value if hasattr(active_plan.status, "value") else active_plan.status
                ).lower()
                if p_status == "completed":
                    raise PlanNotApprovedError(
                        f"Cannot mutate workspace: Plan '{active_plan.id}' is COMPLETED. "
                        "Mutating tools are not permitted on completed plans."
                    )

            if not target.exists():
                raise FileNotFoundError(f"File not found within worktree: '{path_str}'.")

            if not target.is_file():
                raise IsADirectoryError(f"Target is a directory, not a regular file: '{path_str}'.")

            current_size = target.stat().st_size
            if current_size > MAX_READ_FILE_BYTES:
                raise FileLimitExceededError(
                    f"File '{path_str}' ({current_size} bytes) exceeds maximum read limit ({MAX_READ_FILE_BYTES} bytes)."
                )

            current_content = target.read_text(encoding="utf-8", errors="replace")

            # Count occurrences of old_text
            actual_count = current_content.count(old_text)
            if actual_count != expected_replacements:
                raise EditConflictError(
                    f"Edit rejected for '{path_str}': Expected {expected_replacements} replacement(s) "
                    f"of target text, but found {actual_count} match(es)."
                )

            # Perform substitution
            new_content = current_content.replace(old_text, new_text, expected_replacements)
            new_bytes = len(new_content.encode("utf-8"))
            if new_bytes > MAX_WRITE_FILE_BYTES:
                raise FileLimitExceededError(
                    f"Resulting file size ({new_bytes} bytes) exceeds limit ({MAX_WRITE_FILE_BYTES} bytes)."
                )

            # Atomic write pattern inside the worktree
            temp_file = target.parent / f".tmp_{uuid.uuid4().hex[:8]}_{target.name}"
            try:
                with open(temp_file, "w", encoding="utf-8", newline="\n") as f:
                    f.write(new_content)
                    f.flush()
                    os.fsync(f.fileno())

                temp_file.replace(target)
            finally:
                if temp_file.exists():
                    temp_file.unlink(missing_ok=True)

            # Run non-executing verification hook
            verification_data = self._run_verification(target, new_content)

            if verification_data.get("status") == "failed":
                return ToolResult.fail(
                    error=f"Verification failed: {verification_data.get('summary', 'Verification check failed.')}",
                    data={
                        "path": path_str,
                        "replacements": actual_count,
                        "bytes_written": new_bytes,
                        "status": "verification_failed",
                        "verification": verification_data,
                    },
                )

            return {
                "success": True,
                "path": path_str,
                "replacements": actual_count,
                "bytes_written": new_bytes,
                "status": "edited",
                "verification": verification_data,
            }

        except (
            WorkspaceSecurityError,
            DevelopmentError,
            FileNotFoundError,
            IsADirectoryError,
            FileLimitExceededError,
            GitMetadataAccessError,
            EditConflictError,
        ) as exc:
            raise ToolValidationError(str(exc)) from exc

    def _run_verification(self, target_path: Path, content: str) -> dict[str, Any]:
        """Perform lightweight, non-executing verification on edited files."""
        ext = target_path.suffix.lower()
        if ext == ".py":
            res = self.verification_engine.run_verification(
                "python_syntax", content, context={"filename": str(target_path)}
            )
            return {
                "status": "passed" if res.passed else "failed",
                "verifier": "python_syntax",
                "summary": res.summary,
                "message": res.summary,
                "details": res.details,
            }
        elif ext == ".json":
            res = self.verification_engine.run_verification(
                "json_format", content, context={"filename": str(target_path)}
            )
            return {
                "status": "passed" if res.passed else "failed",
                "verifier": "json_format",
                "summary": res.summary,
                "message": res.summary,
                "details": res.details,
            }

        res = self.verification_engine.run_verification(
            "file_integrity", target_path, context={"filename": str(target_path)}
        )
        return {
            "status": "passed" if res.passed else "failed",
            "verifier": "file_integrity",
            "summary": res.summary,
            "message": res.summary,
            "details": res.details,
        }


class GetWorkspaceDiffTool(BaseTool):
    """Level 0 Tool: Safely retrieves unified diff of modifications made inside the authorized worktree."""

    def __init__(self, context: DevelopmentContext) -> None:
        super().__init__(
            name="get_workspace_diff",
            description="Show differences and file modifications made inside the authorized isolated worktree.",
            autonomy_level=AutonomyLevel.LEVEL_0,
            input_schema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional relative path to inspect diff for a specific file. Omit for entire worktree.",
                        "default": "",
                    }
                },
                "additionalProperties": False,
            },
        )
        self.context: DevelopmentContext = context

    def _run(self, arguments: dict[str, Any]) -> Any:
        path_arg = arguments.get("path", "")
        clean_rel = path_arg.strip() if isinstance(path_arg, str) and path_arg.strip() else None

        # Verify active isolation context and path jailing if path is provided
        ws_root = self.context.get_active_workspace()
        if clean_rel:
            self.context.validate_path_access(clean_rel, allow_root=False)

        git_mgr = getattr(self.context.isolation_manager, "git_manager", None)
        if git_mgr and hasattr(git_mgr, "get_worktree_diff"):
            diff_data = git_mgr.get_worktree_diff(ws_root, relative_file_path=clean_rel)
        else:
            diff_data = {
                "files_changed": [],
                "lines_added": 0,
                "lines_removed": 0,
                "diff": "",
                "summary": "No git manager available for worktree diff.",
            }

        return {
            "success": True,
            **diff_data,
        }

