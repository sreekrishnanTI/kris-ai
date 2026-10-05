# KRIS AI — Foundation Hardening Phase: Engineering & Security Audit Report

**Project**: KRIS AI — Personal AI Assistant  
**Phase**: Foundation Hardening (Pre-Phase 4 Bridge)  
**Author**: Sreekrishnan / DeepMind Antigravity Engineering  
**Date**: October 2026  
**Status**: APPROVED & COMPLETE  

---

## 1. Executive Summary

The **Foundation Hardening Phase** addressed critical architectural gaps identified during the engineering review of Phase 3, hardening the system to ensure safety, reliability, and auditability prior to entering Phase 4 (Controlled Autonomous Developer).

Specifically, this phase delivered:
1. **Persistent Memory Runtime Wiring**: Connected `SQLitePersistentMemory` directly into the application bootstrap (`app/main.py`), enabled dynamic context construction (`build_context`) combining active user preferences and historical records with short-term dialogue, and proved multi-session persistence across full process restarts.
2. **Disposable Task Workspaces**: Introduced ephemeral, isolated working sandboxes (`DisposableWorkspace` and `DisposableWorkspaceManager`) rooted under `.kris/workspaces/<workspace_id>` with strict lifecycle states (`CREATE` ──► `USE` ──► `VERIFY` ──► `KEEP` / `DISCARD`), absolute path-jail containment, and containment-guarded deletion logic.
3. **Task & Verification Integration**: Bound planning `Task` models to workspace IDs and integrated `VerificationEngine` (AST syntax parsing and file integrity checks) to verify isolated code without arbitrary code execution.
4. **Zero-Privilege Security Boundary**: Maintained zero OS command execution (zero `subprocess`, zero `os.system`, zero `eval()`, zero `exec()`), enforced deny-by-default autonomy policies, and prevented directory escape or parent root corruption.
5. **Complete Test Coverage**: Expanded the automated test suite from 226 tests to **252 tests** with 100% passing (251 passed, 1 skipped, 0 failed).

---

## 2. Problems Found & Addressed

| Problem ID | Architectural Issue | Resolution |
| :--- | :--- | :--- |
| **GAP-01** | Phase 3 built `SQLitePersistentMemory`, but CLI startup (`app/main.py`) only wired `ShortTermMemory`. Process restart erased all user context. | Updated `app/main.py` bootstrap to initialize `SQLitePersistentMemory`, wire it into `Agent`, register memory tools, and inject durable context via `build_context()`. |
| **GAP-02** | File writing tools modified files directly within the authorized workspace, creating risks of untested or corrupted modifications in source code. | Built `DisposableWorkspace` under `.kris/workspaces/` so tasks operate inside isolated ephemeral sandboxes before verification. |
| **GAP-03** | No formal lifecycle existed for task workspaces, risking orphaned temporary files or premature deletion. | Implemented `WorkspaceLifecycleState` (`CREATED`, `ACTIVE`, `VERIFIED`, `KEPT`, `DISCARDED`) with explicit state transitions and preservation rules. |
| **GAP-04** | Potential vulnerability where bulk cleanup could delete the project root if misconfigured or traversed. | Added strict containment verification in `DisposableWorkspaceManager._safe_delete_workspace()` prohibiting deletion of `parent_root` or the workspaces container. |
| **GAP-05** | Runtime databases were at risk of being committed to Git repository. | Updated `.gitignore` to explicitly ignore `data/`, `*.db`, `*.sqlite`, `*.sqlite3`, and `.kris/`. Verified with `git check-ignore`. |
| **GAP-06** | Persistent memory keyword search only matched `content`, missing records matching user preference keys (e.g. `key='theme'`). | Updated SQL query in `app/memory/persistent.py` to match `(content LIKE ? OR key LIKE ?)`. |

---

## 3. Files Created

1. [`app/memory/tools.py`](file:///d:/Kris%20AI/app/memory/tools.py): First-class memory tools (`SetUserPreferenceTool` [Level 1] and `RecallMemoryTool` [Level 0]).
2. [`app/workspace/disposable.py`](file:///d:/Kris%20AI/app/workspace/disposable.py): Disposable workspace engine (`DisposableWorkspace`, `DisposableWorkspaceManager`, `WorkspaceLifecycleState`).
3. [`tests/test_disposable_workspace.py`](file:///d:/Kris%20AI/tests/test_disposable_workspace.py): 15 comprehensive tests covering disposable workspace creation, lifecycle transitions, path jail security, cross-workspace isolation, cleanup containment, and verification.
4. [`tests/test_runtime_wiring.py`](file:///d:/Kris%20AI/tests/test_runtime_wiring.py): 4 end-to-end integration tests proving persistent memory startup wiring, multi-session persistence across process restarts, and tool-driven memory operations.
5. [`tests/test_foundation_hardening_security.py`](file:///d:/Kris%20AI/tests/test_foundation_hardening_security.py): 7 security audit tests verifying Level 4 permanent blocks, scope enforcement, cleanup containment, path jail strictness, and secret scrubbing.
6. [`docs/FOUNDATION_HARDENING_REPORT.md`](file:///d:/Kris%20AI/docs/FOUNDATION_HARDENING_REPORT.md): This comprehensive architectural and security report.

---

## 4. Files Modified

1. [`.gitignore`](file:///d:/Kris%20AI/.gitignore): Added `data/`, `*.db`, `*.sqlite`, `*.sqlite3`, and `.kris/` to prevent committing runtime databases and task sandboxes.
2. [`app/core/config.py`](file:///d:/Kris%20AI/app/core/config.py): Added `memory_backend: str = "sqlite"` and `memory_db_path: Optional[str] = None` with validation in `Settings` and `load_settings()`.
3. [`.env.example`](file:///d:/Kris%20AI/.env.example): Added configuration examples for `MEMORY_BACKEND` and `MEMORY_DB_PATH`.
4. [`app/memory/__init__.py`](file:///d:/Kris%20AI/app/memory/__init__.py): Exported `SetUserPreferenceTool` and `RecallMemoryTool`.
5. [`app/workspace/__init__.py`](file:///d:/Kris%20AI/app/workspace/__init__.py): Exported `DisposableWorkspace`, `DisposableWorkspaceManager`, and `WorkspaceLifecycleState`.
6. [`app/planning/models.py`](file:///d:/Kris%20AI/app/planning/models.py): Added optional `workspace_id: Optional[str] = None` to the `Task` dataclass and `to_dict()`.
7. [`app/planning/engine.py`](file:///d:/Kris%20AI/app/planning/engine.py): Allowed `workspace_id` propagation when deserializing task dictionaries in `PlanEngine`.
8. [`app/tools/registry.py`](file:///d:/Kris%20AI/app/tools/registry.py): Updated `create_default_registry()` factory to register memory tools when `persistent_memory` is supplied, and workspace tools when `workspace` is supplied.
9. [`app/core/agent.py`](file:///d:/Kris%20AI/app/core/agent.py): Implemented `build_context()` for dynamic persistent memory retrieval, heuristic user preference detection, conversation turn persistence, and `close()` method.
10. [`app/providers/mock_provider.py`](file:///d:/Kris%20AI/app/providers/mock_provider.py): Added deterministic awareness of user preferences in system context when answering identity queries.
11. [`app/main.py`](file:///d:/Kris%20AI/app/main.py): Wired `SQLitePersistentMemory`, `PermissionScope`, and safe database shutdown into `create_agent()` and `main()`.
12. [`app/memory/persistent.py`](file:///d:/Kris%20AI/app/memory/persistent.py): Improved `find_records()` to match queries against both `content` and `key`.
13. [`README.md`](file:///d:/Kris%20AI/README.md): Updated architecture ASCII diagram, capabilities, test counts, and documentation references.
14. [`docs/ARCHITECTURE.md`](file:///d:/Kris%20AI/docs/ARCHITECTURE.md): Added deep technical specifications for Persistent Memory and Disposable Workspace subsystems.
15. [`docs/SECURITY.md`](file:///d:/Kris%20AI/docs/SECURITY.md): Documented disposable workspace path containment, cleanup safety, and secret scrubbing.
16. [`docs/LEARNING_GUIDE.md`](file:///d:/Kris%20AI/docs/LEARNING_GUIDE.md): Added step-by-step traces for restart persistence and workspace lifecycles.

---

## 5. Persistent Memory Architecture & Runtime Flow

```text
               USER INPUT
                   │
                   ▼
              Agent.process()
                   │
                   ├── 1. Heuristic & Tool Preference Extraction
                   │      └── BasePersistentMemory.set_preference("preferred_name", value)
                   │
                   ├── 2. ShortTermMemory.add_message(user_msg)
                   │
                   ├── 3. Context Construction: Agent.build_context()
                   │      ├── Query BasePersistentMemory:
                   │      │   find_records(category="user_preference")
                   │      │   find_records(query=user_tokens)
                   │      ├── Assemble SYSTEM Context Message
                   │      └── Concatenate ShortTermMemory Dialogue History
                   │
                   ├── 4. AIProvider.generate_response(context)
                   │
                   ├── 5. ShortTermMemory.add_message(assistant_msg)
                   │
                   └── 6. BasePersistentMemory.store_record("conversation", turn_text)
```

### Abstraction Integrity
The `Agent` depends strictly on the `BasePersistentMemory` interface rather than `sqlite3`. Database access is encapsulated inside `SQLitePersistentMemory`. If the backend is transitioned to PostgreSQL or a vector index in future phases, the `Agent` orchestrator requires zero modifications.

---

## 6. Disposable Workspace Architecture & Lifecycle

```text
       Task Execution Request
                 │
                 ▼
    DisposableWorkspaceManager.create_workspace(task_id)
                 │
                 ▼
       [State: CREATED]
       Root: <project_root>/.kris/workspaces/ws_task_<clean_id>_<uuid>/
                 │
                 ▼
         Tool Operations (Read, Write, List)
                 │
                 ▼
       [State: ACTIVE] (File operations jailed to root)
                 │
                 ▼
       VerificationEngine Inspection (AST Syntax / File Integrity)
                 │
                 ├── FAIL ──► Discard or Re-plan
                 │
                 └── PASS
                      │
                      ▼
            [State: VERIFIED]
                      │
           ┌──────────┴──────────┐
           ▼                     ▼
    keep_workspace()     discard_workspace()
    [State: KEPT]        [State: DISCARDED]
    (Preserved for       (Safely deleted via
     code review)         shutil.rmtree within jail)
```

### Path Jail Security Guarantees
1. **Canonical Containment**: Every relative path is resolved to its real canonical path using `Path.resolve()`.
2. **Containment Verification**: All operations verify `resolved_path.is_relative_to(workspace.root_path)`.
3. **Attack Neutralization**:
   - `../outside.txt`: Rejected with `WorkspaceSecurityError`.
   - `../../secret.txt`: Rejected with `WorkspaceSecurityError`.
   - `C:\Windows\System32\...`: Rejected with `WorkspaceSecurityError`.
   - `/etc/passwd`: Rejected with `WorkspaceSecurityError`.
   - `file.txt\0.exe` (null bytes): Rejected with `WorkspaceSecurityError`.
   - Symlinks resolving outside the root: Rejected with `WorkspaceSecurityError`.

---

## 7. Security Audit & Regression Verification

### Prohibited Code Inspection
A static search was performed across all application code in `app/` for dangerous execution patterns:

| Pattern | Search Query | Result | Finding |
| :--- | :--- | :---: | :--- |
| Subprocess Execution | `subprocess` | **PASS** | Only present in docstrings; zero active subprocess calls. |
| OS Command Shell | `os.system` | **PASS** | Zero occurrences in `app/`. |
| Dynamic Code Eval | `eval(` | **PASS** | Zero occurrences in `app/`. |
| Dynamic Code Exec | `exec(` | **PASS** | Zero occurrences in `app/`. |
| Shell Execution | `shell=True` | **PASS** | Zero occurrences in `app/`. |
| Process Spawning | `Popen(` | **PASS** | Zero occurrences in `app/`. |
| Command Execution | `check_output(` | **PASS** | Zero occurrences in `app/`. |

### Security Policy Enforcement Audit

| Check | Expected Behavior | Audit Status |
| :--- | :--- | :---: |
| **Level 4 Prohibited** | `LEVEL_4` tools can never execute, even with elevated scope. | **PASS** |
| **Scope Whitelist** | Tools not explicitly listed in active `PermissionScope` are blocked. | **PASS** |
| **Deny-by-Default** | Unregistered tool requests are immediately rejected. | **PASS** |
| **Cleanup Containment** | Cleanup cannot delete paths outside `.kris/workspaces/`. | **PASS** |
| **Parent Root Protection**| Project root and workspace base container are impossible to delete. | **PASS** |
| **Secret Scrubbing** | API keys and Bearer tokens are redacted prior to SQLite storage. | **PASS** |
| **Git Exclusion** | Runtime databases and task workspaces are untracked by Git. | **PASS** |

---

## 8. Test Suite Results

The complete automated test suite was executed against the hardened codebase:

```text
Ran:     252 tests
Passed:  251 tests
Skipped: 1 test (real Gemini live API test requiring network key)
Failed:  0 tests
Errors:  0 tests
Time:    0.473s
```

All 226 original tests from Phase 3 continue to pass without regression. The 26 newly added tests validate:
- 15 tests: `tests/test_disposable_workspace.py`
- 4 tests: `tests/test_runtime_wiring.py`
- 7 tests: `tests/test_foundation_hardening_security.py`

---

## 9. Manual Verification Walkthrough

The following manual verification tests were executed directly in terminal environments:

### Test A: Persistent Memory Process Restart
- **Action**: Ran Python process executing `create_agent()`, stored preference `"My preferred name is KRISGON."`, cleanly closed agent. Started a completely new Python process executing `create_agent()`, queried `"What is my preferred name?"`.
- **Result**: **PASS**. Output:
  ```text
  Session 1 response: [MOCK] Your preferred name is KRISGON.
  Session 2 response: [MOCK] Your preferred name is KRISGON.
  ```

### Test B: Disposable Workspace Creation & Path Jail
- **Action**: Instantiated `DisposableWorkspaceManager`, created task workspace `ws_task_manual_test_312d96ac`, wrote and read `notes.txt`. Attempted reading `../outside.txt`.
- **Result**: **PASS**. Path traversal was caught and blocked:
  ```text
  Access Denied: Path '../outside.txt' resolves outside the authorized workspace.
  ```

### Test C: Workspace Cleanup Safety
- **Action**: Cleaned up the manual test workspace via `cleanup_workspace()`. Verified directory removal and parent root safety.
- **Result**: **PASS**. Workspace directory deleted (`root_path.exists() == False`), project root remained untouched (`project_root.exists() == True`).

### Test D: Interactive CLI Session
- **Action**: Launched `python -m app.main` with user input stream `@('hello', 'what time is it?', 'exit')`.
- **Result**: **PASS**. Clean startup banner, handled responses, exited cleanly on `exit` with `Goodbye.`, closed SQLite connection.

---

## 10. Learning & Interview Notes (10 Deep-Dive Q&A)

### Q1: Persistent Memory vs Short-Term Memory
- **What is it?**: Short-term memory is an in-process bounded buffer (`collections.deque(maxlen=20)`). Persistent memory is durable on-disk storage (`SQLitePersistentMemory`).
- **Why do we need both?**: Short-term memory keeps immediate dialogue turns fast and fits within the LLM's finite context window. Persistent memory retains durable knowledge (user preferences, task history) across process restarts without consuming tokens on irrelevant past dialogue.
- **Which file contains it?**: `app/memory/short_term.py` and `app/memory/persistent.py`.
- **Interviewer Question**: *"Why not just store the entire conversation history in SQLite and send everything to the model every turn?"*
  - **Answer**: Sending infinite conversation history leads to three critical failures: (1) token context exhaustion, (2) quadratic latency and inference cost increases, and (3) "lost-in-the-middle" attention degradation. A production AI architecture splits memory into a bounded sliding window for dialogue and a structured database for queryable, durable facts.

### Q2: SQLite vs PostgreSQL for Local AI
- **What is it?**: SQLite is a serverless, zero-configuration, single-file embedded database engine. PostgreSQL is a client-server relational database.
- **Why do we use SQLite here?**: KRIS AI is a personal assistant running locally on the user's machine (Windows/Linux/macOS). SQLite requires zero external services, zero port management, zero background daemons, and zero database setup scripts.
- **Interviewer Question**: *"When would SQLite become insufficient, and how does your architecture handle migrating away from it?"*
  - **Answer**: SQLite becomes a bottleneck under high concurrency write contention (database-level locking) or multi-node clustering. Because KRIS AI mediates all memory through the `BasePersistentMemory` abstract base class, replacing SQLite with PostgreSQL or a pgvector service requires implementing a single subclass without changing a single line of `Agent` code.

### Q3: Dependency Injection in the Bootstrap Pipeline
- **What is it?**: Providing components with their dependencies from the outside (`app/main.py`) rather than letting classes instantiate their own dependencies internally.
- **Why do we need it?**: Prevents tight coupling, eliminates hidden global state, and enables testability (e.g. injecting `MockProvider` or in-memory databases during tests).
- **Interviewer Question**: *"What happens if `Agent` instantiates `SQLitePersistentMemory` directly inside its `__init__`?"*
  - **Answer**: The class becomes impossible to unit test without side effects on disk, cannot run in environments without disk access, and violates the Single Responsibility Principle. External bootstrap assembly ensures clean separation between configuration, infrastructure, and domain orchestration.

### Q4: Workspace Isolation and the "Disposable Workspace"
- **What is it?**: An ephemeral directory under `.kris/workspaces/<ws_id>` dedicated to a single task's code generation and experimentation.
- **Why not modify the main project directly?**: Directly modifying the source repository risks corrupting functional code, leaving partial edits, or introducing syntax errors. A disposable workspace provides an isolated stage where changes can be generated, AST-verified, and inspected before anything touches the main project.
- **Interviewer Question**: *"How do you guarantee that a rogue model cannot write files into the parent repository from a disposable workspace?"*
  - **Answer**: Every operation is mediated by `WorkspaceManager`, which resolves the canonical target path and verifies `target.is_relative_to(workspace_root)`. If a path attempts to escape via `../` or symlinks, a `WorkspaceSecurityError` is raised before filesystem I/O occurs.

### Q5: Path Traversal Defenses (Double Dots, Absolute Paths, Null Bytes)
- **What is it?**: Directory traversal attacks attempt to access unauthorized files by supplying relative path tokens (`../`) or absolute paths (`C:\...`, `/etc/passwd`).
- **Why string prefix checks fail**: Naive checks like `path.startswith(root)` can be bypassed by `root_dir_suffix` tricks, nested double-dots (`sub/../../file`), or uncanonicalized symlinks.
- **Interviewer Question**: *"How does KRIS AI prevent path traversal on Windows specifically?"*
  - **Answer**: KRIS AI uses `pathlib.Path(root / rel_path).resolve()`, which resolves drive letters, normalizes separators, resolves symlinks, and eliminates relative segments. It then checks `resolved.is_relative_to(canonical_root)`. In addition, explicit checks reject null bytes (`\0`) and raw drive letters.

### Q6: Symlink Attacks
- **What is it?**: A symlink attack creates a symbolic link inside an authorized directory that points to a restricted target outside the directory (e.g. `secret.txt -> C:\Users\user\.ssh\id_rsa`).
- **How KRIS AI defends against it**: `Path.resolve()` traverses and evaluates symlinks to their ultimate target path *before* containment verification. If the target path is outside the authorized root, `is_relative_to()` returns `False` and access is denied.

### Q7: Principle of Least Privilege & Autonomy Scoping
- **What is it?**: Granting an agent only the exact permissions needed for its current task, session, or project.
- **How it is implemented**: `PermissionScope` defines `max_autonomy_level` and an immutable `allowed_tools` whitelist. Even if a tool is registered in `ToolRegistry`, execution fails if the tool is absent from the scope's whitelist.
- **Interviewer Question**: *"Can the AI prompt inject instructions to widen its own PermissionScope?"*
  - **Answer**: No. `PermissionScope` is a frozen dataclass managed exclusively by the host application bootstrap. The LLM's output is parsed strictly as a `ToolCallRequest(name, arguments)`. The model has no access to the `scope` object in Python memory.

### Q8: Task Workspace Lifecycle (CREATE ──► USE ──► VERIFY ──► KEEP / DISCARD)
- **What is it?**: A deterministic state machine governing task directories from instantiation to cleanup.
- **Why do we need states?**: Without explicit states, there is no way to know whether a directory contains untested code, passed verification, or is safe to delete. `KEEP` preserves artifacts for human review; `DISCARD` removes ephemeral scratch directories.

### Q9: Verification Without Arbitrary Code Execution
- **What is it?**: Validating code correctness using static analysis rather than running the code.
- **How KRIS AI verifies Python code**: The `VerificationEngine` uses Python's built-in `ast.parse(code)`. This parses the code into an Abstract Syntax Tree to detect syntax errors, unclosed brackets, and malformed constructs.
- **Interviewer Question**: *"Why not just run `python file.py` or `pytest` to verify the code?"*
  - **Answer**: Running untrusted code generated by an AI model allows arbitrary code execution (ACE). In this foundation phase, before containerization or sandboxed VMs are introduced in Phase 4, running code poses a critical security risk. Static AST parsing provides syntax verification with zero execution risk.

### Q10: How Phase 4 Will Build on This Hardened Foundation
- **What is Phase 4?**: The Controlled Autonomous Developer phase.
- **How it builds on this phase**:
  - The **Disposable Workspace** will become the working sandbox where Phase 4 agents clone Git branches and draft code changes.
  - The **Verification Engine** will inspect generated code across multiple passes (Syntax ──► Formatting ──► Type Checks).
  - The **Persistent Memory** layer will track project milestones, task plans, and user preferences across days of development.
  - The **Permission Scope** will enforce human confirmation (Level 2) before any verified changes from a disposable workspace are committed back to the main repository.

---

## 11. Known Limitations

1. **No Semantic Vector Search**: Memory recall currently uses exact category filtering and SQL `LIKE` substring queries. Semantic embeddings will be introduced in future phases.
2. **No Interactive User Approval Prompt**: Level 2 tools are currently denied by default in CLI mode until an interactive confirmation dialog workflow is built in Phase 4.
3. **No Direct OS Execution**: By design, no shell execution or subprocess runners exist in KRIS AI.

---

## 12. Recommended Next Step: Phase 4 — Controlled Autonomous Developer

With the foundation hardened, tested, and verified, the project is ready to proceed to:

### **PHASE 4: CONTROLLED AUTONOMOUS DEVELOPER**
```text
Task Specification
       │
       ▼
Planning Engine (DAG Task Decomposition)
       │
       ▼
User Approval Gate (Autonomy Level 2)
       │
       ▼
Git Branch Isolation
       │
       ▼
Disposable Task Workspace (.kris/workspaces/<task_id>/)
       │
       ▼
Controlled Tool Execution (Read, Write, List within Jail)
       │
       ▼
Verification Engine (AST Syntax, Integrity, Linters)
       │
       ├── FAIL ──► Bounded Self-Correction Loop (Max 3 Rounds)
       │
       └── PASS
            │
            ▼
User Review / Diff Presentation
            │
            ▼
Merge / Commit to Repository
            │
            ▼
Workspace Disposal (discard_workspace())
```
