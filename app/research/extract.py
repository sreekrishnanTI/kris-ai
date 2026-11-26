"""Turn a fetched page into clean, readable text (standard library only)."""

from __future__ import annotations

import io
import re
from html.parser import HTMLParser
from typing import Optional

from app.research.fetcher import HTML_TYPES, PDF_TYPE, FetchedPage, FetchError

MAX_PDF_PAGES = 60

# Content inside these is never page text (code, menus, page chrome, forms)
_SKIP_TAGS = frozenset({
    "script", "style", "noscript", "template", "svg", "math", "canvas", "iframe", "object",
    "nav", "footer", "header", "aside", "form", "button", "select", "dialog",
})
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                        "param", "source", "track", "wbr"})
_BLOCK_TAGS = frozenset({
    "address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption", "figure", "h1", "h2",
    "h3", "h4", "h5", "h6", "hr", "li", "main", "ol", "p", "pre", "section", "summary", "table", "td", "th",
    "tr", "ul",
})


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._skip_tag: Optional[str] = None
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if self._skip_tag:  # inside skipped chrome: only track nesting of the same tag
            if tag == self._skip_tag and tag not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
            return
        if tag in _SKIP_TAGS and tag not in _VOID_TAGS:
            self._skip_tag, self._skip_depth = tag, 1
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
            if tag in {"h1", "h2", "h3"}:
                self.parts.append("## ")
            elif tag == "li":
                self.parts.append("- ")

    def handle_startendtag(self, tag: str, attrs) -> None:
        if not self._skip_tag and tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_tag:
            if tag == self._skip_tag:
                self._skip_depth -= 1
                if self._skip_depth == 0:
                    self._skip_tag = None
            return
        if tag == "title":
            self._in_title = False
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif not self._skip_tag:
            self.parts.append(data)


def _tidy(text: str) -> str:
    lines = []
    for line in text.splitlines():
        line = re.sub(r"[ \t ​]+", " ", line).strip()
        if line in {"", "-", "##"}:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def html_to_text(html: str) -> tuple[str, str]:
    """Return (title, text) for an HTML document."""
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # badly broken markup: keep what was read
        pass
    title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
    return title, _tidy("".join(parser.parts))


def pdf_to_text(data: bytes) -> tuple[str, str]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for index, page in enumerate(reader.pages):
            if index >= MAX_PDF_PAGES:
                pages.append(f"[stopped after {MAX_PDF_PAGES} pages]")
                break
            pages.append(page.extract_text() or "")
        title = ""
        if reader.metadata and reader.metadata.title:
            title = str(reader.metadata.title).strip()
    except Exception:
        raise FetchError("This PDF could not be read.") from None
    return title, _tidy("\n\n".join(pages))


def page_to_text(page: FetchedPage) -> tuple[str, str]:
    """Return (title, text) for any fetched page type."""
    if page.content_type == PDF_TYPE:
        return pdf_to_text(page.body)
    if page.content_type in HTML_TYPES:
        return html_to_text(page.text())
    return "", _tidy(page.text())


def split_parts(text: str, size: int) -> list[str]:
    """Split text into parts of at most `size` characters, preferring paragraph / line / word breaks."""
    parts: list[str] = []
    remaining = text
    while len(remaining) > size:
        cut: Optional[int] = None
        for sep in ("\n\n", "\n", " "):
            pos = remaining.rfind(sep, size // 2, size)
            if pos != -1:
                cut = pos
                break
        cut = cut or size
        parts.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining or not parts:
        parts.append(remaining)
    return parts
