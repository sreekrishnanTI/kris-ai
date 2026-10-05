"""Unit and safety tests for the Verification Engine."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.verification.base import VerificationStatus
from app.verification.verifiers import (
    FileIntegrityVerifier,
    JsonFormatVerifier,
    PythonSyntaxVerifier,
    VerificationEngine,
)


class TestVerificationEngine(unittest.TestCase):
    """Test suite covering AST syntax checks, JSON verification, file checks, and retry loop limits."""

    def setUp(self) -> None:
        self.engine = VerificationEngine(max_consecutive_failures=3)
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # =========================================================================
    # 1. PYTHON SYNTAX VERIFIER TESTS
    # =========================================================================

    def test_valid_python_syntax_passes(self) -> None:
        """Verify syntactically correct Python code passes AST verification."""
        code = "def add(a: int, b: int) -> int:\n    return a + b\n"
        res = self.engine.run_verification("python_syntax", code)
        self.assertTrue(res.passed)
        self.assertEqual(res.status, VerificationStatus.PASS)
        self.assertIn("syntax is valid", res.summary)

    def test_invalid_python_syntax_fails_with_details(self) -> None:
        """Verify syntax error is caught with line number without crashing or executing."""
        broken_code = "def broken_func(\n    print('Missing closing paren')\n"
        res = self.engine.run_verification("python_syntax", broken_code)
        self.assertFalse(res.passed)
        self.assertEqual(res.status, VerificationStatus.FAIL)
        self.assertIn("SyntaxError", res.summary)
        self.assertIn("lineno", res.details)

    def test_empty_python_code_fails(self) -> None:
        """Verify empty Python code fails verification."""
        res = self.engine.run_verification("python_syntax", "   ")
        self.assertFalse(res.passed)

    # =========================================================================
    # 2. JSON FORMAT VERIFIER TESTS
    # =========================================================================

    def test_valid_json_passes(self) -> None:
        """Verify valid JSON string passes verification."""
        res = self.engine.run_verification("json_format", '{"status": "ok", "count": 5}')
        self.assertTrue(res.passed)

    def test_invalid_json_fails_with_details(self) -> None:
        """Verify malformed JSON fails with line/col offset."""
        res = self.engine.run_verification("json_format", '{"status": "unclosed')
        self.assertFalse(res.passed)
        self.assertIn("Invalid JSON", res.summary)
        self.assertIn("lineno", res.details)

    # =========================================================================
    # 3. FILE INTEGRITY VERIFIER TESTS
    # =========================================================================

    def test_file_integrity_valid_file(self) -> None:
        """Verify existing non-empty file passes integrity check."""
        test_file = Path(self.temp_dir) / "valid.txt"
        test_file.write_text("Hello verification", encoding="utf-8")

        res = self.engine.run_verification("file_integrity", str(test_file))
        self.assertTrue(res.passed)

    def test_file_integrity_empty_file_fails(self) -> None:
        """Verify empty file fails integrity check."""
        empty_file = Path(self.temp_dir) / "empty.txt"
        empty_file.write_text("", encoding="utf-8")

        res = self.engine.run_verification("file_integrity", str(empty_file))
        self.assertFalse(res.passed)
        self.assertIn("empty", res.summary)

    def test_file_integrity_nonexistent_file_fails(self) -> None:
        """Verify non-existent file path fails cleanly."""
        missing = Path(self.temp_dir) / "does_not_exist.txt"
        res = self.engine.run_verification("file_integrity", str(missing))
        self.assertFalse(res.passed)
        self.assertIn("does not exist", res.summary)

    # =========================================================================
    # 4. LOOP LIMIT & SECURITY TESTS
    # =========================================================================

    def test_consecutive_failure_limit_prevents_infinite_loop(self) -> None:
        """Security: Verify exceeding failure limit aborts to prevent infinite diagnose-fix loop."""
        broken_code = "def error("
        target_id = "test_task_login"

        # 1st failure
        res1 = self.engine.run_verification("python_syntax", broken_code, target_id=target_id)
        self.assertFalse(res1.passed)

        # 2nd failure
        res2 = self.engine.run_verification("python_syntax", broken_code, target_id=target_id)
        self.assertFalse(res2.passed)

        # 3rd failure
        res3 = self.engine.run_verification("python_syntax", broken_code, target_id=target_id)
        self.assertFalse(res3.passed)

        # 4th attempt: Should be blocked by loop guard
        res4 = self.engine.run_verification("python_syntax", broken_code, target_id=target_id)
        self.assertFalse(res4.passed)
        self.assertIn("Infinite self-diagnosis loop prevented", res4.summary)
        self.assertTrue(res4.details.get("loop_prevented"))

    def test_zero_shell_or_subprocess_execution(self) -> None:
        """Security: Verify verification engine never invokes shell or subprocess."""
        with patch.object(subprocess, "Popen", side_effect=RuntimeError("Subprocess blocked")):
            with patch.object(subprocess, "run", side_effect=RuntimeError("Subprocess blocked")):
                with patch("os.system", side_effect=RuntimeError("os.system blocked")):
                    res = self.engine.run_verification("python_syntax", "x = 42\n")
                    self.assertTrue(res.passed)


if __name__ == "__main__":
    unittest.main()
