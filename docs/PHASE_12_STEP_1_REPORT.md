# KRIS AI — Phase 12 Step 1: Smarter Answers Backend — Implementation Report

**Date:** 2026-12-16  
**Phase:** Phase 12 Step 1  
**Status:** Complete

---

## 1. Summary

Implemented the backend support for smarter, personalized, structured answers across chat, research, cloud `/deep`, and live mode: user answer profiles (`app/profile.py`), validated inline visual diagram blocks (`app/visuals.py`), recent-news `/now <topic>` via Google News RSS (`search_news` + `ResearchOrchestrator.run_now`), and real-world scenario `/practice <topic>` (`app/practice.py`).

---

## 2. Files Added and Changed

| File | Change |
| :--- | :--- |
| `app/profile.py` | Added `load_profile`, `save_profile`, `validate_profile`, `profile_instruction`, `parse_interests_text`, and `format_profile_display` stored in `PersonalStore` meta key `"answer_profile"` (defaults: `en` / `intermediate` / `normal` / `[]` / `true`, strict validation, ignores unknown keys, caps interests to 8 x 50 chars) |
| `app/visuals.py` | Added `VISUAL_SYSTEM_INSTRUCTION` and `validate_visuals(text)` supporting up to 2 normalized ```kris-visual``` blocks (`steps`, `compare`, `timeline`, `bars`, `mindmap`), stripping HTML/markup and unknown fields, capping string lengths, rejecting non-finite numbers (`NaN`/`Infinity`), and degrading invalid or excess blocks to plain text |
| `app/practice.py` | Added `build_practice_messages`, `validate_practice_data`, `parse_practice_response`, `format_practice_text`, and `generate_practice` using the local chat model (`research_provider`), validating 1-5 plain-text `{"scenario", "question", "answer"}` items |
| `app/research/sources.py`, `tools.py`, `__init__.py` | Added `NewsSource` (`news.google.com/rss/search?q=<topic>+when:7d&hl=en-IN&gl=IN&ceid=IN:en` via `SafeFetcher` + `app/digest/feeds.py` publisher split) and `SearchNewsTool` (`search_news`, `LEVEL_0`, `returns_untrusted_content=True`), registered in `RESEARCH_TOOL_NAMES` and `create_research_tools` |
| `app/research/orchestrator.py` | Added `"news"` source support, `ResearchOrchestrator.run_now` (forces `news` / optional `web`, injects recency/date/forecast instruction), injected `profile_instruction` and `VISUAL_SYSTEM_INSTRUCTION` into the answer prompt, and applied `validate_visuals` before returning |
| `app/cloud/context.py`, `app/cloud/service.py` | Added `VISUAL_SYSTEM_INSTRUCTION` and `profile_instruction(..., include_interests=False, include_scenarios=False)` so only `language`, `level`, and `length` ever reach cloud `/deep`; ran `validate_visuals` on `/deep` replies before saving and returning |
| `app/live/service.py` | Injected spoken `profile_instruction(..., include_interests=False, include_scenarios=False, spoken=True)` when `personal_store` is attached, preserving the 1-3 spoken sentences rule with zero interests or visual blocks |
| `app/core/agent.py` | Updated `build_context` with profile and visual instructions, applied `validate_visuals` to `Agent.process()` replies before saving/returning, and added `Agent.run_now()` and `Agent.run_practice()` |
| `app/main.py` | Passed `personal_store` into `ResearchOrchestrator`, `create_cloud_service`, and `LiveService` |
| `app/interfaces/cli.py` | Added `/profile`, `/now`, and `/practice` commands and `/help` documentation; passed profile to `/deep` |
| `app/web/server.py` | Added token- and remote-login-guarded `GET /api/profile`, `POST /api/profile`, `/now` streamed progress chat handler, `/practice` chat handler returning `"practice": [...]` alongside plain text, and profile propagation into `/deep` |
| `tests/test_smarter.py` | Added 10 offline unit and HTTP integration tests (fake providers/feeds, no network) |
| `CLAUDE.md` | Updated status with Phase 12 Step 1 |

No new dependencies (standard library only). CRLF line endings preserved in `app/core/agent.py`, `app/main.py`, and `app/interfaces/cli.py`. `app/web/page.html` and `.env` were not modified.

---

## 3. Safety & Privacy Guarantees

- `search_news` runs at `AutonomyLevel.LEVEL_0` with `returns_untrusted_content=True`, triggering KRIS's read-only lock for the rest of a chat turn and wrapping results in `<search_results>` via `SafeFetcher` and `FeedFetcher` (`<!DOCTYPE`/`<!ENTITY` rejection).
- Personal `interests` and `scenarios` are excluded from both `/deep` cloud payloads and Live mode payloads; only `language`, `level`, and `length` are included when building cloud context.
- `/practice` runs exclusively on the local chat model (`tools=None`) and never sends automatic requests to cloud providers.

---

## 4. Verification

- Ran `venv\Scripts\python -m unittest tests\test_smarter.py -v`: 10 tests passed (`OK`).
- Ran `venv\Scripts\python -m unittest discover tests`: 917 tests OK (1 skipped: live Gemini).

## Review and page work (Claude Code, 2026-12-16)

- **Page:** `kris-visual` blocks are drawn from the checked JSON with DOM nodes only (steps with numbered
  connectors, comparison tables, timelines, bar charts with red only for negative values, mind maps); invalid
  JSON or unknown types fall back to plain text. `/practice` shows scenario cards with "Show answer".
  ⏻ menu → **Answer settings** (language, level, length, interests, real-world examples) saves to
  `/api/profile`. Empty-state chips include `/now AI news` and `/practice video editing`.
- **Fix (Claude's earlier code):** copying the Stop wrapper (`_StopCheckProvider`, done by `research_provider`
  for `/practice`) recursed forever and could have pushed changes onto the real provider. The wrapper now
  refuses to forward special names and copies its inner provider. Tests: `tests/test_stop_wrapper_copy.py` (4).
- `/practice` format errors now read "Could not make practice questions this time…".
- Browser check on a test instance: all five visual types, practice card reveal, settings save and reload.
- Full suite: 921 tests OK, 1 skipped.
