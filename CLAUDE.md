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

## Longer roadmap (agreed in chat, not started)
Research Mode steps 3–7 → Claude API as optional "cloud brain" (`/deep`, ask before sending, never train on its
outputs — Anthropic terms forbid that) → wake word / always-listening voice → rich UI answers → rented GPU
(30B–70B model, songs, images) → self-improvement (daily learning into the library, model upgrade checks, code
upgrades only with approval) → calendar, email, smart home.
