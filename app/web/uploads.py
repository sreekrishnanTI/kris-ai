"""Storage for files the user uploads through the web page (kept only on this PC, in data/uploads)."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Optional

MAX_UPLOAD_BYTES = 30 * 1024 * 1024
ATTACHMENT_NAME = re.compile(r"^[\w.\- ()]{1,120}$")

# Extension -> required leading bytes (checked so a renamed .exe can't pose as a PDF or photo)
_SIGNATURES = {
    ".pdf": (b"%PDF",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".bmp": (b"BM",),
    ".tif": (b"II*\x00", b"MM\x00*"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
    ".docx": (b"PK\x03\x04",),
}
_TEXT_TYPES = {".txt", ".md", ".csv", ".json", ".log"}
ALLOWED_UPLOAD_TYPES = set(_SIGNATURES) | _TEXT_TYPES | {".webp"}


class UploadError(ValueError):
    """Raised for uploads that are too big, of a disallowed type, or not what they claim to be."""


def _content_matches(suffix: str, data: bytes) -> bool:
    if suffix == ".webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if suffix in _TEXT_TYPES:
        if b"\x00" in data[:8192]:
            return False
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    return any(data.startswith(sig) for sig in _SIGNATURES[suffix])


def save_upload(upload_dir: Path, original_name: str, data: bytes) -> Path:
    """Validate and store an upload under a new, safe file name. Returns the stored path."""
    name = Path(str(original_name).replace("\\", "/")).name.strip() or "upload"
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_TYPES:
        raise UploadError("Kris can read PDF, Word (.docx), text files and photos (JPG, PNG, WEBP...).")
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError("Files larger than 30 MB are not accepted.")
    if not _content_matches(suffix, data):
        raise UploadError(f"This file's contents don't look like a real {suffix} file.")

    stem = re.sub(r"[^\w\-]+", "_", Path(name).stem).strip("_")[:60] or "file"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / f"{stamp}_{stem}{suffix}"
    counter = 1
    while target.exists():
        counter += 1
        target = upload_dir / f"{stamp}_{stem}_{counter}{suffix}"
    target.write_bytes(data)
    return target


def resolve_attachment(upload_dir: Optional[Path], name: str) -> Path:
    """Map an attachment name sent by the page back to a stored upload, refusing anything else."""
    if upload_dir is None or not isinstance(name, str) or not ATTACHMENT_NAME.match(name):
        raise UploadError("Unknown attachment.")
    path = (upload_dir / name).resolve()
    if path.parent != upload_dir.resolve() or not path.is_file():
        raise UploadError("Unknown attachment.")
    return path
