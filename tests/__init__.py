"""Automated test suite for KRIS AI."""

import atexit
import shutil
import tempfile
from pathlib import Path

import app.core.logging as _kris_logging

# Keep test logs in a temporary directory so real data/logs/kris.log only records real KRIS events.
_TEST_LOG_DIR = Path(tempfile.mkdtemp(prefix="kris_test_logs_"))
_TEST_LOG_FILE = _TEST_LOG_DIR / "kris.log"

_kris_logging.DEFAULT_LOG_DIR = _TEST_LOG_DIR
_kris_logging.DEFAULT_LOG_FILE = _TEST_LOG_FILE
_kris_logging.setup_logging(log_file=_TEST_LOG_FILE, force_reconfigure=True)


def _cleanup_test_logs() -> None:
    _kris_logging.reset_logging()
    shutil.rmtree(_TEST_LOG_DIR, ignore_errors=True)


atexit.register(_cleanup_test_logs)
