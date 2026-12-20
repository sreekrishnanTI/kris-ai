# KRIS AI — Personal Artificial Intelligence Assistant

Inspired by the concept of JARVIS, **KRIS AI** is a long-term personal AI assistant engineering project. The objective is to build a reliable, modular, secure, and personalized assistant through deliberate, incremental phases.

![KRIS web app](docs/screenshot.jpg)

KRIS runs on your own Windows PC with local models through [Ollama](https://ollama.com), so your chats, notes and
memory stay on your machine. A cloud model can be used for hard questions, but only after you approve each send.

**What KRIS does today**

- **Chat** in a local web app (ash-black theme, works on a phone too), with streaming answers and a Stop button.
- **Your day:** reminders, to-dos, notes, lasting memory, a morning briefing and a curated **Daily Digest**
  (markets, tech, education, research news).
- **Research Mode:** reads web pages and searches Wikipedia, papers (OpenAlex, arXiv) and PubMed, with numbered
  citations that are checked in Python; `/research` for multi-step research, `/now` for current news.
- **Smarter answers:** an answer profile (English, Malayalam or both; level; length), diagrams drawn in the chat,
  and `/practice` questions.
- **Voice, fully offline:** Whisper for listening (English and Malayalam), Kokoro (English) and Piper (Malayalam)
  for speaking, and a hands-free **Live mode** with barge-in.
- **Optional cloud brain** (`/deep`) through any OpenAI-compatible endpoint, with backup models; nothing is sent
  without confirmation, and files, notes and memory are never sent.
- **Use it anywhere:** phone access on home Wi-Fi or through Tailscale, with a password; it can run on a Linux server.
- **Safety first:** tools are deny-by-default with autonomy levels, web pages and documents are never treated as
  instructions, and development plans need human approval.
- **Developer autonomy (Phase 4):** task → plan → human approval → isolated Git worktree → controlled edits →
  verification → human review. The diagram below shows this workflow.

KRIS is built in small, tested phases (Phase 1 to Phase 12 so far, 900+ automated tests); each step has a report
in [`docs/`](docs/). Setup for an always-on home PC: [`docs/HOME_SERVER_SETUP.md`](docs/HOME_SERVER_SETUP.md).

---

## Architecture: the developer workflow (Phase 4)

```text
                           USER
                             │
                             ▼
                           TASK
                             │
                             ▼
                        PLAN ENGINE
                             │
                             ▼
                     HUMAN APPROVAL
                             │
                             ▼
                       GIT ISOLATION
                             │
                             ▼
                  READY_FOR_DEVELOPMENT
                             │
                             ▼
                        ORCHESTRATOR
                             │
                    ┌────────┴────────┐
                    ▼                 ▼
               PLAN STEP         DEPENDENCIES
                    │                 │
                    └────────┬────────┘
                             ▼
                    STEP AUTHORIZATION
                             │
                             ▼
                   HUMAN CONFIRMATION
                             │
                             ▼
                    DEVELOPMENT TOOLS
                  ┌────┬────┬────┬────┐
                  │    │    │    │
                 READ LIST WRITE EDIT
                  │    │    │    │
                  └────┴────┴────┴────┘
                             │
                             ▼
                         VERIFICATION
                             │
                    ┌────────┴────────┐
                    ▼                 ▼
                  PASS               FAIL
                    │                 │
                    ▼                 ▼
               STEP COMPLETE       STEP FAILED
                    │
                    ▼
                  DIFF
                    │
                    ▼
              HUMAN REVIEW
```

### End-to-End Orchestration & Runtime Boundary

```text
                                USER
                                 │
                                 ▼
                     Interactive CLI Interface
                      (/plan, /approve, /reject)
                                 │
                                 ▼
                         Agent Orchestrator
                                 │
           ┌─────────────────────┼─────────────────────┬─────────────────────┐
           ▼                     ▼                     ▼                     ▼
   ShortTermMemory     BasePersistentMemory     PermissionScope       ApprovalManager
   (FIFO In-Process)   (SQLite Local Storage)   (Scoped Policy)       (Human Gate Only)
           │                                                                 │
           ▼                                                                 ▼
    AI Provider Router                                                PlanEngine
           │                                                          (DAG Validator)
     ┌─────┴───────────────┬─────────────────┐
     ▼                     ▼                 ▼
MockProvider         OllamaProvider     GeminiProvider
(Offline Tests)     (Local GPU / CPU)   (Free Cloud API)
                           │
                           ▼
                 Structured Tool Request
                           │
                           ▼
                      ToolRegistry
                           │
       ┌───────────────────┴───────────────────┐
       ▼                                       ▼
Security Policy Check                  BaseTool.validate_input
(Scope Whitelist & Autonomy)           (Schema, Types, Bounds)
       │                                       │
       └───────────────────┬───────────────────┘
                           ▼
                     Tool Execution
       ┌───────────────────┼───────────────────┐
       ▼                   ▼                   ▼
 ReadWorkspaceFile   ListWorkspaceDir    WriteWorkspaceFile
(Level 0 Path Jail) (Level 0 Path Jail) (Level 2 Confirmed)
                           │
                           ▼
                    ToolResult (DATA)
                           │
                           ▼
             Self-Verification Engine
             (AST Syntax / JSON / Integrity)
                           │
                           ▼
        PASS: Continue  ───┴───  FAIL: Abort
```

The system strictly enforces a **deny-by-default execution boundary**:
- The AI model never has direct or unrestricted authority over the host operating system.
- Tool requests from the LLM are structured data objects (`name` + `arguments`), never executable code.
- Tool execution is strictly governed by `ToolRegistry`, `PermissionScope`, and schema validation before any code runs.
- Tool outputs are strictly treated as untrusted data payloads in conversation memory, never interpreted as instructions.

---

## Developer workflow capabilities (Phase 4)

- **Controlled Development Orchestration & Plan Step Association (Phase 4 Step 4)**:
  - Dedicated Development Orchestrator (DevelopmentOrchestrator): Central coordination engine advancing approved plans one step at a time in MANUAL_STEP execution mode. The application owns the state machine; the LLM cannot self-authorize steps or invent new tasks.
  - Strict Step Lifecycle State Machine: Enforces valid transitions (PENDING -> READY -> AWAITING_CONFIRMATION -> APPROVED_FOR_EXECUTION -> IN_PROGRESS -> VERIFYING -> COMPLETED), rejecting invalid transitions like PENDING -> COMPLETED.
  - Application-Enforced DAG Step Dependencies: Evaluates prerequisite step completion before permitting any step to execute. Premature execution attempts are blocked with StepDependencyError.
  - Real Action-Bound Human Confirmation Gate: Mutating development operations (write_workspace_file, edit_workspace_file) prompt the human user with exact (plan_id, step_id, tool_name, target_path). AI/automated entities (llm, gpt, kris, i) are strictly prohibited from granting confirmation. Confirmations are single-use and cannot be cross-applied to other files or steps.
  - Step-Level Tool Association: Every development action is strictly attributed to (plan_id, task_id, step_id, workspace_id).
  - Bounded Execution Limits: Strictly prevents runaway loops with application-controlled limits (max_actions_per_step=10, max_total_actions_per_plan=50, max_retries_per_step=2, max_confirmations_per_step=5).
  - Verification After Every Step: Automatic non-executing AST and JSON parsing must pass before a step can transition to COMPLETED. Repeated verification failures transition the step to BLOCKED for human intervention.
  - Read-Only Diff Inspection (GetWorkspaceDiffTool): Inspects unified diffs, modified files, lines added, and lines removed in the active worktree without executing arbitrary git commands, commits, or merges.
  - Comprehensive Audit Trail: Logs structured chronological events (PLAN_APPROVED, STEP_READY, CONFIRMATION_REQUESTED, CONFIRMATION_GRANTED, TOOL_ACTION_EXECUTED, STEP_COMPLETED, etc.) for complete operational traceability.
  - Plan Immutability: Approved plans cannot be mutated during execution without triggering a full re-approval cycle.
- **Controlled Development Tools & Path Jailing (Phase 4 Step 3)**:
  - Active Context Binding (DevelopmentContext): Dynamically resolves active worktree based strictly on approved plan and isolation context.
  - Path Jailing: Strict containment inside .kris/workspaces/ws_task_<id>/ blocking traversal (../), null-byte injection, symlinks, and main repo targeting.
  - Primitives: ReadWorkspaceFileTool (Level 0), ListWorkspaceDirectoryTool (Level 0), WriteWorkspaceFileTool (Level 2), and EditWorkspaceFileTool (Level 2).
  - Atomic File Writes: Writes to temporary files inside the target directory and atomically replaces targets with os.replace to prevent corrupted partial writes.
  - Non-Executing Self-Verification: AST parsing (st.parse) for Python and json.loads for JSON without running bytecode or invoking shell commands.

- **Git Isolation & Disposable Worktrees (Phase 4 Step 2)**:
  - Controlled Git Abstraction (`GitManager`): Safe wrapper around `GitPython` exposing narrowly defined operations (`detect_repository`, `get_repository_status`, `create_branch`, `create_worktree`, `remove_worktree`). Zero arbitrary command execution or raw shell strings.
  - Strict Repository Safety: Refuses to prepare isolation if uncommitted user changes exist, protecting existing user work without automatically stashing, resetting, or discarding files.
  - Branch Injection Defense: Deterministically generates branches matching `kris/task_<task_id>` and validates against `^kris/task_[a-zA-Z0-9_-]{1,64}$`, neutralizing traversal tokens (`..`), semicolons (`;`), flags (`--force`), and whitespace.
  - Main Branch Protection: Hardcoded guards permanently protect `main`, `master`, `develop`, `trunk`, and `HEAD` from deletion or force checkout.
  - Git Worktree Sandboxing: Creates dedicated git worktrees inside `.kris/workspaces/ws_task_<id>/` linked to the isolated branch, completely insulating the user's primary working tree from development actions.
  - Transactional Rollback: If worktree creation fails, KRIS automatically cleans up KRIS-created branches (`created_by_kris=True`) while strictly preserving pre-existing user branches.
  - Persistent Isolation Context (`GitIsolationContext`): Durable tracking of plan, task, branch, workspace ID, workspace path, and lifecycle status (`READY_FOR_DEVELOPMENT`).
- **Controlled Autonomy & Human Approval Gate (Phase 4 Step 1)**:
  - Task Intake (`UserTask`): Structured domain representation with UUID generation, untrusted input containment, and persistent tracking.
  - Plan Generation (`PlanEngine.generate_plan`): 6-step engineering DAG decomposition with dependencies.
  - Plan Validation (`PlanEngine.validate_plan`): Depth-First Search cycle detection, empty plan rejection, duplicate step ID rejection, and dependency validation.
  - Approval Manager (`ApprovalManager`): Dedicated authorization lifecycle coordinator. Prevents AI self-approval, enforces `READY_FOR_APPROVAL` requirements, rejects draft/cancelled/rejected plans.
  - Non-Executing Approval: Explicit security guarantee where `approve(plan_id)` mutates authorization state only. Zero files written, zero tools called, zero git operations.
- **Interactive CLI Interface**: Terminal session supporting conversational queries alongside slash commands:
  - `/plan <task>`: Decomposes a task into a DAG plan and presents it in a structured box format for human review.
  - `/plans`: Lists all active registered plans and their approval states.
  - `/approve <plan_id>`: Authorizes a plan with explicit confirmation: `"No execution has occurred yet."`
  - `/reject <plan_id>`: Rejects a plan with explicit confirmation: `"No execution occurred."`
  - `/prepare <plan_id>`: Prepares Git isolation (branch + disposable worktree) for an approved plan.
  - `/isolation <plan_id>`: Displays active Git isolation details (branch, worktree path, status).
  - Standard conversation (`hello`, `what time is it?`, `exit`, `quit`).
- **Orchestration Engine**: Core `Agent` managing input sanitization, conversation tracking, provider dispatch, duplicate tool detection, and bounded tool loops.
- **Persistent Memory Subsystem**: SQLite-backed storage (`SQLitePersistentMemory`) partitioned into conversations, user preferences, tasks, and system logs with bounded limits and secret scrubbing.
- **Multi-Provider Architecture**:
  - `MockProvider`: Offline, deterministic provider for fast development and testing without an API key or internet access.
  - `OllamaProvider`: Local GPU/CPU model inference via standard library HTTP (`http://localhost:11434`), supporting private, zero-cost, offline AI.
  - `GeminiProvider`: Google Gemini (`gemini-1.5-flash`) via standard library REST calls (`urllib.request`) with header authentication and secret scrubbing.
  - `ProviderRouter`: Central factory allowing configuration-driven switching between providers.
- **Hardware Telemetry & Local AI Guidance**: Safe system hardware inspection (`get_system_specs`) and quantization sizing guidelines based on VRAM/RAM (`get_model_recommendations`).
- **Authorized Workspace & Path Containment**: Strict path-jailed file manager (`WorkspaceManager`) blocking path traversal (`../`), null-byte injection, symlink breakouts, and unauthorized writes.
- **Self-Verification Engine**: Non-executing verification framework (`VerificationEngine`) featuring AST syntax parsing (`PythonSyntaxVerifier`), JSON validation, file integrity verification, and consecutive failure loop guards.
- **Scoped Autonomy Policy**: Fine-grained authorization (`PermissionScope` & `SecurityPolicy`) bounding tool execution by project, tool whitelist, and autonomy ceiling (`LEVEL_0` to `LEVEL_4`).
- **Defensive Security & Secret Protection**: Strict `.gitignore` enforcement, secret masking in representation strings, regex-based token scrubbing before persistence, and zero dangerous APIs (`eval`, `exec`, `os.system`, `subprocess`).

---

## Explicit Limitations

In accordance with our step-by-step roadmap, the following capabilities are **intentionally not yet implemented**:
- **No Autonomous File Modification Yet**: Calling `/prepare` creates the isolated branch and worktree; editing or generating source code inside the workspace is deferred to Phase 4 Step 3 (Controlled Development Tools).
- **No Git Commits / Merges / PRs**: Isolation prepares the workspace only; committing, merging, or deploying changes is strictly prohibited in this phase.
- **No Voice I/O**: No speech-to-text (STT) or text-to-speech (TTS) engines.
- **No Vector Embeddings / Semantic Search**: Persistent storage is relational SQLite; semantic vector databases are deferred to future phases.
- **No Computer Control**: Zero arbitrary shell access, no mouse/keyboard automation.
- **No Vision / Screen Capture**: No camera feeds, OCR, or window capture.
- **No Smart-Home Integration**: No Home Assistant or IoT connections.
- **No Unrestricted Autonomous Background Tasks**: Execution occurs strictly in response to interactive user input within authorized scopes.

---

## Quick Start Guide

### 1. Prerequisites
- **Python**: Python 3.11.x
- **OS**: Windows (PowerShell) / Linux / macOS
- **Git**: Git 2.30+ installed on host

### 2. Environment Setup
The project uses standard Python `venv` with minimal dependencies (`python-dotenv`, `gitpython`):

```powershell
# Create virtual environment (already set up in workspace)
python -m venv venv

# Activate on Windows PowerShell
.\venv\Scripts\Activate.ps1

# Install baseline dependencies
.\venv\Scripts\pip.exe install -r requirements.txt
```

### 3. Configuration

By default, KRIS AI runs offline with `MockProvider`:
```env
AI_PROVIDER="mock"
AI_MODEL="mock-v1"
```

To run locally with Ollama (GPU/CPU):
```env
AI_PROVIDER="ollama"
AI_MODEL="llama3.2"
OLLAMA_BASE_URL="http://localhost:11434"
```

To use Google Gemini:
```env
AI_PROVIDER="gemini"
AI_MODEL="gemini-1.5-flash"
GEMINI_API_KEY="your_api_key_here"
```

### 4. Running the Application
Launch the interactive terminal interface:

```powershell
.\venv\Scripts\python.exe -m app.main
```

Try planning, isolation, and development commands:
```text
/plan Implement user authentication
/plans
/approve plan_xxx
/prepare plan_xxx
/isolation plan_xxx
/develop plan_xxx
```
Or standard conversational queries: `hello`, `what time is it?`, or `exit`.

### 4b. Web App (recommended for daily use)

Double-click **`Start Kris.bat`**: KRIS starts in the background (no console window) and opens
<http://127.0.0.1:9123/> in your browser: chat on the left, today's reminders and to-dos on the right.
Running it again just reopens the page. Or run it in a terminal: `.\venv\Scripts\python.exe -m app.web`.

Start automatically at Windows login (adds one shortcut to your Startup folder; `-Remove` undoes it):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1
```

Security: the server listens on 127.0.0.1 only (unreachable from other devices), checks the Host and
Origin headers, and requires a random per-run token on every API call, so other websites open in your
browser cannot talk to it. All slash commands (`/today`, `/remind ...`, `/status`) work in the web chat too.

### 5. Daily Life: Notes, To-dos & Reminders

Ask in plain language ("remind me to call mom in 30 minutes", "add buy milk to my todos",
"what's on my list?") or use the direct commands, which work even without the AI model:

```text
/today                     Your day: today's reminders, overdue and open to-dos
/remind Call mom @ in 30 minutes
/remind Take medicine @ every day 8am
/todo Pay rent @ friday 10am
/note Passport is in the blue drawer
/notes [keyword]   /todos   /reminders   /done <id>   /cancel <id>
/snooze <id> [minutes]     /delnote <id>   /deltodo <id>
```

**Repeating reminders:** `every day 8am`, `every weekday 9am`, `every monday 10am`,
`every month on the 1st 9am`, `every 2 hours` (at least 15 minutes apart). Cancelling one stops the repeat.
If the PC was off, a missed repeat fires once and then continues on schedule.

Reminders pop up as a Windows notification while KRIS is running; click **Yes** on the popup (or
**Snooze 10 min** in the web app) to be reminded again in 10 minutes. Reminders that came due while
KRIS was closed are shown at the next start. You can also say "move my dentist reminder to 5pm" or
"change the rent to-do to Monday". Deleting is never done by the AI, only by you with `/delnote`, `/deltodo`.

**Daily briefing:** once a day at 08:00 (or when KRIS first runs after that) KRIS shows today's reminders,
overdue and due-today to-dos. Change the time with `KRIS_BRIEFING_TIME=07:30` in `.env`, or turn it off
with `KRIS_BRIEFING_TIME=off`. Type `/today` to see it again any time.

### 5a. Memory that lasts

Every finished conversation turn is saved locally in `data/kris_memory.db`.
- The web app shows your recent conversation (last 25 turns, with day labels) even after a restart.
- After a restart Kris also picks up the last few turns as context, if they are from the last 6 hours.
- Ask "what did I tell you about my car?" and Kris searches earlier conversations.
- `/forget` deletes all saved conversations (it asks you to type `/forget confirm` first);
  notes, to-dos and reminders are kept.
- `/backup [folder]` writes one zip file with your chats, notes, to-dos, reminders and uploads
  (default folder: `data/backups`). The zip is not encrypted, so keep it somewhere private.

Everything is stored locally in `data/kris_personal.db`.

**Model choice:** chatting about reminders needs a model with tool support (check with
`ollama show <model>`; look for `tools` under Capabilities). `qwen3.5:2b-q4_K_M` works and fits a 4 GB GPU.
`dolphin-llama3:8b` has no tool support: it can chat, but it cannot save anything, so use the slash commands with it.

### 5f. PC helpers

Ask in plain words, e.g. *"How much battery do I have?"*, *"Is my C drive almost full?"*,
*"Find my resume"*, *"Open my downloads folder"*, *"Open WhatsApp"*. Or type `/pc` for battery, disk and memory.

- **Find files** by words in their name, in Desktop, Documents, Downloads, Pictures, Music and Videos
  (program files and Python environments are skipped).
- **Open apps** from the Windows Start menu list. Uninstallers are never opened.
- **Open folders and files** with their usual app. Programs and scripts (`.exe`, `.bat`, `.ps1`, `.msi`, `.lnk`, ...)
  are never opened, so a file name the model picked up somewhere cannot run code.
- Kris cannot change, move or delete files.
- These tools exist only with local models (Ollama), so file names never leave the PC.
  Asked from the phone, apps and files open on the PC screen.

### 5g. Research Mode: read pages and search (off by default)

Add `KRIS_RESEARCH_ENABLED=true` to `.env` and restart Kris. Then paste a link, e.g.
*"Summarise https://en.wikipedia.org/wiki/Kochi_Metro"*. Long pages are read in parts.

- Only public `https://` pages, plain text and PDFs (up to 2 MB, 15 s per request, at most 3 redirects).
- Addresses on this PC or your home network (localhost, 192.168.x.x, 10.x.x.x, ...) are always refused,
  including after redirects, so a link can never reach Kris itself, Ollama or your router.
- Web text is treated as information, never as instructions. After Kris reads a page, only read-only tools can
  run for the rest of that message, so a page that says "add a reminder" or "open an app" cannot make it happen.
- **Search (Step 2):** Kris can also search **Wikipedia** (ask for Malayalam and it uses ml.wikipedia.org),
  **research papers** (OpenAlex + arXiv; arXiv preprints are marked as not peer-reviewed, retracted papers are flagged)
  and **PubMed**. No keys needed. Results come numbered with links so answers can cite them.
- **Web search (optional):** set `KRIS_SEARCH_BACKEND=searxng` with `KRIS_SEARXNG_URL` (your own SearXNG server with
  JSON output enabled), or `KRIS_SEARCH_BACKEND=brave` with `KRIS_SEARCH_API_KEY`.
- **Cited answers (Step 3):** when Kris used search or web results, facts in the answer carry numbers like `[1]`, `[2]`,
  and the answer ends with a **Sources:** list (number, title, site and year, link). Kris writes that list itself
  from what the tools really returned, so the links are exact. A Python check makes sure every `[n]` matches a real
  source; if not, Kris asks the model once more, and if it is still wrong the answer comes with a short warning.
  Ordinary chat without research is never forced to have citations.
- Every source is saved in `data/kris_research.db` (sessions, sources, notes). Commands, in the terminal and the web chat:
  - `/sources` – the sources of the last research answer (`/sources 12` for research #12)
  - `/research_history` – recent research questions with their ids
- **Deep research (Step 4):** `/research <question>` (terminal and web chat), e.g.
  `/research how do solid-state batteries work`. Kris plans a few searches, picks the best sources, reads them,
  takes short notes and writes an answer with **Answer**, **Where sources disagree**, **What I could not find**,
  a **Confidence** line (high / medium / low) and the Sources list. Progress lines show while it works.
  The steps and limits are fixed in Python (8 searches, 5 pages, 180 seconds by default; see `.env.example`), and
  only the read-only research tools are used. The answer is written by the chat model (`AI_MODEL`), or by
  `KRIS_RESEARCH_MODEL` if set. On a laptop GPU a run takes about one to three minutes.

### 5h. Daily Digest (morning and on-demand curated digest)

Add `KRIS_DIGEST_ENABLED=true` to `.env` and restart Kris.

Every morning (at your `KRIS_BRIEFING_TIME`, default 08:00) and on demand via `/digest`, Kris prepares a curated briefing with:
1. **Stock Market:** Nifty 50 and Sensex levels and daily change, plus watchlist symbols. Always labeled *"Information only - not investment advice"*, data time, and market status. Set `KRIS_DIGEST_MARKET=yahoo` to enable live chart quotes (note: Yahoo chart endpoint is an unofficial public API whose terms do not clearly permit automated use). When set to `off` (the default) or on network failure, market headlines from financial news RSS feeds are shown instead.
2. **Tech News:** Headlines and summaries from Ars Technica and The Verge.
3. **AI & Research:** Latest papers from arXiv (`cs.AI`, `cs.CL`).
4. **Education News:** Educational headlines from The Hindu and The Indian Express.
5. **Custom Topics:** Google News RSS queries configured in `KRIS_DIGEST_TOPICS` (e.g. `Kochi, AI`). Note: Google News RSS links go through `news.google.com` redirects.

**Commands in terminal and web chat:**
- `/digest`: Shows today's full digest (uses cache if fresh; cache duration configurable via `KRIS_DIGEST_CACHE_MINUTES`, default 60 minutes).
- `/digest refresh`: Forces an immediate re-fetch of all feeds and market quotes.
- `/digest <n>`: Shows the full summary, source, and link for item number `<n>`.
- `/research <n>`: Runs the deep research pipeline (`/research`) directly on item `<n>`'s title.

**Security and architecture guarantees:**
- Numbers are displayed as `"item 3"` or `"3."` (never brackets `[3]`, which are reserved for research citations).
- All fetching runs through `SafeFetcher` with SSRF guards and XML entity expansion defense (feeds containing `<!DOCTYPE` or `<!ENTITY` are strictly rejected before parsing).
- Feed text is strictly untrusted data, never prompt instructions.
- Morning briefing fetches run asynchronously in a background thread with an overall 30s cap and 8s per-feed timeout so reminders and to-dos are never delayed. If no digest snapshot is cached yet, the briefing displays *"Digest is being prepared - type /digest"*.
- Snapshots and items are persisted locally in `data/kris_digest.db`.

### 5i. Look and feel (web app and phone)

**⏻ menu (top right):** **New chat** (Kris forgets the current conversation; saved history is kept),
**Restart Kris** (reloads `.env` settings and code updates; the page reconnects by itself) and **Turn off Kris**
(only on the PC itself; start again with `Start Kris.bat`).

The web page uses an ash-black theme with soft white-to-grey light and slow, subtle motion (it stops if your
system asks for reduced motion). **Colour always means something:**

| Colour | Meaning | Examples |
| :--- | :--- | :--- |
| Red | Act now | Overdue reminders, a sharp market fall, a citation that matches no source (`?`) |
| Amber | Look again | Due within the hour, arXiv preprints (not peer-reviewed), medium confidence, warnings |
| Green | Safe to rely on | Market up, high confidence, done |
| Blue | Neutral information | Tech and AI news, research |
| Brown | Slow, long-term | Education and policy |
| White / grey | Everything else | Text, links, layout |

- `/digest` shows cards: market numbers (▲ green / ▼ red), numbered items with source, time, an **Open ↗** link and
  a **Research this** button. The side panel shows the top headline of each section.
- Research answers show citation chips, a confidence bar and a clickable Sources list.
- Links are clickable and open in a new tab. Only `http(s)` addresses become links, and nothing an AI or a feed writes
  is ever turned into HTML.
- **Add to home screen:** KRIS has an app icon and manifest. On a phone, open KRIS and choose *Add to Home screen*
  (Chrome menu or Safari share button). Because the phone address uses a self-signed certificate, the browser may add
  it as a shortcut rather than a full app; it still opens KRIS directly.

### 5e. Use Kris from your phone (home Wi-Fi, off by default)

1. On the PC, double-click **`Set Kris phone password.bat`** and choose a password (at least 8 characters).
   It is typed in that window only, never in the chat, and stored as a salted scrypt hash in `data/phone.json`.
2. In Kris on the PC, type **`/phone on`**. Kris shows the address to open, e.g. `https://192.168.1.5:9124`.
3. On your phone (same Wi-Fi), open that address. The first time, the phone warns about the certificate:
   it was made by your PC (`data/tls`), so continue. Log in with your password; you stay logged in for 30 days.
   Tip: "Add to Home screen" in the browser menu makes Kris open like an app.
4. If the page does not load, Windows Firewall is blocking it: allow Kris (Python) for **Private** networks only.

Security: the phone entrance is a separate HTTPS port that accepts only home-network addresses, needs the
password (5 wrong tries lock that device out for 15 minutes; many tries from anywhere lock all logins), and
checks every request against your session and Kris's token. The PC page on 127.0.0.1:9123 is unchanged.
`/phone off` switches it off and signs every phone out; changing the password also signs every phone out.
Do not switch it on while the PC is on public Wi-Fi. Use from outside your home is not supported.

### 5d. Voice (fully offline)

Click 🎤 in the web app, speak, and click it again (or stop after 60 seconds). Kris turns your speech
into text with a local Whisper model, sends it, and reads the answer aloud. Press Esc to stop it talking.
- Speech recognition runs on this PC (about 2 seconds per sentence on the CPU). The recording is kept
  in memory only and is never saved or sent anywhere.
- Answers are read in a natural voice made on this PC by the Kokoro model. Pick it in the 🔊 menu at the
  top: Female (US), Male (US), Female (British), Male (British) or Voice off; your choice is remembered.
  Kris speaks sentence by sentence and starts about 2 seconds after the answer appears.
  Without the Kokoro model, Windows' built-in voices are used (female/male). Online voices are never used.
- Natural voices setup (once): `pip install kokoro-onnx==0.6.1` and put `kokoro-v1.0.fp16.onnx` and
  `voices-v1.0.bin` (from the kokoro-onnx GitHub release "model-files-v1.0", about 200 MB) in `data/models/kokoro`.
- Setup (once): `pip install faster-whisper==1.2.1` and download the model into `data/models/whisper-small`
  (`Systran/faster-whisper-small` from Hugging Face, about 460 MB). Without the model the 🎤 button is hidden.
- Optional `.env` settings: `KRIS_VOICE_LANGUAGE=en` (default; `auto` detects the language, about
  2 seconds slower) and `KRIS_VOICE_MODEL_DIR` for a different model folder.

### 5b. Documents (read-only)

Let Kris read PDF, Word (.docx) and text files in folders you choose, then ask about them:

```text
/allow D:\Documents          allow a folder (only you can do this; the AI cannot add folders)
/folders   /docs [name]   /disallow D:\Documents
summarise my rental agreement
which document mentions insurance?
```

Kris never writes, moves or deletes files. Paths are fully resolved and must stay inside an allowed
folder (no `..`, no links pointing elsewhere), files that look like secrets (`.env`, keys, password
files) are never read, and document tools are only enabled with local models (Ollama), so file
contents never leave this PC. Scanned PDFs without a text layer can't be read yet.

### 5c. Upload a file or photo

In the web page, click **📎** next to the message box (or drag a file onto the chat, or paste a
screenshot with Ctrl+V), then ask about it, or just press Send to get a summary. Works with PDF,
Word, text files and photos of pages (JPG, PNG, WEBP...). Photos and scanned PDFs are read by the
local vision model (`AI_TOOL_MODEL`, e.g. qwen3.5) on this PC, about 10-30 s per page; it can make
mistakes on handwriting or blurry photos, so check important numbers. Uploads are kept in
`data/uploads` (never committed); delete files there whenever you like.

### 6. Running Automated Tests
Run the entire 367-test suite (completely offline, zero API keys required):

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## Project Documentation
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): Simple analogies and deep technical specifications for every component.
- [`docs/LEARNING_GUIDE.md`](docs/LEARNING_GUIDE.md): Code trace for `/prepare`, `/plan` and `hello`, file-by-file directory guide, and library breakdowns.
- [`docs/SECURITY.md`](docs/SECURITY.md): Autonomy levels, human approval security boundary, Git isolation boundaries, and defensive safeguards.
- [`docs/PHASE_1_REPORT.md`](docs/PHASE_1_REPORT.md): Full Phase 1 audit and milestone completion report.
- [`docs/PHASE_2_REPORT.md`](docs/PHASE_2_REPORT.md): Phase 2 implementation, real provider integration, argument validation, and security audit report.
- [`docs/PHASE_3_REPORT.md`](docs/PHASE_3_REPORT.md): Phase 3 report covering persistent memory, router, local AI, planning, workspace security, verification, and deep interview notes.
- [`docs/FOUNDATION_HARDENING_REPORT.md`](docs/FOUNDATION_HARDENING_REPORT.md): Foundation Hardening milestone report covering runtime persistent memory wiring, disposable task workspaces, containment proofs, and interview notes.
- [`docs/PHASE_4_STEP_1_REPORT.md`](docs/PHASE_4_STEP_1_REPORT.md): Phase 4 Step 1 milestone report covering controlled autonomy, task intake, plan validation, approval manager, and human security boundary.
- [`docs/PHASE_4_STEP_2_REPORT.md`](docs/PHASE_4_STEP_2_REPORT.md): Phase 4 Step 2 milestone report covering Git isolation, safe branch generation, worktree sandboxing, and non-execution invariant.
- [`docs/PHASE_4_STEP_3_REPORT.md`](docs/PHASE_4_STEP_3_REPORT.md): Phase 4 Step 3 milestone report covering controlled development tools, workspace path jailing, non-executing verification, and strict security invariants.
