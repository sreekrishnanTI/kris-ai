# KRIS AI — Project Learning Guide (Foundation Hardened)

This guide is designed for developers working on KRIS AI. It explains what happens inside the codebase when you interact with the system, which file handles each task, and why each Python standard library module was chosen.

---

## 1. What Happens Across Process Restarts? (Persistent Memory Trace)

Here is the exact step-by-step execution path when you introduce yourself and restart KRIS:

### Session 1: Storing Durable Knowledge
```text
[User] "My preferred name is KRISGON."
  │
  ▼
1. CLI.run() in app/interfaces/cli.py forwards to Agent.process()
2. Agent.process() in app/core/agent.py:
   ├── Detects preference pattern: r"\bmy preferred name is ([A-Za-z0-9_-]+)\b"
   ├── Extracts: name = "KRISGON"
   └── Calls self.persistent_memory.set_preference("preferred_name", "KRISGON")
       └── SQLitePersistentMemory in app/memory/persistent.py:
           ├── Scrubs secrets via scrub_secrets()
           ├── Executes INSERT OR REPLACE into memory_records table
           └── Commits transaction to data/kris_memory.db
3. User turn is added to ShortTermMemory (in-process deque)
4. Provider generates acknowledgement: "[MOCK] Your preferred name is KRISGON."
5. Assistant turn is saved to ShortTermMemory AND persistent_memory as a conversation record.
6. User exits: CLI terminates, agent.close() closes the SQLite database connection.
```

### Session 2: Starting Again (Surviving Restart)
```text
[Process restarts] python -m app.main
  │
  ▼
1. main.py create_agent():
   ├── Instantiates SQLitePersistentMemory(db_path="data/kris_memory.db")
   ├── Instantiates clean, empty ShortTermMemory (0 messages)
   └── Returns newly wired Agent instance
2. [User] "What is my preferred name?"
3. Agent.process() calls self.build_context("What is my preferred name?"):
   ├── Queries SQLitePersistentMemory for user preferences:
   │   find_records(category="user_preference") -> returns [preferred_name: KRISGON]
   ├── Queries SQLitePersistentMemory for query matches:
   │   find_records(query="name") -> returns matching historical records
   ├── Formats SYSTEM context message:
   │   "[PERSISTENT MEMORY CONTEXT]\nUSER PREFERENCES:\n- preferred_name: KRISGON\n[END...]"
   └── Appends current dialogue turns from ShortTermMemory
4. AI Provider receives system context + user message
5. Provider reads durable context and responds: "[MOCK] Your preferred name is KRISGON."
```

---

## 2. What Happens During a Disposable Task Workspace Lifecycle?

```text
1. Task Initialization
   └── PlanEngine or Agent creates a task: Task(id="task_123", title="Refactor Module")
2. Disposable Workspace Creation
   └── DisposableWorkspaceManager.create_workspace(task_id="task_123")
       ├── Creates safe directory: .kris/workspaces/ws_task_task_123_<uuid>/
       └── Sets initial state: WorkspaceLifecycleState.CREATED
3. Code Generation & Isolated Editing
   └── DisposableWorkspace.write_file("refactored.py", code_content)
       ├── WorkspaceManager validates path is inside workspace jail (blocks ../, C:\, \0)
       ├── Writes content to the isolated directory
       └── State transitions to: WorkspaceLifecycleState.ACTIVE
4. Self-Verification
   └── DisposableWorkspace.verify_file("refactored.py", "python_syntax", engine)
       ├── VerificationEngine evaluates AST syntax without executing code
       └── On PASS: transitions to WorkspaceLifecycleState.VERIFIED
5. Cleanup / Preservation
   ├── If approved: keep_workspace() marks KEPT for review
   └── If rejected or finished: discard_workspace() safely deletes directory
```

---

## 3. "Which File Does What?" Table

| File | Simple Meaning | Main Responsibility |
| :--- | :--- | :--- |
| [`app/main.py`](file:///d:/Kris%20AI/app/main.py) | **Bootstrap Coordinator** | Wires Settings, Providers, PersistentMemory, ShortTermMemory, Scope, Registry, and Agent. |
| [`app/core/agent.py`](file:///d:/Kris%20AI/app/core/agent.py) | **The Manager** | Orchestrates input validation, memory context construction (`build_context`), provider queries, and tool loops. |
| [`app/core/config.py`](file:///d:/Kris%20AI/app/core/config.py) | **Settings & Rules** | Strongly typed dataclass loading `.env`, configuring memory backend and paths, and redacting keys. |
| [`app/memory/base.py`](file:///d:/Kris%20AI/app/memory/base.py) | **Memory Contract** | Abstract base class `BasePersistentMemory`, `MemoryRecord`, and regex `scrub_secrets()`. |
| [`app/memory/persistent.py`](file:///d:/Kris%20AI/app/memory/persistent.py) | **Durable Storage** | Concrete SQLite implementation with indexed categories, keyword search, and schema migrations. |
| [`app/memory/short_term.py`](file:///d:/Kris%20AI/app/memory/short_term.py) | **Active Conversation Window** | Bounded FIFO memory buffer retaining recent dialogue turns ($O(1)$ deque). |
| [`app/memory/tools.py`](file:///d:/Kris%20AI/app/memory/tools.py) | **Memory Tools** | Safe `SetUserPreferenceTool` (Level 1) and `RecallMemoryTool` (Level 0). |
| [`app/planning/models.py`](file:///d:/Kris%20AI/app/planning/models.py) | **Planning Entities** | Domain models: `UserTask`, `Plan`, `Task` steps, and `PlanStatus` lifecycle states. |
| [`app/planning/engine.py`](file:///d:/Kris%20AI/app/planning/engine.py) | **DAG Validator & Planner** | Generates 6-step engineering DAGs and performs DFS cycle detection. |
| [`app/planning/approval.py`](file:///d:/Kris%20AI/app/planning/approval.py) | **Human Gatekeeper** | Manages human approval, rejects AI self-approval, and durably persists plans. |
| [`app/interfaces/cli.py`](file:///d:/Kris%20AI/app/interfaces/cli.py) | **Terminal Presentation** | Thin CLI presentation layer parsing `/plan`, `/plans`, `/approve`, `/reject`, `/prepare`, `/isolation`. |
| [`app/git/__init__.py`](file:///d:/Kris%20AI/app/git/__init__.py) | **Git Module Package** | Exports `GitManager`, `GitIsolationManager`, `GitIsolationContext`, and Git domain exceptions. |
| [`app/git/manager.py`](file:///d:/Kris%20AI/app/git/manager.py) | **Git Abstraction** | Strictly typed wrapper around `git.Repo` enforcing status checks, branch sanitization, and worktrees. |
| [`app/git/isolation.py`](file:///d:/Kris%20AI/app/git/isolation.py) | **Isolation Coordinator** | Connects approved plans to branches and disposable worktrees with transactional rollback. |
| [`app/git/models.py`](file:///d:/Kris%20AI/app/git/models.py) | **Git Domain Models** | `GitIsolationContext`, `GitRepositoryStatus`, and `IsolationStatus` lifecycle enums. |
| [`app/git/exceptions.py`](file:///d:/Kris%20AI/app/git/exceptions.py) | **Git Error Hierarchy** | Domain exceptions (`GitIsolationError`, `RepositoryDirtyError`, `BranchExistsError`, etc.). |
| [`app/workspace/disposable.py`](file:///d:/Kris%20AI/app/workspace/disposable.py) | **Disposable Sandboxes** | Isolated task workspaces with lifecycle tracking, path containment, and safe cleanup. |
| [`app/workspace/manager.py`](file:///d:/Kris%20AI/app/workspace/manager.py) | **Path Jail Guard** | Resolves canonical paths, enforces containment, and prevents directory traversal attacks. |
| [`app/verification/verifiers.py`](file:///d:/Kris%20AI/app/verification/verifiers.py) | **AST & File Inspector** | Verifies Python AST syntax, JSON formatting, and file integrity without executing code. |
| [`app/security/permissions.py`](file:///d:/Kris%20AI/app/security/permissions.py) | **Autonomy Scope** | Evaluates tool requests against whitelists, autonomy caps, and project boundaries. |
| [`app/tools/registry.py`](file:///d:/Kris%20AI/app/tools/registry.py) | **Tool Registry** | Deny-by-default execution registry managing tool schemas and policy enforcement. |

---

## 4. "Which Library Does What?" Section

KRIS AI maintains strict minimalism: standard library only + `python-dotenv` + `gitpython`:

- **`gitpython` (`git.Repo`)**:
  - *Why*: Powers `GitManager` for programmatic Git operations (branching, worktrees, dirty checking) without exposing shell execution to the LLM.
  - *Benefit*: High-level Python API with strong typing that avoids shell interpolation vulnerabilities and raw command injection.
- **`sqlite3`**:
  - *Why*: Powers `SQLitePersistentMemory` for zero-configuration, embedded, durable local storage of conversations and plans.
  - *Benefit*: High-speed, transactional, file-based persistence without running a separate database server daemon.
- **`re`**:
  - *Why*: Secret scrubbing in [`app/memory/base.py`](file:///d:/Kris%20AI/app/memory/base.py), prohibited approver tokenization, and branch name validation regex.
  - *Benefit*: Robust regex pattern matching for API keys, tokens, and conversational intent phrases.
- **`shutil` & `pathlib.Path`**:
  - *Why*: Manages directories, creates isolated workspaces, and resolves canonical paths.
  - *Benefit*: Platform-independent directory tree deletion (`rmtree`) and traversal containment checks (`resolve()`, `is_relative_to()`).
- **`ast` (`ast.parse`)**:
  - *Why*: Powers `PythonSyntaxVerifier` in [`app/verification/verifiers.py`](file:///d:/Kris%20AI/app/verification/verifiers.py).
  - *Benefit*: Inspects Python code for syntax correctness by compiling the Abstract Syntax Tree without executing a single byte of code.
- **`dataclasses` (`@dataclass(frozen=True)`)**:
  - *Why*: Creates immutable domain containers (`Message`, `MemoryRecord`, `ProviderResponse`, `ToolResult`, `GitIsolationContext`).
  - *Benefit*: Prevents accidental side-effect mutations across concurrent calls and threads.
- **`enum.Enum` & `enum.IntEnum`**:
  - *Why*: Strict sets of valid states (`AutonomyLevel`, `MemoryCategory`, `WorkspaceLifecycleState`, `PlanStatus`, `IsolationStatus`).
  - *Benefit*: Eliminates string typo bugs and provides compile/IDE autocompletion.
- **`unittest`**:
  - *Why*: Comprehensive test suite covering 324 tests.
  - *Benefit*: Runs completely offline in under 22 seconds with zero external test framework dependencies.

---

## 5. Controlled Autonomy Trace: Task → Plan → Approval

Here is the exact step-by-step trace of what happens when a user creates and approves a plan:

```text
1. User enters: "/plan Add authentication to the project"
   │
   ▼
2. CLI.handle_command() detects "/plan"
   └── Calls Agent.create_plan_for_task(description="Add authentication to the project")
       └── Delegates to ApprovalManager.create_plan_for_task()
           ├── 1. Creates UserTask instance (id="task_xxx", status=DRAFT)
           ├── 2. Calls PlanEngine.generate_plan() -> creates 6 DAG steps with dependencies
           ├── 3. Calls PlanEngine.validate_plan() -> verifies non-empty, unique IDs, DFS DAG cycle-free
           ├── 4. Sets plan.status = READY_FOR_APPROVAL
           ├── 5. Persists task and plan to SQLite persistent memory (category=TASK)
           └── Returns Plan instance
   │
   ▼
3. CLI renders formatted plan box
   └── Displays Task, Plan ID, Status: READY_FOR_APPROVAL, ordered steps with dependencies,
       and required approval commands:
       /approve plan_xxx
       /reject plan_xxx
   │
   ▼
4. User reviews steps and enters: "/approve plan_xxx"
   │
   ▼
5. CLI.handle_command() detects "/approve"
   └── Calls Agent.approve_plan("plan_xxx")
       └── Delegates to ApprovalManager.approve("plan_xxx", approver="human_user")
           ├── 1. Verifies approver identity is NOT an AI/automated entity (PROHIBITED_APPROVERS)
           ├── 2. Re-validates plan structural integrity via PlanEngine.validate_plan()
           ├── 3. Verifies plan is eligible (must be READY_FOR_APPROVAL, not REJECTED or CANCELLED)
           ├── 4. Mutates authorization state: plan.status = APPROVED
           ├── 5. Updates metadata: approved_by="human_user", approved_at=<UTC timestamp>
           ├── 6. Persists approved state to SQLite storage
           └── ZERO execution takes place! Zero files modified, zero tools run, zero git calls.
   │
   ▼
6. CLI prints explicit confirmation:
   "Plan plan_xxx approved.

   No execution has occurred yet."
```

---

## 6. Git Isolation Trace: Approved Plan → Branch → Worktree

Here is the exact step-by-step trace of what happens when a user runs `/prepare <plan_id>`:

```text
1. User enters: "/prepare plan_17b42fb82f"
   │
   ▼
2. CLI.handle_command() detects "/prepare"
   └── Calls Agent.prepare_isolation(plan_id="plan_17b42fb82f")
   │
   ▼
3. Agent forwards to GitIsolationManager.prepare_isolation(plan_id="plan_17b42fb82f"):
   ├── 1. Plan Authorization Check:
   │      - Retrieves plan from ApprovalManager
   │      - Asserts plan.status == PlanStatus.APPROVED
   │      - Rejects if DRAFT, READY_FOR_APPROVAL, REJECTED, or CANCELLED (raises PlanNotApprovedError)
   │
   ├── 2. Pre-Flight Repository Safety Check:
   │      - GitManager.detect_repository() verifies .git exists
   │      - GitManager.get_repository_status() inspects working tree
   │      - Refuses with RepositoryDirtyError if uncommitted user changes exist
   │      - ZERO automatic stashing, discarding, or resets!
   │
   ├── 3. Branch Generation & Collision Guard:
   │      - GitManager.generate_branch_name(task_id) -> "kris/task_task_68982837aa"
   │      - Validates against ^kris/task_[a-zA-Z0-9_-]{1,64}$
   │      - Checks GitManager.branch_exists()
   │      - Raises BranchExistsError if duplicate branch already present
   │
   ├── 4. Branch Creation:
   │      - GitManager.create_branch("kris/task_task_68982837aa")
   │      - Records created_by_kris = True
   │      - State transitions to BRANCH_CREATED
   │
   ├── 5. Disposable Worktree Provisioning:
   │      - DisposableWorkspaceManager allocates path inside .kris/workspaces/
   │      - GitManager.create_worktree(workspace_path, branch_name)
   │      - Worktree mounted with isolated HEAD connected to branch
   │      - State transitions to WORKSPACE_CREATED -> READY_FOR_DEVELOPMENT
   │
   ├── 6. Transactional Rollback (on any failure):
   │      - If worktree creation fails, cleans only KRIS-created branch
   │      - Pre-existing branches and user files are NEVER touched
   │
   └── 7. Durable Context Persistence:
          - Stores GitIsolationContext in SQLite persistent memory
          - Records plan_id, task_id, branch_name, workspace_id, workspace_path, status
   │
   ▼
4. CLI displays confirmation:
   "Git isolation prepared.
   Plan: plan_17b42fb82f
   Task: Create a README section explaining the project architecture.
   Branch: kris/task_task_68982837aa
   Workspace: D:\Kris AI\.kris\workspaces\ws_task_task_68982837aa_1b47d330
   Status: READY_FOR_DEVELOPMENT"
```

---

## 7. Interview & Systems Engineering Deep Dive

### 1. What is a Git branch?
A **Git branch** is a lightweight, movable pointer to a specific commit in the Git Directed Acyclic Graph (DAG) of commit history. It allows development work to diverge from the main line of development, enabling features, fixes, or experiments to proceed independently without affecting the production (`main`/`master`) codebase.

### 2. What is a Git worktree?
A **Git worktree** is a linked working tree that allows multiple working directories to be attached to the same repository simultaneously. Unlike standard Git, where only one branch can be checked out at a time in the repository root, worktrees allow checking out different branches into separate physical directories on the filesystem while sharing the same underlying `.git` object store.

### 3. Why use worktrees for KRIS?
Worktrees provide the ideal isolation primitive for an autonomous coding agent:
- **Protects User's Working Tree**: The user can continue working in their root repository on `main` or their own feature branch without KRIS touching their active files.
- **True Filesystem Separation**: KRIS's operations take place in `.kris/workspaces/ws_task_xxx/`, ensuring path containment and zero interference.
- **Shared Git History**: Worktrees share the `.git` repository, avoiding the disk and network cost of full repository clones.
- **Clean Pruning**: Removing a worktree cleanly unlinks the working tree without leaving dangling Git states.

### 4. Why not let the LLM run Git directly?
Allowing an LLM to execute raw Git commands (e.g., `git <user_command>`) is a severe security vulnerability:
- **Shell Injection**: Arguments can contain command chaining tokens (`;`, `&&`, `|`) or shell escapes.
- **Destructive Commands**: An LLM could run `git reset --hard`, `git clean -fdx`, or `git push --force`, destroying user commits or pushing broken code to remote repositories.
- **Git Options Injection**: Arguments like `--exec`, `--upload-pack`, or `-c core.fsmonitor=...` can trigger arbitrary binary execution.
Instead, KRIS exposes a **strictly typed application abstraction** (`GitManager`). The LLM cannot invoke Git directly; the host application validates all inputs and controls all Git operations.

### 5. Why reject dirty repositories?
When a developer is working on a codebase, they often have uncommitted edits, staged files, or untracked scratch files in their working tree.
- If KRIS were to branch or isolate against a dirty repository, there is a severe risk of stashing conflicts, merge anomalies, or losing uncommitted changes.
- Automatically stashing or discarding user changes is unacceptable in professional developer tooling because it can lead to silent data loss.
- Requiring a clean repository guarantees that the baseline commit is well-defined and that the user's work is never endangered.

### 6. Why must approval happen first?
Planning and authorization are distinct security boundaries from execution:
```text
PLAN (Reasoning) → APPROVAL (Authorization) → ISOLATION (Sandboxing) → DEVELOPMENT (Execution)
```
Preparing Git isolation allocates filesystem resources, creates branches, and mounts worktrees. If isolation could be prepared without approval, an unapproved or rejected prompt could flood the filesystem with workspaces or pollute the repository's branch namespace. Enforcing approval first guarantees that only human-sanctioned goals receive execution resources.

### 7. What is transactional rollback in Git isolation?
Transactional rollback ensures that multi-step operations either succeed completely or leave no orphaned artifacts:
- If KRIS creates branch `kris/task_abc` and then worktree mounting fails (e.g., disk full or permission error), KRIS catches the exception, checks `created_by_kris == True`, and deletes the branch it just created.
- **Ownership Invariant**: KRIS tracks resource ownership. It only ever deletes resources created during the current transaction. Pre-existing branches and user files are NEVER deleted.

### 8. What is the difference between Approval, Isolation, and Execution?
- **Approval (`/approve`)**: A human authorization signal changing plan state to `APPROVED`. Mutates metadata only; zero filesystem or Git changes occur.
- **Isolation (`/prepare`)**: A sandboxing operation that creates a Git branch and mounts a disposable worktree in `.kris/workspaces/`. Zero source code files are modified.
- **Execution (Future Step 3)**: Controlled development tools modifying files strictly inside the isolated worktree under human supervision and automated verification.

---

### Example Interview Question & Answer
**Question:** *How would you architect a safe isolation boundary for an autonomous coding agent operating on a user's local repository?*

**Architectural Answer:**
> We isolate the agent using a four-layer defense-in-depth model:
> 
> ```text
> 1. Human Approval Gate: Only human-authorized plans can initiate isolation.
> 2. Clean Working Tree Verification: Refuses isolation if user has uncommitted changes.
> 3. Deterministic Git Branching: Branches generated strictly as kris/task_<id>, with regex sanitization preventing argument injection.
> 4. Git Worktree Path Sandboxing: Worktree mounted inside .kris/workspaces/ under strict path jail containment.
> ```
> 
> Key Invariants:
> - **The LLM never runs Git directly**: All operations flow through a controlled Python API (`GitManager`) with zero shell execution (`shell=True`).
> - **Zero Code Modification at Isolation Time**: Preparing isolation sets up the sandbox (`READY_FOR_DEVELOPMENT`); code modifications are deferred to dedicated development tools.
> - **Transactional Rollback**: If workspace mounting fails, KRIS automatically rolls back only the branches it created, preserving all user work.
> - **Main Branch Armor**: Protected branches (`main`, `master`, `HEAD`) cannot be deleted, checked out over, or rewritten.

