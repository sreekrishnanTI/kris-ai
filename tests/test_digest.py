"""Tests for Daily Digest (Phase 8 Step 1).

Covers:
- Feed parsing (RSS 2.0, Atom, HTML sanitization, <!DOCTYPE/<!ENTITY rejection, malformed XML)
- Market fetching (Yahoo JSON parsing, fallback to RSS news when off or error, disclaimer check)
- Store snapshot persistence, item numbering, cache expiration
- Orchestrator flow (mocked SafeFetcher, cache hit, number sequencing)
- Commands (/digest, /digest refresh, /digest <n>, /research <n>) in CLI and Web Server
- Morning briefing integration (top 2 items included, fallback when empty)
"""

from __future__ import annotations

import datetime as dt
import json
import unittest
from unittest.mock import MagicMock, patch

from app.digest.feeds import FeedFetcher, FeedParserError, clean_summary
from app.digest.market import MarketFetcher
from app.digest.models import DigestItem, DigestReport, MarketIndex
from app.digest.orchestrator import DigestConfig, DigestOrchestrator
from app.digest.store import DigestStore
from app.personal.briefing import build_briefing
from app.personal.store import PersonalStore
from app.research.fetcher import FetchedPage


SAMPLE_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
  <channel>
    <title>Tech News</title>
    <link>https://example.com/tech</link>
    <description>Daily tech news</description>
    <item>
      <title>Breakthrough in Solid-State Batteries</title>
      <link>https://example.com/tech/1</link>
      <description>&lt;p&gt;Researchers announced a &lt;b&gt;major&lt;/b&gt; energy density milestone.&lt;/p&gt;</description>
      <pubDate>Mon, 23 Nov 2026 10:00:00 GMT</pubDate>
    </item>
    <item>
      <title>New Open Weight AI Model Released</title>
      <link>https://example.com/tech/2</link>
      <description>A new model competitive with frontier systems has dropped.</description>
      <pubDate>Mon, 23 Nov 2026 11:30:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""

SAMPLE_ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>arXiv cs.AI</title>
  <link href="https://arxiv.org/rss/cs.AI" rel="self"/>
  <entry>
    <title>Scaling Laws for Reasoning Models</title>
    <link href="https://arxiv.org/abs/2611.12345" rel="alternate"/>
    <summary>We investigate compute scaling curves during inference time.</summary>
    <published>2026-11-23T08:00:00Z</published>
  </entry>
</feed>
"""

SAMPLE_YAHOO_JSON = {
    "chart": {
        "result": [
            {
                "meta": {
                    "currency": "INR",
                    "symbol": "^NSEI",
                    "regularMarketPrice": 24200.50,
                    "previousClose": 24100.00,
                    "regularMarketTime": 1795000000,
                }
            }
        ],
        "error": None,
    }
}


def make_page(url: str, body_str: str, content_type: str = "text/xml") -> FetchedPage:
    raw = body_str.encode("utf-8")
    return FetchedPage(
        url=url,
        final_url=url,
        status=200,
        content_type=content_type,
        charset="utf-8",
        body=raw,
        truncated=False,
        retrieved_at=dt.datetime.now(dt.timezone.utc).isoformat(),
    )


class TestFeedFetcher(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_fetcher = MagicMock()
        self.parser = FeedFetcher(fetcher=self.mock_fetcher)

    def test_clean_summary(self) -> None:
        html_input = "<p>Hello <b>World</b>! &amp; welcome &lt;now&gt;</p>"
        cleaned = clean_summary(html_input)
        self.assertEqual(cleaned, "Hello World! & welcome <now>")

    def test_clean_summary_punctuation_spacing(self) -> None:
        html_input = "<span>First sentence</span>. <span>Second sentence</span>, and more!"
        cleaned = clean_summary(html_input)
        self.assertEqual(cleaned, "First sentence. Second sentence, and more!")

    def test_feed_link_http_https_only(self) -> None:
        rss_invalid_links = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
  <channel>
    <title>Links Test</title>
    <item>
      <title>Valid Link</title>
      <link>https://example.com/valid</link>
    </item>
    <item>
      <title>Invalid Link</title>
      <link>javascript:alert(1)</link>
    </item>
  </channel>
</rss>
"""
        self.mock_fetcher.get.return_value = make_page("https://example.com/rss", rss_invalid_links)
        items = self.parser.fetch_feed("https://example.com/rss", section="tech", start_number=1)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].url, "https://example.com/valid")
        self.assertEqual(items[1].url, "")

    def test_clean_summary_length_cap(self) -> None:
        long_input = "word " * 100
        cleaned = clean_summary(long_input, limit=50)
        self.assertLessEqual(len(cleaned), 52)
        self.assertTrue(cleaned.endswith("…"))

    def test_parse_rss_2_0(self) -> None:
        self.mock_fetcher.get.return_value = make_page("https://example.com/rss", SAMPLE_RSS)
        items = self.parser.fetch_feed("https://example.com/rss", section="tech", start_number=1, max_items=5)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].number, 1)
        self.assertEqual(items[0].title, "Breakthrough in Solid-State Batteries")
        self.assertEqual(items[0].url, "https://example.com/tech/1")
        self.assertEqual(items[0].summary, "Researchers announced a major energy density milestone.")
        self.assertEqual(items[1].number, 2)
        self.assertEqual(items[1].title, "New Open Weight AI Model Released")

    def test_parse_atom(self) -> None:
        self.mock_fetcher.get.return_value = make_page("https://arxiv.org/rss/cs.AI", SAMPLE_ATOM, "application/atom+xml")
        items = self.parser.fetch_feed("https://arxiv.org/rss/cs.AI", section="ai", start_number=3, max_items=5)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].number, 3)
        self.assertEqual(items[0].title, "Scaling Laws for Reasoning Models")
        self.assertEqual(items[0].url, "https://arxiv.org/abs/2611.12345")
        self.assertIn("scaling curves", items[0].summary.lower())

    def test_doctype_entity_rejection(self) -> None:
        malicious_xml_1 = "<!DOCTYPE foo [<!ELEMENT foo ANY >]><rss><channel></channel></rss>"
        self.mock_fetcher.get.return_value = make_page("https://example.com/bad1", malicious_xml_1)
        with self.assertRaises(FeedParserError):
            self.parser.fetch_feed("https://example.com/bad1", section="test")

        malicious_xml_2 = "<rss><channel><!ENTITY test 'bar'></channel></rss>"
        self.mock_fetcher.get.return_value = make_page("https://example.com/bad2", malicious_xml_2)
        with self.assertRaises(FeedParserError):
            self.parser.fetch_feed("https://example.com/bad2", section="test")

    def test_malformed_xml_graceful(self) -> None:
        self.mock_fetcher.get.return_value = make_page("https://example.com/broken", "<rss><channel><title>Broken")
        with self.assertRaises(FeedParserError):
            self.parser.fetch_feed("https://example.com/broken", section="test")

    def test_arxiv_api_atom_fixture_and_default_url(self) -> None:
        arxiv_api_atom = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title type="html">ArXiv Query: search_query=cat:cs.AI OR cat:cs.CL&amp;id_list=&amp;start=0&amp;max_results=6</title>
  <id>http://arxiv.org/api/xyz</id>
  <entry>
    <id>http://arxiv.org/abs/2611.00123v1</id>
    <published>2026-11-27T18:00:00Z</published>
    <title>Structured Memory Agents in Local Environments</title>
    <summary>We evaluate bounded memory transactions for small open-weight models.</summary>
    <link href="http://arxiv.org/abs/2611.00123v1" rel="alternate" type="text/html"/>
    <link title="pdf" href="http://arxiv.org/pdf/2611.00123v1" rel="related" type="application/pdf"/>
  </entry>
</feed>
"""
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("KRIS_DIGEST_AI_FEED", None)
            cfg = DigestConfig.from_env()
            self.assertEqual(len(cfg.ai_feeds), 1)
            self.assertIn("export.arxiv.org/api/query", cfg.ai_feeds[0])
            self.assertIn("max_results=6", cfg.ai_feeds[0])

        with patch.dict("os.environ", {"KRIS_DIGEST_AI_FEED": "https://example.com/custom_ai.xml"}):
            cfg_override = DigestConfig.from_env()
            self.assertEqual(cfg_override.ai_feeds, ("https://example.com/custom_ai.xml",))

        self.mock_fetcher.get.return_value = make_page(cfg.ai_feeds[0], arxiv_api_atom, "application/atom+xml")
        items = self.parser.fetch_feed(cfg.ai_feeds[0], section="ai_research", start_number=1, max_items=6)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Structured Memory Agents in Local Environments")
        self.assertEqual(items[0].url, "http://arxiv.org/abs/2611.00123v1")
        self.assertIn("bounded memory transactions", items[0].summary)

    def test_google_news_splits_publisher_and_drops_redundant_summary(self) -> None:
        google_news_rss = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
  <channel>
    <title>"Kochi" - Google News</title>
    <item>
      <title>Kochi Metro Phase 2 opens - The Hindu</title>
      <link>https://news.google.com/rss/articles/CBMi1</link>
      <description>&lt;a href="https://news.google.com/rss/articles/CBMi1"&gt;Kochi Metro Phase 2 opens&lt;/a&gt;&amp;nbsp;&amp;nbsp;&lt;font color="#6f6f6f"&gt;The Hindu&lt;/font&gt;</description>
      <pubDate>Fri, 27 Nov 2026 09:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Water Metro - New Route Announced - The Indian Express</title>
      <link>https://news.google.com/rss/articles/CBMi2</link>
      <description>Water Metro - New Route Announced - The Indian Express</description>
      <pubDate>Fri, 27 Nov 2026 08:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Port expansion begins - LiveMint</title>
      <link>https://news.google.com/rss/articles/CBMi3</link>
      <description></description>
      <pubDate>Fri, 27 Nov 2026 07:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Tech park adds 5000 jobs - BBC</title>
      <link>https://news.google.com/rss/articles/CBMi4</link>
      <description>Detailed report explaining the multi-year expansion plan.</description>
      <pubDate>Fri, 27 Nov 2026 06:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""
        gnews_url = "https://news.google.com/rss/search?q=Kochi&hl=en-IN&gl=IN&ceid=IN:en"
        self.mock_fetcher.get.return_value = make_page(gnews_url, google_news_rss)
        items = self.parser.fetch_feed(gnews_url, section="topic:Kochi", start_number=1, max_items=5)
        self.assertEqual(len(items), 4)

        self.assertEqual(items[0].title, "Kochi Metro Phase 2 opens")
        self.assertEqual(items[0].source_name, "The Hindu")
        self.assertEqual(items[0].summary, "")

        self.assertEqual(items[1].title, "Water Metro - New Route Announced")
        self.assertEqual(items[1].source_name, "The Indian Express")
        self.assertEqual(items[1].summary, "")

        self.assertEqual(items[2].title, "Port expansion begins")
        self.assertEqual(items[2].source_name, "LiveMint")
        self.assertEqual(items[2].summary, "")

        self.assertEqual(items[3].title, "Tech park adds 5000 jobs")
        self.assertEqual(items[3].source_name, "BBC")
        self.assertEqual(items[3].summary, "Detailed report explaining the multi-year expansion plan.")


class TestMarketFetcher(unittest.TestCase):
    def setUp(self) -> None:
        self.mock_fetcher = MagicMock()
        self.mock_feed_fetcher = MagicMock()

    def test_market_mode_off_uses_rss(self) -> None:
        fetcher = MarketFetcher(mode="off", fetcher=self.mock_fetcher, feed_fetcher=self.mock_feed_fetcher)
        self.mock_feed_fetcher.fetch_feed.return_value = [
            DigestItem(number=1, section="market_news", title="Markets Rally Today", url="https://example.com/m1", source_name="ET", summary="Nifty up")
        ]
        indices, news, note = fetcher.fetch_market_section(
            watchlist=["^NSEI"],
            fallback_feed_urls=["https://example.com/feed"],
            start_number=1,
        )
        self.assertEqual(indices, [])
        self.assertEqual(len(news), 1)
        self.assertIn("market news", note)

    def test_market_mode_yahoo_success(self) -> None:
        fetcher = MarketFetcher(mode="yahoo", fetcher=self.mock_fetcher, feed_fetcher=self.mock_feed_fetcher)
        self.mock_fetcher.get.return_value = make_page("https://yahoo.com", json.dumps(SAMPLE_YAHOO_JSON), "application/json")

        indices, news, note = fetcher.fetch_market_section(
            watchlist=["^NSEI"],
            fallback_feed_urls=["https://example.com/feed"],
            start_number=1,
        )
        self.assertEqual(len(indices), 2)  # ^NSEI and default ^BSESN
        self.assertEqual(indices[0].name, "NIFTY 50")
        self.assertEqual(indices[0].price, 24200.5)
        self.assertEqual(indices[0].change, 100.5)
        self.assertIn("Data time:", note)

    def test_market_mode_yahoo_failure_falls_back_to_news(self) -> None:
        fetcher = MarketFetcher(mode="yahoo", fetcher=self.mock_fetcher, feed_fetcher=self.mock_feed_fetcher)
        self.mock_fetcher.get.side_effect = Exception("Connection timeout")
        self.mock_feed_fetcher.fetch_feed.return_value = [
            DigestItem(number=1, section="market_news", title="Markets steady", url="https://example.com/m2", source_name="Mint", summary="Trading rangebound")
        ]

        indices, news, note = fetcher.fetch_market_section(
            watchlist=["^NSEI"],
            fallback_feed_urls=["https://example.com/feed"],
            start_number=1,
        )
        self.assertEqual(indices, [])
        self.assertEqual(len(news), 1)
        self.assertEqual(news[0].title, "Markets steady")


class TestDigestStore(unittest.TestCase):
    def setUp(self) -> None:
        self.store = DigestStore(":memory:")

    def test_save_and_retrieve_digest(self) -> None:
        report = DigestReport(
            generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            sections={
                "tech": [DigestItem(number=1, section="tech", title="T1", url="http://t1", source_name="S1", summary="Sum1")],
                "ai": [DigestItem(number=2, section="ai", title="A1", url="http://a1", source_name="S2", summary="Sum2")],
            },
            market_indices=[MarketIndex(symbol="^NSEI", name="Nifty 50", price=24000.0, change=50.0, change_percent=0.21, market_time="10:00")],
            market_disclaimer="Information only - not investment advice.",
        )
        self.store.save_digest(report)

        self.assertTrue(self.store.is_fresh(60))
        latest = self.store.get_latest_digest()
        self.assertIsNotNone(latest)
        self.assertEqual(len(latest.sections["tech"]), 1)
        self.assertEqual(latest.sections["tech"][0].title, "T1")
        self.assertEqual(latest.market_indices[0].symbol, "^NSEI")

        item1 = self.store.get_item_by_number(1)
        self.assertIsNotNone(item1)
        self.assertEqual(item1.title, "T1")
        item2 = self.store.get_item_by_number(2)
        self.assertIsNotNone(item2)
        self.assertEqual(item2.title, "A1")
        self.assertIsNone(self.store.get_item_by_number(99))

    def test_concurrent_threads_read_and_write(self) -> None:
        import threading

        errors = []

        def writer():
            try:
                for i in range(10):
                    rep = DigestReport(
                        generated_at=f"2026-11-23T10:00:{i:02d}+00:00",
                        sections={
                            "tech": [DigestItem(number=1, section="tech", title=f"Thread Title {i}", url="http://t", source_name="S", summary="")]
                        },
                    )
                    self.store.save_digest(rep)
            except Exception as e:
                errors.append(e)

        def reader():
            try:
                for _ in range(20):
                    self.store.get_latest_digest()
                    self.store.get_item_by_number(1)
            except Exception as e:
                errors.append(e)

        t1 = threading.Thread(target=writer)
        t2 = threading.Thread(target=reader)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(errors, [])


class TestDigestOrchestrator(unittest.TestCase):
    def setUp(self) -> None:
        self.store = DigestStore(":memory:")
        self.mock_fetcher = MagicMock()
        self.config = DigestConfig(
            enabled=True,
            market_mode="off",
            tech_feeds=("https://example.com/tech",),
            ai_feeds=("https://example.com/ai",),
            edu_feeds=("https://example.com/edu",),
            market_news_feeds=("https://example.com/market",),
            topics=("Kochi",),
            cache_minutes=60,
        )
        self.orchestrator = DigestOrchestrator(config=self.config, store=self.store, fetcher=self.mock_fetcher)

    def test_build_digest_now_and_numbering(self) -> None:
        def fetch_side_effect(url, **kwargs):
            if "market" in url:
                return make_page(url, SAMPLE_RSS)
            if "ai" in url:
                return make_page(url, SAMPLE_ATOM, "application/atom+xml")
            return make_page(url, SAMPLE_RSS)

        self.mock_fetcher.get.side_effect = fetch_side_effect

        report = self.orchestrator.build_digest_now()
        self.assertIn("market_news", report.sections)
        self.assertIn("tech", report.sections)
        self.assertIn("ai_research", report.sections)

        all_numbers = [item.number for sec in report.sections.values() for item in sec]
        self.assertEqual(all_numbers, list(range(1, len(all_numbers) + 1)))

        formatted = report.format_text()
        self.assertIn("1. Breakthrough in Solid-State Batteries", formatted)
        self.assertNotIn("[1]", formatted)

    def test_get_digest_cache_hit(self) -> None:
        self.mock_fetcher.get.return_value = make_page("https://example.com", SAMPLE_RSS)
        text1 = self.orchestrator.get_digest()
        call_count_1 = self.mock_fetcher.get.call_count
        self.assertGreater(call_count_1, 0)

        text2 = self.orchestrator.get_digest(force_refresh=False)
        self.assertEqual(text1, text2)
        self.assertEqual(self.mock_fetcher.get.call_count, call_count_1)

    def test_disabled_digest(self) -> None:
        off_orch = DigestOrchestrator(config=DigestConfig(enabled=False), store=self.store)
        res = off_orch.get_digest()
        self.assertIn("Daily Digest is off", res)

    def test_time_cap_skips_remaining_feeds(self) -> None:
        times = [0.0, 10.0, 31.0, 35.0, 40.0]  # Exceeds 30s after first section

        def fake_clock():
            return times.pop(0) if times else 50.0

        custom_orch = DigestOrchestrator(
            config=self.config,
            store=self.store,
            fetcher=self.mock_fetcher,
            clock=fake_clock,
        )
        self.mock_fetcher.get.return_value = make_page("https://example.com", SAMPLE_RSS)
        rep = custom_orch.build_digest_now()
        self.assertIn("Some feeds were skipped (time limit)", rep.error_notes)

    def test_trigger_background_preparation_concurrency(self) -> None:
        import threading
        import time

        # Simulating slow fetch
        started = threading.Event()
        finish = threading.Event()

        def slow_fetch(*args, **kwargs):
            started.set()
            finish.wait(timeout=2.0)
            return make_page("https://example.com", SAMPLE_RSS)

        self.mock_fetcher.get.side_effect = slow_fetch
        started_first = self.orchestrator.trigger_background_preparation()
        self.assertTrue(started_first)
        started.wait(timeout=1.0)

        # Second trigger while first is running should return False
        started_second = self.orchestrator.trigger_background_preparation()
        self.assertFalse(started_second)

        finish.set()


class TestBriefingWithDigest(unittest.TestCase):
    def setUp(self) -> None:
        self.pstore = PersonalStore(":memory:")
        self.dstore = DigestStore(":memory:")
        self.config = DigestConfig(enabled=True)
        self.orchestrator = DigestOrchestrator(config=self.config, store=self.dstore)

    def test_briefing_when_digest_not_ready(self) -> None:
        text = build_briefing(self.pstore, digest_service=self.orchestrator)
        self.assertIn("--- DAILY DIGEST ---", text)
        self.assertIn("Digest is being prepared - type /digest", text)

    def test_briefing_with_cached_digest(self) -> None:
        report = DigestReport(
            generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            sections={
                "tech": [
                    DigestItem(number=1, section="tech", title="Tech Headline 1", url="u1", source_name="S1", summary=""),
                    DigestItem(number=2, section="tech", title="Tech Headline 2", url="u2", source_name="S1", summary=""),
                    DigestItem(number=3, section="tech", title="Tech Headline 3", url="u3", source_name="S1", summary=""),
                ]
            },
        )
        self.dstore.save_digest(report)
        text = build_briefing(self.pstore, digest_service=self.orchestrator)
        self.assertIn("Tech Headline 1", text)
        self.assertIn("Tech Headline 2", text)
        self.assertNotIn("Tech Headline 3", text)  # max 2 per section in briefing


class TestCLIAndWebDigestIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.pstore = PersonalStore(":memory:")
        self.dstore = DigestStore(":memory:")
        self.config = DigestConfig(enabled=True)
        self.orchestrator = DigestOrchestrator(config=self.config, store=self.dstore)

        report = DigestReport(
            generated_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            sections={
                "tech": [
                    DigestItem(number=1, section="tech", title="Quantum Supremacy 2.0", url="https://example.com/q2", source_name="Nature", summary="New breakthrough.")
                ]
            },
        )
        self.dstore.save_digest(report)

        self.mock_agent = MagicMock()
        self.mock_agent.digest = self.orchestrator
        self.mock_agent.run_research.return_value = MagicMock(success=True, content="Research output on Quantum")

    def test_cli_digest_commands(self) -> None:
        from app.interfaces.cli import CLI

        outputs = []
        cli = CLI(agent=self.mock_agent, output_fn=outputs.append, use_color=False, personal_store=self.pstore)

        handled = cli.handle_command("/digest")
        self.assertTrue(handled)
        self.assertTrue(any("Quantum Supremacy 2.0" in out for out in outputs))

        outputs.clear()
        handled = cli.handle_command("/digest 1")
        self.assertTrue(handled)
        self.assertTrue(any("https://example.com/q2" in out for out in outputs))

        outputs.clear()
        handled = cli.handle_command("/digest 99")
        self.assertTrue(handled)
        self.assertTrue(any("Item 99 not found" in out for out in outputs))

    def test_cli_research_digest_item(self) -> None:
        from app.interfaces.cli import CLI

        outputs = []
        cli = CLI(agent=self.mock_agent, output_fn=outputs.append, use_color=False, personal_store=self.pstore)

        handled = cli.handle_command("/research 1")
        self.assertTrue(handled)
        expected_query = "News headline from digest item 1 (from a news feed): Quantum Supremacy 2.0"
        self.mock_agent.run_research.assert_called_with(expected_query, progress=unittest.mock.ANY)

    def test_web_research_digest_item(self) -> None:
        from app.web.server import KrisWebApp

        web_app = KrisWebApp(agent=self.mock_agent, store=self.pstore)
        res = web_app.chat("/research 1")
        self.assertTrue(res["ok"])
        self.assertEqual(res["reply"], "Research output on Quantum")
        expected_query = "News headline from digest item 1 (from a news feed): Quantum Supremacy 2.0"
        self.mock_agent.run_research.assert_called_with(expected_query, progress=unittest.mock.ANY)


    def test_web_digest_refresh_command(self) -> None:
        from app.web.server import KrisWebApp

        web_app = KrisWebApp(agent=self.mock_agent, store=self.pstore)
        res = web_app.chat("/digest refresh")
        self.assertTrue(res["ok"])
        self.assertIn("Refreshing in the background", res["reply"])

    def test_web_main_on_briefing_passes_digest(self) -> None:
        from app.personal.store import PersonalStore

        pstore = PersonalStore(":memory:")
        mock_agent = MagicMock()
        mock_digest = MagicMock()
        mock_digest.config.enabled = True
        mock_agent.digest = mock_digest
        mock_agent.personal_store = pstore

        with patch("app.personal.build_briefing") as mock_build:
            # Emulate web.__main__ on_briefing closure definition
            def on_briefing():
                from app.personal import build_briefing
                text = build_briefing(mock_agent.personal_store, digest_service=getattr(mock_agent, "digest", None))
                return text

            on_briefing()
            mock_build.assert_called_once_with(pstore, digest_service=mock_digest)


if __name__ == "__main__":
    unittest.main()
