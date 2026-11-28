"""Daily Digest Orchestrator.

Coordinates fetching all sections (Stock market, Tech news, AI research,
Education news, User topics), caching, item numbering, and background morning preparation.
"""

from __future__ import annotations

import datetime as dt
import os
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Optional

from app.core.logging import get_logger
from app.digest.feeds import FeedFetcher
from app.digest.market import MarketFetcher
from app.digest.models import DigestItem, DigestReport
from app.digest.store import DigestStore
from app.research.fetcher import SafeFetcher

logger = get_logger("digest")

DEFAULT_TECH_FEEDS = "https://feeds.arstechnica.com/arstechnica/technology-lab, https://www.theverge.com/rss/index.xml"
DEFAULT_AI_FEEDS = "https://export.arxiv.org/api/query?search_query=cat:cs.AI+OR+cat:cs.CL&sortBy=submittedDate&sortOrder=descending&max_results=6"
DEFAULT_EDU_FEEDS = "https://www.thehindu.com/education/feeder/default.rss, https://indianexpress.com/section/education/feed/"
DEFAULT_MARKET_NEWS_FEEDS = "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms, https://www.livemint.com/rss/markets"


@dataclass(frozen=True)
class DigestConfig:
    enabled: bool = False
    market_mode: str = "off"  # off | yahoo
    watchlist: tuple[str, ...] = ("TCS.NS", "INFY.NS", "RELIANCE.NS")
    topics: tuple[str, ...] = ()
    tech_feeds: tuple[str, ...] = ("https://feeds.arstechnica.com/arstechnica/technology-lab",)
    ai_feeds: tuple[str, ...] = (DEFAULT_AI_FEEDS,)
    edu_feeds: tuple[str, ...] = ("https://www.thehindu.com/education/feeder/default.rss",)
    market_news_feeds: tuple[str, ...] = ("https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",)
    cache_minutes: int = 60
    max_items_per_feed: int = 4
    overall_timeout_seconds: float = 30.0

    @classmethod
    def from_env(cls) -> DigestConfig:
        def _split_urls(raw: str, default: str) -> tuple[str, ...]:
            text = raw if raw.strip() else default
            return tuple(u.strip() for u in text.split(",") if u.strip())

        enabled = os.getenv("KRIS_DIGEST_ENABLED", "false").strip().lower() in {"true", "1", "yes"}
        market_mode = os.getenv("KRIS_DIGEST_MARKET", "off").strip().lower()
        if market_mode not in {"yahoo", "off"}:
            market_mode = "off"

        raw_watchlist = os.getenv("KRIS_DIGEST_WATCHLIST", "TCS.NS, INFY.NS, RELIANCE.NS")
        watchlist = tuple(s.strip() for s in raw_watchlist.split(",") if s.strip())

        raw_topics = os.getenv("KRIS_DIGEST_TOPICS", "")
        topics = tuple(t.strip() for t in raw_topics.split(",") if t.strip())

        tech_feeds = _split_urls(os.getenv("KRIS_DIGEST_TECH_FEED", ""), DEFAULT_TECH_FEEDS)
        ai_feeds = _split_urls(os.getenv("KRIS_DIGEST_AI_FEED", ""), DEFAULT_AI_FEEDS)
        edu_feeds = _split_urls(os.getenv("KRIS_DIGEST_EDU_FEED", ""), DEFAULT_EDU_FEEDS)
        market_news_feeds = _split_urls(os.getenv("KRIS_DIGEST_MARKET_NEWS_FEED", ""), DEFAULT_MARKET_NEWS_FEEDS)

        try:
            cache_mins = max(5, int(os.getenv("KRIS_DIGEST_CACHE_MINUTES", "60")))
        except ValueError:
            cache_mins = 60

        return cls(
            enabled=enabled,
            market_mode=market_mode,
            watchlist=watchlist,
            topics=topics,
            tech_feeds=tech_feeds,
            ai_feeds=ai_feeds,
            edu_feeds=edu_feeds,
            market_news_feeds=market_news_feeds,
            cache_minutes=cache_mins,
        )


class DigestOrchestrator:
    """Fetches, caches, and formats the Daily Digest."""

    def __init__(
        self,
        config: Optional[DigestConfig] = None,
        store: Optional[DigestStore] = None,
        fetcher: Optional[SafeFetcher] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.config = config or DigestConfig.from_env()
        self.store = store or DigestStore()
        self.fetcher = fetcher or SafeFetcher(timeout=8.0, max_bytes=1024 * 1024)
        self.feed_fetcher = FeedFetcher(self.fetcher)
        self.market_fetcher = MarketFetcher(mode=self.config.market_mode, fetcher=self.fetcher, feed_fetcher=self.feed_fetcher)
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._fetching = False

    def get_digest(self, force_refresh: bool = False, max_per_section: Optional[int] = None) -> str:
        """Get the formatted digest text. Uses cache if fresh, otherwise fetches synchronously."""
        if not self.config.enabled:
            return "Daily Digest is off. Add KRIS_DIGEST_ENABLED=true to the .env file and restart Kris."

        report = None
        if not force_refresh and self.store.is_fresh(self.config.cache_minutes):
            report = self.store.get_latest_digest()

        if report is None:
            report = self.build_digest_now()

        return report.format_text(max_per_section=max_per_section)

    def trigger_background_preparation(self, on_done: Optional[Callable[[DigestReport], None]] = None) -> bool:
        """Trigger a non-blocking background fetch so morning reminders are not delayed.
        
        Returns:
            bool: True if background thread was started, False if disabled or already fetching.
        """
        if not self.config.enabled:
            return False

        acquired = self._lock.acquire(blocking=False)
        if not acquired:
            return False

        if self._fetching:
            self._lock.release()
            return False

        self._fetching = True
        self._lock.release()

        def _worker() -> None:
            try:
                rep = self.build_digest_now()
                if on_done:
                    on_done(rep)
            except Exception as exc:
                logger.warning("Background digest preparation error: %s", type(exc).__name__)
            finally:
                with self._lock:
                    self._fetching = False

        thread = threading.Thread(target=_worker, name="kris-digest-prep", daemon=True)
        thread.start()
        return True

    def build_digest_now(self) -> DigestReport:
        """Fetch all digest sections synchronously, save to store, and return DigestReport."""
        generated_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        current_number = 1
        sections: dict[str, list[DigestItem]] = {}
        error_notes: list[str] = []

        start_time = self.clock()
        deadline = start_time + self.config.overall_timeout_seconds
        time_limit_hit = False

        def _past_deadline() -> bool:
            return self.clock() >= deadline

        # 1. Market Section
        if not _past_deadline():
            indices, market_items, market_note = self.market_fetcher.fetch_market_section(
                watchlist=list(self.config.watchlist),
                fallback_feed_urls=list(self.config.market_news_feeds),
                start_number=current_number,
            )
            if market_items:
                sections["market_news"] = market_items
                current_number += len(market_items)
        else:
            time_limit_hit = True
            indices, market_note = [], "Market check skipped (time limit)."

        # 2. Tech News
        if not _past_deadline():
            tech_items, current_number = self._fetch_section_feeds(
                self.config.tech_feeds, "tech", current_number, error_notes, deadline
            )
            if tech_items:
                sections["tech"] = tech_items
        else:
            time_limit_hit = True

        # 3. AI & Research
        if not _past_deadline():
            ai_items, current_number = self._fetch_section_feeds(
                self.config.ai_feeds, "ai_research", current_number, error_notes, deadline
            )
            if ai_items:
                sections["ai_research"] = ai_items
        else:
            time_limit_hit = True

        # 4. Education News
        if not _past_deadline():
            edu_items, current_number = self._fetch_section_feeds(
                self.config.edu_feeds, "education", current_number, error_notes, deadline
            )
            if edu_items:
                sections["education"] = edu_items
        else:
            time_limit_hit = True

        # 5. User Topics (Google News RSS queries)
        for topic in self.config.topics:
            topic_clean = topic.strip()
            if not topic_clean:
                continue
            if _past_deadline():
                time_limit_hit = True
                break
            encoded_q = urllib.parse.quote(topic_clean)
            topic_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-IN&gl=IN&ceid=IN:en"
            t_items, current_number = self._fetch_section_feeds(
                (topic_url,), f"topic:{topic_clean}", current_number, error_notes, deadline
            )
            if t_items:
                sections[f"topic:{topic_clean}"] = t_items

        if time_limit_hit:
            error_notes.append("Some feeds were skipped (time limit)")

        report = DigestReport(
            generated_at=generated_at,
            sections=sections,
            market_indices=indices,
            market_note=market_note,
            error_notes=error_notes,
        )

        try:
            self.store.save_digest(report)
        except Exception as exc:
            logger.error("Failed to save digest snapshot: %s", exc)

        return report

    def _fetch_section_feeds(
        self,
        urls: tuple[str, ...],
        section: str,
        start_number: int,
        error_notes: list[str],
        deadline: Optional[float] = None,
    ) -> tuple[list[DigestItem], int]:
        all_items: list[DigestItem] = []
        cur_num = start_number

        for url in urls:
            if deadline is not None and self.clock() >= deadline:
                break
            try:
                items = self.feed_fetcher.fetch_feed(
                    url.strip(),
                    section=section,
                    start_number=cur_num,
                    max_items=self.config.max_items_per_feed,
                )
                all_items.extend(items)
                cur_num += len(items)
                if len(all_items) >= self.config.max_items_per_feed:
                    break
            except Exception as exc:
                error_notes.append(f"Feed error ({url}): {type(exc).__name__}")
                logger.warning("Error fetching feed %s: %s", url, exc)
                continue

        return all_items, cur_num

    def get_item(self, number: int) -> Optional[DigestItem]:
        """Retrieve a specific numbered digest item."""
        return self.store.get_item_by_number(number)

    def is_cached_ready(self) -> bool:
        return self.store.is_fresh(self.config.cache_minutes)
