# KRIS AI — notes for Claude Code

KRIS is Sreekrishnan's personal AI assistant (Python, Windows, local Ollama + optional Gemini), built in small,
tested phases. Each phase/step ends with a report in `docs/` and waits for his explicit approval before the next.

## How to work here
- Run tests from the project venv: `venv\Scripts\python -m unittest discover tests`
- Keep the existing style: standard library first, no new dependencies without asking, every feature has tests.
- Some files use Windows line endings (CRLF), e.g. `app/core/agent.py`, `app/main.py`, `.env.example`. Keep them as they are.
- Never edit `.env` (it holds secrets). Tell the user which line to add instead; document new settings in `.env.example`.
- KRIS runs windowless via `Start Kris.bat` (pythonw). After code changes the user must end `pythonw.exe` and start it again.
- Safety rules that must stay: tools are deny-by-default with autonomy levels (`app/tools/base.py`), the human
  approval gate for development plans, document/file tools only with local models, and nothing from the web or
  documents is ever treated as instructions.

## Current status (2026-11-24)
- Phase 6B Step 5 done (empty/blocked AI replies are rejected and rolled back) — `docs/PHASE_6B_STEP_5_REPORT.md`.
- Long chat messages (> 1500 chars) are saved as a .txt attachment and read in parts (`app/web/server.py`).
- **Research Mode (Phase 7)**, plan in `docs/PHASE_7_RESEARCH_MODE_PLAN.md`, package `app/research/`:
  - Step 1 done: `read_web_page` with SSRF guard, limits, HTML/PDF extraction — `docs/PHASE_7_STEP_1_REPORT.md`.
    After any tool that returns internet content, the agent allows only LEVEL_0 tools for the rest of the turn.
    Messages containing a link get a system note (read it with the tool, or say web reading is off).
  - Step 2 done: `search_wikipedia` (en/ml), `search_papers` (OpenAlex + arXiv), `search_pubmed`, optional
    `search_web` (SearXNG or Brave) — `docs/PHASE_7_STEP_2_REPORT.md`.
  - Research Mode is ON on the user's PC. First live check passed (2026-11-24): Wikipedia and paper search
    worked and the facts were right, but answers listed sources without [n] numbers or URLs.
  - Step 3 done: `data/kris_research.db` (`app/research/store.py`, `SourceLedger` numbers sources per turn),
    pure-Python citation check + one retry without tools + warning (`app/research/citations.py`), Kris writes
    the Sources list itself, `/sources` and `/research_history` — `docs/PHASE_7_STEP_3_REPORT.md`.
    Live-checked 2026-11-24 with dolphin-llama3: numbers and links worked. Follow-up: ranges over 3 sources
    (e.g. [6-13]) don't count as citing, unknown numbers become [?] in the text, Wikipedia dates show "updated".
    That model still invents details and leaks reasoning; a stronger chat model is the user's call.
  - Step 4 done (2026-11-26): `/research <question>` — `app/research/orchestrator.py`, Python-driven
    plan → search → select → read → notes → answer → citation check, limits in `.env`, answer written by the
    chat model (normal chat answers after tools come from the tool model) — `docs/PHASE_7_STEP_4_REPORT.md`.
    Not yet live-checked. Chat model is now `qwen3.5:4b-q4_K_M` (PC: RTX 3050 4 GB VRAM, 16 GB RAM).
- **Agreed next order (2026-11-26):** Daily Digest (stock market, tech, education, research news; morning
  schedule; "research item n") → installable app (PWA: manifest, icon, Today tab) → optional Tailscale for
  away-from-home access, Claude summaries, Telegram for public news only. Each starts with a plan for approval.
- OpenClaw 2026.2.13 is also installed (`~/.openclaw`); its Telegram bot is open to anyone (`dmPolicy=open`,
  `allowFrom=*`). User was warned; not changed. Don't let KRIS send commands to OpenClaw.
- Full suite on the Windows venv (2026-11-26): 796 tests OK, 1 skipped (live Gemini), Git tests included.
- **Phase 8 Step 1 done (2026-11-27): Daily Digest** — `docs/PHASE_8_STEP_1_REPORT.md`.
  - Package `app/digest/`: RSS 2.0 & Atom parser with `<!DOCTYPE`/`<!ENTITY` rejection (`feeds.py`), market fetcher with Yahoo quotes or RSS fallback and mandatory investment advice disclaimers (`market.py`), SQLite snapshot caching in `data/kris_digest.db` (`store.py`), and `DigestOrchestrator` (`orchestrator.py`).
  - Attached to agent as `agent.digest` in `app/main.py` (only when enabled); `app/core/agent.py` only closes its store.
  - Commands `/digest`, `/digest refresh`, `/digest <n>`, and `/research <n>`.
  - Integrated into morning briefing (top 2 items per section from cache; non-blocking background thread prep).
  - Review fixes applied (time cap, store lock, web briefing, marked headlines). Full suite on Windows venv
    (2026-11-28): 821 tests OK, 1 skipped. Not yet live-checked.
  - Workflow: Claude decides/reviews and writes prompts; Antigravity implements.
- **Phase 8 Step 2 done (2026-11-28): UI upgrade** — `docs/PHASE_8_STEP_2_REPORT.md`. Ash-black theme, colour only
  with meaning (red act now, amber look again, green reliable, blue info, brown long-term), digest cards, safe rich
  rendering (DOM only, http(s) links only), urgency-coloured Today panel, manifest + icons (`app/web/icons.py`), no
  service worker. Built by Claude. Stop button (Send turns into Stop; `/api/stop`; checked before each model
  call, each streamed word and each research step; stopped turns keep nothing). Full suite: 852 tests OK, 1 skipped.
- **Phase 8 Step 3 done (2026-11-28): Performance, feed & logging fixes** — `docs/PHASE_8_STEP_3_REPORT.md`.
  - Ollama sends `"think": false` by default (`OLLAMA_THINK=false`, documented in `.env.example`) with automatic
    one-time HTTP 400 retry + per-instance fallback if a model lacks thinking support.
  - Default Digest AI feed changed to arXiv Atom API (`export.arxiv.org/api/query...max_results=6`, overridable via `KRIS_DIGEST_AI_FEED`).
  - Google News topic items split trailing `" - Publisher"` into `source_name` and drop empty/title-repeating summaries.
  - Test suite logs redirected to a temporary directory in `tests/__init__.py` so `data/logs/kris.log` stays clean.
  - Full suite on Windows venv: 843 tests OK, 1 skipped.
- **Phase 9 Step 1 done (2026-12-03): Optional Cloud Brain (`/deep`, `/cloud`)** — `docs/PHASE_9_STEP_1_REPORT.md`. Reviewed: tool turns never sent, web confirm card added; 872 tests OK.
  - `OpenAICompatibleProvider` (`app/providers/openai_compat_provider.py`) using stdlib `urllib` with SSE streaming (`stops_stream`), `ProviderAuthenticationError` (`401`/`403`), `429` `Retry-After`, `5xx` single retry, `https://` or local-only `http://`, and explicit model check (refuses empty/`auto`).
  - Package `app/cloud/` (`context.py`, `pending.py`, `log.py`, `service.py`): confirmation-gated `/deep`, exclusions for attachments/documents/tools/memory/notes/reminders/to-dos, 5-minute single-use pending store (max 5), metadata-only `data/logs/cloud_sends.jsonl`.
  - Wired into `app/main.py` (`agent.cloud`, off by default), `app/interfaces/cli.py` (`/deep`, `/cloud`, `/help`), `app/web/server.py` (`/deep` preview, `/api/cloud/confirm`, `/api/cloud/cancel`, `/api/stop`), and `.env.example`.
  - Full suite on Windows venv: 868 tests OK, 1 skipped (live Gemini).
- **Phase 9 Step 2 done (2026-12-16): cloud fallback models** — `docs/PHASE_9_STEP_2_REPORT.md`. `KRIS_CLOUD_FALLBACK_MODELS`
  (max 3): stream error/5xx/429/timeout before any text → retry once (not on timeout) → next model; OmniRoute's
  401 `provider_not_configured` (blocked model) also falls back, a plain 401 never does. Real answering model shown
  and logged; consent cards list fallbacks. OmniRoute combo `kris-deep` also exists (optional). 928 tests OK.
- **Phase 10 Step 1 done (2026-12-10): Portable KRIS & Tailscale remote access** — `docs/PHASE_10_STEP_1_REPORT.md`.
  - Cross-platform: lazy `ctypes`/`wintypes` and `getattr(os, "startfile", None)` in `pc.py`/`tools.py`, Linux-safe `notifier.py` logging, `Path` in `documents.py`, headless / no-display browser guard in `app/web/__main__.py`.
  - One data folder (`KRIS_DATA_DIR`, defaulting to `<project>/data`, while `MEMORY_DB_PATH` still wins for `kris_memory.db` only) across DBs, logs, uploads, voice models, `tls`, and `phone.json`.
  - Linux scripts & systemd unit in `scripts/linux/` (LF endings) + `docs/MOVING_KRIS.md`.
  - Tailscale Serve remote access (`KRIS_ALLOWED_HOSTS`, `PhoneAuth` login + `https://` origin check + clear refusal if no password set, loopback unchanged).
  - Full suite on Windows venv: 884 tests OK, 1 skipped (live Gemini).
- **Phase 11 Step 1 done (2026-12-12): Live mode backend** — `docs/PHASE_11_STEP_1_REPORT.md`. Live panel UI by Claude (hands-free voice loop, sentence-by-sentence speech, barge-in, cloud consent once per session); Ollama stop fix; 898 tests OK. Voice loop not yet tried with a real microphone.
  - `app/live/store.py` (`LiveStore`, `<KRIS_DATA_DIR>/kris_live.db`, thread-safe SQLite CRUD) and `app/live/service.py` (`LiveService`, isolated live context, local + consented cloud brains with `purpose="live"` metadata logging, incremental `SentenceBuffer` for English + Indic `।`/`॥` without splitting decimals like `3.5`, `KRIS_LIVE_HISTORY_TURNS`, `KRIS_LIVE_SAVE_HISTORY`).
  - Token- & remote-login-guarded endpoints in `app/web/server.py` (`/api/live/config`, `/api/live/start`, `/api/live/turn/stream` NDJSON + `/api/stop` barge-in, `/api/live/end`, `/api/live/sessions*`).
  - Wired into `app/main.py` (`agent.live`), `app/core/agent.py` (`close()`), `app/interfaces/cli.py` (`/live_history`), and `.env.example`.
  - Full suite on Windows venv: 895 tests OK, 1 skipped (live Gemini).
- **Phase 12 Step 1 done (2026-12-16): Smarter answers backend** — `docs/PHASE_12_STEP_1_REPORT.md`.
  - Answer profile (`app/profile.py` in `PersonalStore` meta `"answer_profile"`): `language` (`en`|`ml`|`both`), `level`, `length`, up to 8 `interests`, `scenarios`; wired into `agent.py` `build_context`, `research/orchestrator.py`, `cloud/context.py` (`language`/`level`/`length` only), and `live/service.py` (1-3 spoken sentences preserved, no interests); `GET`/`POST /api/profile` + CLI `/profile`.
  - Visual diagram blocks (`app/visuals.py`): validates up to 2 ```kris-visual``` JSON blocks (`steps`, `compare`, `timeline`, `bars`, `mindmap`), strips markup/unknown fields, rejects non-finite values, and converts invalid/excess blocks to plain text on chat, research, `/deep`, and `/now` (not live).
  - `/now <topic>` via new `search_news` (`LEVEL_0`, `returns_untrusted_content=True`, Google News RSS + publisher split) and `ResearchOrchestrator.run_now` (news/+web only, date & forecast rules, citations).
  - `/practice <topic>` (`app/practice.py`): 3 local-chat-model scenario questions returning structured `"practice": [...]` in web chat and questions + `"Answers:"` in CLI.
  - Full suite on Windows venv: 917 tests OK, 1 skipped (live Gemini).
- **Fixes (2026-12-16, Claude):** cloud streams that only send keep-alives now time out after
  KRIS_CLOUD_TIMEOUT with no text (then fall back) and are capped at 10 min; Stop is checked on every SSE line
  (this hang had blocked Live and chat via the shared agent lock). Broken kris-visual JSON: two narrow typo repairs,
  otherwise a short "diagram skipped" note instead of raw JSON.
- **Phase 11 Step 2 done (2026-12-16): Malayalam voice** — `docs/PHASE_11_STEP_2_REPORT.md`.
  - Offline Piper ONNX Malayalam TTS (`app/personal/malayalam_tts.py`) routed per sentence on `U+0D00–U+0D7F` without Kokoro fallback, Whisper `KRIS_VOICE_LANGUAGE=en,ml` detection + `/api/voice` `"language"`, `"malayalam_voice"` status flags, and Live reply-language steering overriding only `"both"` in Live.
  - Full suite on Windows venv: 936 tests OK, 1 skipped (live Gemini).

## Longer roadmap (agreed in chat, not started)
Research Mode steps 3–7 → Claude API as optional "cloud brain" (`/deep`, ask before sending, never train on its
outputs — Anthropic terms forbid that) → wake word / always-listening voice → rich UI answers → rented GPU
(30B–70B model, songs, images) → self-improvement (daily learning into the library, model upgrade checks, code
upgrades only with approval) → calendar, email, smart home.
- **Power menu (2026-12-12, Claude):** ⏻ in the web header: New chat (clears the model context, hides older turns in the chat window and after restarts via personal-store meta `new_chat_at`; saved turns stay), Restart Kris (`/api/power` restart: closes ports, then starts a new detached process, or exits 75 under systemd), Turn off Kris (only from the PC itself, never remotely). Tests: `tests/test_power_menu.py`; 907 tests OK.
- **Phase 12 Step 1 reviewed (2026-12-16):** page draws kris-visual blocks, practice cards and Answer settings (⏻ menu); Stop-wrapper copy fix; 921 tests OK. Not yet live-checked with a real model.
