"""Metadata-only JSONL audit log for actual cloud brain sends.

Logs timestamps, model/label, purpose, character counts, history count, and
ok/error status to cloud_sends.jsonl — never prompts, context, or replies.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
from pathlib import Path
from typing import Any, Optional

from app.core.config import resolve_data_dir
import app.core.logging as kris_logging
from app.memory.base import scrub_secrets


def default_cloud_log_path(data_dir: Optional[Path] = None) -> Path:
    """Resolve cloud_sends.jsonl under the active data/log directory (temp dir in tests)."""
    if data_dir is not None:
        return Path(data_dir) / "logs" / "cloud_sends.jsonl"
    if (os.getenv("KRIS_DATA_DIR") or "").strip():
        return resolve_data_dir() / "logs" / "cloud_sends.jsonl"
    return Path(kris_logging.DEFAULT_LOG_DIR) / "cloud_sends.jsonl"


class CloudLog:
    """Thread-safe JSONL writer and reader for cloud send metadata."""

    def __init__(self, log_path: Optional[Path | str] = None) -> None:
        self.path: Path = Path(log_path) if log_path is not None else default_cloud_log_path()
        self._lock = threading.Lock()

    def record(
        self,
        *,
        model: str,
        label: str,
        purpose: str,
        chars: int,
        history: int,
        ok: bool,
        error: str = "",
        custom_secrets: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Append one metadata-only JSON line for an executed cloud send."""
        entry: dict[str, Any] = {
            "time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "model": model,
            "label": label,
            "purpose": purpose,
            "chars": int(chars),
            "history": int(history),
            "ok": bool(ok),
        }
        if error:
            clean_err = scrub_secrets(str(error).strip(), custom_secrets=custom_secrets)
            entry["error"] = clean_err[:200]

        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        return entry

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        """Read up to the last `limit` log entries."""
        cap = max(1, int(limit))
        with self._lock:
            if not self.path.is_file():
                return []
            try:
                lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return []

        entries: list[dict[str, Any]] = []
        for line in lines[-cap:]:
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    entries.append(parsed)
            except ValueError:
                continue
        return entries
