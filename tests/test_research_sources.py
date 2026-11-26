"""Phase 7 Step 2: search sources and search tools. All network access is replaced by fake responses."""

from __future__ import annotations

import json
import unittest
from typing import Any, Optional
from unittest.mock import patch

from app.research import FetchError, SearchPapersTool, SearchPubMedTool, SearchWebTool, SearchWikipediaTool
from app.research.fetcher import FetchedPage
from app.research.sources import (ArxivSource, BraveSource, OpenAlexSource, PubMedSource, RateLimiter, SearchHit,
                                  SearxngSource, WikipediaSource, _openalex_abstract, clean_text, format_hits)
from app.research.tools import create_research_tools, web_search_source
from app.tools.base import AutonomyLevel

WIKI = {"query": {"search": [
    {"title": "Kochi Metro", "snippet": 'The <span class="searchmatch">Kochi</span> Metro is a rapid transit &amp; system',
     "timestamp": "2026-10-01T10:00:00Z"},
    {"title": "Kochi Water Metro", "snippet": "Boats", "timestamp": "2026-09-01T10:00:00Z"},
]}}

ARXIV = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2005.11401v4</id>
    <published>2020-05-22T17:55:53Z</published>
    <title>Retrieval-Augmented Generation for
      Knowledge-Intensive NLP Tasks</title>
    <summary>Large pre-trained language models have been shown to store factual knowledge.</summary>
    <author><name>Patrick Lewis</name></author>
    <author><name>Ethan Perez</name></author>
  </entry>
</feed>"""

OPENALEX = {"results": [
    {"display_name": "Attention Is All You Need", "doi": "https://doi.org/10.48550/arxiv.1706.03762",
     "publication_year": 2017, "cited_by_count": 100000, "is_retracted": False,
     "abstract_inverted_index": {"The": [0], "dominant": [1], "models": [2]},
     "authorships": [{"author": {"display_name": "Ashish Vaswani"}}]},
    {"display_name": "Bad study", "doi": None, "id": "https://openalex.org/W1",
     "primary_location": {"landing_page_url": "https://journal.example/bad"}, "publication_year": 2019,
     "is_retracted": True, "cited_by_count": 3},
    {"display_name": "", "doi": "https://doi.org/x"},
]}

PUBMED_IDS = {"esearchresult": {"idlist": ["111", "222"]}}
PUBMED_SUMMARY = {"result": {"uids": ["111", "222"],
                             "111": {"title": "Vitamin B12 status in vegans.", "pubdate": "2024 Mar",
                                     "source": "Nutrients", "authors": [{"name": "Rao A"}]},
                             "222": {"title": "", "pubdate": "2020"}}}

BRAVE = {"web": {"results": [{"title": "Kochi Metro news", "url": "https://news.example/kmrl",
                              "description": "<strong>New</strong> line opens", "age": "2 days ago"},
                             {"title": "bad", "url": "javascript:alert(1)"}]}}


def page_of(body: Any, content_type: str = "application/json") -> FetchedPage:
    raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    return FetchedPage(url="https://x", final_url="https://x", status=200, content_type=content_type,
                       charset="utf-8", body=raw, truncated=False, retrieved_at="now")


class FakeFetcher:
    def __init__(self, *pages: FetchedPage):
        self.pages = list(pages)
        self.calls: list[tuple[str, Optional[dict]]] = []

    def get(self, url: str, headers: Optional[dict[str, str]] = None) -> FetchedPage:
        self.calls.append((url, headers))
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def no_wait(source):
    source.limiter = RateLimiter(0)
    return source


class TestSources(unittest.TestCase):
    def test_wikipedia_english_and_malayalam(self):
        fetcher = FakeFetcher(page_of(WIKI), page_of(WIKI))
        source = no_wait(WikipediaSource(fetcher))
        hits = source.search("Kochi Metro", 5)
        self.assertEqual(hits[0].title, "Kochi Metro")
        self.assertEqual(hits[0].url, "https://en.wikipedia.org/wiki/Kochi_Metro")
        self.assertEqual(hits[0].snippet, "The Kochi Metro is a rapid transit & system")
        self.assertEqual(hits[0].published, "2026-10-01")
        source.search("കൊച്ചി", 5, lang="ml")
        self.assertTrue(fetcher.calls[1][0].startswith("https://ml.wikipedia.org/w/api.php?"))

    def test_wikipedia_rejects_odd_language_codes(self):
        for lang in ["evil.com/x", "en.attacker", "1"]:
            with self.subTest(lang=lang), self.assertRaises(FetchError):
                no_wait(WikipediaSource(FakeFetcher())).search("x", 3, lang=lang)

    def test_arxiv_atom(self):
        hits = no_wait(ArxivSource(FakeFetcher(page_of(ARXIV, "application/atom+xml")))).search("rag", 3)
        self.assertEqual(hits[0].title, "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks")
        self.assertEqual(hits[0].url, "https://arxiv.org/abs/2005.11401v4")
        self.assertEqual(hits[0].authors, ("Patrick Lewis", "Ethan Perez"))
        self.assertIn("not peer-reviewed", hits[0].source_type)

    def test_arxiv_bad_xml(self):
        with self.assertRaises(FetchError):
            no_wait(ArxivSource(FakeFetcher(page_of("<feed", "application/atom+xml")))).search("x", 3)

    def test_openalex_abstract_retraction_and_citations(self):
        hits = no_wait(OpenAlexSource(FakeFetcher(page_of(OPENALEX)))).search("attention", 5)
        self.assertEqual(len(hits), 2)  # the untitled one is skipped
        self.assertEqual(hits[0].snippet, "The dominant models")
        self.assertEqual(hits[0].extra, "cited by 100000")
        self.assertEqual(hits[1].url, "https://journal.example/bad")
        self.assertTrue(hits[1].extra.startswith("RETRACTED"))

    def test_openalex_abstract_ignores_junk(self):
        self.assertEqual(_openalex_abstract({"a": [1], "b": [0], "c": ["x", -1, 99999]}), "b a")
        self.assertEqual(_openalex_abstract(None), "")

    def test_pubmed_two_step(self):
        fetcher = FakeFetcher(page_of(PUBMED_IDS), page_of(PUBMED_SUMMARY))
        hits = no_wait(PubMedSource(fetcher)).search("b12 vegan", 5)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].url, "https://pubmed.ncbi.nlm.nih.gov/111/")
        self.assertIn("id=111%2C222", fetcher.calls[1][0])

    def test_pubmed_no_results_makes_one_call(self):
        fetcher = FakeFetcher(page_of({"esearchresult": {"idlist": []}}))
        self.assertEqual(no_wait(PubMedSource(fetcher)).search("zzz", 5), [])
        self.assertEqual(len(fetcher.calls), 1)

    def test_brave_sends_key_in_header_only(self):
        fetcher = FakeFetcher(page_of(BRAVE))
        source = no_wait(BraveSource("SECRET-KEY-123", fetcher))
        hits = source.search("kochi metro", 5)
        url, headers = fetcher.calls[0]
        self.assertNotIn("SECRET", url)
        self.assertEqual(headers["X-Subscription-Token"], "SECRET-KEY-123")
        self.assertNotIn("SECRET", repr(source))
        self.assertEqual([h.url for h in hits], ["https://news.example/kmrl"])
        self.assertEqual(hits[0].snippet, "New line opens")

    def test_bad_json_is_a_fetch_error(self):
        with self.assertRaises(FetchError):
            no_wait(WikipediaSource(FakeFetcher(page_of("not json", "text/plain")))).search("x", 3)

    def test_rate_limiter_waits_between_calls(self):
        now = [100.0]
        waits = []
        limiter = RateLimiter(3.0, clock=lambda: now[0], sleep=lambda s: (waits.append(s), now.__setitem__(0, now[0] + s)))
        limiter.wait()
        now[0] += 1.0
        limiter.wait()
        self.assertEqual(waits, [2.0])

    def test_clean_text_and_formatting(self):
        self.assertEqual(clean_text("<b>a</b>   &amp;\n b"), "a & b")
        self.assertTrue(clean_text("word " * 200, 50).endswith("…"))
        text = format_hits([SearchHit("T", "https://u", "s", "paper", "2020", ("A", "B", "C", "D"), "cited by 5")])
        self.assertTrue(text.startswith("<search_results>") and text.endswith("</search_results>"))
        self.assertIn("[1] T (paper, 2020, cited by 5)", text)
        self.assertIn("by A, B, C et al.", text)


class TestSearxng(unittest.TestCase):
    def test_bad_urls_refused(self):
        for bad in ["ftp://x", "localhost:8080", "http://user:pw@localhost:8080", ""]:
            with self.subTest(bad=bad), self.assertRaises(FetchError):
                SearxngSource(bad)

    def test_parses_results_from_the_configured_server_only(self):
        source = no_wait(SearxngSource("http://localhost:8080/"))
        body = json.dumps({"results": [{"title": "A", "url": "https://a.example", "content": "c",
                                        "publishedDate": "2026-11-01T00:00:00"},
                                       {"title": "B", "url": "file:///etc/passwd"}]}).encode()

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return body

        with patch.object(source._opener, "open", return_value=Resp()) as opened:
            hits = source.search("kochi", 5)
        self.assertTrue(opened.call_args[0][0].full_url.startswith("http://localhost:8080/search?q=kochi"))
        self.assertEqual([h.url for h in hits], ["https://a.example"])

    def test_server_down_is_explained(self):
        source = no_wait(SearxngSource("http://localhost:8080"))
        with patch.object(source._opener, "open", side_effect=ConnectionRefusedError()):
            with self.assertRaises(FetchError) as ctx:
                source.search("x", 3)
        self.assertIn("SearXNG", str(ctx.exception))


class FakeSource:
    def __init__(self, name, hits=None, error=None):
        self.name, self.hits, self.error, self.calls = name, hits or [], error, []

    def search(self, query, limit=5, **options):
        self.calls.append((query, limit, options))
        if self.error:
            raise self.error
        return self.hits[:limit]


HIT = SearchHit("Kochi Metro", "https://en.wikipedia.org/wiki/Kochi_Metro", "rapid transit", "encyclopedia")


class TestSearchTools(unittest.TestCase):
    def test_all_read_only_and_untrusted(self):
        for tool in [SearchWikipediaTool(FakeSource("w")), SearchPapersTool([]), SearchPubMedTool(FakeSource("p")),
                     SearchWebTool(FakeSource("b"))]:
            with self.subTest(tool=tool.name):
                self.assertEqual(tool.autonomy_level, AutonomyLevel.LEVEL_0)
                self.assertTrue(tool.returns_untrusted_content)

    def test_wikipedia_tool_output(self):
        source = FakeSource("w", [HIT])
        result = SearchWikipediaTool(source).execute({"query": "Kochi Metro", "lang": "ml"})
        self.assertTrue(result.success)
        self.assertIn("[1] Kochi Metro", result.data["results"])
        self.assertIn("untrusted", result.data["source"])
        self.assertEqual(source.calls[0][2], {"lang": "ml"})

    def test_empty_results_say_so(self):
        result = SearchPubMedTool(FakeSource("p")).execute({"query": "nothing here"})
        self.assertTrue(result.success)
        self.assertEqual(result.data["count"], 0)
        self.assertIn("found nothing", result.data["note"])

    def test_papers_merge_dedupe_and_partial_failure(self):
        a = FakeSource("openalex", [SearchHit("Same Paper", "https://doi.org/1"), SearchHit("Other", "https://o")])
        b = FakeSource("arxiv", [SearchHit("Same paper.", "https://arxiv.org/abs/1")])
        result = SearchPapersTool([a, b]).execute({"query": "x y"})
        self.assertEqual(result.data["count"], 2)
        c = FakeSource("arxiv", error=FetchError("The site took too long to answer."))
        result = SearchPapersTool([a, c]).execute({"query": "x y"})
        self.assertTrue(result.success)
        self.assertIn("arxiv", result.data["warning"])
        result = SearchPapersTool([c]).execute({"query": "x y"})
        self.assertFalse(result.success)
        self.assertIn("too long", result.error)

    def test_query_validation(self):
        tool = SearchWikipediaTool(FakeSource("w"))
        self.assertFalse(tool.execute({}).success)
        self.assertFalse(tool.execute({"query": "x"}).success)
        self.assertFalse(tool.execute({"query": "y" * 301}).success)

    def test_web_search_only_when_configured(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(web_search_source())
            self.assertNotIn("search_web", [t.name for t in create_research_tools()])
        with patch.dict("os.environ", {"KRIS_SEARCH_BACKEND": "brave", "KRIS_SEARCH_API_KEY": "k"}):
            self.assertIn("search_web", [t.name for t in create_research_tools()])
        with patch.dict("os.environ", {"KRIS_SEARCH_BACKEND": "brave"}, clear=True):
            self.assertIsNone(web_search_source())  # no key, no web search
        with patch.dict("os.environ", {"KRIS_SEARCH_BACKEND": "searxng", "KRIS_SEARXNG_URL": "ftp://bad"}):
            names = [t.name for t in create_research_tools()]  # a bad URL must not stop Kris
            self.assertNotIn("search_web", names)
            self.assertIn("search_wikipedia", names)


if __name__ == "__main__":
    unittest.main()
