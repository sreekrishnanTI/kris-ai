"""Search sources for Research Mode (Phase 7 Step 2).

Every source turns a query into a list of SearchHit. Public APIs go through SafeFetcher (public https only).
The only exception is a self-hosted SearXNG server whose address the user sets in .env; that address is
trusted because it comes from the user, never from a web page.
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.research.fetcher import USER_AGENT, FetchError, SafeFetcher

MAX_RESULTS = 8
SNIPPET_CHARS = 320
_TAG_RE = re.compile(r"<[^>]+>")
_LANG_RE = re.compile(r"^[a-z]{2,3}$")


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str = ""
    source_type: str = ""  # encyclopedia, preprint, paper, medical paper, web
    published: str = ""
    authors: tuple[str, ...] = field(default_factory=tuple)
    extra: str = ""  # e.g. "cited by 120", "retracted"


def clean_text(value: Any, limit: int = SNIPPET_CHARS) -> str:
    text = html.unescape(_TAG_RE.sub("", str(value or "")))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0] + "…"
    return text


class RateLimiter:
    """Keeps a minimum gap between calls to one service (APIs ask for this; arXiv asks for ~3 s)."""

    def __init__(self, min_interval: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.min_interval = min_interval
        self._clock, self._sleep = clock, sleep
        self._last: Optional[float] = None
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if self._last is not None and now - self._last < self.min_interval:
                self._sleep(self.min_interval - (now - self._last))
                now = self._clock()
            self._last = now


def _json(fetcher: SafeFetcher, url: str, headers: Optional[dict[str, str]] = None) -> Any:
    page = fetcher.get(url, headers={"Accept": "application/json", **(headers or {})})
    try:
        return json.loads(page.text())
    except ValueError:
        raise FetchError("The search service sent an answer KRIS could not read.") from None


class SearchSource:
    name = "source"
    min_interval = 1.0

    def __init__(self, fetcher: Optional[SafeFetcher] = None) -> None:
        self.fetcher = fetcher or SafeFetcher(timeout=12, max_bytes=1024 * 1024)
        self.limiter = RateLimiter(self.min_interval)

    def search(self, query: str, limit: int = 5, **options: Any) -> list[SearchHit]:
        self.limiter.wait()
        return self._search(query.strip(), max(1, min(limit, MAX_RESULTS)), **options)[:limit]

    def _search(self, query: str, limit: int, **options: Any) -> list[SearchHit]:
        raise NotImplementedError


class WikipediaSource(SearchSource):
    name = "wikipedia"

    def _search(self, query: str, limit: int, lang: str = "en", **_: Any) -> list[SearchHit]:
        lang = (lang or "en").lower()
        if not _LANG_RE.match(lang):
            raise FetchError("Language must be a short Wikipedia code like 'en' or 'ml'.")
        params = urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": query,
                                         "srlimit": limit, "format": "json", "utf8": 1})
        data = _json(self.fetcher, f"https://{lang}.wikipedia.org/w/api.php?{params}")
        hits = []
        for item in (data.get("query") or {}).get("search") or []:
            title = str(item.get("title") or "")
            if not title:
                continue
            page = urllib.parse.quote(title.replace(" ", "_"), safe="_()',")
            hits.append(SearchHit(title=title, url=f"https://{lang}.wikipedia.org/wiki/{page}",
                                  snippet=clean_text(item.get("snippet")), source_type="encyclopedia",
                                  published=str(item.get("timestamp") or "")[:10]))
        return hits


_ATOM = "{http://www.w3.org/2005/Atom}"


class ArxivSource(SearchSource):
    name = "arxiv"
    min_interval = 3.0  # arXiv API terms ask for at most one request every 3 seconds

    def _search(self, query: str, limit: int, **_: Any) -> list[SearchHit]:
        params = urllib.parse.urlencode({"search_query": f"all:{query}", "start": 0, "max_results": limit,
                                         "sortBy": "relevance"})
        page = self.fetcher.get(f"https://export.arxiv.org/api/query?{params}",
                                headers={"Accept": "application/atom+xml"})
        try:
            root = ET.fromstring(page.body)
        except ET.ParseError:
            raise FetchError("arXiv sent an answer KRIS could not read.") from None
        hits = []
        for entry in root.findall(f"{_ATOM}entry"):
            title = clean_text(entry.findtext(f"{_ATOM}title"), 200)
            url = (entry.findtext(f"{_ATOM}id") or "").strip()
            if not title or not url.startswith("http"):
                continue
            authors = tuple(clean_text(a.findtext(f"{_ATOM}name"), 80)
                            for a in entry.findall(f"{_ATOM}author"))[:5]
            hits.append(SearchHit(title=title, url=url.replace("http://", "https://", 1),
                                  snippet=clean_text(entry.findtext(f"{_ATOM}summary")),
                                  source_type="preprint (not peer-reviewed)",
                                  published=(entry.findtext(f"{_ATOM}published") or "")[:10], authors=authors))
        return hits


def _openalex_abstract(index: Any) -> str:
    if not isinstance(index, dict):
        return ""
    words: dict[int, str] = {}
    for word, positions in index.items():
        for pos in positions if isinstance(positions, list) else []:
            if isinstance(pos, int) and 0 <= pos < 5000:
                words[pos] = word
    return " ".join(words[i] for i in sorted(words))


class OpenAlexSource(SearchSource):
    name = "openalex"

    def _search(self, query: str, limit: int, **_: Any) -> list[SearchHit]:
        params = urllib.parse.urlencode({"search": query, "per_page": limit})
        data = _json(self.fetcher, f"https://api.openalex.org/works?{params}")
        hits = []
        for work in data.get("results") or []:
            title = clean_text(work.get("display_name") or work.get("title"), 200)
            location = work.get("primary_location") or {}
            url = (work.get("doi") or location.get("landing_page_url") or work.get("id") or "")
            if not title or not str(url).startswith("http"):
                continue
            authors = tuple(clean_text((a.get("author") or {}).get("display_name"), 80)
                            for a in (work.get("authorships") or [])[:5])
            extra = [f"cited by {work['cited_by_count']}"] if isinstance(work.get("cited_by_count"), int) else []
            if work.get("is_retracted"):
                extra.insert(0, "RETRACTED")
            hits.append(SearchHit(title=title, url=str(url),
                                  snippet=clean_text(_openalex_abstract(work.get("abstract_inverted_index"))),
                                  source_type="paper", published=str(work.get("publication_year") or ""),
                                  authors=authors, extra=", ".join(extra)))
        return hits


class PubMedSource(SearchSource):
    name = "pubmed"
    min_interval = 0.5  # NCBI allows about 3 requests per second without a key; each search makes two

    def _search(self, query: str, limit: int, **_: Any) -> list[SearchHit]:
        base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
        ids_data = _json(self.fetcher, f"{base}/esearch.fcgi?" + urllib.parse.urlencode(
            {"db": "pubmed", "term": query, "retmode": "json", "retmax": limit, "sort": "relevance"}))
        ids = [i for i in (ids_data.get("esearchresult") or {}).get("idlist") or [] if str(i).isdigit()]
        if not ids:
            return []
        self.limiter.wait()
        summary = _json(self.fetcher, f"{base}/esummary.fcgi?" + urllib.parse.urlencode(
            {"db": "pubmed", "id": ",".join(ids), "retmode": "json"}))
        result = summary.get("result") or {}
        hits = []
        for uid in ids:
            item = result.get(uid) or {}
            title = clean_text(item.get("title"), 200)
            if not title:
                continue
            authors = tuple(clean_text(a.get("name"), 80) for a in (item.get("authors") or [])[:5])
            hits.append(SearchHit(title=title, url=f"https://pubmed.ncbi.nlm.nih.gov/{uid}/",
                                  snippet=clean_text(item.get("source")), source_type="medical paper",
                                  published=str(item.get("pubdate") or ""), authors=authors))
        return hits


class NewsSource(SearchSource):
    """Recent news via Google News RSS search (through SafeFetcher and digest FeedFetcher)."""

    name = "news"

    def _search(self, query: str, limit: int, **_: Any) -> list[SearchHit]:
        from app.digest.feeds import FeedFetcher, FeedParserError

        params = urllib.parse.urlencode(
            {"q": f"{query} when:7d", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
        )
        url = f"https://news.google.com/rss/search?{params}"
        feed_fetcher = FeedFetcher(self.fetcher)
        try:
            items = feed_fetcher.fetch_feed(url, section="news", max_items=limit)
        except FeedParserError as exc:
            raise FetchError(str(exc)) from None

        hits: list[SearchHit] = []
        for item in items:
            if not item.url or not item.title:
                continue
            hits.append(
                SearchHit(
                    title=item.title,
                    url=item.url,
                    snippet=item.summary,
                    source_type="news",
                    published=item.published,
                    extra=item.source_name,
                )
            )
        return hits


class BraveSource(SearchSource):
    name = "brave"

    def __init__(self, api_key: str, fetcher: Optional[SafeFetcher] = None) -> None:
        super().__init__(fetcher)
        self._api_key = api_key

    def __repr__(self) -> str:  # never show the key
        return "BraveSource(api_key=***)"

    def _search(self, query: str, limit: int, **_: Any) -> list[SearchHit]:
        params = urllib.parse.urlencode({"q": query, "count": limit})
        data = _json(self.fetcher, f"https://api.search.brave.com/res/v1/web/search?{params}",
                     headers={"X-Subscription-Token": self._api_key})
        hits = []
        for item in (data.get("web") or {}).get("results") or []:
            url = str(item.get("url") or "")
            if not url.startswith("http"):
                continue
            hits.append(SearchHit(title=clean_text(item.get("title"), 200), url=url,
                                  snippet=clean_text(item.get("description")), source_type="web",
                                  published=str(item.get("age") or item.get("page_age") or "")[:20]))
        return hits


class SearxngSource(SearchSource):
    """A SearXNG server the user runs themselves (JSON output must be enabled in its settings.yml)."""

    name = "searxng"

    def __init__(self, base_url: str, timeout: float = 12.0, max_bytes: int = 1024 * 1024) -> None:
        super().__init__(SafeFetcher())
        parts = urllib.parse.urlsplit(base_url.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            raise FetchError("KRIS_SEARXNG_URL must look like http://localhost:8080")
        self.base_url = base_url.strip().rstrip("/")
        self.timeout, self.max_bytes = timeout, max_bytes
        # Only the user's configured address is called; redirects are not followed.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _search(self, query: str, limit: int, **_: Any) -> list[SearchHit]:
        url = f"{self.base_url}/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with self._opener.open(request, timeout=self.timeout) as resp:
                raw = resp.read(self.max_bytes + 1)
        except Exception as exc:
            raise FetchError(f"Your SearXNG server did not answer ({type(exc).__name__}). "
                             "Is it running, with JSON output enabled?") from None
        if len(raw) > self.max_bytes:
            raise FetchError("Your SearXNG server sent too much data.")
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            raise FetchError("SearXNG did not send JSON. Enable 'json' under search.formats in settings.yml.") from None
        hits = []
        for item in data.get("results") or []:
            link = str(item.get("url") or "")
            if not link.startswith("http"):
                continue
            hits.append(SearchHit(title=clean_text(item.get("title"), 200), url=link,
                                  snippet=clean_text(item.get("content")), source_type="web",
                                  published=str(item.get("publishedDate") or "")[:10]))
        return hits


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        raise FetchError("Your SearXNG server tried to redirect; KRIS does not follow that.")


def format_hits(hits: list[SearchHit], numbers: Optional[list[int]] = None) -> str:
    """Numbered, compact text for the model, wrapped as untrusted search text.

    numbers are the turn-wide source numbers from the research ledger; without them hits are numbered 1, 2, ...
    """
    lines = []
    if numbers is None or len(numbers) != len(hits):
        numbers = list(range(1, len(hits) + 1))
    for n, hit in zip(numbers, hits):
        meta = ", ".join(x for x in (hit.source_type, hit.published, hit.extra) if x)
        who = ", ".join(hit.authors[:3]) + (" et al." if len(hit.authors) > 3 else "")
        lines.append(f"[{n}] {hit.title} ({meta})" if meta else f"[{n}] {hit.title}")
        if who:
            lines.append(f"    by {who}")
        lines.append(f"    {hit.url}")
        if hit.snippet:
            lines.append(f"    {hit.snippet}")
    return "<search_results>\n" + "\n".join(lines) + "\n</search_results>"
