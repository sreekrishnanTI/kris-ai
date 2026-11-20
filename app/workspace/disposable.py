"""Disposable Workspace management for KRIS AI.

Provides isolated, ephemeral task workspaces within an authorized parent project directory,
supporting a strict lifecycle (CREATE -> USE -> VERIFY -> KEEP / DISCARD) to prevent
untested modifications from directly mutating the main project workspace.
"""

from __future__ import annotations

import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from app.verification.base import VerificationResult
from app.verification.verifiers import VerificationEngine
from app.workspace.manager import (
    WorkspaceManager,
    WorkspacePermissionError,
    WorkspaceSecurityError,
)

DEFAULT_WORKSPACES_REL_PATH = ".kris/workspaces"


def format_size_bytes(bytes_total: Optional[int]) -> str:
    """Format a byte count into a concise, human-readable string."""
    if bytes_total is None:
        return "unknown"
    if bytes_total < 1024:
        return f"{bytes_total} B"
    if bytes_total < 1024 * 1024:
        return f"{bytes_total / 1024:.1f} KB"
    if bytes_total < 1024 * 1024 * 1024:
        return f"{bytes_total / (1024 * 1024):.1f} MB"
    return f"{bytes_total / (1024 * 1024 * 1024):.1f} GB"


class WorkspaceLifecycleState(str, Enum):
    """Lifecycle states for a disposable task workspace."""
    CREATED = "created"
    ACTIVE = "active"
    IN_USE = "active"
    VERIFIED = "verified"
    KEPT = "kept"
    DISCARDED = "discarded"


@dataclass
class DisposableWorkspace:
    """An isolated working directory bound to a specific task.
    
    Security & Architecture Guarantees:
    - Path Containment: All read, write, and list operations are jailed within self.root_path.
    - Lifecycle Tracking: Records state transitions (CREATED, ACTIVE, VERIFIED, KEPT, DISCARDED).
    - Verification Coupling: Can be evaluated against VerificationEngine before keeping or discarding.
    """
    workspace_id: str
    task_id: str
    root_path: Path
    state: WorkspaceLifecycleState = WorkspaceLifecycleState.CREATED
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    metadata: dict[str, Any] = field(default_factory=dict)
    _manager: WorkspaceManager = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.root_path = Path(self.root_path).resolve()
        # Initialize internal manager allowing write and delete within this isolated jail
        self._manager = WorkspaceManager(
            root_path=self.root_path,
            allow_write=True,
            allow_delete=True,
        )

    @property
    def id(self) -> str:
        """Convenience alias for workspace_id."""
        return self.workspace_id

    def resolve_safe_path(self, relative_path: str) -> Path:
        """Resolve a relative path safely inside this disposable workspace."""
        return self._manager.resolve_safe_path(relative_path)

    def read_file(self, relative_path: str, max_bytes: int = 2_000_000) -> str:
        """Read a file safely inside this disposable workspace."""
        return self._manager.read_file(relative_path, max_bytes=max_bytes)

    def write_file(self, relative_path: str, content: str, overwrite: bool = True) -> int:
        """Write content to a file inside this disposable workspace."""
        bytes_written = self._manager.write_file(relative_path, content, overwrite=overwrite)
        if self.state == WorkspaceLifecycleState.CREATED:
            self.state = WorkspaceLifecycleState.ACTIVE
            self.updated_at = datetime.now(timezone.utc).isoformat()
        return bytes_written

    def list_directory(self, relative_path: str = "") -> list[dict[str, Any]]:
        """List files inside this disposable workspace."""
        return self._manager.list_directory(relative_path)

    def delete_file(self, relative_path: str) -> bool:
        """Delete a file safely inside this disposable workspace."""
        return self._manager.delete_file(relative_path)

    def file_exists(self, relative_path: str) -> bool:
        """Check if a relative path exists inside this workspace."""
        try:
            return self.resolve_safe_path(relative_path).exists()
        except WorkspaceSecurityError:
            return False

    def verify_file(
        self,
        relative_path: str,
        verifier_name: str,
        engine: VerificationEngine,
    ) -> VerificationResult:
        """Evaluate a file within this workspace against a registered verifier."""
        target_path = self.resolve_safe_path(relative_path)
        content = self.read_file(relative_path)

        result = engine.run_verification(
            verifier_name=verifier_name,
            target=content,
            target_id=f"{self.workspace_id}:{relative_path}",
            context={"filename": str(target_path), "path": str(target_path)},
        )

        if result.passed:
            self.state = WorkspaceLifecycleState.VERIFIED
            self.updated_at = datetime.now(timezone.utc).isoformat()

        return result

    def mark_verified(self) -> None:
        """Explicitly transition workspace to VERIFIED status."""
        self.state = WorkspaceLifecycleState.VERIFIED
        self.updated_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict[str, Any]:
        """Serialize workspace metadata to dictionary."""
        return {
            "workspace_id": self.workspace_id,
            "task_id": self.task_id,
            "root_path": str(self.root_path),
            "state": self.state.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }


class DisposableWorkspaceManager:
    """Manages lifecycle and containment for all disposable task workspaces.
    
    Security & Architecture Guarantees:
    - Root Separation: Manages isolated task workspaces inside an authorized parent location (e.g. .kris/workspaces).
    - Containment Enforcement: Deletions and path resolutions are strictly jailed to the workspaces directory.
    - Path Traversal Defense: Blocks any escape attempts outside the disposable workspaces container.
    - Cleanup Safety: Prohibits deleting the project root or the parent project workspace.
    """

    def __init__(
        self,
        parent_root: str | Path,
        base_dir_name: str = DEFAULT_WORKSPACES_REL_PATH,
    ) -> None:
        raw_parent = Path(parent_root).resolve()
        if not raw_parent.exists() or not raw_parent.is_dir():
            raise WorkspaceSecurityError(
                f"Parent workspace root does not exist or is not a directory: '{parent_root}'."
            )

        self.parent_root: Path = raw_parent
        self.workspaces_base_dir: Path = (self.parent_root / base_dir_name).resolve()

        # Security check: workspaces_base_dir must reside within parent_root
        if (
            self.workspaces_base_dir != self.parent_root
            and self.parent_root not in self.workspaces_base_dir.parents
        ):
            raise WorkspaceSecurityError(
                f"Workspaces directory '{self.workspaces_base_dir}' escapes parent root '{self.parent_root}'."
            )

        self.workspaces_base_dir.mkdir(parents=True, exist_ok=True)
        self._workspaces: dict[str, DisposableWorkspace] = {}

    def create_workspace(
        self,
        task_id: str = "default_task",
        metadata: Optional[dict[str, Any]] = None,
    ) -> DisposableWorkspace:
        """Create an isolated, ephemeral workspace directory for a task."""
        if not task_id or not isinstance(task_id, str):
            raise WorkspaceSecurityError("task_id must be a non-empty string.")

        # Sanitize task_id to prevent directory traversal in name
        clean_task_id = re.sub(r"[^A-Za-z0-9_-]", "_", task_id.strip())[:32]
        if not clean_task_id:
            clean_task_id = "task"

        ws_id = f"ws_task_{clean_task_id}_{uuid.uuid4().hex[:8]}"
        target_dir = (self.workspaces_base_dir / ws_id).resolve()

        # Strict containment verification
        if not target_dir.is_relative_to(self.workspaces_base_dir):
            raise WorkspaceSecurityError(
                f"Workspace path breakout detected during creation: '{ws_id}'."
            )

        target_dir.mkdir(parents=True, exist_ok=True)

        workspace = DisposableWorkspace(
            workspace_id=ws_id,
            task_id=task_id.strip(),
            root_path=target_dir,
            metadata=metadata or {},
        )
        self._workspaces[ws_id] = workspace
        return workspace

    def get_workspace(self, workspace_id: str) -> Optional[DisposableWorkspace]:
        """Retrieve an active workspace by ID."""
        if not workspace_id or not isinstance(workspace_id, str):
            return None

        # Check in-memory registry first
        if workspace_id in self._workspaces:
            ws = self._workspaces[workspace_id]
            if ws.root_path.exists():
                return ws

        # Check on-disk existence within workspaces_base_dir
        clean_id = workspace_id.strip()
        candidate = (self.workspaces_base_dir / clean_id).resolve()
        if candidate.exists() and candidate.is_dir() and candidate.is_relative_to(self.workspaces_base_dir):
            ws = DisposableWorkspace(
                workspace_id=clean_id,
                task_id=clean_id,
                root_path=candidate,
            )
            self._workspaces[clean_id] = ws
            return ws

        return None

    def list_workspaces(self) -> list[dict[str, Any]]:
        """List all active or registered disposable workspaces."""
        results: list[dict[str, Any]] = []
        for ws in list(self._workspaces.values()):
            if ws.root_path.exists() and ws.state != WorkspaceLifecycleState.DISCARDED:
                results.append(ws.to_dict())
        return results

    def keep_workspace(self, workspace_id: str, reason: str = "") -> DisposableWorkspace:
        """Mark a workspace as KEPT so it is preserved for debugging."""
        ws = self.get_workspace(workspace_id)
        if not ws:
            raise WorkspaceSecurityError(f"Workspace '{workspace_id}' not found.")

        ws.state = WorkspaceLifecycleState.KEPT
        if reason:
            ws.metadata["keep_reason"] = reason
        ws.updated_at = datetime.now(timezone.utc).isoformat()
        return ws

    def measure_workspace(
        self,
        workspace_id: str,
        max_files: int = 1000,
        max_depth: int = 10,
    ) -> tuple[Optional[int], Optional[int]]:
        """Safely measure file count and byte size of a workspace directory.

        Guarantees:
        - Bounded traversal: stops at max_files or max_depth.
        - Never executes workspace code or opens file contents.
        - Never follows symlinks.
        - Handles permission errors and inaccessible files gracefully.
        - Rejects path traversal and containment violations.

        Returns:
            tuple[Optional[int], Optional[int]]: (file_count, size_bytes) or (None, None) on security/validation error.
        """
        if not workspace_id or not isinstance(workspace_id, str):
            return None, None

        clean_id = workspace_id.strip()
        if ".." in clean_id or "/" in clean_id or "\\" in clean_id or "\0" in clean_id:
            return None, None

        raw_dir = self.workspaces_base_dir / clean_id
        if raw_dir.is_symlink():
            resolved = raw_dir.resolve()
            if not resolved.is_relative_to(self.workspaces_base_dir) or resolved == self.parent_root:
                return None, None

        target_dir = raw_dir.resolve()
        if (
            target_dir == self.workspaces_base_dir
            or target_dir == self.parent_root
            or not target_dir.is_relative_to(self.workspaces_base_dir)
        ):
            return None, None

        if not target_dir.exists() or not target_dir.is_dir():
            return 0, 0

        files_counted = 0
        bytes_total = 0
        stack: list[tuple[Path, int]] = [(target_dir, 0)]

        while stack and files_counted < max_files:
            curr_dir, depth = stack.pop()
            if depth > max_depth:
                continue
            try:
                with os.scandir(curr_dir) as entries:
                    for entry in entries:
                        try:
                            # Never follow symlinks
                            if entry.is_symlink():
                                continue
                            if entry.is_file(follow_symlinks=False):
                                files_counted += 1
                                try:
                                    bytes_total += entry.stat(follow_symlinks=False).st_size
                                except (OSError, PermissionError):
                                    pass
                                if files_counted >= max_files:
                                    break
                            elif entry.is_dir(follow_symlinks=False):
                                stack.append((Path(entry.path), depth + 1))
                        except (OSError, PermissionError):
                            continue
            except (OSError, PermissionError):
                continue

        return files_counted, bytes_total

    def list_disk_workspaces(self) -> list[str]:
        """Safely list workspace directory names present inside workspaces_base_dir.

        Ignores symlinks pointing outside the workspace container or invalid directory names.
        """
        if not self.workspaces_base_dir.exists():
            return []

        disk_workspaces: list[str] = []
        try:
            with os.scandir(self.workspaces_base_dir) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            candidate_path = Path(entry.path).resolve()
                            if (
                                candidate_path.is_relative_to(self.workspaces_base_dir)
                                and candidate_path != self.workspaces_base_dir
                                and candidate_path != self.parent_root
                            ):
                                disk_workspaces.append(entry.name)
                    except (OSError, PermissionError):
                        continue
        except (OSError, PermissionError):
            return []

        return sorted(disk_workspaces)

    def discard_workspace(self, workspace_id: str) -> bool:
        """Discard and safely delete an isolated disposable workspace directory."""
        return self.cleanup_workspace(workspace_id, force=True)

    def cleanup_workspace(self, workspace_id: str, force: bool = False) -> bool:
        """Safely delete an isolated disposable workspace directory.
        
        Security Guarantee:
            Never deletes outside self.workspaces_base_dir. Prohibits deleting
            parent_root or the workspaces directory itself. Rejects symlink escapes.
        """
        if not workspace_id or not isinstance(workspace_id, str):
            return False

        clean_id = workspace_id.strip()

        # Reject path traversal tokens in workspace_id
        if ".." in clean_id or "/" in clean_id or "\\" in clean_id or "\0" in clean_id or clean_id == ".":
            raise WorkspaceSecurityError(
                f"Path traversal detected in workspace cleanup identifier: '{clean_id}'."
            )

        raw_target = self.workspaces_base_dir / clean_id
        if raw_target.is_symlink():
            resolved_target = raw_target.resolve()
            if not resolved_target.is_relative_to(self.workspaces_base_dir) or resolved_target == self.parent_root:
                raise WorkspaceSecurityError(
                    f"Symlink escape detected in workspace cleanup: '{clean_id}' points outside container."
                )
            raw_target.unlink()
            if clean_id in self._workspaces:
                del self._workspaces[clean_id]
            return True

        target_dir = raw_target.resolve()

        # CRITICAL SAFETY CHECKS
        if (
            clean_id == self.workspaces_base_dir.name
            or clean_id == self.parent_root.name
            or target_dir == self.workspaces_base_dir
            or target_dir == self.parent_root
            or not target_dir.is_relative_to(self.workspaces_base_dir)
        ):
            raise WorkspaceSecurityError(
                f"Cleanup containment violation: Target path '{target_dir}' is not a contained disposable workspace."
            )

        if not target_dir.exists():
            ws = self.get_workspace(clean_id)
            if ws:
                ws.state = WorkspaceLifecycleState.DISCARDED
                ws.updated_at = datetime.now(timezone.utc).isoformat()
            if clean_id in self._workspaces:
                del self._workspaces[clean_id]
            return True

        # If kept and not forced, preserve for debugging
        ws = self.get_workspace(clean_id)
        if ws and ws.state == WorkspaceLifecycleState.KEPT and not force:
            return False

        try:
            shutil.rmtree(target_dir)
            if ws:
                ws.state = WorkspaceLifecycleState.DISCARDED
                ws.updated_at = datetime.now(timezone.utc).isoformat()
            if clean_id in self._workspaces:
                del self._workspaces[clean_id]
            return True
        except Exception as exc:
            raise WorkspaceSecurityError(
                f"Failed to cleanup workspace '{clean_id}': {exc}"
            ) from exc

    def cleanup_all_workspaces(self, include_kept: bool = False) -> int:
        """Safely remove all disposable task workspaces within the managed base directory.
        
        Returns:
            int: Number of workspaces cleaned up.
        """
        cleaned_count = 0
        if not self.workspaces_base_dir.exists():
            return 0

        for child in list(self.workspaces_base_dir.iterdir()):
            if child.is_dir() and child.name.startswith("ws_task_"):
                try:
                    if self.cleanup_workspace(child.name, force=include_kept):
                        cleaned_count += 1
                except Exception:
                    continue

        return cleaned_count

    def cleanup_all(self, include_kept: bool = False) -> int:
        """Convenience alias for cleanup_all_workspaces."""
        return self.cleanup_all_workspaces(include_kept=include_kept)

    def _safe_delete_workspace(self, target_path: Path) -> None:
        """Internal containment guard verifying a path is strictly inside workspaces_base_dir before deletion."""
        resolved = Path(target_path).resolve()
        if (
            resolved == self.workspaces_base_dir
            or resolved == self.parent_root
            or not resolved.is_relative_to(self.workspaces_base_dir)
        ):
            raise WorkspaceSecurityError(
                f"Cleanup containment violation: Target path '{resolved}' escapes managed workspace boundary."
            )
        if resolved.exists():
            shutil.rmtree(resolved)
