# KRIS AI — Phase 7 Step 3: Research Store & Citations — Implementation Report

**Date:** 2026-11-24  
**Phase:** Phase 7 Step 3 (Research Mode)  
**Status:** Complete (active when `KRIS_RESEARCH_ENABLED=true`)  
**Plan:** `docs/PHASE_7_RESEARCH_MODE_PLAN.md`

---

## 1. Summary

The first live test showed correct research answers whose sources were only listed as "Author (year)", with no numbers and no links. Now:

- Every source a research tool returns in a turn gets a **stable number for that turn** and is saved in `data/kris_research.db`.
- Research answers cite facts as `[1]`, `[2]` and end with a **Sources:** list (number, title, site/year, URL) that **Kris writes itself** from the saved sources, so titles and links are exact.
- A **pure-Python citation check** rejects unknown numbers and uncited research answers, retries once, then returns the answer with a short warning.
- New commands **`/sources [id]`** and **`/research_history`**, in the terminal and the web chat.

Root cause fixed along the way: `format_hits` restarted at `[1]` on every search call, so a turn with two searches had two different `[1]`s. Numbers now come from one per-turn ledger shared by all research tools.

## 2. Files

| File | Change |
| :--- | :--- |
| `app/research/store.py` | New: `ResearchStore` (SQLite, same pattern as `PersonalStore`: one lock, parameterised queries) and `SourceLedger` (per-turn numbering, de-duplication by URL) |
| `app/research/citations.py` | New: `find_citations`, `check_citations`, `strip_sources_section`, `build_sources_list`, `retry_instruction`, `finalize_answer` |
| `app/research/tools.py` | Search tools and `read_web_page` record results in the ledger and show the turn-wide numbers (`read_web_page` adds `source_number` / `cite_as`) |
| `app/research/sources.py` | `format_hits(hits, numbers=None)` accepts the ledger's numbers |
| `app/research/__init__.py` | Exports |
| `app/core/agent.py` | Citation rule in the system instruction; `research_ledger` parameter; ledger started each turn and closed as `done`/`failed`; `_apply_citations()` before the answer is stored; store closed in `close()` |
| `app/main.py` | Creates `kris_research.db` next to the other databases (in memory when the memory backend is not SQLite) and wires the ledger into the tools and the agent |
| `app/interfaces/cli.py` | `/sources`, `/research_history`, help entries (web chat reuses the CLI commands) |
| `README.md` | Section 5g |
| `tests/test_research_store.py` | 45 new tests |

No new dependencies, no new `.env` settings. CRLF line endings kept in `agent.py`, `main.py` and `cli.py`.

## 3. Design

### 3.1 Database (`data/kris_research.db`)
- `research_sessions(id, question, started_at, finished_at, status)` — status `running` / `done` / `failed`.
- `sources(id, session_id, number, url, title, source_type, published, retrieved_at, content_hash, reliability)` — `UNIQUE(session_id, number)`; `content_hash` is SHA-256 of the text the tool returned (search snippet or page part); `reliability` is reserved for Step 6.
- `notes(id, session_id, source_id, text, created_at)` — table and methods exist and are tested; the Step 4 orchestrator will fill them.
- A session is created **only when the first source arrives**, so normal chat leaves no trace. The question is passed through `scrub_secrets` and capped at 2,000 characters; at most 60 sources per session.
- If the database cannot be written, numbering still works in memory and the error is logged.

### 3.2 Citation check (`citations.py`)
- Understands `[1]`, `[1, 2]`, `[2-4]` and `[2–4]`; four-digit numbers like `[2017]` are not citations.
- A sources list written by the model ("Sources:", "**References**", "## Sources" …) is removed before checking — its `[n]` lines do not count — and replaced by Kris's own list.
- Pass = at least one citation and every number matches a saved source.
- The Sources list shows only the cited sources; if nothing was cited, it shows all sources looked at.

### 3.3 Agent flow
1. Research answer arrives → check.
2. Fails → **one** retry with the draft plus a system note naming the problem and the valid numbers. **No tools are offered for the retry**, so the read-only lock after web content cannot be bypassed; a tool call returned by the retry is ignored. The retry context is trimmed to stay within `MAX_SHORT_TERM_MESSAGES`.
3. The retry is used if it passes (or if it cites something when the draft cited nothing); otherwise the draft is kept.
4. Still failing → answer + warning ("some citation numbers … do not match any source" or "this answer does not mark which source supports which fact") + Sources list.
5. Turns where no research tool returned sources (including searches with zero results) are returned unchanged.

The stored conversation turn and the web reply contain the checked answer. The web page already replaces the live-streamed text with the final reply, so no page change was needed.

## 4. Safety

All existing rules unchanged: tools deny-by-default, research tools `LEVEL_0`, read-only lock after untrusted content, `<web_page_text>` / `<search_results>` treated as data. The commands read only the local database; no model and no network.

## 5. Tests

`tests/test_research_store.py` (45 tests, no network): schema, sessions/sources/notes, unique numbers, secret scrubbing, file database reopen; ledger numbering, URL de-duplication, new turn = new session, no session without sources, database failure fallback; citation parsing, unknown/missing citations, model source list replaced, sources list format (title, site without `www.`, year, URL); tools continue numbering across searches and `read_web_page` reuses a search result's number; agent: cited answer, retry once without tools, warning after a failed retry, provider error and tool call during the retry, no citations forced without research or with empty results, failed turn marks the session `failed`, read-only lock still applies; `/sources`, `/sources <id>`, `/research_history`, Research Mode off, help, and both commands through the web chat.

**Full suite on the host (Windows venv):** `venv\Scripts\python -m unittest discover tests` → **763 tests, OK (1 skipped: the live Gemini test, which needs `RUN_LIVE_GEMINI_TESTS=1`)**. The Git tests that could not run in the cloud copy (`test_git_manager`, `test_git_isolation`, `test_git_security`, 28 tests) and the Windows path tests all passed.

## 6. How to Use

Restart Kris (end `pythonw.exe`, run `Start Kris.bat`), then ask e.g. *"Find research papers on retrieval augmented generation"*. The answer should show `[1]`-style numbers and a Sources list with links. Type `/sources` to see them again, `/research_history` for earlier research.

## 7. Follow-up After the First Live Check (2026-11-24)

The first live answer on the user's PC (model `dolphin-llama3`, research #1, 13 sources) showed Step 3 working, with links and the warning, but also showed three gaps. All three are now fixed:

| Seen live | Fix |
| :--- | :--- |
| Whole sections cited as `[1-5]` and `[6-13]` passed the check | A range covering more than 3 sources (`MAX_CITED_RANGE`) no longer counts: the check fails, the retry note asks for one or two sources per fact, and if the range is still there the answer gets a warning naming it. `[2-4]` and `[2, 3]` still pass. |
| Made-up numbers `[31]`, `[24]`, `[29]`, `[38]` stayed in the text | They are now replaced in the text with `[?]` (`[1, 24]` → `[1, ?]`), so a bad citation shows where it is. The warning still names the original numbers. |
| "en.wikipedia.org, 2026" looked like a publication year | For encyclopedia sources the list now says "updated 2026" (the date is the last edit). |

Also seen, and caused by the model, not by the code: invented details ("RMGIL owns 24%", an arXiv "cited by" count) and leaked reasoning ("The user wants me to…"). A stronger instruction-following chat model should reduce these; the choice is the user's.

7 tests were added (52 in `tests/test_research_store.py`). **Full suite: 770 tests, OK (1 skipped, the live Gemini test).**

## 8. Known Limits

- Small local models may still cite the wrong number for a fact; the check verifies that a number exists, not that the source supports the fact (Step 4 notes and Step 6 reliability address this).
- `/backup` does not yet include `kris_research.db`.

## 9. Next Step

**Phase 7 Step 4 — Bounded Research Orchestrator** (`/research <question>`), pending explicit approval.
