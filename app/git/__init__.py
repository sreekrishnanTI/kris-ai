"""Git isolation subsystem for KRIS AI (Phase 4 Step 2).

Provides safe repository status inspection, deterministic task branch creation,
disposable Git worktree isolation, and human-gated environment preparation.
"""

from app.git.exceptions import (
    BranchError,
    BranchExistsError,
    BranchNameInvalidError,
    GitIsolationError,
    MainBranchProtectionError,
    PlanNotApprovedError,
    RepositoryDirtyError,
    RepositoryNotFoundError,
    WorktreeError,
)
from app.git.manager import GitManager
from app.git.models import (
    GitIsolationContext,
    GitRepositoryStatus,
    IsolationStatus,
)
from app.git.isolation import GitIsolationManager

__all__ = [
    "GitIsolationError",
    "RepositoryNotFoundError",
    "RepositoryDirtyError",
    "BranchError",
    "BranchExistsError",
    "BranchNameInvalidError",
    "WorktreeError",
    "MainBranchProtectionError",
    "PlanNotApprovedError",
    "GitManager",
    "IsolationStatus",
    "GitRepositoryStatus",
    "GitIsolationContext",
    "GitIsolationManager",
]
