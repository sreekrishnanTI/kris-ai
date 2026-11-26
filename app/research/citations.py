"""Citation check for research answers (Phase 7 Step 3). Pure Python: no model call, no network.

Rules:
- Every [n] in the answer must match a source saved this turn.
- A research answer must cite at least one source.
- The "Sources:" list is always written here from the saved sources, so titles and URLs are exact;
  any list the model wrote itself is replaced.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Sequence
from urllib.parse import urlsplit

from app.research.store import Source

MAX_RANGE = 50
# A range like [6-13] that covers a whole section says nothing about which source supports which fact.
# Ranges of up to this many sources ([2-4]) are fine; wider ones do not count as citing.
MAX_CITED_RANGE = 3
# [1]  [1, 2]  [1,2,3]  [2-4]  [2–4]
CITATION_RE = re.compile(r"\[(\d{1,3}(?:\s*[,;\-–]\s*\d{1,3})*)\]")
# A heading line that starts the model's own source list: "Sources:", "**References**", "## Sources" ...
_SOURCES_HEADING_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*|__)?[ \t]*(?:sources|references|citations|bibliography)"
    r"[ \t]*(?:\*\*|__)?[ \t]*:?[ \t]*(?:\*\*|__)?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_INLINE_SOURCES_RE = re.compile(r"^[ \t]*(?:\*\*)?(?:sources|references)(?:\*\*)?[ \t]*:", re.IGNORECASE | re.MULTILINE)
_YEAR_RE = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b")

WARNING_UNKNOWN = ("Note: citations marked [?] (the answer said {numbers}) do not match any source Kris found, "
                   "so treat those facts with care.")
WARNING_WIDE = ("Note: some parts cite a whole range of sources ({ranges}) instead of one source per fact, "
                "so check those parts against the list below.")
WARNING_NONE = ("Note: this answer does not mark which source supports which fact. "
                "The sources Kris looked at are listed below.")


@dataclass(frozen=True)
class _Part:
    """One item inside [...]: a single number '3' or a range '2-4'."""
    text: str
    numbers: tuple[int, ...]
    is_range: bool


def _parts(group: str) -> list[_Part]:
    parts = []
    for piece in re.split(r"\s*[,;]\s*", group):
        bounds = re.split(r"\s*[\-–]\s*", piece)
        if len(bounds) == 2:
            start, end = int(bounds[0]), int(bounds[1])
            numbers = tuple(range(start, end + 1)) if 0 <= end - start <= MAX_RANGE else (start, end)
            parts.append(_Part(piece, numbers, True))
        else:
            parts.append(_Part(piece, (int(bounds[0]),), False))
    return parts


def find_citations(text: str) -> list[int]:
    """All citation numbers in the text, in order of first appearance."""
    found: list[int] = []
    for match in CITATION_RE.finditer(text or ""):
        for part in _parts(match.group(1)):
            for n in part.numbers:
                if n not in found:
                    found.append(n)
    return found


def find_wide_ranges(text: str) -> list[str]:
    """Ranges such as [6-13] that cover more than MAX_CITED_RANGE sources."""
    wide: list[str] = []
    for match in CITATION_RE.finditer(text or ""):
        for part in _parts(match.group(1)):
            if part.is_range and len(part.numbers) > MAX_CITED_RANGE:
                label = f"[{part.text}]"
                if label not in wide:
                    wide.append(label)
    return wide


def mark_unknown_citations(text: str, known: Iterable[int]) -> str:
    """Replace citation numbers that match no source with '?', e.g. '[1, 31]' -> '[1, ?]', '[31]' -> '[?]'."""
    known_set = set(known)

    def fix(match: re.Match) -> str:
        parts = _parts(match.group(1))
        if all(n in known_set for p in parts for n in p.numbers):
            return match.group(0)
        out: list[str] = []
        for part in parts:
            label = part.text if all(n in known_set for n in part.numbers) else "?"
            if not (label == "?" and "?" in out):
                out.append(label)
        return "[" + ", ".join(out) + "]"

    return CITATION_RE.sub(fix, text or "")


def strip_sources_section(answer: str) -> str:
    """Remove a sources list the model wrote at the end of its answer."""
    text = answer or ""
    matches = list(_SOURCES_HEADING_RE.finditer(text)) or list(_INLINE_SOURCES_RE.finditer(text))
    if not matches:
        return text.rstrip()
    last = matches[-1]
    # Only cut a list that sits in the last part of the answer, never the middle of the text
    if last.start() < len(text) * 0.4 and len(text) > 400:
        return text.rstrip()
    return text[: last.start()].rstrip()


@dataclass(frozen=True)
class CitationCheck:
    cited: tuple[int, ...]
    unknown: tuple[int, ...]
    wide_ranges: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return bool(self.cited) and not self.unknown and not self.wide_ranges

    def problem(self, known_count: int) -> str:
        if not self.cited:
            return "the answer does not cite any source with [n] numbers"
        problems = []
        if self.unknown:
            numbers = ", ".join(f"[{n}]" for n in self.unknown)
            problems.append(f"the answer cites {numbers}, but only sources [1] to [{known_count}] exist")
        if self.wide_ranges:
            problems.append(f"the answer cites whole ranges ({', '.join(self.wide_ranges)}) instead of the one "
                            "source each fact came from")
        return "; ".join(problems)


def check_citations(answer: str, known_numbers: Iterable[int]) -> CitationCheck:
    known = set(known_numbers)
    body = strip_sources_section(answer)
    cited = find_citations(body)
    return CitationCheck(cited=tuple(cited), unknown=tuple(n for n in cited if n not in known),
                         wide_ranges=tuple(find_wide_ranges(body)))


def _site(url: str) -> str:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    return host[4:] if host.startswith("www.") else host


def _year(published: str) -> str:
    match = _YEAR_RE.search(published or "")
    return match.group(1) if match else ""


def format_source_line(source: Source) -> str:
    year = _year(source.published)
    # For Wikipedia and similar, the date is the last edit, not when the article was written
    if year and source.source_type == "encyclopedia":
        year = f"updated {year}"
    meta = ", ".join(x for x in (_site(source.url), year) if x)
    head = f"[{source.number}] {source.title}"
    if meta:
        head += f" — {meta}"
    return f"{head}\n    {source.url}"


def build_sources_list(sources: Sequence[Source], cited: Optional[Iterable[int]] = None) -> str:
    """'Sources:' block with number, title, site/year and URL. Only cited sources, or all when none are cited."""
    wanted = set(cited or ())
    chosen = [s for s in sources if s.number in wanted] if wanted else list(sources)
    if not chosen:
        chosen = list(sources)
    chosen.sort(key=lambda s: s.number)
    return "Sources:\n" + "\n".join(format_source_line(s) for s in chosen)


def retry_instruction(check: CitationCheck, sources: Sequence[Source]) -> str:
    listing = "\n".join(f"[{s.number}] {s.title}" for s in sources)
    return (
        f"CITATION CHECK FAILED: {check.problem(len(sources))}. Write your answer again. After each fact, put "
        "the number of the source it came from in square brackets, e.g. 'It opened in 2017 [2].' Cite one or two "
        "sources per fact, never a whole range like [1-8] for a section. Use ONLY these "
        f"numbers:\n{listing}\nDo not invent numbers and do not write a sources list (Kris adds it). "
        "If the sources do not support a fact, leave the fact out or say it was not found."
    )


def apply_citation_check(answer: str, sources: Sequence[Source],
                         regenerate: Callable[[str, str], Optional[str]]) -> str:
    """Check an answer's citations; if they fail, ask once more via regenerate(draft, instruction); then finalise.

    The retry is kept when it passes, or when it cites something and the draft cited nothing.
    """
    known = {s.number for s in sources}
    check = check_citations(answer, known)
    if check.ok:
        return finalize_answer(answer, sources, check)
    retry_text = (regenerate(answer, retry_instruction(check, sources)) or "").strip()
    if retry_text:
        retry_check = check_citations(retry_text, known)
        if retry_check.ok or (retry_check.cited and not check.cited):
            return finalize_answer(retry_text, sources, retry_check)
    return finalize_answer(answer, sources, check)


def finalize_answer(answer: str, sources: Sequence[Source], check: Optional[CitationCheck] = None) -> str:
    """Body + optional warning + exact Sources list."""
    known = {s.number for s in sources}
    check = check or check_citations(answer, known)
    body = strip_sources_section(answer) or (answer or "").strip()
    parts = [mark_unknown_citations(body, known) if check.unknown else body]
    if not check.cited:
        parts.append(WARNING_NONE)
    if check.unknown:
        parts.append(WARNING_UNKNOWN.format(numbers=", ".join(f"[{n}]" for n in check.unknown)))
    if check.wide_ranges:
        parts.append(WARNING_WIDE.format(ranges=", ".join(check.wide_ranges)))
    parts.append(build_sources_list(sources, [n for n in check.cited if n in known]))
    return "\n\n".join(parts)
