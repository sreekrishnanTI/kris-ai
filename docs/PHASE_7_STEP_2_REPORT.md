# KRIS AI — Phase 7 Step 2: Search Sources — Implementation Report

**Date:** 2026-11-24  
**Phase:** Phase 7 Step 2 (Research Mode)  
**Status:** Complete (active when `KRIS_RESEARCH_ENABLED=true`)  
**Plan:** `docs/PHASE_7_RESEARCH_MODE_PLAN.md`

---

## 1. Summary

KRIS can now find sources by itself instead of needing a pasted link. Four new read-only search tools return numbered, citable results; `read_web_page` (Step 1) then reads any result in full.

| Tool | Backend | Key | Notes |
| :--- | :--- | :--- | :--- |
| `search_wikipedia` | Wikipedia Action API | No | `lang` parameter, e.g. `ml` for Malayalam Wikipedia; language code validated |
| `search_papers` | OpenAlex + arXiv | No | Merged and de-duplicated; arXiv marked "not peer-reviewed"; OpenAlex retractions flagged "RETRACTED"; citation counts shown; one failing source does not fail the search |
| `search_pubmed` | NCBI E-utilities (esearch + esummary) | No | Medical/biology papers |
| `search_web` | SearXNG (self-hosted) or Brave Search API | Brave only | Registered only when `KRIS_SEARCH_BACKEND` is configured; a bad setting leaves it off instead of stopping KRIS |

## 2. Files

| File | Change |
| :--- | :--- |
| `app/research/sources.py` | New: `SearchHit`, per-source `RateLimiter`, Wikipedia / arXiv / OpenAlex / PubMed / Brave / SearXNG clients, `format_hits` |
| `app/research/tools.py` | Four search tools, `web_search_source()`, `create_research_tools()` now returns all research tools |
| `app/research/fetcher.py` | Accepts Atom/RSS XML; optional request headers (used for the Brave key) |
| `app/research/__init__.py` | Exports |
| `app/core/agent.py` | System rule covers `<search_results>`; "search first, say when nothing reliable was found" |
| `.env.example`, `README.md` | Search settings documented |
| `tests/test_research_sources.py` | 24 new tests |

`app/main.py` needed no change: it already registers every tool from `create_research_tools()` and `RESEARCH_TOOL_NAMES` now lists the new tools.

## 3. Safety

- All public APIs go through `SafeFetcher` (public https only, SSRF guard, size/time limits).
- **SearXNG exception:** the user's own server address from `.env` may be local (e.g. `http://localhost:8080`). Only that configured address is called, proxies are ignored, redirects are refused, and responses are size-capped. Web pages can never supply this address.
- **Rate limits:** arXiv ≥ 3 s between calls (its API terms), PubMed 0.5 s per request, others 1 s.
- **API key:** sent only in the `X-Subscription-Token` header, never in URLs or error messages; hidden from `repr`.
- **Prompt injection:** results are wrapped in `<search_results>` and the tools set `returns_untrusted_content`, so the Step 1 read-only lock applies after any search.

## 4. Tests

`tests/test_research_sources.py` (24 tests, fake responses in each service's documented format): Wikipedia (incl. Malayalam URL and language-code validation), arXiv Atom parsing and bad XML, OpenAlex abstract rebuilding, retraction and citation flags, PubMed two-step lookup, Brave key handling, SearXNG URL rules / parsing / server-down message, rate limiter, text cleaning and formatting, tool outputs, paper merge / de-duplication / partial failure, query validation, and web search registration rules.

Live API calls could not be made from the build environment (its network does not allow these hosts); the first real check is a search from KRIS on the host PC.

## 5. How to Use

With `KRIS_RESEARCH_ENABLED=true` in `.env` and KRIS restarted, ask for example:
- *"Search Wikipedia for Kochi Water Metro"*
- *"Find research papers on retrieval augmented generation"*
- *"Search PubMed for vitamin B12 in vegans"*

## 6. Next Step

**Phase 7 Step 3 — Research Store & Citations** (`data/kris_research.db`, citation checking, `/sources`), pending explicit approval.
