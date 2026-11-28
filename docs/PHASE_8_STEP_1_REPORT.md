# KRIS AI — Phase 8 Step 1: Daily Digest — Implementation Report

**Date:** 2026-11-27  
**Phase:** Phase 8 Step 1 (Daily Digest)  
**Status:** Complete (active when `KRIS_DIGEST_ENABLED=true`)  
**Previous Report:** `docs/PHASE_7_STEP_4_REPORT.md`

---

## 1. Summary

Implemented the **Daily Digest** subsystem for KRIS AI, providing morning briefings and on-demand curated digests with five core sections:
1. **Stock Market:** Live Nifty 50 and Sensex quotes plus custom watchlists when `KRIS_DIGEST_MARKET=yahoo`, or fallback financial news headlines when `off` or failed. Always labeled with *"Information only - not investment advice"*, data time, and market open/closed notes.
2. **Tech News:** Top tech headlines and clean summaries from Ars Technica and The Verge.
3. **AI & Research:** Latest papers from arXiv (`cs.AI`, `cs.CL`).
4. **Education News:** Educational news from The Hindu and The Indian Express.
5. **User Topics:** Topic-based search queries via Google News RSS (e.g. `Kochi`, `AI`).

Commands added to terminal CLI and web chat:
- `/digest`: Displays current curated digest from SQLite cache or fetches synchronously if empty/expired.
- `/digest refresh`: Forces an immediate re-fetch and cache update.
- `/digest <n>`: Inspects details (title, source, URL, full summary) for digest item `<n>`.
- `/research <n>`: Invokes deep research pipeline on the exact title of digest item `<n>`.

---

## 2. Verification of Default Feed URLs

All default feed endpoints were verified with live network requests outside the test suite:
- **Ars Technica Tech:** `https://feeds.arstechnica.com/arstechnica/technology-lab` (HTTP 200 OK)
- **The Verge:** `https://www.theverge.com/rss/index.xml` (HTTP 200 OK)
- **arXiv cs.AI + cs.CL:** `https://rss.arxiv.org/rss/cs.AI+cs.CL` (HTTP 200 OK)
- **The Hindu Education:** `https://www.thehindu.com/education/feeder/default.rss` (HTTP 200 OK)
- **Indian Express Education:** `https://indianexpress.com/section/education/feed/` (HTTP 200 OK)
- **Economic Times Markets:** `https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms` (HTTP 200 OK)
- **Livemint Markets:** `https://www.livemint.com/rss/markets` (HTTP 200 OK)
- **Google News RSS:** `https://news.google.com/rss/search?q=Kochi&hl=en-IN&gl=IN&ceid=IN:en` (HTTP 200 OK)
- **Yahoo Finance Chart API:** `https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI?interval=1d&range=1d` (HTTP 200 OK)

*Dead/Blocked Feed Replacements:*
- NDTV Education returned 404; replaced with Indian Express Education.
- Moneycontrol blocked automated User-Agent with 403; replaced with Livemint Markets.

---

## 3. Files Created and Modified

| File | Change |
| :--- | :--- |
| `app/digest/__init__.py` | Package initialization exporting models, config, orchestrator, and store |
| `app/digest/models.py` | Data models: `MarketIndex`, `DigestItem` (sequential numbering, plain "item 3" / "3." formatting without brackets), `DigestReport` |
| `app/digest/feeds.py` | `FeedFetcher` using `SafeFetcher`; rejects `<!DOCTYPE` and `<!ENTITY` declarations; parses RSS 2.0 and Atom; `clean_summary()` HTML stripper |
| `app/digest/market.py` | `MarketFetcher` supporting Yahoo Finance chart API and fallback RSS news feeds; mandatory investment disclaimers |
| `app/digest/store.py` | `DigestStore` managing SQLite snapshots and item lookups in `data/kris_digest.db` |
| `app/digest/orchestrator.py` | `DigestOrchestrator` and `DigestConfig`: orchestrates section gathering, timeout budgeting, numbering, background prep |
| `app/personal/briefing.py` | Extended `build_briefing()` with `digest_service`: includes top 2 items per section from cache; shows "Digest is being prepared" if not ready |
| `app/interfaces/cli.py` | Added `/digest`, `/digest refresh`, `/digest <n>`, and `/research <n>` mapping; updated help and briefing integration |
| `app/web/server.py` | Added `/digest` handling in web chat; updated `/research <n>` mapping and `/api/briefing` |
| `app/main.py` | Instantiates `DigestStore` and `DigestOrchestrator`, attaches as `agent.digest` without modifying `app/core/agent.py` |
| `app/core/agent.py` | Safe resource cleanup in `close()` releases `digest_store` connection cleanly on Windows |
| `.env.example` | Documented all `KRIS_DIGEST_*` configuration flags and Yahoo Finance terms limitations |
| `README.md` | Added Section 5h ("Daily Digest") and documented Google News redirect behavior |
| `CLAUDE.md` | Updated project status and test count |
| `tests/test_digest.py` | 18 unit tests covering parsing, security rejections, market modes, store snapshots, and commands |

---

## 4. Architecture & Security Guarantees

1. **Untrusted Data Boundary:** All fetched feeds are treated strictly as data payloads and never prompt instructions.
2. **SSRF and XML Entity Defense:** All requests execute through `SafeFetcher` (public IPs only, localhost and private subnets blocked). Any response containing `<!DOCTYPE` or `<!ENTITY` is rejected before XML parsing to prevent entity expansion / billion laughs attacks.
3. **Non-blocking Morning Briefing:** Daily briefing reminder execution is never blocked or delayed. The digest section in the briefing pulls exclusively from SQLite cache. If no cache exists, it shows `"Digest is being prepared - type /digest"` and triggers an asynchronous background thread with an overall 30s timeout cap and 8s per-feed request limit.
4. **Disclaimers & Terms Transparency:** Yahoo Finance chart API is documented as an unofficial endpoint whose terms do not explicitly allow automated access, defaulted to `off`. Both Yahoo numbers and RSS fallbacks always display `"Information only - not investment advice"`.
5. **Item Numbering Disambiguation:** Numbers are displayed as `"3."` / `"item 3"` and never bracketed like `[3]` to prevent confusion with research source citations.

---

## 5. Test Suite Verification

### Unit Tests
- `tests/test_digest.py`: 18 tests passed.

### Full Test Suite
Ran `venv\Scripts\python -m unittest discover tests`:
```
Ran 821 tests in 104.653s

OK (skipped=1)
```
*(1 skipped: live Gemini provider test requiring online credentials).*
All 821 tests passed with zero failures and zero errors.

---

## 6. Review Fixes

Following review, the following targeted corrections were applied:
1. **Clean Summary & Punctuation Spacing (`app/digest/feeds.py`)**:
   - Fixed `clean_summary()` so stripping HTML tags replaces structural block tags (`<p>`, `<div>`, `<br>`, `<li>`, `<h#>`) with space while stripping inline tags without extra whitespace.
   - Cleans up any trailing whitespace before punctuation (`[.,!?;:]`), ensuring strings like `"<p>Hello <b>World</b>! &amp; welcome &lt;now&gt;</p>"` format cleanly as `"Hello World! & welcome <now>"`.
2. **Web App Morning Briefing Delivery (`app/web/__main__.py`)**:
   - `on_briefing()` now forwards `digest_service=getattr(agent, "digest", None)` into `build_briefing()`, matching the CLI and ensuring desktop popups and web notifications receive the digest.
3. **Overall Time Budget & Web Chat Refresh (`app/digest/orchestrator.py`, `app/web/server.py`)**:
   - Implemented `overall_timeout_seconds` (30 s) cap in `build_digest_now()` with an injectable clock (`self.clock`). When the deadline is crossed, new feed and market requests stop starting, and `"Some feeds were skipped (time limit)"` is recorded in error notes.
   - In web chat, `/digest refresh` starts non-blocking background preparation and replies `"Refreshing in the background - type /digest in a minute"` if a cached snapshot already exists, avoiding blocking the web chat thread.
4. **DigestStore Concurrency (`app/digest/store.py`)**:
   - Added a `threading.Lock` protecting every SQLite connection read/write operation, identical to `PersonalStore`.
5. **Background Fetch Deduplication (`app/digest/orchestrator.py`)**:
   - In `trigger_background_preparation()`, `_fetching` is checked and flagged using `self._lock.acquire(blocking=False)` so concurrent background triggers cannot spawn duplicate threads.
6. **Marked Headline Data in `/research <n>` (`app/interfaces/cli.py`, `app/web/server.py`)**:
   - Invoking `/research <n>` passes input as explicitly marked untrusted feed data: `"News headline from digest item {n} (from a news feed): {title}"`, with title whitespace normalized and truncated to 200 characters.
7. **Feed Parser Link Validation (`app/digest/feeds.py`)**:
   - Feeds now retain item URLs only if they start with `http://` or `https://`; non-HTTP(S) or invalid links are set to empty strings.
8. **Resource Initialization Tidy-up (`app/main.py`, `app/personal/briefing.py`)**:
   - `DigestStore` and `DigestOrchestrator` are only instantiated when `KRIS_DIGEST_ENABLED=true` (`agent.digest = None` otherwise).
   - Added `Any` import to `app/personal/briefing.py`.
   - Expanded unit tests in `tests/test_digest.py` from 18 to 25 tests, verifying link filtering, punctuation handling, time cap limits, multithreaded store access, background prep deduplication, and web chat refresh behavior.
