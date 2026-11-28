# KRIS AI — Phase 8 Step 3: Performance, Feed & Logging Fixes — Implementation Report

**Date:** 2026-11-28  
**Phase:** Phase 8 Step 3  
**Status:** Complete

---

## 1. Summary

Targeted fixes for four runtime issues observed during live KRIS usage:

1. **Ollama thinking disabled by default (`app/providers/ollama_provider.py`, `.env.example`):** Local Ollama `/api/chat` requests now send `"think": false` by default (`OLLAMA_THINK=false`), eliminating hidden thinking tokens that made local responses ~10× slower (measured 262 s → 24 s on `qwen3.5:4b-q4_K_M`). Setting `OLLAMA_THINK=true` restores the previous behaviour (omits the `"think"` field). If a model or Ollama version responds with HTTP 400 mentioning `"think"`, `OllamaProvider` retries once without `"think"` and remembers that for the provider instance.
2. **Digest AI & Research feed switched to arXiv API (`app/digest/orchestrator.py`, `.env.example`):** Replaced `https://rss.arxiv.org/rss/cs.AI+cs.CL` (which exceeded the 1 MB fetch limit and failed XML parsing mid-stream) with `https://export.arxiv.org/api/query?search_query=cat:cs.AI+OR+cat:cs.CL&sortBy=submittedDate&sortOrder=descending&max_results=6` (Atom format, one request per digest respecting arXiv's 3 s rule). `KRIS_DIGEST_AI_FEED` remains overridable.
3. **Google News topic formatting (`app/digest/feeds.py`):** For `news.google.com` feeds, the trailing `" - Publisher"` is split off the headline into `source_name`, and redundant summaries that are empty or merely repeat the headline (with or without the publisher suffix) are dropped.
4. **Test log isolation (`tests/__init__.py`):** Redirected `app.core.logging.DEFAULT_LOG_DIR` and `DEFAULT_LOG_FILE` to a temporary directory cleaned up at exit, keeping `data/logs/kris.log` strictly for real KRIS sessions without changing application logging behaviour.

---

## 2. Files

| File | Change |
| :--- | :--- |
| `app/providers/ollama_provider.py` | Added `_think_unsupported` instance state, `_should_disable_thinking()`, `"think": False` default in `/api/chat` payload, `OLLAMA_THINK` support, and HTTP 400 `"think"` one-time retry + remember |
| `.env.example` | Documented `OLLAMA_THINK=false`; updated default `KRIS_DIGEST_AI_FEED` comment |
| `app/digest/orchestrator.py` | Updated `DEFAULT_AI_FEEDS` and `DigestConfig.ai_feeds` default to the arXiv API Atom query URL |
| `app/digest/feeds.py` | Added `_split_google_news_title()` and `_is_redundant_summary()` for `news.google.com` feeds |
| `tests/__init__.py` | Redirected test logging to a temporary directory (with `atexit` `reset_logging()` + cleanup) |
| `tests/test_ollama.py` | Added 3 tests: default `think=False` payload, `OLLAMA_THINK=true` omission, HTTP 400 retry + instance memory |
| `tests/test_digest.py` | Added 2 tests: arXiv API Atom fixture + default/override `KRIS_DIGEST_AI_FEED`, Google News publisher split + redundant summary removal |
| `tests/test_logging.py` | Added test verifying test runs log to temporary path instead of `data/logs/kris.log` |
| `CLAUDE.md` | Updated status with Phase 8 Step 3 and test count |

No new dependencies. CRLF line endings preserved in `.env.example` and `tests/test_ollama.py`. `.env` was not edited.

---

## 3. Verification

- Verified `.env.example` and `tests/test_ollama.py` retain CRLF (`crlf=True, bare_lf=False`).
- Verified `data/logs/kris.log` modification timestamp did not change before and after running the full test suite.
- Full test suite on the Windows venv (`venv\Scripts\python -m unittest discover tests`):

```text
Ran 843 tests in 84.058s

OK (skipped=1)
```

*(1 skipped: live Gemini provider test).*
