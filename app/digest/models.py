"""Data models for the Daily Digest."""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from typing import Any, Optional


def local_time_label(iso: str) -> str:
    """"2026-11-28T06:56:00+00:00" -> "28 Nov, 12:26" in this PC's time zone (raw text if unparsable)."""
    try:
        moment = dt.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return (iso or "")[:16].replace("T", " ")
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return moment.strftime("%d %b, %H:%M")


SECTION_TITLES = {"market_news": "Market", "tech": "Tech", "ai_research": "AI and research", "education": "Education"}


@dataclass(frozen=True)
class MarketIndex:
    symbol: str
    name: str
    price: float
    change: float
    change_percent: float
    market_time: str
    is_market_open: bool = False

    def format_line(self) -> str:
        sign = "+" if self.change >= 0 else ""
        pct_sign = "+" if self.change_percent >= 0 else ""
        return f"{self.name} ({self.symbol}): {self.price:,.2f} ({sign}{self.change:,.2f}, {pct_sign}{self.change_percent:.2f}%)"


@dataclass(frozen=True)
class DigestItem:
    number: int
    section: str
    title: str
    summary: str
    source_name: str
    url: str
    published: str = ""

    def format_item(self) -> str:
        source_part = f" ({self.source_name})" if self.source_name else ""
        lines = [f"{self.number}. {self.title}{source_part}"]
        if self.summary:
            lines.append(f"   {self.summary}")
        if self.url:
            lines.append(f"   {self.url}")
        return "\n".join(lines)


@dataclass(frozen=True)
class DigestReport:
    generated_at: str
    sections: dict[str, list[DigestItem]] = field(default_factory=dict)
    market_indices: list[MarketIndex] = field(default_factory=list)
    market_disclaimer: str = "Information only - not investment advice."
    market_note: str = ""
    error_notes: list[str] = field(default_factory=list)

    def total_items(self) -> int:
        return sum(len(items) for items in self.sections.values())

    def format_text(self, max_per_section: Optional[int] = None) -> str:
        lines: list[str] = [f"Daily Digest ({local_time_label(self.generated_at)})"]

        # Sections are named, not numbered: numbers belong to items only ("item 3")
        lines.append(f"\nMARKET\n{self.market_disclaimer}")
        if self.market_note:
            lines.append(self.market_note)

        if self.market_indices:
            for idx in self.market_indices:
                lines.append(f"   • {idx.format_line()}")
        elif "market_news" in self.sections:
            m_items = self.sections["market_news"]
            if max_per_section:
                m_items = m_items[:max_per_section]
            for it in m_items:
                lines.append(it.format_item())
        else:
            lines.append("   (Market data unavailable)")

        # Section display mappings
        section_titles = [
            ("tech", "TECH"),
            ("ai_research", "AI AND RESEARCH"),
            ("education", "EDUCATION"),
        ]

        for sec_key, sec_title in section_titles:
            items = self.sections.get(sec_key, [])
            if max_per_section:
                items = items[:max_per_section]
            lines.append(f"\n{sec_title}")
            if items:
                for it in items:
                    lines.append(it.format_item())
            else:
                lines.append("   (No news items available)")

        # User Topics
        topic_sections = [k for k in self.sections.keys() if k.startswith("topic:")]
        if topic_sections:
            lines.append("\nYOUR TOPICS")
            for t_sec in topic_sections:
                topic_name = t_sec.split(":", 1)[1]
                t_items = self.sections[t_sec]
                if max_per_section:
                    t_items = t_items[:max_per_section]
                lines.append(f"   [Topic: {topic_name}]")
                if t_items:
                    for it in t_items:
                        lines.append(it.format_item())
                else:
                    lines.append("   (No updates for this topic)")

        lines.append("\nType /digest <number> to view an item or /research <number> to research it.")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        """Structured digest for the web page's cards (plain data, never markup)."""
        sections = []
        for key, items in self.sections.items():
            title = SECTION_TITLES.get(key) or (key.split(":", 1)[1] if key.startswith("topic:") else key)
            sections.append({"key": key, "title": title, "items": [asdict(item) for item in items]})
        return {
            "generated_at": self.generated_at,
            "generated_label": local_time_label(self.generated_at),
            "market_indices": [asdict(index) for index in self.market_indices],
            "market_disclaimer": self.market_disclaimer,
            "market_note": self.market_note,
            "error_notes": list(self.error_notes),
            "sections": sections,
            "total_items": self.total_items(),
        }
