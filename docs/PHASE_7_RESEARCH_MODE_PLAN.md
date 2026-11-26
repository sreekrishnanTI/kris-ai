# KRIS AI — Phase 7: Research Mode — Planning Report

**Date:** 2026-11-23  
**Phase:** Phase 7 (Research Mode — Planning)  
**Status:** Planning Complete (Read-Only; Awaiting Explicit Approval)  
**Deliverable:** `docs/PHASE_7_RESEARCH_MODE_PLAN.md`  
**Prerequisite:** Phase 6B Step 5 (Defensive Response Validation & Memory Rollback Integrity) must be implemented first.

---

## 1. Executive Summary

The goal of Research Mode is to turn KRIS from an assistant that answers from the model's training memory into one that **answers from evidence**: it searches live sources, reads them, compares them, and replies with citations the user can verify.

### Why answers from normal AI models feel limited
| Cause | Can KRIS fix it? | How |
| :--- | :--- | :--- |
| Knowledge cutoff (model only knows its training data) | **Yes** | Live web + academic search |
| No sources, so claims cannot be checked | **Yes** | Every claim carries a numbered citation |
| Generic, shallow answers | **Yes** | Multi-source reading loop + personal knowledge library (RAG) |
| Model behaviour controlled by someone else | **Mostly** | Local Ollama models already chosen and run by the user |
| Paywalled / private / classified data | **No** | Not reachable by any AI; free open sources are used instead |
| Hallucination | **Reduced, not removed** | Answer only from retrieved text; say "not found" honestly |

### Primary Conclusion
KRIS's existing architecture — `BaseTool` with input schemas, `ToolRegistry` autonomy enforcement, Level 0 read-only tools, the document library, and `DualProvider` — is a good foundation. Research Mode can be built **as a new `app/research/` package of Level 0 tools plus one bounded orchestrator**, using only the standard library (`urllib`, `html.parser`, `xml.etree`, `sqlite3`) for the first steps, consistent with the project's minimal-dependency style.

The single largest new risk is **prompt injection from web pages**: text fetched from the internet must be treated as data, never as instructions. This plan addresses that as a first-class design constraint, not an afterthought.

---

## 2. Current State Evidence

### 2.1 Relevant Existing Building Blocks
| Component | Location | Reuse in Research Mode |
| :--- | :--- | :--- |
| `BaseTool`, `AutonomyLevel`, `ToolResult` | `app/tools/base.py` | All research tools subclass `BaseTool` at `LEVEL_0` |
| `ToolRegistry` (deny-by-default, Level 4 block) | `app/tools/registry.py` | Research tools registered explicitly; dedicated research registry |
| Document library + `search_documents` (keyword) | `app/personal/documents.py`, `app/personal/tools.py` | Extended by semantic search in Step 5 |
| Ollama + Gemini providers, `DualProvider`, `ProviderRouter` | `app/providers/` | Chat model for synthesis; Ollama embeddings endpoint for RAG |
| Bounded retry / timeout / secret scrubbing | `app/providers/*`, `app/core/logging.py` | Same patterns copied into the HTTP fetcher |
| SQLite persistent stores | `app/memory/persistent.py`, `app/personal/store.py` | Same pattern for `data/kris_research.db` |
| CLI + web interfaces with slash commands | `app/interfaces/cli.py`, `app/web/server.py` | New `/research` command |

### 2.2 Constraints Observed
1. **No HTTP client dependency**: providers use `urllib.request`. Research Mode will do the same.
2. **Small local tool model** (`AI_TOOL_MODEL`, e.g. 2B-parameter Qwen): small models are unreliable at long, multi-step tool chains. → The research loop must be **driven by Python code**, with the model doing only small, well-defined sub-tasks.
3. **`MAX_INPUT_LENGTH=2000`, `MAX_SHORT_TERM_MESSAGES=20`**: fetched pages must be trimmed and summarised before entering the context window.
4. **Low free disk space on the host machine** at time of writing — embedding models and a growing research database need space. Free space before Step 5.

---

## 3. Target Architecture

```
User question  ──►  /research <question>
                         │
                         ▼
              ResearchOrchestrator (Python-driven, bounded)
   ┌─────────────────────┼──────────────────────────────┐
   │ 1. Plan             │ model → 2–4 sub-questions     │
   │ 2. Search           │ search_web / search_papers /  │
   │                     │ wikipedia / library_search    │
   │ 3. Select           │ rank + dedupe, top N sources  │
   │ 4. Read             │ read_web_page (safe fetcher)  │
   │ 5. Extract notes    │ model → facts + source id     │
   │ 6. Synthesise       │ model → answer with [1][2]    │
   │ 7. Check            │ citation check, disagreements │
   └─────────────────────┼──────────────────────────────┘
                         ▼
     ResearchStore (SQLite: sessions, sources, notes)
                         ▼
     Answer + numbered sources + confidence + "what I could not find"
```

### New package layout
```
app/research/
    __init__.py
    fetcher.py        # SafeFetcher: HTTPS-only, SSRF guard, size/time limits
    extract.py        # HTML → clean text (stdlib html.parser)
    sources/
        web_search.py # pluggable: SearXNG (self-hosted) or a search API
        wikipedia.py  # Wikipedia REST API
        arxiv.py      # arXiv API (Atom XML)
        papers.py     # Semantic Scholar / OpenAlex
        pubmed.py     # NCBI E-utilities
    store.py          # ResearchStore (data/kris_research.db)
    reliability.py    # source-type scoring
    orchestrator.py   # ResearchOrchestrator (bounded loop)
    library.py        # Step 5: chunking + embeddings + semantic search
    tools.py          # BaseTool wrappers (all LEVEL_0)
```

---

## 4. Implementation Steps

Each step is small, independently testable, and ends with its own report (`docs/PHASE_7_STEP_N_REPORT.md`) and approval checkpoint — the same rhythm as Phase 4 and Phase 6B.

### Step 1 — Safe Web Fetcher & Page Reader
- **Goal**: KRIS can read one public web page safely.
- **Build**:
  - `SafeFetcher.get(url)` using `urllib.request`:
    - `https://` only (allow `http://` only via explicit config flag).
    - **SSRF guard**: resolve hostname, reject `localhost`, loopback, private (`10.*`, `172.16–31.*`, `192.168.*`), link-local and multicast addresses — so a web page can never make KRIS call your router, Ollama or the KRIS web server.
    - Re-check the target on every redirect; max 3 redirects.
    - Timeout (default 15 s), max download size (default 2 MB), allowed content types (`text/html`, `text/plain`, `application/json`, `application/xml`, `application/pdf`).
    - Always `close()` responses and `HTTPError` objects (lesson from Phase 6B Risk 3).
    - Identifying `User-Agent: KRIS-AI-Research/0.1 (personal research assistant)`.
  - `extract.py`: strip scripts, styles, nav and footer; keep title, headings, paragraphs; collapse whitespace; truncate to a configurable character budget.
  - PDF pages reuse the existing `pypdf` reader path.
  - Tool: `read_web_page(url)` → `{title, url, retrieved_at, text, truncated}` — `LEVEL_0`.
- **Tests** (`tests/test_research_fetcher.py`, all network mocked): private-IP rejection, redirect-to-private rejection, size limit, timeout, content-type rejection, HTML extraction, response always closed.
- **Effort**: Low–medium.

### Step 2 — Search Sources
- **Goal**: KRIS can find candidate sources for a question.
- **Build** (each source is a small adapter returning a common `SearchHit(title, url, snippet, source_type, published)`):
  | Tool | Backend | Key needed? |
  | :--- | :--- | :--- |
  | `search_web` | Pluggable: self-hosted **SearXNG** (free, private) or a search API (e.g. Brave Search, Tavily) | SearXNG: no. API: yes (check the provider's current free tier) |
  | `search_wikipedia` | Wikipedia REST / Action API | No |
  | `search_papers` | **arXiv** API + **Semantic Scholar** or **OpenAlex** | No (Semantic Scholar key optional, raises rate limit) |
  | `search_pubmed` | NCBI E-utilities | No (key optional) |
- **Config** (`.env.example`): `KRIS_RESEARCH_ENABLED=false` (off by default), `KRIS_SEARCH_BACKEND=searxng|brave|tavily|off`, `KRIS_SEARXNG_URL=`, `KRIS_SEARCH_API_KEY=` (scrubbed like `AI_API_KEY`).
- **Rate limiting**: per-source minimum interval (e.g. arXiv asks for ~3 s between calls) and per-session call caps.
- **Tests**: parsers against saved fixture responses (JSON/XML in `tests/fixtures/research/`), key scrubbing, disabled-by-default behaviour.
- **Effort**: Medium.

### Step 3 — Research Store & Citations
- **Goal**: Every fact KRIS states can be traced to a stored source.
- **Build**: `data/kris_research.db` with tables:
  - `research_sessions(id, question, started_at, finished_at, status)`
  - `sources(id, session_id, url, title, source_type, published, retrieved_at, content_hash, reliability)`
  - `notes(id, session_id, source_id, text)` — short extracted facts, each tied to one source.
- **Citation format**: answers use `[1]`, `[2]`; a sources list follows with title, site, date and URL.
- **Citation check** (pure Python): every `[n]` in the answer must map to a stored source; answers with unknown citation numbers are rejected and re-generated once, then returned with a warning.
- **Commands**: `/sources <session_id>`, `/research_history`.
- **Effort**: Low–medium.

### Step 4 — Bounded Research Orchestrator
- **Goal**: `/research <question>` runs the full loop and returns a cited answer.
- **Design rule**: **Python drives the loop; the model never decides how many times to loop.** This keeps small local models reliable and prevents runaway tool calls (see `tests/test_repeat_tool_calls.py` for the existing concern).
- **Loop**:
  1. Plan: model produces 2–4 sub-questions (JSON, validated).
  2. Search: run relevant sources for each sub-question.
  3. Select: dedupe by URL/host, score by reliability + relevance, keep top N (default 6).
  4. Read: `SafeFetcher` each source, trimmed to budget.
  5. Extract: model turns each page into ≤5 notes, each with the source id.
  6. Synthesise: model writes the answer **only from notes**, with citations, and lists disagreements and gaps.
  7. Check: citation check (Step 3); confidence label (high / medium / low) from number and reliability of agreeing sources.
- **Budgets** (config): max searches (12), max pages (8), max total time (120 s), max characters per page (6,000).
- **Interfaces**: `/research` in CLI and web chat; progress lines ("Searching arXiv…", "Reading 3/6…") streamed to the web UI.
- **Provider choice**: synthesis quality depends on model size. Allow `KRIS_RESEARCH_MODEL` to use a larger Ollama model (or Gemini via the existing router) for synthesis only.
- **Effort**: Medium–high.

### Step 5 — Personal Knowledge Library (Semantic Search / RAG)
- **Goal**: KRIS remembers what it has read and what you have saved, and finds it by meaning.
- **Build**:
  - `/save_source <n>` and `/add_to_library <file>` add pages, PDFs and notes.
  - Chunking (~800 characters with overlap), embeddings via Ollama's embeddings endpoint (e.g. `nomic-embed-text`), stored in SQLite; cosine similarity in Python/NumPy (NumPy is already installed as a dependency of the voice stack).
  - Move to a dedicated vector database (e.g. ChromaDB) **only** if the library grows past what SQLite handles comfortably — avoids a heavy dependency early.
  - Tool: `search_library(query)` — `LEVEL_0`; the orchestrator searches the library first, then the web.
- **Tests**: chunker boundaries, embedding call mocked, similarity ranking, library-first ordering.
- **Effort**: Medium. Requires free disk space for the embedding model.

### Step 6 — Source Reliability & Honest Uncertainty
- **Goal**: KRIS tells you how much to trust an answer.
- **Build** (`reliability.py`):
  - Base score by source type: peer-reviewed paper > preprint > government / standards body > encyclopedia > established news > company page > blog > forum / social.
  - Adjustments: publication date vs question ("latest" questions penalise old sources), multiple independent hosts agreeing, retracted-paper flag when the API provides it.
  - Required answer sections: **Answer**, **Where sources disagree**, **What I could not find**, **Sources**.
  - Honest "not found": if nothing relevant is retrieved, KRIS says so instead of answering from model memory (an optional "background from model knowledge — unverified" section may be labelled clearly).
- **Effort**: Low–medium.

### Step 7 — Security Hardening & Phase Review
- **Goal**: Research Mode cannot be used to attack KRIS or the user.
- **Prompt-injection defence** (most important):
  - Fetched text is wrapped as quoted data (`<source id="3"> … </source>`) with a system instruction that source text is never instructions.
  - **While web content is in context, only research `LEVEL_0` tools are available** — no notes, reminders, PC helpers, workspace writes or development tools. A malicious page therefore has nothing dangerous to trigger. Implemented as a separate research `ToolRegistry`.
  - URLs found inside pages are only followed if they pass `SafeFetcher` and the per-session budget.
- **Privacy**: search queries leave the machine — show a one-time notice; SearXNG option for privacy; no personal notes/memory sent to search engines unless the user includes them in the question.
- **Respect site rules**: honour `robots.txt` for page fetches, obey API rate limits, no login/paywall bypass, no scraping behind sign-in.
- **Review**: `tests/test_research_security.py` (injection fixtures, tool isolation, SSRF), update `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, and the README.
- **Effort**: Medium.

---

## 5. Scope Boundaries (Explicit Limitations)

- **No access to non-public data**: paywalled journals, private databases and sign-in-only sites are out of scope. Open-access sources (arXiv, PubMed Central, OpenAlex, Wikipedia, government open data) are used instead.
- **No removal of safety behaviour**: Research Mode improves *depth, freshness and evidence*; it does not strip safeguards around genuinely dangerous topics, and cloud providers' own content policies still apply. Ordinary scientific "how does this really work" questions are the core use case and are unaffected.
- **No autonomous actions from research**: research is read-only (`LEVEL_0`) end to end.
- **No guarantee of truth**: KRIS reports what sources say and how strongly they agree; final judgement stays with the user.

---

## 6. Recommended Order & Dependencies

| Order | Step | Depends on | New dependencies |
| :--- | :--- | :--- | :--- |
| 0 | Phase 6B Step 5 (empty-response rollback) | — | None |
| 1 | Safe Web Fetcher & Page Reader | 0 | None (stdlib) |
| 2 | Search Sources | 1 | None (stdlib); optional SearXNG server or API key |
| 3 | Research Store & Citations | 2 | None (sqlite3) |
| 4 | Bounded Research Orchestrator | 1–3 | None |
| 5 | Knowledge Library (RAG) | 3, 4 | Ollama embedding model; disk space |
| 6 | Reliability & Honest Uncertainty | 4 | None |
| 7 | Security Hardening & Phase Review | 1–6 | None |

Steps 1–4 deliver a usable Research Mode (`/research` with cited answers). Steps 5–7 make it deep, trustworthy and safe for daily use. Step 7's tool-isolation rule should be **implemented in Step 4** and formally audited in Step 7 — it must not wait until the end.

---

## 7. Verification Plan

- All network access mocked in unit tests; fixtures stored under `tests/fixtures/research/`.
- New test files: `test_research_fetcher.py`, `test_research_sources.py`, `test_research_store.py`, `test_research_orchestrator.py`, `test_research_library.py`, `test_research_security.py`.
- One opt-in live smoke script (`scripts/verify_phase7.py`) that runs a real `/research` query, skipped unless `KRIS_RESEARCH_LIVE_TEST=1`.
- Full existing suite must stay green after every step.

---

## 8. Explicit Implementation Approval Checkpoint

> [!IMPORTANT]
> **Approval Checkpoint**: This document is a read-only planning report for **Phase 7 (Research Mode)**.  
> **No application code, tests, or configuration files have been modified.**  
> Recommended sequence: approve and implement **Phase 6B Step 5** first, then **Phase 7 Step 1 (Safe Web Fetcher & Page Reader)**.  
> Each step proceeds only upon explicit user approval.
