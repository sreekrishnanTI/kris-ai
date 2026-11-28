"""Data models for the Daily Digest."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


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
        lines: list[str] = [f"Daily Digest ({self.generated_at[:16].replace('T', ' ')})"]

        # 1. Market Section
        lines.append(f"\n1. Stock Market\n{self.market_disclaimer}")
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
            ("tech", "2. Tech News"),
            ("ai_research", "3. AI & Research"),
            ("education", "4. Education News"),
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
            lines.append("\n5. User Topics")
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
