"""One-file backups of everything Kris keeps: conversations and memory, notes/to-dos/reminders,
and uploaded files. Backups are made only when the user asks (/backup) and stay on this PC
unless the user chooses another folder.
"""

from __future__ import annotations

import datetime as dt
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Optional


class BackupError(ValueError):
    pass


def create_backup(dest_dir: Path, personal_store: Any, persistent_memory: Any = None,
                  uploads_dir: Optional[Path] = None) -> Path:
    """Zip copies of Kris's databases and uploads into dest_dir; returns the zip path."""
    dest_dir = Path(dest_dir)
    if not dest_dir.is_absolute():
        raise BackupError("Give a full folder path, e.g. /backup D:\\Backups")
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"kris-backup-{dt.datetime.now():%Y%m%d-%H%M%S}.zip"
    with tempfile.TemporaryDirectory() as tmp:
        personal_copy = Path(tmp) / "kris_personal.db"
        personal_store.backup_to(str(personal_copy))
        files = [(personal_copy, "kris_personal.db")]
        if persistent_memory is not None and hasattr(persistent_memory, "backup_to"):
            memory_copy = Path(tmp) / "kris_memory.db"
            persistent_memory.backup_to(memory_copy)
            files.append((memory_copy, "kris_memory.db"))
        if uploads_dir is not None and Path(uploads_dir).is_dir():
            files += [(f, f"uploads/{f.name}") for f in sorted(Path(uploads_dir).iterdir()) if f.is_file()]
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for source, name in files:
                archive.write(source, name)
    return target
