"""Concrete verifiers and verification coordinator for KRIS AI.

Implements safe, standard-library verification checks:
- PythonSyntaxVerifier (via ast.parse, zero execution)
- JsonFormatVerifier (via json.loads)
- FileIntegrityVerifier (non-empty UTF-8 checks)
- VerificationEngine with loop/retry guards to prevent infinite self-diagnosis loops.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any, Optional

from app.verification.base import (
    BaseVerifier,
    VerificationResult,
    VerificationStatus,
)


class PythonSyntaxVerifier(BaseVerifier):
    """Verifies that Python code parses cleanly into an AST without execution."""

    def __init__(self) -> None:
        super().__init__(
            name="python_syntax",
            description="Verify Python source code syntax validity using AST parsing without executing code.",
        )

    def verify(self, target: Any, context: Optional[dict[str, Any]] = None) -> VerificationResult:
        if not isinstance(target, str):
            return VerificationResult.error(
                self.name,
                f"Expected Python source code as string, got {type(target).__name__}.",
            )

        if not target.strip():
            return VerificationResult.fail(
                self.name, "Python source code is empty.", details={"empty": True}
            )

        filename = (context or {}).get("filename", "<verification_sandbox>")
        try:
            ast.parse(target, filename=filename)
            return VerificationResult.ok(
                self.name,
                "Python code syntax is valid.",
                details={"lines": len(target.splitlines())},
            )
        except SyntaxError as syn_err:
            return VerificationResult.fail(
                self.name,
                f"SyntaxError at line {syn_err.lineno}: {syn_err.msg}",
                details={
                    "lineno": syn_err.lineno,
                    "offset": syn_err.offset,
                    "text": syn_err.text.strip() if syn_err.text else None,
                    "error_type": "SyntaxError",
                },
            )
        except Exception as exc:
            return VerificationResult.error(
                self.name,
                f"Unexpected error during AST parse: {exc}",
                details={"exception": type(exc).__name__},
            )


class JsonFormatVerifier(BaseVerifier):
    """Verifies that a text payload parses as valid JSON."""

    def __init__(self) -> None:
        super().__init__(
            name="json_format",
            description="Verify JSON text payload formatting using standard JSON decoder.",
        )

    def verify(self, target: Any, context: Optional[dict[str, Any]] = None) -> VerificationResult:
        if not isinstance(target, str):
            return VerificationResult.error(
                self.name, f"Expected JSON string, got {type(target).__name__}."
            )

        try:
            parsed = json.loads(target)
            return VerificationResult.ok(
                self.name,
                "JSON format is valid.",
                details={"parsed_type": type(parsed).__name__},
            )
        except json.JSONDecodeError as decode_err:
            return VerificationResult.fail(
                self.name,
                f"Invalid JSON at line {decode_err.lineno}, col {decode_err.colno}: {decode_err.msg}",
                details={
                    "lineno": decode_err.lineno,
                    "colno": decode_err.colno,
                    "pos": decode_err.pos,
                },
            )


class FileIntegrityVerifier(BaseVerifier):
    """Verifies that a workspace file exists, is non-empty, and encodes valid UTF-8."""

    def __init__(self) -> None:
        super().__init__(
            name="file_integrity",
            description="Verify file exists, is non-empty, and has valid UTF-8 encoding.",
        )

    def verify(self, target: Any, context: Optional[dict[str, Any]] = None) -> VerificationResult:
        file_path: Path
        if isinstance(target, (str, Path)):
            file_path = Path(target)
        else:
            return VerificationResult.error(
                self.name, f"Expected file path, got {type(target).__name__}."
            )

        if not file_path.exists():
            return VerificationResult.fail(
                self.name, f"File does not exist: '{file_path}'.", details={"exists": False}
            )

        if not file_path.is_file():
            return VerificationResult.fail(
                self.name, f"Target is not a file: '{file_path}'.", details={"is_file": False}
            )

        size = file_path.stat().st_size
        if size == 0:
            return VerificationResult.fail(
                self.name, f"File is empty (0 bytes): '{file_path}'.", details={"size_bytes": 0}
            )

        try:
            file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as ude:
            return VerificationResult.fail(
                self.name,
                f"File contains invalid UTF-8 bytes: {ude}",
                details={"encoding": "invalid_utf8"},
            )

        return VerificationResult.ok(
            self.name,
            f"File integrity verified ({size} bytes).",
            details={"size_bytes": size},
        )


class VerificationEngine:
    """Central registry and coordinator for safe self-verification checks.
    
    Security & Architecture Guarantees:
    - Zero shell command execution.
    - Loop Limit Guard: Tracks consecutive failures for targets to prevent infinite re-plan loops.
    """

    def __init__(self, max_consecutive_failures: int = 3) -> None:
        self._verifiers: dict[str, BaseVerifier] = {}
        self._failure_counts: dict[str, int] = {}
        self.max_consecutive_failures: int = max(1, max_consecutive_failures)

        # Register default baseline verifiers
        self.register(PythonSyntaxVerifier())
        self.register(JsonFormatVerifier())
        self.register(FileIntegrityVerifier())

    def register(self, verifier: BaseVerifier) -> None:
        """Register a new verifier."""
        if not isinstance(verifier, BaseVerifier):
            raise TypeError(f"Expected BaseVerifier, got {type(verifier).__name__}.")
        self._verifiers[verifier.name.lower()] = verifier

    def get(self, name: str) -> Optional[BaseVerifier]:
        """Retrieve a registered verifier by name."""
        return self._verifiers.get(name.strip().lower())

    def run_verification(
        self,
        verifier_name: str,
        target: Any,
        target_id: Optional[str] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> VerificationResult:
        """Run a specific verification check with infinite loop guard protection.
        
        Args:
            verifier_name: Identifier of the registered verifier.
            target: The content, code, or path to verify.
            target_id: Optional identifier (e.g. task id or filename) to track retry limits.
            context: Optional contextual parameters.
            
        Returns:
            VerificationResult: Structured outcome.
        """
        v_name = verifier_name.strip().lower()
        verifier = self.get(v_name)
        if not verifier:
            return VerificationResult.error(
                verifier_name, f"Verifier '{verifier_name}' is not registered."
            )

        # Check loop limit if target_id is provided
        tid = target_id or f"{v_name}_target"
        current_fails = self._failure_counts.get(tid, 0)
        if current_fails >= self.max_consecutive_failures:
            return VerificationResult.fail(
                verifier.name,
                f"Aborting verification: Exceeded maximum consecutive failures ({self.max_consecutive_failures}) "
                f"for target '{tid}'. Infinite self-diagnosis loop prevented.",
                details={"consecutive_failures": current_fails, "loop_prevented": True},
            )

        result = verifier.verify(target, context=context)

        # Update failure tracking
        if result.passed:
            self._failure_counts[tid] = 0
        else:
            self._failure_counts[tid] = current_fails + 1

        return result
