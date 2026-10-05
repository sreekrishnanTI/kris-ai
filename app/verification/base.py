"""Base verification abstractions and result domain models for KRIS AI.

Provides the foundational contract for self-verification and quality checks
without granting the AI model arbitrary command or shell execution authority.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


class VerificationStatus(str, Enum):
    """Result status of a verification check."""
    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"


@dataclass(frozen=True)
class VerificationResult:
    """Structured, immutable outcome of a verification evaluation."""
    verifier_name: str
    status: VerificationStatus
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @property
    def passed(self) -> bool:
        """Indicates whether verification succeeded completely."""
        return self.status == VerificationStatus.PASS

    @classmethod
    def ok(
        cls, verifier_name: str, summary: str, details: Optional[dict[str, Any]] = None
    ) -> VerificationResult:
        """Create a passing VerificationResult."""
        return cls(
            verifier_name=verifier_name,
            status=VerificationStatus.PASS,
            summary=summary,
            details=details or {},
        )

    @classmethod
    def fail(
        cls, verifier_name: str, summary: str, details: Optional[dict[str, Any]] = None
    ) -> VerificationResult:
        """Create a failing VerificationResult."""
        return cls(
            verifier_name=verifier_name,
            status=VerificationStatus.FAIL,
            summary=summary,
            details=details or {},
        )

    @classmethod
    def error(
        cls, verifier_name: str, summary: str, details: Optional[dict[str, Any]] = None
    ) -> VerificationResult:
        """Create an error VerificationResult."""
        return cls(
            verifier_name=verifier_name,
            status=VerificationStatus.ERROR,
            summary=summary,
            details=details or {},
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert result to dictionary representation."""
        return {
            "verifier_name": self.verifier_name,
            "status": self.status.value,
            "passed": self.passed,
            "summary": self.summary,
            "details": dict(self.details),
            "timestamp": self.timestamp,
        }


class BaseVerifier(ABC):
    """Abstract Base Class for all verification modules.
    
    Ensures verification checks are explicitly defined, isolated, and safe.
    """

    def __init__(self, name: str, description: str) -> None:
        self.name: str = name.strip()
        self.description: str = description.strip()

    @abstractmethod
    def verify(self, target: Any, context: Optional[dict[str, Any]] = None) -> VerificationResult:
        """Execute the verification check against the target input.
        
        Args:
            target: The code string, file path, or object to verify.
            context: Optional contextual parameters (e.g. workspace manager).
            
        Returns:
            VerificationResult: Structured evaluation outcome.
        """
        pass
