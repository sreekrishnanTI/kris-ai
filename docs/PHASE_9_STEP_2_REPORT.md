# KRIS AI — Phase 9 Step 2: Cloud Brain Fallback Models — Implementation Report

**Date:** 2026-12-16  
**Phase:** Phase 9 Step 2  
**Status:** Complete

---

## 1. Summary

Added safe retry and fallback model support for `OpenAICompatibleProvider` so transient stream error chunks (`{"error": ...}` after HTTP 200 keep-alive chunks), HTTP `5xx`/`429`, and request timeouts fall back cleanly when no reply text has been emitted yet, while preserving Stop responsiveness, explicit model consent, and secret/privacy boundaries.

---

## 2. Files Added and Changed

| File | Change |
| :--- | :--- |
| `app/providers/openai_compat_provider.py` | Added `fallback_models` validation (`validate_cloud_fallback_models`: checks each with `validate_cloud_model`, refuses `'auto'`/empty, deduplicates, caps at 3; survives `copy.copy`), `last_model_used` (reset each call, convenience only; `ProviderResponse.model` is the source of truth), `emitted_any` tracking so stream errors/`5xx`/`429` before any text retry primary once then try fallbacks sequentially while timeouts skip primary retry and go straight to fallbacks, partial-text errors / `401` / `403` / `400` / `stops_stream` propagate immediately, optional `stop_check` between attempts, and sanitized `WARNING` log (`cloud model X failed (reason); trying Y`) |
| `app/cloud/context.py` | Added `fallback_models` to `CloudPreview` (`to_dict()` and `format_text()`) and `build_cloud_messages()` |
| `app/cloud/service.py` | Added `KRIS_CLOUD_FALLBACK_MODELS` parsing in `CloudConfig.inspect_env()` / `CloudConfig.from_env()`, passed `fallback_models` in `create_cloud_service()`, used `ProviderResponse.model` in `execute_pending()` for `cloud_sends.jsonl` and updated `CloudPreview.model` so `/deep` answer labels reflect the actual answering model |
| `.env.example` | Documented `# KRIS_CLOUD_FALLBACK_MODELS=gemini/gemini-3.1-flash-lite,gemini/gemini-3-flash-preview` next to `KRIS_CLOUD_MODEL` (CRLF preserved) |
| `app/live/service.py` | Included fallback models in `config_summary()` and `needs_consent` payloads; logged `ProviderResponse.model` in `cloud_sends.jsonl` during Live cloud turns |
| `app/web/server.py` | Updated `_StopCheckProvider` to pass `stop_check` into providers supporting it so `/api/stop` cancels between retry/fallback attempts; added `cloud_fallback_models` to `live_config()` fallback |
| `app/web/page.html` | Minimal DOM-only (`textContent`) addition displaying fallback models on the `/deep` and Live consent cards when configured |
| `app/interfaces/cli.py` | Updated `/cloud` status display to list configured fallback models (CRLF preserved) |
| `tests/test_cloud.py` | Added 6 offline tests in `TestCloudFallbackModels` covering SSE error before text + fallback + warning log, timeout skipping main retry, partial-text/401/400 non-fallback, Stop between attempts, `fallback_models` validation/`copy.copy`/`KRIS_CLOUD_FALLBACK_MODELS`, consent card, `/cloud` status, `/deep` answer label, and Live metadata logging |

No new dependencies (standard library only). `.env` was not modified; no Git commits were made.

---

## 3. Verification

- Ran `venv\Scripts\python -m unittest tests\test_cloud.py -v`: 22 tests passed (`OK`).
- Ran `venv\Scripts\python -m unittest discover tests`: 927 tests OK (1 skipped: live Gemini).

---

## 4. Review (Claude, 2026-12-16)

- **`.env.example` regression fixed:** the edit had dropped the Live mode settings (`KRIS_LIVE_HISTORY_TURNS`,
  `KRIS_LIVE_SAVE_HISTORY`) and added a duplicate `MEMORY_DB_PATH` line. Both restored/removed; the file now differs
  from the last commit only by the new `KRIS_CLOUD_FALLBACK_MODELS` line (CRLF kept).
- **OmniRoute "blocked model" 401 now falls back:** a live check showed that after a model fails, OmniRoute locks it
  out and answers `401 {"code": "provider_not_configured", "message": "No active credentials for provider: gemini."}`.
  The key is fine in that case, so the provider now treats a 401/403 whose body contains `provider_not_configured`
  as "model blocked": no same-model retry, straight to the next fallback. A plain 401/403 (wrong key) still never
  falls back. New test: `test_router_blocked_model_401_goes_straight_to_fallback`.
- **Live check through the real OmniRoute:** main model `gemini/gemini-2.5-flash-lite` (retired, blocked) with
  fallbacks `gemini-3.1-flash-lite, gemini-3-flash-preview`, streaming on → one WARNING line, answered by
  `gemini/gemini-3.1-flash-lite` in 10.5 s, streamed.
- **Known limit:** if OmniRoute's circuit breaker blocks the whole Gemini provider, every Gemini fallback fails too.
  Adding a model from another provider (e.g. Groq) as the last fallback covers that; the consent card lists it.
- Full suite after review: **928 tests OK, 1 skipped**.
