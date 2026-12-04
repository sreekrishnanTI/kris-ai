# KRIS AI — Phase 9 Step 1: Optional Cloud Brain (/deep) — Implementation Report

**Date:** 2026-12-03  
**Phase:** Phase 9 Step 1  
**Status:** Complete (off by default: `KRIS_CLOUD_ENABLED=false`)

---

## 1. Summary

Implemented an optional, confirmation-gated **"cloud brain"** (`/deep <question>` and `/cloud`) routed through an OpenAI-compatible `/chat/completions` endpoint (such as OmniRoute on `http://localhost:20128/v1` or an HTTPS API). Normal chat stays strictly on local Ollama, and all cloud features remain off by default.

---

## 2. Files Added and Changed

| File | Change |
| :--- | :--- |
| `app/providers/base.py` | Added `ProviderAuthenticationError(ProviderUnavailableError)` for HTTP 401/403 mapping |
| `app/providers/openai_compat_provider.py` | New `OpenAICompatibleProvider(AIProvider)` using stdlib `urllib`: `/chat/completions`, SSE streaming (`data:` / `[DONE]`, re-raising `stops_stream=True` exceptions), `Authorization: Bearer` header, `scrub_secrets` sanitization, error mapping (`401`/`403`, `429` + `Retry-After`, `5xx` single retry, `400`, timeout), `https://` or local `http://` validation, explicit non-`auto` model validation, no tools sent |
| `app/providers/__init__.py` | Exported `OpenAICompatibleProvider` and `ProviderAuthenticationError` |
| `app/cloud/__init__.py` | Package exports for `app/cloud` |
| `app/cloud/context.py` | `build_cloud_messages()` & `CloudPreview`: builds `[system, <= n chat msgs, question]`, excluding attachment hints, `<document_text>`, tool/system messages, persistent memory, preferences, notes, reminders, and to-dos |
| `app/cloud/pending.py` | `PendingCloudRequests`: URL-safe IDs (`secrets.token_urlsafe`), single-use `confirm()`, `cancel()`, 5-minute TTL, max 5 pending items |
| `app/cloud/log.py` | `CloudLog`: appends metadata-only JSONL records to `data/logs/cloud_sends.jsonl` (temp log dir in tests); never logs prompt or reply text |
| `app/cloud/service.py` | `CloudConfig` (env validation), `CloudService`, `create_cloud_service()`, `record_cloud_turn()` |
| `app/main.py` | Instantiates `agent.cloud` only when `KRIS_CLOUD_ENABLED=true` and valid (`None` otherwise, logging invalid settings without failing startup) |
| `app/interfaces/cli.py` | Added `/deep <question>` (preview + `y/N` confirmation), `/cloud` (status + last 10 log entries), `/help` entries, and secret scrubbing |
| `app/web/server.py` | Added `/deep` preview (`cloud_confirm` payload), `POST /api/cloud/confirm` and `POST /api/cloud/cancel` (token-protected), Stop button (`/api/stop`) cancellation via `_StopCheckProvider` / `stops_stream`, and attachment rejection on `/deep` |
| `.env.example` | Documented `KRIS_CLOUD_*` settings (all off/empty by default) |
| `tests/test_cloud.py` | 16 offline unit and local `http.server` integration tests |
| `CLAUDE.md` | Updated status with Phase 9 Step 1 |

No new dependencies. CRLF line endings preserved in `app/main.py`, `app/interfaces/cli.py`, and `.env.example`. `app/web/page.html` left untouched for the separate UI step. `.env` was not edited.

---

## 3. Privacy & Security Guarantees

1. **Off by default, explicit model required:** `KRIS_CLOUD_ENABLED=false` by default; `"auto"` and empty `KRIS_CLOUD_MODEL` are refused so the user always knows which provider receives text.
2. **Transport safety:** `base_url` must be `https://...`, or `http://` strictly for `localhost`, `127.0.0.1`, or `[::1]`; embedded URL credentials are refused.
3. **Explicit per-request confirmation:** Nothing is transmitted until confirmed (`y/N` in CLI, `POST /api/cloud/confirm` once-only token in web).
4. **Local-only boundary:** Documents, attachments, `<document_text>`, tool outputs, persistent memory, preferences, notes, reminders, and to-dos are excluded from cloud context, and no tools are sent.
5. **Credential and audit isolation:** API keys are scrubbed from errors, logs, and `repr`, and `cloud_sends.jsonl` records only metadata (`time`, `model`, `label`, `purpose`, `chars`, `history`, `ok`/`error`).
6. **Conversation provenance:** Confirmed cloud replies are stored with `[cloud: <label> · <model>]` prefix in conversation memory.

---

## 4. Verification

- Verified `tests/test_cloud.py` (16 tests) and `tests/test_uploads.py` (13 tests): 29 tests passed.
- Verified full test suite (`venv\Scripts\python -m unittest discover tests`): 868 tests OK (1 skipped: live Gemini).

## 5. Review in Claude Code (2026-12-03)

- **Privacy fix:** a reply written after a tool ran (for example a summary of a private PDF, a note or a
  reminder) carries no marker, so the marker filter alone could send it. `app/cloud/context.py` now drops
  every whole turn in which a tool ran (`_turns_without_tools`) before choosing history messages.
- **Confirm card (web):** `/deep` shows an amber card with the question, the label, model and character count,
  the exact earlier messages that would be included (`history_preview`, shown under "Also sends …"), the list
  of things never sent, and **Send to cloud / Cancel**. While it runs, Send turns into Stop.
- `tests/test_cloud_privacy.py` (4 tests). Full suite: 872 tests OK, 1 skipped.
- Browser check with a fake OpenAI-compatible server: card shown, answer arrived labelled
  "Kris · cloud · OmniRoute · fake-model", and `data/logs/cloud_sends.jsonl` held metadata only (no text).
