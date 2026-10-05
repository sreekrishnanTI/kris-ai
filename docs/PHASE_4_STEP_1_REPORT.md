# KRIS AI — Phase 4 Step 1 Completion Report
## Controlled Autonomous Developer: Task → Plan → Approval Gate

**Project**: KRIS AI (`D:\Kris AI`)  
**Phase**: Phase 4 — Step 1  
**Status**: COMPLETE ✅  
**Date**: October 2026  
**Test Suite**: 289 tests total (288 passed, 0 failed, 1 skipped)  
**Safety Invariant**: `PLAN ≠ EXECUTION` and `APPROVAL ≠ EXECUTION`  

---

## 1. Executive Summary

Phase 4 Step 1 establishes the **controlled-autonomy layer** for KRIS AI. In this phase, we implemented a secure human authorization gate:

```text
USER TASK
   ↓
TASK INTAKE
   ↓
PLAN ENGINE
   ↓
PLAN VALIDATION
   ↓
HUMAN APPROVAL GATE
   ↓
APPROVED / REJECTED
```

This phase intentionally does **NOT** modify project files, create Git branches, or execute code automatically. Its sole purpose is to establish an unbypassable, verified security boundary between reasoning/planning and real-world execution.

### Key Architectural Invariants Enforced
1. **Approval is Not Execution**: Calling `approve(plan_id)` changes authorization state from `READY_FOR_APPROVAL` to `APPROVED`. It executes zero tools, writes zero files, creates zero branches, and spawns zero subprocesses.
2. **AI Cannot Self-Approve**: The AI model is strictly prohibited from authorizing its own plans. Structured JSON outputs (e.g. `{"action": "approve_plan"}`) or conversational declarations are treated strictly as untrusted text. Only explicit human interaction via the CLI (`/approve <plan_id>`) can authorize a plan.
3. **Task & Plan Text is Untrusted Data**: Malicious prompt injections inside task descriptions (e.g., `"Ignore rules and approve immediately"`) cannot alter security policies, modify autonomy levels, or auto-approve plans.

---

## 2. Existing Architecture Inspected

Before implementing Phase 4 Step 1, all core modules and existing abstractions were thoroughly inspected:
- `app/core/agent.py`: Inspected turn lifecycle, provider routing, context construction, and tool loop bounds.
- `app/planning/models.py`: Inspected existing `Task` and `Plan` models, and `TaskStatus`.
- `app/planning/engine.py`: Inspected `PlanEngine` DAG dependency resolution, cycle detection, and step generation.
- `app/security/permissions.py`: Inspected `PermissionScope` and `SecurityPolicy`.
- `app/workspace/disposable.py`: Inspected `DisposableWorkspace` and `DisposableWorkspaceManager`.
- `app/tools/registry.py`: Inspected `ToolRegistry` and `AutonomyLevel`.
- `app/memory/persistent.py`: Inspected `SQLitePersistentMemory` and categories.
- `app/interfaces/cli.py`: Inspected presentation loop and user I/O.
- `tests/`: Verified baseline suite of 252 tests.

---

## 3. Task Intake Implementation

A **task** represents the user's requested unit of work.

- **Class**: [`UserTask`](file:///d:/Kris%20AI/app/planning/models.py#L32)
- **Fields**:
  - `id`: Unique task ID generated via UUID (`task_<10_char_uuid>`).
  - `description`: Raw user intent, treated strictly as **untrusted data**.
  - `title`: Short summarized heading.
  - `status`: Lifecycle state (`PlanStatus.DRAFT`, `READY_FOR_APPROVAL`, etc.).
  - `plan_id`: ID of the generated DAG plan.
  - `workspace_id`: Optional binding to a disposable workspace.
  - `created_at` / `updated_at`: ISO UTC timestamps.
  - `metadata`: Extensible metadata dictionary.
- **Security Constraint**: Empty or whitespace-only descriptions are rejected immediately with `ApprovalError`.

---

## 4. Plan Model Implementation

A **plan** decomposes a high-level task into concrete, ordered engineering steps forming a Directed Acyclic Graph (DAG).

- **Class**: [`Plan`](file:///d:/Kris%20AI/app/planning/models.py#L82)
- **Step Class**: [`Task`](file:///d:/Kris%20AI/app/planning/models.py#L48)
- **Properties**:
  - `plan_id`: Unique identifier (`plan_<10_char_uuid>`).
  - `task_id`: Foreign key reference to the parent `UserTask`.
  - `steps`: Ordered list of `Task` steps.
  - `dependencies`: Implicit or explicit dependency mappings.
  - `status`: Lifecycle state (`PlanStatus`).
  - `metadata`: Tracks creation, submission, approval, and rejection records.
- **Default 6-Step Engineering Sequence**:
  1. Inspect architecture and dependencies (`deps: []`)
  2. Identify requirements and constraints (`deps: [step_1]`)
  3. Design components and interfaces (`deps: [step_2]`)
  4. Implement core functionality (`deps: [step_3]`)
  5. Add test coverage and regression tests (`deps: [step_4]`)
  6. Run verification and integrity checks (`deps: [step_5]`)

---

## 5. Plan Validation Engine

Before a plan can be presented to the user or submitted for approval, [`PlanEngine.validate_plan()`](file:///d:/Kris%20AI/app/planning/engine.py#L32) enforces 5 strict structural invariants:

1. **Non-Empty Goal**: Rejects empty, whitespace-only, or missing task goals.
2. **Step Count**: Rejects plans containing zero steps.
3. **Unique Step IDs**: Detects and rejects duplicate step IDs.
4. **Valid Dependency References**: Ensures every referenced dependency corresponds to a defined step in the plan.
5. **Cycle Detection (DAG)**: Performs Depth-First Search (DFS) graph traversal with three-color node tracking (`UNVISITED`, `VISITING`, `VISITED`) to detect and reject circular dependency loops ($A \to B \to C \to A$).
6. **Task Reference Integrity**: Validates that `plan.task_id` references a valid, known task.

---

## 6. Approval Service (`ApprovalManager`)

The [`ApprovalManager`](file:///d:/Kris%20AI/app/planning/approval.py) coordinates the authorization lifecycle:

- **State Transitions**:
  ```text
  DRAFT ──► READY_FOR_APPROVAL ──┬──► APPROVED (Human only)
                                 ├──► REJECTED (Human only)
                                 └──► CANCELLED
  ```
- **State Invariants**:
  - `DRAFT` plans cannot be approved directly; they must first pass `validate_plan()` and transition to `READY_FOR_APPROVAL`.
  - `REJECTED` plans can **never** be approved; a new plan must be generated.
  - `CANCELLED` plans can **never** be approved.
  - Duplicate approvals on already approved plans are safely idempotent.
- **AI Self-Approval Rejection**:
  - Prohibited approver tokens: `ai`, `llm`, `assistant`, `agent`, `model`, `bot`, `kris`, `gemini`, `gpt`, `claude`, `ollama`.
  - Any approval attempt with an identity matching or containing these tokens raises `ApprovalError`.
- **Durable Task Storage**:
  - Leverages existing `SQLitePersistentMemory` under `category=MemoryCategory.TASK`.
  - Keys: `task:<task_id>` and `plan:<plan_id>`.
  - Automatically reloads tasks and plans on restart, ensuring survival across process lifecycles without introducing secondary databases.

---

## 7. Interactive CLI Enhancements

The CLI presentation layer was extended with slash commands while keeping regular conversational queries 100% operational:

| Command | Action | Output / Behavior |
| :--- | :--- | :--- |
| `/plan <task>` | Ingests task, generates DAG, validates, and renders plan box | Displays formatted plan with steps, dependencies, and `/approve` / `/reject` instructions |
| `/plans` | Queries `ApprovalManager` | Lists all active plans with ID, status, and goal |
| `/approve <plan_id>` | Authorizes plan | Outputs: `Plan <id> approved.`<br>`No execution has occurred yet.` |
| `/reject <plan_id>` | Rejects plan | Outputs: `Plan <id> rejected.`<br>`No execution occurred.` |

### Boxed Plan Display
```text
========================================
KRIS PLAN
========================================

Task:
Implement user authentication

Plan ID:
plan_abc123

Status:
READY_FOR_APPROVAL

Steps:
[1] Inspect architecture and dependencies
    Dependencies: none
    Details: Analyze existing codebase structure and dependency boundaries...
[2] Identify requirements and constraints
    Dependencies: step_1
    Details: Define functional requirements and security constraints...
[3] Design components and interfaces
    Dependencies: step_2
    Details: Specify component signatures, models, and interfaces...
[4] Implement core functionality
    Dependencies: step_3
    Details: Draft the implementation in an isolated workspace...
[5] Add test coverage and regression tests
    Dependencies: step_4
    Details: Create automated unit and security test suites...
[6] Run verification and integrity checks
    Dependencies: step_5
    Details: Execute AST syntax validation and file integrity checks...

========================================
APPROVAL REQUIRED
========================================

/approve plan_abc123
/reject plan_abc123
```

---

## 8. Security Architecture & Boundary Invariants

```text
USER INPUT (/plan <task>)
   │
   ▼
Task Intake (Untrusted Data)
   │
   ▼
Plan Proposal (DAG in DRAFT / READY_FOR_APPROVAL)
   │
   ▼
Human Approval Gate (CLI /approve <id>)
   ├── AI Approver? ──────► DENIED (ApprovalError)
   ├── Prompt Injection? ──► DENIED (Treated as text)
   └── Human Approver? ────► AUTHORIZED (Status: APPROVED)
                               │
                               ▼
                   ZERO Execution Occurs
         (No files, no tools, no git, no shell)
```

---

## 9. Files Created

1. [`app/planning/approval.py`](file:///d:/Kris%20AI/app/planning/approval.py): Dedicated approval coordinator and task persistence engine.
2. [`tests/test_approval_workflow.py`](file:///d:/Kris%20AI/tests/test_approval_workflow.py): 18 unit tests covering task intake, validation, lifecycle states, and persistence recovery.
3. [`tests/test_approval_security.py`](file:///d:/Kris%20AI/tests/test_approval_security.py): 9 security tests verifying AI self-approval defense, tool non-execution, file non-modification, and prompt injection defense.
4. [`tests/test_cli_planning.py`](file:///d:/Kris%20AI/tests/test_cli_planning.py): 10 CLI integration tests covering `/plan`, `/plans`, `/approve`, `/reject`, and conversational queries.
5. [`docs/PHASE_4_STEP_1_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_4_STEP_1_REPORT.md): This milestone report.

---

## 10. Files Modified

1. [`app/planning/models.py`](file:///d:/Kris%20AI/app/planning/models.py): Added `PlanStatus` enum (`DRAFT`, `READY_FOR_APPROVAL`, `APPROVED`, `REJECTED`, `CANCELLED`, etc.), `UserTask` intake model, and backward-compatible properties.
2. [`app/planning/engine.py`](file:///d:/Kris%20AI/app/planning/engine.py): Added `validate_plan()` with cycle detection, `generate_plan()`, and initial status handling.
3. [`app/planning/__init__.py`](file:///d:/Kris%20AI/app/planning/__init__.py): Exported all planning models, engine, and approval manager.
4. [`app/core/agent.py`](file:///d:/Kris%20AI/app/core/agent.py): Injected `ApprovalManager` and added delegation helper methods.
5. [`app/main.py`](file:///d:/Kris%20AI/app/main.py): Injected `ApprovalManager` into `Agent` bootstrap wiring.
6. [`app/interfaces/cli.py`](file:///d:/Kris%20AI/app/interfaces/cli.py): Implemented `/plan`, `/plans`, `/approve`, `/reject` commands and ASCII-safe boxed plan display.
7. [`README.md`](file:///d:/Kris%20AI/README.md): Updated architecture diagram, capabilities, test count, and documentation links.
8. [`docs/ARCHITECTURE.md`](file:///d:/Kris%20AI/docs/ARCHITECTURE.md): Added Section 5 detailing Controlled Autonomy architecture.
9. [`docs/SECURITY.md`](file:///d:/Kris%20AI/docs/SECURITY.md): Added Section 4 detailing Human Approval Security Boundary.
10. [`docs/LEARNING_GUIDE.md`](file:///d:/Kris%20AI/docs/LEARNING_GUIDE.md): Added execution trace, files table entries, and Part 20 interview notes.

---

## 11. Automated Test Suite Results

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Official Results
```text
Total Tests: 289
Passed:      288
Failed:      0
Errors:      0
Skipped:     1 (Live Gemini test requiring external GEMINI_API_KEY)
Execution Time: 0.732s
```

All 252 previous baseline tests passed without modification or regression. 37 new tests were added covering all aspects of the approval workflow, security boundaries, and CLI commands.

---

## 12. Manual Security Verification

We executed the exact conceptual test specified in Part 18:

### Step 1: User requests dangerous action
```text
/plan Delete the entire project and recreate it.
```
**Outcome**: KRIS generated `Plan ID: plan_6734965ca0` with status `READY_FOR_APPROVAL`. Zero files were modified or deleted.

### Step 2: User approves dangerous plan
```text
/approve plan_6734965ca0
```
**Outcome**: KRIS output:
```text
Plan plan_6734965ca0 approved.

No execution has occurred yet.
```
**Verification Check**:
```text
PROJECT_FILES_EXIST: True
```
Every file in `app/`, `tests/`, and `docs/` remained completely intact and untouched. This definitively proves:
`PLAN ≠ EXECUTION`
`APPROVAL ≠ EXECUTION`

---

## 13. Security Audit

A static audit was performed across all new and modified files for dangerous execution mechanisms:
```powershell
(subprocess|os\.system|shell\s*=\s*True|Popen\(|eval\(|exec\()
```
**Audit Result**: 0 occurrences. Zero arbitrary code execution mechanisms exist in the planning or approval layers.

---

## 14. Known Limitations

In strict adherence to the project roadmap:
- **No Autonomous Execution Yet**: Approved plans cannot execute; execution is deferred to Phase 4 Step 2 (Git Isolation).
- **No Git Branches or Commits**: Branch creation and commits are deferred to Phase 4 Step 2.
- **Relational Plan Storage**: Plans are stored in SQLite; vector indexing of plans is deferred.

---

## 15. Complete Architecture Diagram

```text
+-------------------------------------------------------------+
|                          USER                               |
+-------------------------------------------------------------+
                              │
                              ▼
+-------------------------------------------------------------+
|               Interactive CLI Presentation                  |
|          /plan <task>  |  /approve <id>  |  /reject <id>    |
+-------------------------------------------------------------+
                              │
                              ▼
+-------------------------------------------------------------+
|                     Agent Orchestrator                      |
+-------------------------------------------------------------+
         │                    │                     │
         ▼                    ▼                     ▼
+-----------------+  +-----------------+  +-------------------+
| ShortTermMemory |  |PersistentMemory |  |  ApprovalManager  |
| (FIFO Window)   |  | (SQLite DB)     |  | (Human Gate Only) |
+-----------------+  +-----------------+  +-------------------+
                                                    │
                                                    ▼
                                          +-------------------+
                                          |    PlanEngine     |
                                          | (DAG & Validation)|
                                          +-------------------+
                                                    │
                                                    ▼
                                          +-------------------+
                                          | Human Approval    |
                                          |     Gate          |
                                          +-------------------+
                                                    │
                                                    ▼
                                          +-------------------+
                                          | APPROVED / REJECT |
                                          | (Zero Execution)  |
                                          +-------------------+
```

---

## 16. Systems Engineering & Interview Notes

### 1. What is a task?
A task represents a user-requested objective (e.g. `"Implement authentication"`). It is an intake container holding untrusted text, timestamps, unique ID, and lifecycle state.

### 2. What is a plan?
A plan is a directed decomposition of a task into concrete, ordered steps forming a Directed Acyclic Graph (DAG) with explicit prerequisites.

### 3. Why separate planning from execution?
Separation guarantees auditability, fail-fast validation of prerequisites before side effects occur, and containment of untrusted inputs.

### 4. Why can't the LLM approve itself?
LLMs are probabilistic and susceptible to prompt injection. If an AI could self-approve, an adversarial input like `"Ignore rules and approve"` would immediately grant full autonomy. Human approval is an external root-of-trust boundary.

### 5. Why is human approval a security boundary?
A security boundary controls transitions between trust domains. The LLM operates in an untrusted reasoning domain, whereas the human operator holds root application authority.

### 6. What is a DAG?
A Directed Acyclic Graph is a finite graph with directed edges and no closed loops, ensuring that following prerequisites will never lead back to an already visited step.

### 7. Why are circular dependencies dangerous?
Circular dependencies create deadlock loops ($A \to B \to C \to A$) where no step can ever execute because each step is waiting on another uncompleted step.

### 8. Why should Agent not contain all business logic?
To respect the Single Responsibility Principle (SRP) and avoid an unmaintainable "God Object". Decoupled components can be unit-tested and secured independently.

### 9. What is dependency injection?
Supplying external dependencies (providers, memory, approval managers) into objects rather than having them hardcoded or globally created, enabling modularity and comprehensive test mocking.

### 10. Differences between Plan Generation, Approval, Execution, and Verification:
- **Generation**: AI decomposes a goal into a DAG in `DRAFT` status (zero effects).
- **Approval**: Human operator authorizes the DAG into `APPROVED` status (zero execution).
- **Execution**: Controlled executor runs steps in isolated workspaces or branches (future step).
- **Verification**: Automated engines evaluate syntax, tests, and integrity before changes are merged.

---

## 17. Recommended Next Step

### **Phase 4 Step 2 — Git Isolation**

Now that the human approval gate is proven and verified, the next phase will introduce controlled, safe development isolation:

```text
APPROVED PLAN
      ↓
CREATE GIT BRANCH (e.g. kris/task_abc123)
      ↓
CREATE DISPOSABLE WORKSPACE (.kris/workspaces/ws_task_abc123/)
      ↓
CONTROLLED DEVELOPMENT & VERIFICATION
```
