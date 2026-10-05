"""Git Isolation exceptions for KRIS AI (Phase 4 Step 2).

Defines strongly typed exception classes for Git repository detection,
status verification, branch creation, worktree isolation, and safety bounds.
"""

from __future__ import annotations


class GitIsolationError(Exception):
    """Base exception for all Git isolation failures."""
    pass


class RepositoryNotFoundError(GitIsolationError):
    """Raised when the target project directory is not a Git repository."""
    pass


class RepositoryDirtyError(GitIsolationError):
    """Raised when the target repository contains uncommitted user changes."""
    pass


class BranchError(GitIsolationError):
    """Base exception for Git branch manipulation errors."""
    pass


class BranchExistsError(BranchError):
    """Raised when an isolated task branch already exists."""
    pass


class BranchNameInvalidError(BranchError):
    """Raised when a branch name violates safety patterns or contains injection attempts."""
    pass


class WorktreeError(GitIsolationError):
    """Raised when creating, accessing, or removing a Git worktree fails."""
    pass


class MainBranchProtectionError(GitIsolationError):
    """Raised when an operation attempts to modify, delete, or rewrite a protected branch (main/master)."""
    pass


class PlanNotApprovedError(GitIsolationError):
    """Raised when attempting to isolate a plan that is not in APPROVED status."""
    pass
