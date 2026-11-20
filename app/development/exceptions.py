"""Exceptions for the Controlled Development Subsystem in KRIS AI (Phase 4 Step 3).

Establishes domain-specific errors for workspace binding, isolation context prerequisites,
path containment, Git metadata protection, and edit conflicts.
"""

from __future__ import annotations


class DevelopmentError(Exception):
    """Base exception for all controlled development errors."""
    pass


class ActiveContextNotFoundError(DevelopmentError):
    """Raised when a development tool is invoked without an active plan or task."""
    pass


class PlanNotApprovedError(DevelopmentError):
    """Raised when the active plan is not in APPROVED status."""
    pass


class IsolationNotReadyError(DevelopmentError):
    """Raised when Git isolation context does not exist or status != READY_FOR_DEVELOPMENT."""
    pass


class CrossTaskAccessError(DevelopmentError):
    """Raised when a task or operation attempts to access another task's workspace."""
    pass


class GitMetadataAccessError(DevelopmentError):
    """Raised when an operation attempts to access .git or Git administrative metadata."""
    pass


class FileLimitExceededError(DevelopmentError):
    """Raised when file read/write size or edit input exceeds safety boundaries."""
    pass


class EditConflictError(DevelopmentError):
    """Raised when expected replacements count does not match the actual occurrences."""
    pass


class VerificationFailedError(DevelopmentError):
    """Raised when file content fails self-verification checks (e.g. AST syntax error)."""
    pass


class OrchestrationError(DevelopmentError):
    """Base exception for all development orchestration errors (Phase 4 Step 4)."""
    pass


class InvalidStepTransitionError(OrchestrationError):
    """Raised when an illegal step lifecycle transition is attempted (e.g. PENDING -> COMPLETED)."""
    pass


class StepDependencyError(OrchestrationError):
    """Raised when a step is attempted before its prerequisite dependencies are completed."""
    pass


class StepNotExecutableError(OrchestrationError):
    """Raised when a step is not in an executable state (e.g. BLOCKED, CANCELLED, or already COMPLETED)."""
    pass


class ConfirmationRequiredError(OrchestrationError):
    """Raised when a mutating action is attempted without explicit human confirmation."""
    pass


class ConfirmationMismatchError(OrchestrationError):
    """Raised when a confirmation does not match the attempted action (wrong plan, step, tool, or path)."""
    pass


class PlanImmutableError(OrchestrationError):
    """Raised when an attempt is made to modify an approved plan during execution."""
    pass


class ActionLimitExceededError(OrchestrationError):
    """Raised when execution exceeds the maximum actions, retries, or confirmations per step/plan."""
    pass

