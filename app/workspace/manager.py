"""Authorized Workspace boundary manager for KRIS AI.

Enforces strict directory containment, preventing path traversal (../), absolute-path escape,
symlink escape, and unauthorized writes or deletions outside the authorized workspace root.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

MAX_READ_BYTES = 2_000_000  # 2 MB max file read limit
MAX_DIR_ENTRIES = 200       # Maximum directory entries per listing


class WorkspaceSecurityError(Exception):
    """Raised when a path access attempts to escape the authorized workspace."""
    pass


class WorkspacePermissionError(Exception):
    """Raised when an action (e.g. write, delete) is attempted without explicit permission."""
    pass


class WorkspaceManager:
    """Controls filesystem access within an explicitly designated project workspace directory.
    
    Security & Architecture Guarantees:
    - Path Jail / Containment: All resolved paths must reside strictly within self.root_path.
    - Path Traversal Defense: Blocks '../', '..\\', null bytes, and raw absolute escapes.
    - Symlink Traversal Defense: Resolves symlinks to verify target is within root.
    - Permission Separation: Write and delete operations are disabled by default.
    - Bounded I/O: Implements file size and directory entry limits to prevent memory DoS.
    """

    def __init__(
        self,
        root_path: str | Path,
        allow_write: bool = False,
        allow_delete: bool = False,
    ) -> None:
        """Initialize WorkspaceManager with an authorized root directory.
        
        Args:
            root_path: Directory path defining the workspace boundary.
            allow_write: Whether modifying/creating files is permitted. Defaults to False.
            allow_delete: Whether deleting files is permitted. Defaults to False.
            
        Raises:
            WorkspaceSecurityError: If root_path does not exist or is not a directory.
        """
        raw_path = Path(root_path)
        if not raw_path.exists() or not raw_path.is_dir():
            raise WorkspaceSecurityError(
                f"Authorized workspace directory does not exist or is not a directory: '{root_path}'."
            )

        self.root_path: Path = raw_path.resolve()
        self.allow_write: bool = allow_write
        self.allow_delete: bool = allow_delete

    def resolve_safe_path(self, relative_path: str) -> Path:
        """Validate and resolve a path string strictly within the workspace boundary.
        
        Raises:
            WorkspaceSecurityError: If path contains null bytes, invalid syntax, or escapes root.
        """
        if not relative_path or not isinstance(relative_path, str):
            raise WorkspaceSecurityError("Workspace path must be a non-empty string.")

        if "\0" in relative_path:
            raise WorkspaceSecurityError("Null byte injection detected in workspace path.")

        cleaned = relative_path.strip()

        # Combine root with relative path and resolve symlinks & dots
        try:
            # Handle Windows/POSIX absolute paths gracefully by treating as relative to root
            # or resolving candidate directly
            candidate = (self.root_path / cleaned).resolve()
        except Exception as exc:
            raise WorkspaceSecurityError(f"Failed to resolve workspace path: {exc}") from exc

        # Strict containment check
        if candidate != self.root_path and self.root_path not in candidate.parents:
            raise WorkspaceSecurityError(
                f"Access Denied: Path '{relative_path}' resolves outside the authorized workspace."
            )

        return candidate

    def read_file(self, relative_path: str, max_bytes: int = MAX_READ_BYTES) -> str:
        """Read text contents of a file inside the workspace safely."""
        target = self.resolve_safe_path(relative_path)

        if not target.exists():
            raise FileNotFoundError(f"File not found within workspace: '{relative_path}'.")

        if not target.is_file():
            raise IsADirectoryError(f"Target is a directory, not a file: '{relative_path}'.")

        file_size = target.stat().st_size
        bounded_bytes = min(max_bytes, MAX_READ_BYTES)
        if file_size > bounded_bytes:
            raise WorkspaceSecurityError(
                f"File '{relative_path}' ({file_size} bytes) exceeds maximum read limit ({bounded_bytes} bytes)."
            )

        try:
            return target.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            raise WorkspaceSecurityError(f"Error reading file '{relative_path}': {exc}") from exc

    def list_directory(
        self, relative_path: str = "", max_entries: int = MAX_DIR_ENTRIES
    ) -> list[dict[str, Any]]:
        """List files and folders within a directory in the authorized workspace."""
        target = self.resolve_safe_path(relative_path) if relative_path else self.root_path

        if not target.exists():
            raise FileNotFoundError(f"Directory not found within workspace: '{relative_path}'.")

        if not target.is_dir():
            raise NotADirectoryError(f"Target is not a directory: '{relative_path}'.")

        entries: list[dict[str, Any]] = []
        bounded_max = min(max_entries, MAX_DIR_ENTRIES)

        try:
            with os.scandir(target) as it:
                for entry in it:
                    if len(entries) >= bounded_max:
                        break
                    try:
                        stat_info = entry.stat()
                        entries.append({
                            "name": entry.name,
                            "is_dir": entry.is_dir(),
                            "size_bytes": stat_info.st_size if entry.is_file() else None,
                            "path": str(Path(entry.path).relative_to(self.root_path)),
                        })
                    except OSError:
                        continue
        except Exception as exc:
            raise WorkspaceSecurityError(f"Failed to scan directory '{relative_path}': {exc}") from exc

        # Sort entries: directories first, then alphabetical
        entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return entries

    def write_file(self, relative_path: str, content: str, overwrite: bool = False) -> int:
        """Write content to a file inside the authorized workspace.
        
        Requires self.allow_write == True.
        """
        if not self.allow_write:
            raise WorkspacePermissionError(
                "Write access denied: Workspace is currently configured with read-only permissions."
            )

        if not isinstance(content, str):
            raise WorkspaceSecurityError("File content must be a string.")

        target = self.resolve_safe_path(relative_path)

        if target.exists() and not overwrite:
            raise WorkspaceSecurityError(
                f"File '{relative_path}' already exists and overwrite is set to False."
            )

        # Ensure parent directory exists within workspace
        target.parent.mkdir(parents=True, exist_ok=True)

        try:
            target.write_text(content, encoding="utf-8")
            return len(content.encode("utf-8"))
        except Exception as exc:
            raise WorkspaceSecurityError(f"Error writing to file '{relative_path}': {exc}") from exc

    def delete_file(self, relative_path: str) -> bool:
        """Delete a file inside the authorized workspace.
        
        Requires self.allow_delete == True.
        """
        if not self.allow_delete:
            raise WorkspacePermissionError(
                "Delete access denied: Workspace does not permit file deletion."
            )

        target = self.resolve_safe_path(relative_path)

        # Prevent deleting the workspace root itself
        if target == self.root_path:
            raise WorkspaceSecurityError("Cannot delete the workspace root directory.")

        if not target.exists():
            return False

        if target.is_dir():
            raise WorkspaceSecurityError(
                f"Cannot delete directory '{relative_path}' using delete_file."
            )

        try:
            target.unlink()
            return True
        except Exception as exc:
            raise WorkspaceSecurityError(f"Error deleting file '{relative_path}': {exc}") from exc
