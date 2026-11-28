"""Feed fetcher and parser for RSS 2.0 and Atom feeds.

Guarantees:
- SafeFetcher ensures SSRF protection, size caps, and public-only addresses.
- Rejects feeds containing <!DOCTYPE or <!ENTITY to prevent XML entity expansion attacks.
- Feed text is treated strictly as untrusted data.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from typing import Optional
from urllib.parse import urlsplit

from app.digest.models import DigestItem
from app.research.fetcher import SafeFetcher

_TAG_RE = re.compile(r"<[^>]+>")
_DOCTYPE_RE = re.compile(r"<!DOCTYPE", re.IGNORECASE)
_ENTITY_RE = re.compile(r"<!ENTITY", re.IGNORECASE)

_ATOM_NS = "{http://www.w3.org/2005/Atom}"


def clean_summary(text: str, limit: int = 240) -> str:
    """Strip HTML tags, unescape entities, and trim to 1-2 lines."""
    spaced = re.sub(r"</?(?:p|div|br|li|h[1-6])[^>]*>", " ", text or "", flags=re.IGNORECASE)
    no_tags = _TAG_RE.sub("", spaced)
    raw = html.unescape(no_tags)
    cleaned = re.sub(r"\s+", " ", raw).strip()
    cleaned = re.sub(r"\s+([.,!?;:])", r"\1", cleaned)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit - 1].rsplit(" ", 1)[0] + "…"
    return cleaned


class FeedParserError(ValueError):
    """Raised when feed parsing fails or safety constraints are violated."""


class FeedFetcher:
    """Fetches and parses public RSS and Atom feeds via SafeFetcher."""

    def __init__(self, fetcher: Optional[SafeFetcher] = None) -> None:
        self.fetcher = fetcher or SafeFetcher(timeout=8.0, max_bytes=1024 * 1024)

    def fetch_feed(
        self,
        url: str,
        section: str,
        start_number: int = 1,
        max_items: int = 5,
        source_name: Optional[str] = None,
    ) -> list[DigestItem]:
        """Fetch a single feed URL and return a list of parsed DigestItems."""
        page = self.fetcher.get(url, headers={"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"})
        text_content = page.text()

        # Safety Check: Refuse <!DOCTYPE or <!ENTITY (XML expansion / external entity defense)
        if _DOCTYPE_RE.search(text_content) or _ENTITY_RE.search(text_content):
            raise FeedParserError(f"Feed at {url} contains disallowed <!DOCTYPE or <!ENTITY declaration.")

        try:
            root = ET.fromstring(page.body)
        except ET.ParseError as exc:
            raise FeedParserError(f"Failed to parse XML from {url}: {exc}") from exc

        name = source_name or self._derive_source_name(url, root)
        items: list[DigestItem] = []

        # Check if RSS 2.0 (<channel><item>)
        channel = root.find("channel")
        if channel is not None:
            raw_items = channel.findall("item")
            for idx, item_elem in enumerate(raw_items[:max_items]):
                title = clean_summary(item_elem.findtext("title") or "Untitled", limit=160)
                link = (item_elem.findtext("link") or "").strip()
                desc = clean_summary(item_elem.findtext("description") or "")
                pub_date = (item_elem.findtext("pubDate") or "").strip()

                if not link and item_elem.find("guid") is not None:
                    guid_text = (item_elem.findtext("guid") or "").strip()
                    if guid_text.startswith("http"):
                        link = guid_text

                if link and not (link.startswith("http://") or link.startswith("https://")):
                    link = ""

                items.append(
                    DigestItem(
                        number=start_number + idx,
                        section=section,
                        title=title,
                        summary=desc,
                        source_name=name,
                        url=link,
                        published=pub_date[:25],
                    )
                )
            return items

        # Check if Atom (<feed><entry>)
        entries = root.findall(f"{_ATOM_NS}entry") or root.findall("entry")
        for idx, entry_elem in enumerate(entries[:max_items]):
            title = clean_summary(
                entry_elem.findtext(f"{_ATOM_NS}title") or entry_elem.findtext("title") or "Untitled",
                limit=160,
            )
            # Find link with href
            link = ""
            for link_elem in entry_elem.findall(f"{_ATOM_NS}link") or entry_elem.findall("link"):
                href = link_elem.get("href")
                rel = link_elem.get("rel", "alternate")
                if href and rel == "alternate":
                    link = href.strip()
                    break
                elif href and not link:
                    link = href.strip()

            if not link:
                id_text = (entry_elem.findtext(f"{_ATOM_NS}id") or entry_elem.findtext("id") or "").strip()
                if id_text.startswith("http"):
                    link = id_text

            summary = clean_summary(
                entry_elem.findtext(f"{_ATOM_NS}summary")
                or entry_elem.findtext("summary")
                or entry_elem.findtext(f"{_ATOM_NS}content")
                or entry_elem.findtext("content")
                or ""
            )
            pub_date = (
                entry_elem.findtext(f"{_ATOM_NS}published")
                or entry_elem.findtext("published")
                or entry_elem.findtext(f"{_ATOM_NS}updated")
                or entry_elem.findtext("updated")
                or ""
            ).strip()

            if link and not (link.startswith("http://") or link.startswith("https://")):
                link = ""

            items.append(
                DigestItem(
                    number=start_number + idx,
                    section=section,
                    title=title,
                    summary=summary,
                    source_name=name,
                    url=link,
                    published=pub_date[:25],
                )
            )

        return items

    def _derive_source_name(self, url: str, root: ET.Element) -> str:
        """Extract a readable source name from feed metadata or host domain."""
        channel = root.find("channel")
        if channel is not None:
            feed_title = channel.findtext("title")
            if feed_title:
                return clean_summary(feed_title, limit=40)

        atom_title = root.findtext(f"{_ATOM_NS}title") or root.findtext("title")
        if atom_title:
            return clean_summary(atom_title, limit=40)

        parts = urlsplit(url)
        host = parts.hostname or "Web Feed"
        if host.startswith("www."):
            host = host[4:]
        return host

