"""Read-only access to the user's documents inside folders they explicitly allowed.

Security model:
- Only folders the human added with /allow are readable; the AI has no tool to add folders.
- Every path is fully resolved (symlinks and junctions followed) and must still sit inside an
  allowed folder, so '..', absolute paths elsewhere, and links pointing outside are refused.
- Files that usually hold secrets (.env, keys, password vaults, ...) are never read.
- Nothing is ever written, moved, deleted or executed; text is only extracted.
- Size limits on files, pages, archives and output keep a hostile file from exhausting memory.
"""

from __future__ import annotations

import logging
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree

from app.personal.store import PersonalStore

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".ini", ".toml", ".yaml", ".yml",
    ".xml", ".html", ".htm", ".py", ".js", ".ts", ".java", ".c", ".cpp", ".cs", ".sql", ".rtf",
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | IMAGE_EXTENSIONS | {".pdf", ".docx"}

MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_OCR_PAGES = 15  # scanned pages are read by the vision model, ~10-30 s each
OCR_NOTE = "[text read from an image by the local AI; may contain mistakes]"
MAX_DOCX_XML_BYTES = 40 * 1024 * 1024
MAX_EXTRACTED_CHARS = 2_000_000
CHUNK_CHARS = 5000  # part size for long documents
WHOLE_DOC_CHARS = 12000  # documents up to this size are returned in one piece (fits the 8192-token context)
MAX_SCAN_FILES = 5000
MAX_SCAN_DEPTH = 6
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", ".ssh", ".gnupg", "$recycle.bin"}

_SENSITIVE_NAME = re.compile(
    r"(^\.env)|(\.(pem|key|pfx|p12|kdbx|keychain|ovpn|ppk)$)|(^id_(rsa|dsa|ecdsa|ed25519))"
    r"|(password|passwd|secret|credential|wallet|token)",
    re.IGNORECASE,
)

logging.getLogger("pypdf").setLevel(logging.ERROR)  # malformed-PDF warnings are expected noise

_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DocumentAccessError(ValueError):
    """Raised when a path is outside the allowlist, unsupported, sensitive or unreadable."""


@dataclass(frozen=True)
class DocumentInfo:
    path: str
    name: str
    size_kb: int


def normalize_folder(raw: str) -> Path:
    """Validate a folder the human wants to allow."""
    text = raw.strip().strip('"')
    if not text:
        raise DocumentAccessError("Please give a folder path, e.g. /allow D:\\Documents")
    folder = Path(os.path.expandvars(os.path.expanduser(text)))
    if not folder.is_absolute():
        raise DocumentAccessError("Please give the full folder path, e.g. D:\\Documents")
    folder = folder.resolve()
    if not folder.is_dir():
        raise DocumentAccessError(f"Folder not found: {folder}")
    if folder.parent == folder:
        raise DocumentAccessError("Allowing a whole drive is too broad; pick a specific folder.")
    return folder


class DocumentLibrary:
    """Lists, reads and searches documents inside the user's allowed folders."""

    def __init__(self, store: PersonalStore, vision=None, extra_roots: tuple[Path, ...] = ()) -> None:
        self.store = store
        self.vision = vision  # VisionReader or None (then images and scans cannot be read)
        self.extra_roots = extra_roots  # e.g. Kris's own uploads folder
        self._cache: dict[tuple[str, float, bool], str] = {}

    # ---- allowlist ------------------------------------------------------------
    def allowed_roots(self) -> list[Path]:
        roots = [root.resolve() for root in self.extra_roots if root.is_dir()]
        for raw in self.store.list_folders():
            try:
                root = Path(raw).resolve()
            except OSError:
                continue
            if root.is_dir():
                roots.append(root)
        return roots

    def resolve(self, raw_path: str) -> Path:
        """Map a user/model supplied path to a real file inside an allowed folder, or refuse."""
        roots = self.allowed_roots()
        if not roots:
            raise DocumentAccessError("No document folders are allowed yet. The user can add one with /allow <folder>.")
        text = str(raw_path or "").strip().strip('"')
        if not text or "\x00" in text:
            raise DocumentAccessError("Invalid file path.")

        candidate = Path(text)
        candidates = [candidate] if candidate.is_absolute() else [root / candidate for root in roots]
        for option in candidates:
            try:
                real = option.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if not any(real == root or real.is_relative_to(root) for root in roots):
                raise DocumentAccessError("That file is outside the folders you allowed.")
            if not real.is_file():
                raise DocumentAccessError("That path is a folder, not a file.")
            self._check_readable(real)
            return real
        raise DocumentAccessError(f"File not found in allowed folders: {text}")

    def _check_readable(self, path: Path) -> None:
        if _SENSITIVE_NAME.search(path.name) or any(p.lower() in SKIP_DIRS for p in path.parts):
            raise DocumentAccessError("That file looks like it holds secrets, so Kris will not read it.")
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise DocumentAccessError(
                f"Unsupported file type '{path.suffix}'. Supported: PDF, Word (.docx), text files and photos."
            )
        if path.stat().st_size > MAX_FILE_BYTES:
            raise DocumentAccessError("File is larger than 30 MB.")

    # ---- listing -----------------------------------------------------------------
    def iter_documents(self):
        scanned = 0
        for root in self.allowed_roots():
            root_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                current = Path(dirpath)
                if len(current.parts) - root_depth >= MAX_SCAN_DEPTH:
                    dirnames[:] = []
                dirnames[:] = sorted(
                    d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith(".")
                )
                for name in sorted(filenames):
                    scanned += 1
                    if scanned > MAX_SCAN_FILES:
                        return
                    path = current / name
                    if path.suffix.lower() in SUPPORTED_EXTENSIONS and not _SENSITIVE_NAME.search(name):
                        yield path

    def list_documents(self, query: str = "", limit: int = 40) -> list[DocumentInfo]:
        needle = query.strip().lower()
        found: list[DocumentInfo] = []
        for path in self.iter_documents():
            if needle and needle not in str(path).lower():
                continue
            try:
                size_kb = max(1, path.stat().st_size // 1024)
            except OSError:
                continue
            found.append(DocumentInfo(str(path), path.name, size_kb))
            if len(found) >= limit:
                break
        return found

    # ---- reading -----------------------------------------------------------------
    def extract_text(self, path: Path, allow_ocr: bool = True) -> str:
        key = (str(path), path.stat().st_mtime, allow_ocr)
        if key in self._cache:
            return self._cache[key]
        suffix = path.suffix.lower()
        if suffix in IMAGE_EXTENSIONS:
            if not allow_ocr:
                return ""
            text = f"{OCR_NOTE}\n{self._ocr(path.read_bytes())}"
        elif suffix == ".pdf":
            text = _pdf_text(path, self._ocr if allow_ocr and self.vision else None)
        elif suffix == ".docx":
            text = _docx_text(path)
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()[:MAX_EXTRACTED_CHARS]
        if len(self._cache) > 20:
            self._cache.clear()
        self._cache[key] = text
        return text

    def _ocr(self, image_bytes: bytes) -> str:
        from app.personal.vision import VisionError

        if self.vision is None:
            raise DocumentAccessError("Reading images needs a local vision model (set AI_TOOL_MODEL to one).")
        try:
            return self.vision.transcribe(image_bytes)
        except VisionError as exc:
            raise DocumentAccessError(str(exc)) from None

    def read(self, raw_path: str, part: int = 1) -> dict:
        path = self.resolve(raw_path)
        text = self.extract_text(path)
        if not text:
            return {"path": str(path), "part": 1, "total_parts": 1,
                    "text": "", "note": "No readable text (the file may be scanned images)."}
        if len(text) <= WHOLE_DOC_CHARS:
            return {"path": str(path), "part": 1, "total_parts": 1, "text": text}
        total = (len(text) + CHUNK_CHARS - 1) // CHUNK_CHARS
        part = min(max(1, part), total)
        chunk = text[(part - 1) * CHUNK_CHARS: part * CHUNK_CHARS]
        result = {"path": str(path), "part": part, "total_parts": total, "text": chunk}
        if part < total:
            result["note"] = (f"Part {part} of {total} (a long document). Read part {part + 1} if needed, "
                              "and tell the user which parts your answer covers.")
        return result

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Find documents whose text contains every word of the query (case-insensitive)."""
        words = [w for w in re.findall(r"\w{2,}", query.lower())][:6]
        if not words:
            raise DocumentAccessError("Search query is empty.")
        hits: list[dict] = []
        for path in self.iter_documents():
            try:
                self._check_readable(path)
                text = self.extract_text(path, allow_ocr=False)  # OCR across many files would be far too slow
            except Exception:
                continue
            lower = text.lower()
            if all(w in lower for w in words):
                at = lower.find(words[0])
                snippet = text[max(0, at - 120): at + 200].replace("\n", " ")
                hits.append({"path": str(path), "name": path.name, "snippet": snippet})
                if len(hits) >= limit:
                    break
        return hits


def _pdf_text(path: Path, ocr=None) -> str:
    """Extract a PDF's text layer; pages without one (scans) go through `ocr` when given."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise DocumentAccessError("This PDF is password-protected.")
        pages = []
        total = 0
        ocr_pages = 0
        for index, page in enumerate(reader.pages):
            if index >= MAX_PDF_PAGES:
                pages.append(f"[stopped after {MAX_PDF_PAGES} pages]")
                break
            page_text = page.extract_text() or ""
            label = f"[page {index + 1}]"
            if len(page_text.strip()) < 20 and ocr is not None and page.images:
                if ocr_pages >= MAX_OCR_PAGES:
                    pages.append(f"[stopped reading scanned pages after {MAX_OCR_PAGES}]")
                    break
                ocr_pages += 1
                page_text = "\n".join(ocr(img.data) for img in page.images[:3])
                label = f"[page {index + 1}, scanned - {OCR_NOTE}]"
            pages.append(f"{label}\n{page_text}")
            total += len(page_text)
            if total > MAX_EXTRACTED_CHARS:
                break
        return "\n\n".join(pages)
    except DocumentAccessError:
        raise
    except Exception as exc:
        raise DocumentAccessError(f"Could not read this PDF ({type(exc).__name__}).") from None


def _docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise DocumentAccessError("This Word file is too large to read.")
            root = ElementTree.fromstring(archive.read(info))
    except DocumentAccessError:
        raise
    except Exception as exc:
        raise DocumentAccessError(f"Could not read this Word file ({type(exc).__name__}).") from None

    paragraphs = []
    for para in root.iter(f"{_WORD_NS}p"):
        parts = []
        for node in para.iter():
            if node.tag == f"{_WORD_NS}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{_WORD_NS}tab":
                parts.append("\t")
        paragraphs.append("".join(parts))
    return "\n".join(paragraphs)


def describe_folders(library: DocumentLibrary) -> str:
    folders = library.store.list_folders()
    if not folders:
        return "No document folders allowed yet. Add one with: /allow D:\\path\\to\\folder"
    return "Kris may read documents in:\n" + "\n".join(f"  {f}" for f in folders)


def short_path(path: str, roots: Optional[list[Path]] = None) -> str:
    """Path relative to its allowed folder, for compact display."""
    p = Path(path)
    for root in roots or []:
        if p.is_relative_to(root):
            return str(Path(root.name) / p.relative_to(root))
    return path
