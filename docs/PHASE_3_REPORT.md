# KRIS AI — Phase 3 Implementation & Comprehensive Architecture Report

**Project**: KRIS AI (Personal Artificial Intelligence Assistant)  
**Milestone**: Phase 3 — Persistent Memory, Multi-Provider Architecture, Planning, Workspace, Verification & Controlled Autonomy  
**Author**: Sreekrishnan  
**Status**: COMPLETE  
**Baseline Test Count**: 163 tests (Phase 2)  
**New Test Count**: 226 tests (Phase 3) — 225 Passed, 0 Failed, 1 Skipped  
**Target Environment**: Python 3.11 Standard Library + Minimal Dependencies  

---

## 1. Executive Implementation Summary

Phase 3 elevates KRIS AI from a reactive conversation agent into a structured, extensible AI system equipped with:
1. **Persistent Memory Subsystem**: SQLite-backed storage ([`SQLitePersistentMemory`](file:///d:/Kris%20AI/app/memory/persistent.py)) partitioned into conversations, user preferences, tasks, and system logs with bounded limits and secret scrubbing.
2. **Multi-Provider Router**: Central factory ([`ProviderRouter`](file:///d:/Kris%20AI/app/providers/router.py)) supporting dynamic switching between offline test doubles (`MockProvider`), local GPU/CPU models (`OllamaProvider`), and cloud APIs (`GeminiProvider`).
3. **Local AI / GPU Readiness**: Native Ollama local provider integration via standard library HTTP, paired with safe hardware telemetry ([`get_system_specs`](file:///d:/Kris%20AI/app/core/hardware.py)) and model quantization sizing guidelines.
4. **Task Planning Engine**: Cycle-safe planning engine ([`PlanEngine`](file:///d:/Kris%20AI/app/planning/engine.py)) implementing Directed Acyclic Graph (DAG) cycle detection, dependency resolution, and state machine lifecycle tracking (Pending, Running, Completed, Failed, Blocked, Cancelled).
5. **Authorized Workspace & Path Containment**: Strict path-jailed filesystem manager ([`WorkspaceManager`](file:///d:/Kris%20AI/app/workspace/manager.py)) protecting against directory traversal (`../`), null-byte injection, symlink escapes, and unauthorized modifications.
6. **Self-Verification Engine**: Non-executing verification framework ([`VerificationEngine`](file:///d:/Kris%20AI/app/verification/verifiers.py)) featuring AST syntax parsing ([`PythonSyntaxVerifier`](file:///d:/Kris%20AI/app/verification/verifiers.py)), JSON validation, file integrity verification, and consecutive failure loop guards.
7. **Scoped Autonomy Policy**: Fine-grained permission model ([`PermissionScope`](file:///d:/Kris%20AI/app/security/permissions.py) & [`SecurityPolicy`](file:///d:/Kris%20AI/app/security/permissions.py)) bounding tool execution by project, tool whitelist, and autonomy ceiling.

---

## 2. Files Created

| File | Purpose / Responsibility |
|---|---|
| [`app/memory/base.py`](file:///d:/Kris%20AI/app/memory/base.py) | Abstract base class `BasePersistentMemory`, `MemoryRecord` dataclass, `MemoryCategory` enum, and regex-based `scrub_secrets` token sanitizer. |
| [`app/memory/persistent.py`](file:///d:/Kris%20AI/app/memory/persistent.py) | Standard-library SQLite implementation `SQLitePersistentMemory` with parameterized queries, automatic schema/index initialization, bounded retrieval, and secret exclusion. |
| [`app/providers/ollama_provider.py`](file:///d:/Kris%20AI/app/providers/ollama_provider.py) | Local AI provider for Ollama (`/api/chat`) using standard library `urllib.request`. Zero external cloud egress, zero API keys required. |
| [`app/providers/router.py`](file:///d:/Kris%20AI/app/providers/router.py) | `ProviderRouter` factory supporting dynamic provider selection between `mock`, `gemini`, and `ollama` with optional safe fallback. |
| [`app/core/hardware.py`](file:///d:/Kris%20AI/app/core/hardware.py) | Safe system hardware inspection (`get_system_specs`) and VRAM/RAM model sizing recommendations (`get_model_recommendations`). |
| [`app/planning/models.py`](file:///d:/Kris%20AI/app/planning/models.py) | Domain models: `TaskStatus`, `Task`, and `Plan` with dependency resolution logic (`get_next_runnable_task`). |
| [`app/planning/engine.py`](file:///d:/Kris%20AI/app/planning/engine.py) | `PlanEngine` validator enforcing unique task IDs, dependency references, and DFS-based Directed Acyclic Graph (DAG) cycle detection. |
| [`app/planning/__init__.py`](file:///d:/Kris%20AI/app/planning/__init__.py) | Planning subsystem exports. |
| [`app/workspace/manager.py`](file:///d:/Kris%20AI/app/workspace/manager.py) | `WorkspaceManager` path containment manager blocking path traversal (`../`), absolute escapes, symlink escapes, and unauthorized writes. |
| [`app/workspace/tools.py`](file:///d:/Kris%20AI/app/workspace/tools.py) | Controlled tools: `ReadWorkspaceFileTool` (Level 0), `ListWorkspaceDirTool` (Level 0), `WriteWorkspaceFileTool` (Level 2). |
| [`app/workspace/__init__.py`](file:///d:/Kris%20AI/app/workspace/__init__.py) | Workspace subsystem exports. |
| [`app/verification/base.py`](file:///d:/Kris%20AI/app/verification/base.py) | Verification contract: `VerificationStatus`, `VerificationResult`, and `BaseVerifier`. |
| [`app/verification/verifiers.py`](file:///d:/Kris%20AI/app/verification/verifiers.py) | Safe standard-library verifiers (`PythonSyntaxVerifier`, `JsonFormatVerifier`, `FileIntegrityVerifier`) and `VerificationEngine` with loop limits. |
| [`app/verification/__init__.py`](file:///d:/Kris%20AI/app/verification/__init__.py) | Verification subsystem exports. |
| [`app/security/permissions.py`](file:///d:/Kris%20AI/app/security/permissions.py) | `PermissionScope` and `SecurityPolicy` defining scoped boundaries for projects, whitelisted tools, and autonomy levels. |
| [`app/security/__init__.py`](file:///d:/Kris%20AI/app/security/__init__.py) | Security package exports. |
| [`tests/test_persistent_memory.py`](file:///d:/Kris%20AI/tests/test_persistent_memory.py) | Unit and security tests for persistent memory (11 tests). |
| [`tests/test_router.py`](file:///d:/Kris%20AI/tests/test_router.py) | Unit tests for provider routing and hardware inspection (9 tests). |
| [`tests/test_ollama.py`](file:///d:/Kris%20AI/tests/test_ollama.py) | Offline unit and error-handling tests for OllamaProvider (7 tests). |
| [`tests/test_planning.py`](file:///d:/Kris%20AI/tests/test_planning.py) | Unit and safety tests for planning engine, DAG cycles, and dependencies (10 tests). |
| [`tests/test_workspace.py`](file:///d:/Kris%20AI/tests/test_workspace.py) | Path containment, path traversal attacks, and workspace tools tests (11 tests). |
| [`tests/test_verification.py`](file:///d:/Kris%20AI/tests/test_verification.py) | AST syntax parsing, JSON checks, file integrity, and retry loop limits (10 tests). |
| [`tests/test_phase3_security.py`](file:///d:/Kris%20AI/tests/test_phase3_security.py) | Scoped permissions, autonomy boundary enforcement, and zero-shell tests (5 tests). |
| [`docs/PHASE_3_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_3_REPORT.md) | This report. |

---

### 3. Files Modified

| File | Changes Made |
|---|---|
| [`app/core/agent.py`](file:///d:/Kris%20AI/app/core/agent.py) | Added optional `persistent_memory` and `scope` parameters to `Agent.__init__`; passes `scope` to `tool_registry.execute()`; persists conversation turns to `persistent_memory`. |
| [`app/tools/registry.py`](file:///d:/Kris%20AI/app/tools/registry.py) | Extended `ToolRegistry.execute()` to accept `scope: Optional[PermissionScope] = None` and evaluate policies via `SecurityPolicy`. Preserved 100% backward compatibility with `max_allowed_level`. |
| [`app/providers/__init__.py`](file:///d:/Kris%20AI/app/providers/__init__.py) | Exported `OllamaProvider`, `ProviderRouter`, and `get_provider`. |
| [`app/memory/__init__.py`](file:///d:/Kris%20AI/app/memory/__init__.py) | Exported `BasePersistentMemory`, `SQLitePersistentMemory`, `MemoryRecord`, `MemoryCategory`, and `scrub_secrets`. |
| [`app/main.py`](file:///d:/Kris%20AI/app/main.py) | Updated `create_agent()` bootstrap to use `ProviderRouter.create_provider()`. |
| [`README.md`](file:///d:/Kris%20AI/README.md) | Updated architecture diagram, capabilities, limitations, and documentation index. |

---

## 4. Final Phase 3 Architecture Flow

```text
                                USER
                                 │
                                 ▼
                     Interactive CLI Interface
                                 │
                                 ▼
                         Agent Orchestrator
                                 │
           ┌─────────────────────┼─────────────────────┐
           ▼                     ▼                     ▼
   ShortTermMemory     BasePersistentMemory     PermissionScope
   (FIFO In-Process)   (SQLite Local Storage)   (Scoped Policy)
           │
           ▼
    AI Provider Router
           │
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
        PASS: Continue  ───┴───  FAIL: Re-plan (Capped at 3)
```

---

## 5. Subsystem Deep Dives

### 5.1 Persistent Memory Design (`app/memory/`)
- **Technology**: Python 3 standard library `sqlite3`. Zero external database drivers.
- **Categorical Partitioning**:
  - `conversation`: Multi-turn dialogues indexed by session.
  - `user_preference`: Keyed key-value store (e.g. `editor: neovim`, `theme: dark`) with atomic upsert.
  - `task`: Historical and active task state records.
  - `system`: Operational audit telemetry and error records.
- **Secret Scrubbing**: Automatic pre-storage regex inspection (`AIzaSy...`, `sk-...`, `Bearer ...`) redacting credentials to `[REDACTED_SECRET]` before disk writes.
- **DoS Boundary**: Maximum content payload clamped to 50,000 characters; retrieval limits clamped to 200 records.

### 5.2 Provider Routing & Local AI / GPU Strategy (`app/providers/` & `app/core/hardware.py`)
- **The Router Pattern**: `ProviderRouter` decouples the agent orchestrator from specific providers. Switching from `mock` to `ollama` or `gemini` requires only changing `AI_PROVIDER` in `.env`.
- **Local Ollama Integration**: Connects via HTTP REST (`http://localhost:11434/api/chat`). Supports private inference on user hardware with zero telemetry egress and zero cloud costs.
- **Hardware Telemetry & Model Recommendations**:
  - Queries CPU cores, architecture, OS platform, and RAM.
  - Provides formal quantization sizing guidelines (Q4_K_M):
    - 3B Models (Llama 3.2 3B): Minimum 4 GB VRAM / 8 GB RAM.
    - 7B/8B Models (Llama 3.1 8B, Qwen 2.5 7B, Mistral 7B): Minimum 8 GB VRAM / 16 GB RAM.
    - 14B Models (Qwen 2.5 14B): Minimum 12 GB VRAM / 24 GB RAM.
    - 32B–70B Models: Minimum 24+ GB VRAM / 48+ GB RAM.

### 5.3 Planning Engine (`app/planning/`)
- **Model Representation**: `Plan` consists of a goal and discrete `Task` objects.
- **DAG Cycle Detection**: Validates dependency graphs using Depth-First Search (DFS) three-color traversal. Any circular dependencies (e.g. A -> B -> C -> A) are rejected immediately upon plan creation.
- **State Machine**: Tasks transition through `PENDING` -> `RUNNING` -> `COMPLETED`. If a parent task transitions to `FAILED` or `CANCELLED`, dependent children are automatically marked `BLOCKED`.
- **Segregation of Duties**: The Planning Engine only validates and tracks plans; it possesses **zero execution authority**.

### 5.4 Workspace Security & Path Jail (`app/workspace/`)
- **Canonical Containment**: Resolves candidate paths against `self.root_path.resolve()`. Checks that `candidate == root_path` or `root_path in candidate.parents`.
- **Attack Defenses**: Blocks traversal attacks (`../../`), raw absolute escapes (`C:\Windows` or `/etc/passwd`), null bytes (`\0`), and symlink breakouts.
- **Permission Matrix**: Read operations (`ReadWorkspaceFileTool`, `ListWorkspaceDirTool`) are Level 0; write operations (`WriteWorkspaceFileTool`) require explicit confirmation (Level 2) and `allow_write=True`.

### 5.5 Verification Engine (`app/verification/`)
- **AST Parsing without Execution**: `PythonSyntaxVerifier` parses source code into an Abstract Syntax Tree via `ast.parse`. It verifies syntax validity without executing a single line of code.
- **Format Verification**: `JsonFormatVerifier` verifies JSON structure; `FileIntegrityVerifier` verifies file existence and UTF-8 encoding.
- **Infinite Loop Defense**: `VerificationEngine` tracks consecutive failures per target. If failures exceed 3, the engine halts with a loop-prevention error, stopping infinite diagnose-fix cycles.

### 5.6 Controlled Autonomy & Scoped Permissions (`app/security/`)
- **Scope Model**: `PermissionScope` defines project name, workspace root, `max_autonomy_level`, and an immutable `allowed_tools` whitelist.
- **Policy Enforcement**: `SecurityPolicy.evaluate()` checks that tools are whitelisted and within the scope's autonomy ceiling. Prohibited tools (`LEVEL_4`) are permanently blocked under all circumstances.

---

## 6. Test Suite Verification

### Execution Command
```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Complete Test Results
- **Previous Test Count (Phase 2)**: 163 tests
- **New Test Count (Phase 3)**: 226 tests (+63 new tests)
- **Passed**: 225
- **Failed**: 0
- **Errors**: 0
- **Skipped**: 1 (Live Gemini cloud test, skipped by default when `RUN_LIVE_GEMINI_TESTS != "1"`)
- **Total Duration**: ~0.335 seconds
- **Offline Guarantee**: All 225 tests execute completely offline without internet or API keys.

---

## 7. Security Audit Table

| Threat / Component | Status | Verification & Evidence |
|---|---|---|
| **Path Traversal Escape** | **PASS** | Blocked in `test_dot_dot_path_traversal_blocked` and `test_nested_path_traversal_blocked`. |
| **Absolute Path Breakout** | **PASS** | Blocked in `test_absolute_path_escape_blocked`. |
| **Null-Byte Injection** | **PASS** | Blocked in `test_null_byte_injection_blocked`. |
| **Unauthorized Disk Write** | **PASS** | Blocked in `test_write_blocked_when_allow_write_is_false`. |
| **SQL Injection in Memory** | **PASS** | All queries use parameterized placeholders (`?`). Tested in `test_persistent_memory.py`. |
| **Credential / Secret Persistence** | **PASS** | Automatic regex scrubbing tested in `test_secrets_are_scrubbed_before_storage`. |
| **Memory Denial of Service** | **PASS** | Hard limits on payload size (50 KB) and retrieval (200 records) tested in `test_oversized_payload_rejected`. |
| **Circular Plan Deadlocks** | **PASS** | DFS cycle detection tested in `test_circular_dependency_detected_and_rejected`. |
| **Infinite Verification Loops** | **PASS** | Consecutively failing targets halted at limit=3 in `test_consecutive_failure_limit_prevents_infinite_loop`. |
| **Scope Privilege Escalation** | **PASS** | AI arguments cannot alter scope autonomy in `test_ai_cannot_elevate_scope_autonomy`. |
| **Prohibited Tool Execution** | **PASS** | Level 4 tools permanently blocked in `test_prohibited_level_4_permanently_blocked_in_all_scopes`. |
| **Arbitrary OS / Shell Execution** | **PASS** | Trapped via `os.system` and `subprocess` mock patches across all test suites. |
| **Multi-Tenancy Isolation** | **NOT TESTED** | Single-user architecture; multi-user authorization not implemented in this phase. |
| **Vector / Semantic Search** | **NOT IMPLEMENTED** | Relational SQLite used; vector embeddings deferred to future phases. |
| **GPU VRAM Overcommit Protection**| **KNOWN LIMITATION**| Ollama delegates VRAM swapping to host OS; KRIS AI provides guidelines but does not monitor real-time GPU temps/VRAM. |

---

## 8. Manual Verification Summary

1. **Bootstrap with Router**:
   ```powershell
   .\venv\Scripts\python.exe -c "from app.main import create_agent; agent = create_agent(); print(agent); print('Agent initialized successfully')"
   # Output: <app.core.agent.Agent object ...> Agent initialized successfully
   ```
2. **Persistent Memory Storage via Agent**:
   ```powershell
   .\venv\Scripts\python.exe -c "from app.main import create_agent; from app.memory.persistent import SQLitePersistentMemory; mem = SQLitePersistentMemory(); agent = create_agent(); agent.persistent_memory = mem; res = agent.process('Remember that I like python'); print(res); records = mem.find_records(); print('Persisted records count:', len(records))"
   # Output: AgentResponse(status=SUCCESS, tools=0, content='[MOCK] ...') Persisted records count: 1
   ```
3. **Hardware Readiness Check**:
   ```powershell
   .\venv\Scripts\python.exe -c "from app.core.hardware import get_system_specs, get_model_recommendations; print(get_system_specs()); print(get_model_recommendations(8.0))"
   # Output: {'os_name': 'Windows', ...} {'recommended_tier': 'Standard (7B - 8B)', ...}
   ```
4. **Offline Full Test Run**: 226 tests executed in 0.335s with 100% success.

---

## 9. INTERVIEW / LEARNING NOTES

### Component 1: Persistent Memory (`SQLitePersistentMemory`)
- **What is it?** A local, on-disk storage engine using SQLite to preserve conversations, preferences, tasks, and system logs across terminal sessions.
- **Why do we need it?** Phase 1 memory was purely in-process (`collections.deque`); closing the CLI erased all context. Persistent memory gives KRIS AI continuity without requiring an expensive or complex external database server.
- **Where is it?** [`app/memory/persistent.py`](file:///d:/Kris%20AI/app/memory/persistent.py) and [`app/memory/base.py`](file:///d:/Kris%20AI/app/memory/base.py).
- **Responsible Class**: `SQLitePersistentMemory` implementing `BasePersistentMemory`.
- **Internal Flow**: The caller invokes `store_record(category, content, key, metadata)`. The string is scrubbed against `SECRET_PATTERNS`, payload length is verified, and a parameterized `INSERT` or `UPDATE` is committed to SQLite.
- **Connection to other components**: Injected into `Agent(persistent_memory=...)`. When a conversation turn finishes, the agent persists a snapshot.
- **Why this design?** SQLite is built into Python's standard library (zero pip dependencies), runs serverless, and stores everything in a single portable file.
- **Security Considerations**: SQL injection is blocked using `?` parameterized queries. Secret keys are regex-scrubbed before storage to avoid saving credentials in plaintext.

### Component 2: Provider Router (`ProviderRouter`)
- **What is it?** A factory and router that instantiates the configured AI provider (`mock`, `gemini`, `ollama`).
- **Why do we need it?** Prevents hardcoding KRIS AI to any single model or cloud vendor.
- **Where is it?** [`app/providers/router.py`](file:///d:/Kris%20AI/app/providers/router.py).
- **Responsible Class**: `ProviderRouter`.
- **Internal Flow**: Reads `Settings.ai_provider`, validates the name against `SUPPORTED_PROVIDERS`, and instantiates the matching provider class with dependency-injected credentials and timeouts.
- **Connection to other components**: Used in `app/main.py:create_agent()` to supply the agent with its reasoning engine.
- **Why this design?** The Factory/Strategy pattern allows adding new providers (e.g. Anthropic, OpenAI, Local vLLM) without touching agent orchestration code.
- **Security Considerations**: Validates provider names against an explicit whitelist; supports safe offline fallback to `MockProvider` so network outages or missing API keys cannot cause unexpected crashes.

### Component 3: Local AI & GPU Readiness (`OllamaProvider` & `hardware.py`)
- **What is it?** A local provider communicating with local Ollama instances (`http://localhost:11434`) and a system inspection module providing hardware guidance.
- **Why do we need it?** Long-term privacy, offline autonomy, and zero operational API costs require running open-weight models locally on user GPUs.
- **Where is it?** [`app/providers/ollama_provider.py`](file:///d:/Kris%20AI/app/providers/ollama_provider.py) and [`app/core/hardware.py`](file:///d:/Kris%20AI/app/core/hardware.py).
- **Responsible Class/Functions**: `OllamaProvider`, `get_system_specs()`, `get_model_recommendations()`.
- **Internal Flow**: Translates messages and tools to Ollama's native `/api/chat` JSON format via `urllib.request`. If Ollama is offline, catches `URLError` and returns a clean, actionable message (`Ensure Ollama is running ('ollama serve')`).
- **Why this design?** Standard library HTTP calls mean no heavy C-extensions or external frameworks are needed in KRIS AI itself.
- **Security Considerations**: All requests are confined to `localhost`. Zero data leaves the machine.

### Component 4: Planning Engine (`PlanEngine`)
- **What is it?** A cycle-safe state machine for creating, validating, and sequencing multi-step task plans.
- **Why do we need it?** Complex user requests (e.g. "Create a login feature") cannot be executed in a single conversational turn. They require explicit task decomposition, dependency tracking, and verification.
- **Where is it?** [`app/planning/engine.py`](file:///d:/Kris%20AI/app/planning/engine.py) and [`app/planning/models.py`](file:///d:/Kris%20AI/app/planning/models.py).
- **Responsible Class**: `PlanEngine` and `Plan`.
- **Internal Flow**: `create_plan()` builds tasks, validates references, and runs a Depth-First Search (DFS) three-color algorithm to detect cycles. `get_next_runnable_task()` resolves dependencies dynamically.
- **Connection to other components**: Prepares KRIS AI for autonomous multi-step execution. Crucially, the planner produces data structures; it does NOT execute tools.
- **Why this design?** Segregates planning (reasoning about what to do) from execution (doing it under security controls).
- **Security Considerations**: Circular dependencies cause infinite execution deadlocks. DFS cycle detection guarantees plans are strictly acyclic (DAGs).

### Component 5: Workspace Path Containment (`WorkspaceManager`)
- **What is it?** A path-jailed file manager restricting filesystem access to an authorized root directory.
- **Why do we need it?** Giving an AI assistant coding capabilities without strict containment creates massive risk (e.g. reading `/etc/shadow`, overwriting `C:\Windows\System32`, or leaking SSH keys).
- **Where is it?** [`app/workspace/manager.py`](file:///d:/Kris%20AI/app/workspace/manager.py) and [`app/workspace/tools.py`](file:///d:/Kris%20AI/app/workspace/tools.py).
- **Responsible Class**: `WorkspaceManager`.
- **Internal Flow**: `resolve_safe_path(rel_path)` canonicalizes the path using `.resolve()`. It asserts that `root_path in candidate.parents` or `candidate == root_path`. If not, raises `WorkspaceSecurityError`.
- **Connection to other components**: Wraps `ReadWorkspaceFileTool`, `ListWorkspaceDirTool`, and `WriteWorkspaceFileTool`.
- **Why this design?** The Operating System filesystem is inherently dangerous; containment at the application layer guarantees that regardless of what the LLM generates, it cannot escape the sandbox.
- **Security Considerations**: Blocks traversal attacks (`../`), null-byte truncation attacks, and symlink breakout. Write and delete operations are locked behind separate booleans.

### Component 6: Verification Engine (`VerificationEngine`)
- **What is it?** A suite of non-executing checks that evaluates whether work completed by KRIS AI meets correctness standards.
- **Why do we need it?** LLMs produce hallucinated code with syntax errors or malformed JSON. KRIS AI must verify its work before declaring a task complete.
- **Where is it?** [`app/verification/verifiers.py`](file:///d:/Kris%20AI/app/verification/verifiers.py) and [`app/verification/base.py`](file:///d:/Kris%20AI/app/verification/base.py).
- **Responsible Class**: `VerificationEngine`, `PythonSyntaxVerifier`, `JsonFormatVerifier`.
- **Internal Flow**: Code is passed to `ast.parse()`. If a `SyntaxError` is raised, it is caught and converted into a structured `VerificationResult.fail()` containing the exact line and offset.
- **Why this design?** AST parsing validates syntax without running `python script.py` or executing code, preventing accidental execution of malicious scripts.
- **Security Considerations**: Infinite diagnose-fix loops are prevented by a consecutive failure counter (maximum 3 retries).

### Component 7: Scoped Autonomy Policy (`PermissionScope` & `SecurityPolicy`)
- **What is it?** A fine-grained authorization layer bounding tool execution by project, tool whitelist, and autonomy ceiling.
- **Why do we need it?** A user saying "Work on project X" must not grant the AI permission to access project Y or format storage drives.
- **Where is it?** [`app/security/permissions.py`](file:///d:/Kris%20AI/app/security/permissions.py).
- **Responsible Class**: `PermissionScope` and `SecurityPolicy`.
- **Internal Flow**: Evaluates tool requests against `is_tool_whitelisted()`, `max_autonomy_level`, and `LEVEL_4` prohibition. Returns `(is_allowed, reason)`.
- **Why this design?** Principle of Least Privilege: Every task or session operates with the minimum required authority.

---

### Interview Answers to Likely Questions

1. **Why did you choose SQLite?**  
   *Answer*: SQLite is built into Python's standard library, requires zero installation or external servers, runs entirely in-process with negligible latency, and stores records in a single portable file. It allows us to build robust relational persistence with indexes and transactions without adding third-party dependencies or operational complexity.
2. **Why use an abstraction for memory?**  
   *Answer*: Decoupling the Agent from the database engine adheres to the Dependency Inversion Principle. The Agent only interacts with `BasePersistentMemory`. If we migrate to PostgreSQL for multi-user company deployments or pgvector/Chroma for semantic embeddings in Phase 4, the core agent code requires zero modifications.
3. **Why shouldn't the LLM directly access the filesystem?**  
   *Answer*: LLMs are probabilistic text generators susceptible to prompt injection, hallucination, and adversarial jailbreaks. Direct filesystem access allows an attacker to trick the model into overwriting system binaries, deleting user files, or exfiltrating private SSH keys. Confining the LLM to an application-managed path jail (`WorkspaceManager`) ensures safety regardless of model behavior.
4. **Why separate planning from execution?**  
   *Answer*: Planning is reasoning; execution is action. Combining them causes models to act impulsively before thinking through dependencies or risks. Separating them allows the system to validate the plan (e.g. check for circular dependencies, verify permissions) and request user confirmation before any state-modifying action occurs.
5. **Why use multiple AI providers?**  
   *Answer*: To avoid vendor lock-in, manage operational costs, and support private offline computing. Developers can test offline with `MockProvider`, run free fast prototypes with `GeminiProvider`, and perform private code analysis locally using `OllamaProvider`.
6. **Why is local AI important?**  
   *Answer*: Data privacy, zero subscription costs, resilience against internet/cloud outages, and complete user ownership. A personal assistant handling confidential company code or personal data must not be forced to send every token to a third-party cloud.
7. **What is the difference between an LLM and an AI agent?**  
   *Answer*: An LLM is a stateless next-token predictor. An AI agent is a software system that wraps an LLM with memory, tools, planning, verification, and an iterative perception-reasoning-action loop to achieve goals over multiple turns.
8. **What is tool calling?**  
   *Answer*: A structured protocol where the model emits a structured JSON payload requesting an action (`name` and `arguments`) instead of generating free text. The host application executes the tool and passes the output back as data, keeping execution firmly under host control.
9. **How does KRIS prevent privilege escalation?**  
   *Answer*: Autonomy levels (`LEVEL_0` to `LEVEL_4`) and permission scopes are defined by Python code on the host application, not by the LLM. If the model attempts to pass `{"autonomy_level": 0}` in arguments or execute a higher-level tool, `ToolRegistry` and `SecurityPolicy` reject the call at the boundary.
10. **How would you scale this architecture?**  
    *Answer*: Transition `SQLitePersistentMemory` to PostgreSQL for multi-tenant concurrent writes; convert `ShortTermMemory` to Redis for distributed state; place the Agent behind a FastAPI/gRPC asynchronous event worker; and dispatch tool executions into isolated Docker/gVisor sandboxes.
11. **How would you add PostgreSQL later?**  
    *Answer*: Subclass `BasePersistentMemory` as `PostgresPersistentMemory`, implement the abstract methods (`store_record`, `find_records`, etc.) using `asyncpg` or `psycopg`, and inject it into the Agent without changing any agent logic.
12. **How would you add Ollama?**  
    *Answer*: We implemented `OllamaProvider(AIProvider)` connecting to Ollama's REST API (`/api/chat`). Adding new local models simply requires pulling the model (`ollama pull qwen2.5:7b`) and setting `AI_MODEL="qwen2.5:7b"` in `.env`.
13. **How would you support GPU inference?**  
    *Answer*: Through local runtimes like Ollama, llama.cpp, or vLLM, which bind directly to CUDA, ROCm, or Apple Metal. KRIS AI connects via local REST APIs while `hardware.py` inspects system telemetry to recommend the appropriate model quantization tier.
14. **How would you safely give KRIS coding capabilities?**  
    *Answer*: Confine all operations to an authorized workspace directory using `WorkspaceManager`. Require Level 2 human confirmation for write actions (`WriteWorkspaceFileTool`), and run syntax verification before applying modifications.
15. **How would KRIS verify its own code?**  
    *Answer*: Through `VerificationEngine`. After writing or modifying a file, KRIS passes the code to `PythonSyntaxVerifier` to check AST grammar without executing it, ensuring no broken code is committed.
16. **What does autonomous execution mean in your architecture?**  
    *Answer*: Autonomous execution means KRIS AI can pick the next runnable task from an approved plan, execute the scoped tool, verify the outcome, and proceed to the next step without asking for user intervention on every sub-task, provided the tool falls within the approved autonomy level (e.g. Level 0 or Level 1).
17. **How would you prevent an infinite autonomous loop?**  
    *Answer*: Two defense layers: (1) `Agent.max_tool_rounds` halts the conversational tool loop if turns exceed 5 rounds; (2) `VerificationEngine.max_consecutive_failures` aborts if the model repeatedly fails verification on the same task more than 3 consecutive times.

---

## 10. Known Limitations

1. **Local Model Availability**: `OllamaProvider` requires the Ollama binary to be running on the host machine. If it is offline, KRIS AI detects this gracefully, but cannot automatically launch background daemon services.
2. **Ephemeral Memory Migration**: While `SQLitePersistentMemory` is fully implemented, active CLI sessions still default to `ShortTermMemory` unless `agent.persistent_memory` is wired in configuration.
3. **No Dynamic Execution Sandboxes**: File modifications occur directly in the authorized workspace rather than in disposable Git worktrees or Docker containers.
4. **Keyword-Only Memory Search**: Memory record querying uses SQL `LIKE` substring filtering rather than semantic vector similarity.

---

## 11. Recommendations for Phase 4

1. **Git-Integrated Workspace**: Integrate a sandboxed Git tool to commit, branch, and rollback workspace changes automatically upon verification failure.
2. **Interactive Plan Approval UI**: Add CLI commands (`/plan`, `/tasks`, `/approve`) allowing users to review and approve multi-step plans interactively.
3. **Vector / Semantic Memory**: Introduce SQLite `sqlite-vec` or local embeddings (e.g. `sentence-transformers` or Ollama embeddings) to enable semantic recall of past conversations.
4. **Level 1 Safe Execution**: Introduce low-risk automated tools (e.g. running unit tests inside a dedicated sandbox container).
