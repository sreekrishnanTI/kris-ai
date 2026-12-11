# KRIS AI — Phase 11 Step 1: Live Mode Backend — Implementation Report

**Date:** 2026-12-12  
**Phase:** Phase 11 Step 1  
**Status:** Complete

---

## 1. Summary

Implemented the backend engine, isolated SQLite persistence, streaming NDJSON web endpoints, CLI `/live_history` inspection command, and offline test coverage for **Live mode** — real-time spoken conversations kept strictly separate from normal chat memory, personal notes/reminders/to-dos, documents, and attachments.

---

## 2. Files Added and Changed

| File | Change |
| :--- | :--- |
| `app/live/store.py` | Added `LiveStore`, `LiveSession`, `LiveTurn` using `<KRIS_DATA_DIR>/kris_live.db` (single `threading.Lock`, parameterised queries, cascade delete, auto-title from first user message truncated to 60 chars) |
| `app/live/service.py` | Added `LiveService`, `SentenceBuffer`, `_MemorySessionStore`, `LIVE_SYSTEM_PROMPT`, `LiveSessionNotFoundError`, `LiveSessionEndedError`: local/cloud brain selection, once-per-session cloud consent & metadata-only `purpose="live"` cloud logging, isolated last-`KRIS_LIVE_HISTORY_TURNS` context, incremental sentence splitting (English `.!?` ignoring decimals like `3.5` + Indic `।`/`॥`), 2000-char limit, and `KRIS_LIVE_SAVE_HISTORY=false` in-memory mode |
| `app/live/__init__.py` | Package exports for `app/live` |
| `app/web/server.py` | Added token- and remote-login-guarded endpoints: `GET /api/live/config`, `POST /api/live/start`, `POST /api/live/turn/stream` (NDJSON `delta`, `sentence`, `done`/`stopped`/`error` using `_stoppable()` + `_StopCheckProvider` so `/api/stop` interrupts mid-reply and saves user turn only), `POST /api/live/end`, `GET /api/live/sessions`, `GET /api/live/sessions/<id>`, `POST /api/live/sessions/<id>/delete`, `POST /api/live/sessions/<id>/rename` |
| `app/main.py` | Wired `agent.live = LiveService(...)` always for local brain (and cloud brain when `agent.cloud` is enabled), storing at `data_dir / "kris_live.db"` (or `:memory:` when `KRIS_LIVE_SAVE_HISTORY=false` or non-sqlite backend) |
| `app/core/agent.py` | Updated `Agent.close()` to also close `live.store` cleanly |
| `app/interfaces/cli.py` | Added `/live_history` command and documented it in `/help` |
| `.env.example` | Documented `KRIS_LIVE_HISTORY_TURNS` (default `6`, clamped `0-20`) and `KRIS_LIVE_SAVE_HISTORY` (default `true`) |
| `tests/test_live.py` | Added 11 offline unit and HTTP integration tests (fake streaming providers, no real network) |
| `CLAUDE.md` | Updated status with Phase 11 Step 1 |

No new dependencies (standard library only). CRLF line endings preserved in `app/core/agent.py`, `app/main.py`, `app/interfaces/cli.py`, and `.env.example`. `app/web/page.html` and `.env` were not modified.

---

## 3. Design Notes

- **Context isolation:** Live turns build `[LIVE_SYSTEM_PROMPT, ...last N turns of this session..., current user text]` and pass `tools=None` to cloned tool-free providers via `research_provider()` + `_prepare_live_provider()`.
- **Streaming & barge-in:** `_stream_live_turn` runs inside `app.agent_lock` with `app.start_turn()` / `_StopCheckProvider`, emitting `{"delta": ...}` and `{"sentence": ...}` NDJSON lines live. When stopped via `POST /api/stop`, `LiveService.turn()` catches the stop signal, saves the user turn only, does not save a partial assistant reply, and emits `{"done": true, "ok": false, "stopped": true}`.
- **Config safety:** Unknown/ended sessions and invalid IDs/fields return clear 404/400 errors; when `KRIS_LIVE_SAVE_HISTORY=false`, sessions live only in `_MemorySessionStore` (`:memory:` / in-RAM dicts) and leave no database file on disk.

---

## 4. Verification

- Ran `venv\Scripts\python -m unittest tests\test_live.py -v`: 11 tests passed (`OK`).
- Ran `venv\Scripts\python -m unittest discover tests`: 895 tests OK (1 skipped: live Gemini).

## Review and Live panel (Claude Code, 2026-12-12)

- **Stop fix:** a Stop pressed while Ollama was streaming came back as a provider failure, so a live turn
  showed "error" and lost the user's words. `OllamaProvider.generate_response` now re-raises any
  `stops_stream` signal. Tests: `tests/test_live_stop.py` (3).
- **Live panel** (`app/web/page.html`): "● Live" button in the header opens a side panel with Local /
  Cloud brain choice, an orb that shows the state (blue = listening, white = thinking or speaking,
  red = error), Start/End, Mute mic, Stop talking, a text box, and past live conversations (open, delete).
  - Hands-free loop: the microphone runs only during a live session; simple end-of-speech detection
    (adaptive noise floor, 0.9 s of silence ends an utterance, 30 s maximum); Whisper on this PC turns it
    into text; the reply streams and each finished sentence is spoken at once (Kokoro, or the browser's
    local voices); talking loudly while Kris speaks or thinks interrupts it (barge-in), as does Esc.
  - Cloud brain asks for consent once per live session (amber card). Malayalam sentences are shown but
    not spoken yet (no local Malayalam voice).
  - Times in the list are shown in local time.
- Browser check on a test instance (mock model, temporary data folder): start, typed turn, reply,
  back to listening, end, saved and listed. The microphone path could not be tried in the test browser.
- Full suite: 898 tests OK, 1 skipped.
