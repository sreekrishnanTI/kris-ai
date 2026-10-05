# KRIS AI — Personal Artificial Intelligence Assistant

Inspired by the concept of JARVIS, **KRIS AI** is a long-term personal AI assistant engineering project. The objective is to build a reliable, modular, secure, and personalized assistant through deliberate, incremental phases.

This repository implements **Phase 1: Minimal AI Core**, **Phase 2: Real AI Provider & Structured Tool Calling**, **Phase 3: Persistent Memory, Multi-Provider Architecture, Planning, Workspace & Controlled Autonomy**, the **Foundation Hardening Phase**, **Phase 4 Step 1: Controlled Autonomous Developer (Task → Plan → Approval Gate)**, and **Phase 4 Step 2: Git Isolation**.

---

## Architecture (Phase 4 Step 2)

```text
USER TASK (/plan <task>)
   │
   ▼
Task Intake (UserTask)
   │
   ▼
PlanEngine.generate_plan()
   │
   ▼
Plan Validation (PlanEngine.validate_plan)
├── Non-empty steps check
├── Unique step ID check
├── Dependency reference check
└── DAG cycle detection (DFS cycle-free)
   │
   ▼
ApprovalManager (State: READY_FOR_APPROVAL)
   │
   ▼
Human Approval Gate (CLI)
   ├── /reject <plan_id>   ──► State: REJECTED (Zero execution occurred)
   └── /approve <plan_id>  ──► State: APPROVED (Zero execution occurred yet)
                                 │
                                 ▼
                     Git Isolation (/prepare <plan_id>)
                     ├── 1. Repository Safety Check (Refuses dirty working tree)
                     ├── 2. Deterministic Branch Creation (kris/task_<task_id>)
                     ├── 3. Disposable Worktree Isolation (.kris/workspaces/ws_...)
                     └── 4. Isolation Context Persistence (READY_FOR_DEVELOPMENT)
                                 │
                                 ▼
                     (Future Phase 4 Step 3: Controlled Development Tools)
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

## Current Capabilities (Phase 4 Step 2)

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

Try planning and isolation commands:
```text
/plan Implement user authentication
/plans
/approve plan_xxx
/prepare plan_xxx
/isolation plan_xxx
```
Or standard conversational queries: `hello`, `what time is it?`, or `exit`.

### 5. Running Automated Tests
Run the entire 324-test suite (completely offline, zero API keys required):

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## Project Documentation
- [`docs/ARCHITECTURE.md`](file:///d:/Kris%20AI/docs/ARCHITECTURE.md): Simple analogies and deep technical specifications for every component.
- [`docs/LEARNING_GUIDE.md`](file:///d:/Kris%20AI/docs/LEARNING_GUIDE.md): Code trace for `/prepare`, `/plan` and `hello`, file-by-file directory guide, and library breakdowns.
- [`docs/SECURITY.md`](file:///d:/Kris%20AI/docs/SECURITY.md): Autonomy levels, human approval security boundary, Git isolation boundaries, and defensive safeguards.
- [`docs/PHASE_1_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_1_REPORT.md): Full Phase 1 audit and milestone completion report.
- [`docs/PHASE_2_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_2_REPORT.md): Phase 2 implementation, real provider integration, argument validation, and security audit report.
- [`docs/PHASE_3_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_3_REPORT.md): Phase 3 report covering persistent memory, router, local AI, planning, workspace security, verification, and deep interview notes.
- [`docs/FOUNDATION_HARDENING_REPORT.md`](file:///d:/Kris%20AI/docs/FOUNDATION_HARDENING_REPORT.md): Foundation Hardening milestone report covering runtime persistent memory wiring, disposable task workspaces, containment proofs, and interview notes.
- [`docs/PHASE_4_STEP_1_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_4_STEP_1_REPORT.md): Phase 4 Step 1 milestone report covering controlled autonomy, task intake, plan validation, approval manager, and human security boundary.
- [`docs/PHASE_4_STEP_2_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_4_STEP_2_REPORT.md): Phase 4 Step 2 milestone report covering Git isolation, safe branch generation, worktree sandboxing, and non-execution invariant.
