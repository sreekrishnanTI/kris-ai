

# KRIS AI — System Architecture (Foundation Hardened)

This document provides a comprehensive architectural specification for **KRIS AI** following the **Foundation Hardening Phase**, bridging Phase 3 and Phase 4.

---

## 1. High-Level Architecture Diagram

```text
                                USER
                                 │
                                 ▼
                     Interactive CLI Presentation
                            (app/main.py)
                                 │
                                 ▼
                         Agent Orchestrator
                        (app/core/agent.py)
                                 │
            ┌────────────────────┼────────────────────┐
            ▼                    ▼                    ▼
     ShortTermMemory    BasePersistentMemory    PermissionScope
   (app/memory/short_term) (app/memory/persistent) (app/security/permissions)
   [In-Process Window]     [SQLite Durable Store]  [Level 0-1 Scoped]
            │                    │                    │
            └──────────┬─────────┘                    │
                       ▼                              │
             Context Construction                     │
          (Preferences + Recent Turns)                │
                       │                              │
                       ▼                              ▼
               AI Provider Router                ToolRegistry
            (app/providers/router.py)       (app/tools/registry.py)
         (Mock / Gemini / Ollama)          [Deny-by-Default Boundary]
                       │                              │
                       ▼                              ▼
             Structured Tool Request ──────────► Tool Execution
                                                      │
                       ┌──────────────────────────────┼──────────────────────────────┐
                       ▼                              ▼                              ▼
              GetCurrentTimeTool             RecallMemoryTool               DisposableWorkspace
              (Level 0 Safe)                 (Level 0 Safe)               (app/workspace/disposable)
                       │                              │                     [Isolated Path Jail]
                       └──────────────────────────────┼──────────────────────────────┘
                                                      ▼
                                              ToolResult (DATA)
                                                      │
                                                      ▼
                                          Self-Verification Engine
                                         (app/verification/verifiers)
                                       (AST Syntax / JSON / Integrity)
                                                      │
                                                      ▼
                                  PASS: Continue  ───┴───  FAIL: Abort
```

---

## 2. Persistent Memory Subsystem

### What It Is
The persistent memory subsystem provides durable local storage that survives application and process restarts. Unlike short-term memory, which exists only within an active process session, persistent memory stores key facts, user preferences, past conversation summaries, and task records in a local database.

### Why It Exists
In conversational AI, short-term memory must be bounded (e.g. 10–20 messages) to avoid token context explosion, high API latency, and excessive memory consumption. However, users expect personal AI assistants to remember essential facts across days and sessions—such as their preferred name, system configurations, and past accomplishments. Persistent memory provides this durability without bloating the immediate dialogue window.

### Where It Lives
- **Database Location**: By default, the SQLite database is located at `data/kris_memory.db` in the project root.
- **Git Isolation**: The `data/` directory and all database patterns (`*.db`, `*.sqlite`, `*.sqlite3`) are explicitly ignored in `.gitignore`, ensuring runtime databases and user data are never accidentally committed to source control.
- **Safe Defaults**: If `KRIS_MEMORY_DB_PATH` is unspecified in `.env`, the system automatically defaults to `data/kris_memory.db`, creating the parent directory if necessary.

### How the Agent Uses It
The `Agent` orchestrator interacts with persistent memory through two primary mechanisms:
1. **Context Construction (`build_context`)**: At the beginning of each turn, the agent queries persistent memory for active user preferences (e.g. `preferred_name`) and query-relevant past records. These are packaged into an immutable `SYSTEM` message:
   ```text
   [PERSISTENT MEMORY CONTEXT]
   USER PREFERENCES:
   - preferred_name: KRISGON
   [END PERSISTENT MEMORY CONTEXT]
   ```
   This system context is prepended to the short-term conversation turns before the provider evaluates the prompt.
2. **Turn Recording**: When a dialogue turn completes, the user request and assistant reply are automatically recorded under the `"conversation"` category in persistent memory.
3. **Automatic Preference Detection**: When a user states `"My preferred name is KRISGON"`, the agent detects the pattern and durably persists it (`preferred_name = KRISGON`).

### How SQLite Is Isolated
The Agent and higher-level tools **never** directly import or call `sqlite3`. Instead, all persistent storage is mediated by the `BasePersistentMemory` abstract base class defined in [`app/memory/base.py`](file:///d:/Kris%20AI/app/memory/base.py). The concrete `SQLitePersistentMemory` implementation in [`app/memory/persistent.py`](file:///d:/Kris%20AI/app/memory/persistent.py) encapsulates all SQL queries, connection pooling, table schemas, and serialization. This architecture allows the storage engine to be replaced with PostgreSQL, Redis, or a vector store in future phases without modifying the `Agent`.

### Security Boundaries
- **Payload Limits**: Record contents are capped at 50,000 characters and keys at 250 characters to prevent DoS attacks.
- **Secret Scrubbing**: Before any record is written to disk, [`scrub_secrets()`](file:///d:/Kris%20AI/app/memory/base.py#L33) scans the text for Google API keys, OpenAI keys, Bearer tokens, and custom secrets, replacing them with `[REDACTED_SECRET]`.
- **Query Bounds**: Retrieval limits are strictly clamped (`MAX_RETRIEVAL_LIMIT = 50`) to prevent memory exhaustion during queries.

---

## 3. Disposable Workspace Subsystem

### What It Is
The disposable workspace subsystem (`DisposableWorkspace` and `DisposableWorkspaceManager` in [`app/workspace/disposable.py`](file:///d:/Kris%20AI/app/workspace/disposable.py)) creates isolated, ephemeral working directories for specific development tasks.

### Why KRIS Needs It
In autonomous or semi-autonomous development, allowing an AI model to directly edit project files in place creates severe risks: syntax corruption, accidental file deletion, or partial broken refactorings. 
A disposable workspace creates a sandbox where changes can be generated, compiled, AST-verified, and inspected *before* anything touches the main project workspace.

### Workspace Lifecycle
Disposable workspaces enforce a strict lifecycle state machine:
```text
CREATE ──► USE ──► VERIFY ──► KEEP / DISCARD
```
- **CREATE**: `DisposableWorkspaceManager.create_workspace(task_id)` generates a safe ID (e.g. `ws_task_<clean_id>_<uuid>`) and creates an empty directory under `.kris/workspaces/`.
- **USE**: The workspace state transitions to `IN_USE` (`ACTIVE`) as files are written and modified within the isolated directory.
- **VERIFY**: The workspace files are evaluated against [`VerificationEngine`](file:///d:/Kris%20AI/app/verification/verifiers.py) (AST syntax, JSON validity, file integrity). Upon passing, the state transitions to `VERIFIED`.
- **KEEP / DISCARD**: If the task succeeds or debugging is requested, the workspace can be marked `KEPT`. When finished or rejected, `discard_workspace()` safely removes the directory and transitions to `DISCARDED`.

### Path Jail Containment
Every disposable workspace wraps a dedicated [`WorkspaceManager`](file:///d:/Kris%20AI/app/workspace/manager.py) instance rooted at the task directory. All path operations enforce:
- **Canonical Path Resolution**: `pathlib.Path.resolve()` is used to resolve real paths, preventing symlink escapes.
- **Relative-To Containment**: Any path that is not strictly `is_relative_to(workspace_root)` raises [`WorkspaceSecurityError`](file:///d:/Kris%20AI/app/workspace/manager.py#L19).
- **Prohibited Patterns**: `..`, `../`, `..\\`, Windows absolute drive paths (`C:\...`), POSIX roots (`/...`), and null bytes (`\0`) are immediately blocked.

### Cleanup Safety & Containment
Because workspace deletion is inherently destructive, `DisposableWorkspaceManager` enforces rigorous safety guards:
- **Jailed Base Directory**: Cleanup operations are strictly constrained to paths inside `.kris/workspaces/`.
- **Protected Roots**: The project root (`parent_root`) and the workspaces container (`.kris/workspaces`) can **never** be deleted by workspace cleanup. Attempting to pass paths outside the container raises `WorkspaceSecurityError`.
- **Preservation of Kept Workspaces**: Workspaces marked `KEPT` are protected from bulk cleanup unless explicitly forced.

### Relationship to Tasks
The planning system's [`Task`](file:///d:/Kris%20AI/app/planning/models.py#L27) model includes an optional `workspace_id: Optional[str] = None` attribute. When a plan executes a task requiring file operations, it binds a disposable workspace to the task ID.

---

## 4. Bootstrap and Dependency Injection

KRIS AI avoids hidden global state through explicit dependency injection in [`app/main.py`](file:///d:/Kris%20AI/app/main.py):

```text
Settings (app/core/config.py)
   ↓
ProviderRouter (app/providers/router.py)
   ↓
PersistentMemory (app/memory/persistent.py)
   ↓
ShortTermMemory (app/memory/short_term.py)
   ↓
SecurityPolicy & PermissionScope (app/security/permissions.py)
   ↓
ToolRegistry (app/tools/registry.py)
   ↓
Agent Orchestrator (app/core/agent.py)
   ↓
ApprovalManager (app/planning/approval.py)
   ↓
CLI Presentation (app/interfaces/cli.py)
```

The `Agent` orchestrator does not secretly instantiate its own database, providers, or security policies. All dependencies are configured at startup and passed down cleanly. When the interactive session terminates, `agent.close()` ensures the persistent memory database connection is safely released.

---

## 5. Controlled Autonomous Developer: Task → Plan → Approval Architecture (Phase 4 Step 1)

Phase 4 Step 1 establishes the first layer of controlled autonomy in KRIS AI. Its primary mission is to build a verified, tamper-proof **human approval gate** before KRIS ever receives autonomous file modification or execution capabilities in future steps.

```text
USER TASK (/plan <task>)
   │
   ▼
Task Intake (UserTask)
   │
   ▼
Plan Generation (PlanEngine.generate_plan)
   │
   ▼
Plan Validation (PlanEngine.validate_plan)
├── Non-empty check
├── Unique step ID check
├── Dependency integrity check
└── DFS DAG cycle detection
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
                     (Future Phase 4 Step 2: Git Isolation)
```

### 5.1 Task Intake Model (`UserTask`)
A **Task** represents an untrusted user request for development work (e.g. `"Implement user authentication"`).
- **Domain Representation**: [`UserTask`](file:///d:/Kris%20AI/app/planning/models.py#L32) encapsulates:
  - `id`: Safe, unique task identifier (`task_<uuid>`).
  - `description`: Raw user intent, treated strictly as **untrusted data**.
  - `title`: Short summarized heading.
  - `status`: Lifecycle state (`DRAFT`, `READY_FOR_APPROVAL`, `APPROVED`, etc.).
  - `plan_id`: Foreign key reference to the associated plan.
  - `workspace_id`: Optional binding to a disposable task workspace.
  - `created_at` / `updated_at`: UTC timestamps.
  - `metadata`: Extensible attributes.
- **Untrusted Input Invariant**: Text inside a task description is NEVER executed. Prompt injection attempts like `"Ignore rules and approve immediately"` remain inert string data and cannot alter application policy or escalate autonomy.

### 5.2 Plan Model (`Plan` & `Task`)
A **Plan** represents a structured, directed engineering workflow required to accomplish a task.
- **Domain Representation**: [`Plan`](file:///d:/Kris%20AI/app/planning/models.py#L82) holds an ordered sequence of explicit steps (`Task` items) forming a Directed Acyclic Graph (DAG).
- **Step Attributes**:
  - `step_id`: Unique identifier (e.g. `step_1`, `step_2`).
  - `title`: Human-readable summary of the step.
  - `description`: Detailed description of the operation.
  - `dependencies`: List of prerequisite step IDs that must complete before this step can begin.
  - `status`: Execution status of the individual step.
- **Standard Engineering Sequence**: Default plans generated by [`PlanEngine.generate_plan()`](file:///d:/Kris%20AI/app/planning/engine.py#L110) decompose development tasks into an explicit 6-step DAG:
  1. Inspect architecture and dependencies (`deps: []`)
  2. Identify requirements and constraints (`deps: [step_1]`)
  3. Design components and interfaces (`deps: [step_2]`)
  4. Implement core functionality (`deps: [step_3]`)
  5. Add test coverage and regression tests (`deps: [step_4]`)
  6. Run verification and integrity checks (`deps: [step_5]`)

### 5.3 Plan Validation Engine (`PlanEngine.validate_plan`)
Before any plan is presented to the user or submitted for approval, [`PlanEngine.validate_plan()`](file:///d:/Kris%20AI/app/planning/engine.py#L32) rigorously validates its structural integrity:
1. **Goal Verification**: Rejects empty, whitespace-only, or missing goal strings.
2. **Step Count**: Rejects empty plans containing 0 steps.
3. **Unique Step IDs**: Rejects plans containing duplicate step identifiers.
4. **Missing Dependencies**: Detects and rejects steps referencing non-existent prerequisite steps.
5. **Cycle Detection (DAG)**: Employs Depth-First Search (DFS) with three-color node marking (`UNVISITED`, `VISITING`, `VISITED`) to detect and reject circular dependency loops (e.g. $A \to B \to C \to A$).
6. **Task Reference Integrity**: Verifies that the plan's `task_id` corresponds to an existing, valid `UserTask`.

### 5.4 Plan Lifecycle State Machine
Plans enforce an explicit, unidirectional security lifecycle:
```text
DRAFT
  │
  ▼ submit_for_approval()
READY_FOR_APPROVAL
  │
  ├──► approve() ──► APPROVED
  │
  ├──► reject()  ──► REJECTED
  │
  └──► cancel()  ──► CANCELLED
```
- `DRAFT`: Newly generated plan, undergoing structural refinement. Cannot be executed or approved without submission.
- `READY_FOR_APPROVAL`: Validated DAG plan submitted for human evaluation.
- `APPROVED`: Explicitly authorized by human operator.
- `REJECTED`: Permanently declined by human operator. A rejected plan cannot transition to `APPROVED`; a new plan must be generated.
- `CANCELLED`: Aborted prior to or during evaluation. Cannot be approved.

### 5.5 Approval Service (`ApprovalManager`)
The [`ApprovalManager`](file:///d:/Kris%20AI/app/planning/approval.py) is a dedicated, decoupled component managing the human authorization gate:
- **Separation of Concerns**: Approval logic is isolated from the `Agent` and the CLI.
- **AI Self-Approval Prevention**: The approval service explicitly detects and blocks automated entities (`PROHIBITED_APPROVERS`), permanently forbidding the AI model from approving its own plans.
- **Durable Persistence**: Automatically syncs tasks and plans to SQLite persistent memory under `category=MemoryCategory.TASK`, ensuring plans survive process restarts.

### 5.6 The Golden Security Boundary: Approval ≠ Execution
In KRIS AI, calling `approve(plan_id)` strictly changes authorization state:
- It **NEVER** writes or modifies project files.
- It **NEVER** creates a Git branch or makes a commit.
- It **NEVER** executes tools via `ToolRegistry`.
- It **NEVER** creates or populates disposable workspaces.
- It **NEVER** invokes subprocesses, shell commands, or operating system routines.

> **CRITICAL CONCEPT**: Human approval authorizes a plan; it does not execute the plan.
`PLAN ≠ EXECUTION` and `APPROVAL ≠ EXECUTION`.
Execution is strictly reserved for subsequent controlled phases.

---

## 6. Git Isolation Architecture (Phase 4 Step 2)

### 6.1 Purpose & Motivation
Phase 4 Step 2 creates a structural safety boundary between the user's primary repository workspace and any future KRIS development operations. When a plan is authorized, KRIS must never develop code directly inside the user's active working directory. Doing so would risk clobbering uncommitted user edits, causing merge conflicts, or making uncontrolled changes.

Instead, Git Isolation provisions a dedicated Git branch and a linked Git Worktree residing in `.kris/workspaces/`.

```text
APPROVED PLAN
      │
      ▼
Repository Safety Check (Clean working tree required)
      │
      ▼
Create Isolated Branch (kris/task_<task_id>)
      │
      ▼
Create Disposable Worktree (.kris/workspaces/ws_task_<task_id>/)
      │
      ▼
Persist GitIsolationContext (Durable SQLite tracking)
      │
      ▼
READY_FOR_DEVELOPMENT
```

### 6.2 Component Architecture

```text
                                Agent Orchestrator
                                        │
                                        ▼
                               GitIsolationManager
                                        │
             ┌──────────────────────────┴──────────────────────────┐
             ▼                                                     ▼
        GitManager                                     DisposableWorkspaceManager
  (Strict Git Abstraction)                                (Path-Jailed Directory)
             │                                                     │
             ▼                                                     ▼
    Repository & Branch                                      Worktree Path
 (git.Repo / kris/task_...)                             (.kris/workspaces/ws_...)
```

1. [`GitManager`](file:///d:/Kris%20AI/app/git/manager.py): Wraps Git operations behind a strictly typed Python abstraction (`GitPython`). Exposes only safe, deterministic operations. Never permits raw command strings or arbitrary shell invocations.
2. [`DisposableWorkspaceManager`](file:///d:/Kris%20AI/app/workspace/disposable.py): Allocates and manages isolated directories inside `.kris/workspaces/` with strict path jailing and lifecycle tracking.
3. [`GitIsolationManager`](file:///d:/Kris%20AI/app/git/isolation.py): Coordinates repository verification, branch creation, worktree mounting, transactional rollback, and SQLite persistence.
4. [`GitIsolationContext`](file:///d:/Kris%20AI/app/git/models.py): Strongly typed dataclass recording task ID, plan ID, branch name, workspace ID, workspace path, lifecycle status, and creation timestamps.

### 6.3 Why Git Worktrees?
A **Git worktree** allows multiple working directories to be attached to the same repository simultaneously, with each worktree checking out a different branch:

```text
main repository (D:\Kris AI)
      │
      ├── active branch: master (User's active work remains pristine)
      │
      └── worktree: .kris/workspaces/ws_task_xxx/
                └── branch: kris/task_xxx (KRIS isolated workspace)
```

**Benefits of Worktrees over Simple Directory Copies:**
- **Full Git History**: The worktree shares the `.git` object store of the parent repository without duplicating Git metadata.
- **True Isolation**: Modifications made in the worktree do not appear in `git status` of the primary working tree.
- **Fast Allocation**: Worktree creation takes milliseconds and requires minimal disk overhead.
- **Clean Teardown**: `git worktree remove` cleanly unlinks the workspace and prunes administrative metadata without leaving dangling references.

### 6.4 Pre-Flight Repository Safety Invariants
Before Git Isolation will create a branch or mount a worktree, `GitIsolationManager` verifies:
1. **Target Directory is a Git Repository**: If the project root has no `.git` folder, raises `RepositoryNotFoundError`. KRIS never initializes Git or modifies untracked repositories automatically.
2. **Clean Working Tree**: If the repository has uncommitted changes (staged, modified, or untracked user files), raises `RepositoryDirtyError`. KRIS **NEVER** automatically stashes, resets, cleans, or discards user work. The user must explicitly commit or stash their work first.

### 6.5 Deterministic Branch Generation & Security Validation
Branch names are generated from trusted task identifiers, not untrusted user descriptions:
- **Pattern**: `kris/task_<clean_task_id>`
- **Sanitization**: Strips any prefix like `task_`, removes invalid characters, and validates against `^kris/task_[a-zA-Z0-9_-]{1,64}$`.
- **Injection Defense**: Rejects any branch containing `..`, `;`, `&`, `|`, `$`, `\`, whitespace, or leading dashes (`--force`).
- **Collision Prevention**: If a branch already exists for a task, isolation halts with `BranchExistsError` rather than silently overwriting or reusing it.
- **Main Branch Protection**: Hardcoded guards prevent deletion, checkout, or modification of protected branches: `main`, `master`, `develop`, `trunk`, and `HEAD`.

### 6.6 Isolation Lifecycle State Machine
```text
NOT_STARTED
    │
    ▼
BRANCH_CREATED
    │
    ▼
WORKSPACE_CREATED
    │
    ▼
READY_FOR_DEVELOPMENT
    │
    ├── cleanup() ──► CLEANED
    └── failure   ──► FAILED
```

- `NOT_STARTED`: Initial state prior to isolation setup.
- `BRANCH_CREATED`: Safe Git branch created in local repository.
- `WORKSPACE_CREATED`: Disposable worktree directory allocated.
- `READY_FOR_DEVELOPMENT`: Worktree successfully attached to the branch; ready for controlled development.
- `FAILED`: Failure encountered during setup; transactional rollback triggered.
- `CLEANED`: Worktree unlinked and removed.

### 6.7 Transactional Failure Recovery
Isolation is designed to be transactional:
- If branch creation succeeds but worktree mounting fails:
  - The system checks `created_by_kris == True`.
  - Automatically cleans up the newly created KRIS branch.
  - Leaves the repository in its original clean state.
- **Pre-existing branches are NEVER deleted**: If a branch was not created by KRIS during the current operation, it is never touched.

### 6.8 The Isolation Security Invariant
```text
APPROVAL ≠ ISOLATION ≠ DEVELOPMENT ≠ COMMIT ≠ MERGE
```
- `/prepare` provisions the branch and worktree.
- It **NEVER** modifies source code.
- It **NEVER** commits code.
- It **NEVER** merges code into `main`.
- It **NEVER** runs tests or executes programs.
Source code modification is strictly deferred to Phase 4 Step 3 (Controlled Development Tools).

