"""Git abstraction and repository boundary manager for KRIS AI (Phase 4 Step 2).

Provides a strictly controlled, high-level interface over Git repository operations.
Security Guarantees:
- Zero raw shell or arbitrary Git command execution.
- LLM cannot execute arbitrary Git commands.
- Protected branches (main/master) cannot be deleted, modified, or rewritten.
- Branch names are validated against safe deterministic patterns.
"""

from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Optional

import git
from git.exc import GitCommandError, InvalidGitRepositoryError, NoSuchPathError

from app.git.exceptions import (
    BranchError,
    BranchExistsError,
    BranchNameInvalidError,
    GitIsolationError,
    MainBranchProtectionError,
    RepositoryDirtyError,
    RepositoryNotFoundError,
    WorktreeError,
)
from app.git.models import GitRepositoryStatus

PROTECTED_BRANCHES: frozenset[str] = frozenset(
    {"main", "master", "develop", "trunk", "head", "release"}
)

SAFE_BRANCH_PATTERN = re.compile(r"^kris/task_[a-zA-Z0-9_-]{1,64}$")

FORBIDDEN_BRANCH_TOKENS = (
    "--",
    "..",
    "/.",
    "./",
    ";",
    "&",
    "|",
    "$",
    "`",
    "\\",
    " ",
    "\t",
    "\n",
    "\r",
    "~",
    "^",
    ":",
    "?",
    "*",
    "[",
    "@{",
)


class GitManager:
    """Encapsulates Git repository operations within strict safety boundaries.
    
    Architectural Rules:
    - Never exposes arbitrary Git commands or shell access.
    - Only trusted internal application methods can invoke Git routines.
    - Protected branches are unconditionally immune to deletion or disruption.
    """

    def __init__(self, project_root: str | Path) -> None:
        self.project_root: Path = Path(project_root).resolve()
        self._repo: Optional[git.Repo] = None

    @classmethod
    def generate_branch_name(cls, task_id: str) -> str:
        """Deterministically derive a safe Git branch name from a task identifier."""
        clean_id = re.sub(r"[^a-zA-Z0-9_-]", "_", str(task_id or "").strip())
        clean_id = clean_id.strip("-._")[:32]
        if not clean_id:
            clean_id = uuid.uuid4().hex[:10]
        return f"kris/task_{clean_id}"

    @classmethod
    def validate_branch_name(cls, branch_name: str) -> None:
        """Validate branch name against security invariants and injection patterns.
        
        Raises:
            BranchNameInvalidError: If branch name violates pattern or contains injection tokens.
        """
        if not branch_name or not isinstance(branch_name, str):
            raise BranchNameInvalidError("Branch name must be a non-empty string.")

        clean_name = branch_name.strip()
        if not SAFE_BRANCH_PATTERN.match(clean_name):
            raise BranchNameInvalidError(
                f"Security Policy Violation: Branch name '{clean_name}' does not match "
                "required pattern '^kris/task_[a-zA-Z0-9_-]{1,64}$'."
            )

        for token in FORBIDDEN_BRANCH_TOKENS:
            if token in clean_name:
                raise BranchNameInvalidError(
                    f"Security Policy Violation: Branch name '{clean_name}' contains forbidden token '{token}'."
                )

    def is_protected_branch(self, branch_name: str) -> bool:
        """Check if branch name belongs to protected repository branches."""
        if not branch_name:
            return False
        clean = branch_name.strip().lower()
        if clean in PROTECTED_BRANCHES:
            return True
        # Check standard prefix/suffix variations (e.g. refs/heads/master, origin/main)
        parts = clean.split("/")
        return bool(set(parts) & PROTECTED_BRANCHES)

    def detect_repository(self) -> bool:
        """Check if project_root is an initialized Git repository without modifying it."""
        try:
            if not self.project_root.exists() or not self.project_root.is_dir():
                return False
            git.Repo(self.project_root)
            return True
        except (InvalidGitRepositoryError, NoSuchPathError):
            return False

    def get_repository(self) -> git.Repo:
        """Retrieve the active GitPython Repo instance, raising RepositoryNotFoundError if missing."""
        if self._repo is not None:
            return self._repo

        try:
            self._repo = git.Repo(self.project_root)
            return self._repo
        except (InvalidGitRepositoryError, NoSuchPathError) as err:
            raise RepositoryNotFoundError(
                f"Project directory is not a Git repository: '{self.project_root}'."
            ) from err

    def get_current_branch(self) -> str:
        """Retrieve the name of the currently active branch."""
        repo = self.get_repository()
        try:
            return repo.active_branch.name
        except TypeError:
            # Handle detached HEAD state
            return "DETACHED_HEAD"

    def get_repository_status(self) -> GitRepositoryStatus:
        """Inspect working tree cleanliness before permitting isolation operations.
        
        Returns:
            GitRepositoryStatus: Structured report of working tree state.
        """
        repo = self.get_repository()
        current_branch = self.get_current_branch()

        try:
            # Check untracked files outside .gitignore (ignoring KRIS internal workspaces)
            untracked = [
                u for u in repo.untracked_files
                if not u.startswith(".kris") and not u.startswith(".kris/") and not u.startswith(".kris\\")
            ]
            has_untracked = len(untracked) > 0

            # Check modified tracked files in working directory
            unstaged_diff = repo.index.diff(None)
            has_modified = len(unstaged_diff) > 0

            # Check staged changes
            has_staged = False
            try:
                if repo.head.is_valid():
                    staged_diff = repo.index.diff("HEAD")
                    has_staged = len(staged_diff) > 0
            except Exception:
                has_staged = False

            is_clean = not (has_untracked or has_modified or has_staged)

            summary_parts = []
            if has_modified:
                summary_parts.append(f"{len(unstaged_diff)} modified file(s)")
            if has_untracked:
                summary_parts.append(f"{len(untracked)} untracked file(s)")
            if has_staged:
                summary_parts.append("staged index changes")

            summary = ", ".join(summary_parts) if summary_parts else "Working tree clean."

            return GitRepositoryStatus(
                is_clean=is_clean,
                current_branch=current_branch,
                has_untracked_files=has_untracked,
                has_modified_files=has_modified,
                has_staged_files=has_staged,
                uncommitted_summary=summary,
            )
        except Exception as err:
            raise GitIsolationError(f"Failed to inspect Git repository status: {err}") from err

    def branch_exists(self, branch_name: str) -> bool:
        """Check if a branch exists locally in the repository."""
        self.validate_branch_name(branch_name)
        repo = self.get_repository()
        return branch_name in [h.name for h in repo.heads]

    def create_branch(self, branch_name: str, start_point: Optional[str] = None) -> str:
        """Create a dedicated KRIS task branch from a start point (defaults to active branch/HEAD).
        
        Args:
            branch_name: Safe branch name matching pattern (e.g. kris/task_123).
            start_point: Optional commit or branch name to branch off from.
            
        Returns:
            str: The created branch name.
            
        Raises:
            BranchExistsError: If the branch already exists.
            BranchNameInvalidError: If branch name violates security format.
        """
        self.validate_branch_name(branch_name)
        repo = self.get_repository()

        if self.branch_exists(branch_name):
            raise BranchExistsError(
                f"Branch '{branch_name}' already exists in the repository. "
                "Collision prevented; will not overwrite existing work."
            )

        try:
            source = start_point if start_point else repo.active_branch
            repo.create_head(branch_name, commit=source)
            return branch_name
        except Exception as err:
            raise BranchError(f"Failed to create branch '{branch_name}': {err}") from err

    def delete_branch(self, branch_name: str, force: bool = False) -> None:
        """Delete a task branch, enforcing main branch protection.
        
        Args:
            branch_name: Name of branch to delete.
            force: Force deletion even if not fully merged.
            
        Raises:
            MainBranchProtectionError: If attempting to delete main/master.
        """
        if self.is_protected_branch(branch_name):
            raise MainBranchProtectionError(
                f"Security Policy Violation: Protected branch '{branch_name}' can NEVER be deleted by KRIS."
            )

        self.validate_branch_name(branch_name)
        repo = self.get_repository()

        if not self.branch_exists(branch_name):
            return

        try:
            repo.delete_head(branch_name, force=force)
        except Exception as err:
            raise BranchError(f"Failed to delete branch '{branch_name}': {err}") from err

    def create_worktree(self, worktree_path: Path | str, branch_name: str) -> Path:
        """Attach a Git worktree for an isolated task branch at target directory path.
        
        Args:
            worktree_path: Filesystem path where worktree should be mounted.
            branch_name: Existing branch to check out into the worktree.
            
        Returns:
            Path: Resolved Path to mounted worktree directory.
        """
        self.validate_branch_name(branch_name)
        target = Path(worktree_path).resolve()
        repo = self.get_repository()

        if not self.branch_exists(branch_name):
            raise WorktreeError(f"Cannot create worktree: Branch '{branch_name}' does not exist.")

        try:
            # Use discrete argument list to avoid shell execution
            repo.git.worktree("add", str(target), branch_name)
            return target
        except GitCommandError as err:
            raise WorktreeError(f"Git worktree add failed: {err.stderr or err}") from err
        except Exception as err:
            raise WorktreeError(f"Unexpected error creating worktree at '{target}': {err}") from err

    def remove_worktree(self, worktree_path: Path | str, force: bool = True) -> None:
        """Remove a Git worktree and prune administrative metadata.
        
        Args:
            worktree_path: Path of the worktree to remove.
            force: Force removal even if untracked files exist.
        """
        target = Path(worktree_path).resolve()
        repo = self.get_repository()

        try:
            args = ["remove"]
            if force:
                args.append("--force")
            args.append(str(target))
            repo.git.worktree(*args)
        except GitCommandError:
            # If git worktree command fails, fallback to pruning and disk removal
            pass
        except Exception:
            pass

        # Cleanup residual directory if needed
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)

        try:
            repo.git.worktree("prune")
        except Exception:
            pass

    def list_worktrees(self) -> list[dict[str, str]]:
        """Return a structured list of registered Git worktrees."""
        repo = self.get_repository()
        try:
            raw_output = repo.git.worktree("list", "--porcelain")
            worktrees: list[dict[str, str]] = []
            current_entry: dict[str, str] = {}

            for line in raw_output.splitlines():
                line = line.strip()
                if not line:
                    if current_entry:
                        worktrees.append(current_entry)
                        current_entry = {}
                    continue

                if line.startswith("worktree "):
                    current_entry["path"] = line.split(" ", 1)[1]
                elif line.startswith("HEAD "):
                    current_entry["head"] = line.split(" ", 1)[1]
                elif line.startswith("branch "):
                    current_entry["branch"] = line.split(" ", 1)[1]

            if current_entry:
                worktrees.append(current_entry)

            return worktrees
        except Exception as err:
            raise WorktreeError(f"Failed to list Git worktrees: {err}") from err
