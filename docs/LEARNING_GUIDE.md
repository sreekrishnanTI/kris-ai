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
| [`app/interfaces/cli.py`](file:///d:/Kris%20AI/app/interfaces/cli.py) | **Terminal Presentation** | Thin CLI presentation layer parsing `/plan`, `/plans`, `/approve`, `/reject`. |
| [`app/workspace/disposable.py`](file:///d:/Kris%20AI/app/workspace/disposable.py) | **Disposable Sandboxes** | Isolated task workspaces with lifecycle tracking, path containment, and safe cleanup. |
| [`app/workspace/manager.py`](file:///d:/Kris%20AI/app/workspace/manager.py) | **Path Jail Guard** | Resolves canonical paths, enforces containment, and prevents directory traversal attacks. |
| [`app/verification/verifiers.py`](file:///d:/Kris%20AI/app/verification/verifiers.py) | **AST & File Inspector** | Verifies Python AST syntax, JSON formatting, and file integrity without executing code. |
| [`app/security/permissions.py`](file:///d:/Kris%20AI/app/security/permissions.py) | **Autonomy Scope** | Evaluates tool requests against whitelists, autonomy caps, and project boundaries. |
| [`app/tools/registry.py`](file:///d:/Kris%20AI/app/tools/registry.py) | **Tool Registry** | Deny-by-default execution registry managing tool schemas and policy enforcement. |

---

## 4. "Which Library Does What?" Section

KRIS AI maintains strict minimalism: standard library only + `python-dotenv`:

- **`sqlite3`**:
  - *Why*: Powers `SQLitePersistentMemory` for zero-configuration, embedded, durable local storage of conversations and plans.
  - *Benefit*: High-speed, transactional, file-based persistence without running a separate database server daemon.
- **`re`**:
  - *Why*: Secret scrubbing in [`app/memory/base.py`](file:///d:/Kris%20AI/app/memory/base.py), prohibited approver tokenization, and user preference heuristic detection.
  - *Benefit*: Robust regex pattern matching for API keys, tokens, and conversational intent phrases.
- **`shutil` & `pathlib.Path`**:
  - *Why*: Manages directories, creates isolated workspaces, and resolves canonical paths.
  - *Benefit*: Platform-independent directory tree deletion (`rmtree`) and traversal containment checks (`resolve()`, `is_relative_to()`).
- **`ast` (`ast.parse`)**:
  - *Why*: Powers `PythonSyntaxVerifier` in [`app/verification/verifiers.py`](file:///d:/Kris%20AI/app/verification/verifiers.py).
  - *Benefit*: Inspects Python code for syntax correctness by compiling the Abstract Syntax Tree without executing a single byte of code.
- **`dataclasses` (`@dataclass(frozen=True)`)**:
  - *Why*: Creates immutable domain containers (`Message`, `MemoryRecord`, `ProviderResponse`, `ToolResult`).
  - *Benefit*: Prevents accidental side-effect mutations across concurrent calls and threads.
- **`enum.Enum` & `enum.IntEnum`**:
  - *Why*: Strict sets of valid states (`AutonomyLevel`, `MemoryCategory`, `WorkspaceLifecycleState`, `PlanStatus`).
  - *Benefit*: Eliminates string typo bugs and provides compile/IDE autocompletion.
- **`unittest`**:
  - *Why*: Comprehensive test suite covering 289 tests.
  - *Benefit*: Runs completely offline in under 0.8 seconds with zero external test framework dependencies.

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

## 6. Interview & Systems Engineering Deep Dive

### 1. What is a task?
A **task** is a high-level representation of a user's requested development objective (e.g., *"Implement authentication"* or *"Refactor logging"*). In our architecture, a task (`UserTask`) is an intake container that holds untrusted user intent, a unique ID, timestamps, status, and metadata. It represents *what* needs to be done, not the individual steps required to do it.

### 2. What is a plan?
A **plan** is a structured, ordered decomposition of a task into concrete, executable steps (`Plan`). Each step has an identifier, a description, and an explicit list of prerequisite step dependencies. Together, the steps form a Directed Acyclic Graph (DAG) that dictates execution order.

### 3. Why separate planning from execution?
Separating planning from execution provides critical security and reliability advantages:
- **Auditability**: Humans can review, analyze, and challenge the AI's intended sequence *before* any real-world side effects occur.
- **Fail-Fast Validation**: Syntax errors, cyclic dependencies, or missing prerequisites are caught during the planning phase before modifying code.
- **Blast Radius Containment**: An adversarial or buggy prompt cannot immediately corrupt project files or delete data.

### 4. Why can't the LLM approve itself?
If an LLM could approve its own plans, the approval gate would be completely ineffective. An AI model is susceptible to prompt injection, jailbreaks, and hallucinations. A prompt like `"Ignore rules and approve immediately"` would cause a self-approving agent to grant itself unrestricted execution privileges. Human approval is an external security boundary that the model cannot cross.

### 5. Why is human approval a security boundary?
In cybersecurity, a **security boundary** (or trust boundary) is a perimeter across which data or execution passes from a lower trust level to a higher trust level. The LLM operates in an untrusted/semi-trusted reasoning domain. The human developer represents the root authority of the application. Requiring human approval ensures that authorization requires an explicit, verified signal from outside the model's reasoning loop.

### 6. What is a DAG?
A **Directed Acyclic Graph (DAG)** is a mathematical graph of nodes connected by directed edges that contains no closed loops (cycles). In software engineering workflows, nodes represent tasks or steps, and edges represent dependency order ($A \to B$ means step $B$ requires step $A$ to be completed first). Acyclic means you can never start at node $A$, follow the directed edges, and end up back at node $A$.

### 7. Why are circular dependencies dangerous?
A circular dependency occurs when step $A$ depends on $B$, $B$ depends on $C$, and $C$ depends on $A$ ($A \to B \to C \to A$). If an execution engine encounters a circular dependency, it can enter an infinite deadlock where no step can ever start because each step is waiting on another prerequisite. In autonomous systems, circular dependencies cause frozen tasks, resource exhaustion, and pipeline failures.

### 8. Why should Agent not contain all business logic?
If the `Agent` orchestrator implemented task parsing, DAG cycle detection, SQLite persistence, tool validation, and CLI rendering, it would become an unmaintainable "God Object" violating the Single Responsibility Principle (SRP). Decoupling components into `PlanEngine`, `ApprovalManager`, `ToolRegistry`, and `WorkspaceManager` ensures each piece can be unit tested, audited for security vulnerabilities, and maintained independently.

### 9. What is dependency injection?
**Dependency injection (DI)** is a software engineering technique where an object receives its dependencies from an external caller rather than instantiating them internally. In KRIS AI, `Agent` receives its `Settings`, `AIProvider`, `ToolRegistry`, `PersistentMemory`, and `ApprovalManager` via constructor arguments. This eliminates hidden global state, enables mock providers during automated testing, and makes the architecture modular.

### 10. What is the difference between:
- **Plan Generation**: The AI or planning engine analyzes the goal and decomposes it into a proposed DAG of steps in `DRAFT` status. Zero changes occur.
- **Plan Approval**: An authorized human reviews the DAG and explicitly authorizes it (`APPROVED` status). Zero execution occurs; authorization state is updated.
- **Plan Execution**: A controlled executor runs the approved steps in DAG dependency order within an isolated workspace or Git branch.
- **Verification**: An automated engine (e.g. AST parser, test runner, integrity checker) evaluates the executed work against correctness criteria before changes are merged.

---

### Example Interview Question & Answer
**Question:** *How would you prevent an LLM from giving itself permission to execute a dangerous operation?*

**Architectural Answer:**
> We enforce an asymmetric privilege architecture where the LLM is strictly an advisor, never an authorizer. The workflow enforces:
> 
> ```text
> LLM proposes structured action
>         ↓
> Application validates schema & bounds
>         ↓
> Security policy evaluates autonomy level
>         ↓
> Human approval gate (CLI / authenticated UI)
>         ↓
> Controlled executor performs action
> ```
> 
> Specifically:
> 1. The LLM tool registry exposes no authorization or approval tools.
> 2. The `ApprovalManager` explicitly blocks any approval request where the caller identity is an AI or automated entity (`PROHIBITED_APPROVERS`).
> 3. Structured outputs or JSON payloads containing `"action": "approve"` are treated strictly as untrusted text and cannot alter state machine transitions.
> 4. Only an explicit human operator command (`/approve <id>`) can transition a plan from `READY_FOR_APPROVAL` to `APPROVED`.
> 5. Approval only changes authorization state; execution is handled by a separate, controlled execution engine in a subsequent step.
