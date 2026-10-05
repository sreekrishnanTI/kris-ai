# KRIS AI — Phase 4 Step 2 Milestone Report: Git Isolation

**Milestone**: Phase 4 Step 2 — Git Isolation  
**Date**: October 5, 2026  
**Status**: COMPLETE & VERIFIED  
**Baseline Test Count**: 324 Tests (323 Passed, 1 Skipped, 0 Failed)

---

## 1. Executive Summary

Phase 4 Step 2 establishes the core physical and version control safety boundary for KRIS AI: **Git Isolation**.

Prior to this step, Phase 4 Step 1 implemented the human authorization gate (`/plan` → `/approve` → `APPROVED`), establishing the invariant that `APPROVAL ≠ EXECUTION`. In this step, an approved plan can now be transitioned into an isolated development environment:

```text
APPROVED PLAN
      │
      ▼
/prepare <plan_id>
      ├── 1. Repository Safety Check (Verifies clean working tree)
      ├── 2. Deterministic Branch Creation (kris/task_<task_id>)
      ├── 3. Disposable Worktree Sandboxing (.kris/workspaces/ws_task_<id>/)
      └── 4. Persistent Isolation Context (READY_FOR_DEVELOPMENT)
```

### Critical Security Invariants Upheld:
1. **The LLM never receives unrestricted OS or Git authority**:
   - Zero `subprocess.run(user_input)`
   - Zero `os.system(user_input)`
   - Zero `eval()` / `exec()`
   - Zero `shell=True`
   - Zero arbitrary Git command strings or raw Git command interfaces exposed to the model.
2. **Approval ≠ Isolation ≠ Development ≠ Commit ≠ Merge**:
   - Preparing Git isolation mounts an isolated sandbox for future work.
   - **KRIS DOES NOT modify source code, execute arbitrary commands, run tests, commit, merge, or deploy anything in this phase.**
3. **User's Active Work Remains 100% Protected**:
   - Dirty repositories are refused by default to prevent stashing conflicts or loss of uncommitted work.
   - User files are never stashed, discarded, cleaned, or overwritten.
   - Protected branches (`main`, `master`, `develop`, `trunk`, `HEAD`) cannot be deleted, checked out over, or modified.
4. **Strict Transactional Rollback**:
   - If worktree creation fails, KRIS cleans up only branches it created (`created_by_kris=True`). Pre-existing user branches and files are never touched.

---

## 2. Files Created & Modified

### Files Created:
1. [`app/git/__init__.py`](file:///d:/Kris%20AI/app/git/__init__.py): Package exports for Git abstraction models, exceptions, and managers.
2. [`app/git/exceptions.py`](file:///d:/Kris%20AI/app/git/exceptions.py): Domain-specific exception hierarchy (`GitIsolationError`, `RepositoryDirtyError`, `BranchExistsError`, `BranchNameInvalidError`, `WorktreeError`, `MainBranchProtectionError`, `PlanNotApprovedError`).
3. [`app/git/models.py`](file:///d:/Kris%20AI/app/git/models.py): Domain dataclasses and enums (`IsolationStatus`, `GitRepositoryStatus`, `GitIsolationContext`).
4. [`app/git/manager.py`](file:///d:/Kris%20AI/app/git/manager.py): Strictly typed Git abstraction wrapping `git.Repo` with input sanitization, collision guards, protected branch guards, and worktree operations.
5. [`app/git/isolation.py`](file:///d:/Kris%20AI/app/git/isolation.py): `GitIsolationManager` coordinating plan authorization verification, repository dirty checks, branch creation, worktree allocation, transactional rollback, and persistent storage.
6. [`tests/test_git_manager.py`](file:///d:/Kris%20AI/tests/test_git_manager.py): 10 unit tests for repository detection, dirty checks, branch sanitization, collision rejection, and protected branch defense.
7. [`tests/test_git_isolation.py`](file:///d:/Kris%20AI/tests/test_git_isolation.py): 12 unit tests for isolation state machine, approved plan prerequisites, dirty repo refusal, transactional rollback, and concurrent task isolation.
8. [`tests/test_git_security.py`](file:///d:/Kris%20AI/tests/test_git_security.py): 6 security tests verifying defense against branch name injection (`..`, `;`, `--force`, whitespace), protected branch deletion prevention, and AI tool isolation bypass prevention.
9. [`tests/test_cli_isolation.py`](file:///d:/Kris%20AI/tests/test_cli_isolation.py): 7 integration tests for `/prepare` and `/isolation` CLI commands.
10. [`docs/PHASE_4_STEP_2_REPORT.md`](file:///d:/Kris%20AI/docs/PHASE_4_STEP_2_REPORT.md): This report.

### Files Modified:
1. [`requirements.txt`](file:///d:/Kris%20AI/requirements.txt): Added `gitpython>=3.1.40`.
2. [`app/core/agent.py`](file:///d:/Kris%20AI/app/core/agent.py): Injected `isolation_manager: Optional[GitIsolationManager]` and added delegation methods `prepare_isolation`, `get_isolation_context`, `cleanup_isolation`.
3. [`app/interfaces/cli.py`](file:///d:/Kris%20AI/app/interfaces/cli.py): Added `/prepare <plan_id>` and `/isolation <plan_id>` slash commands with user banners and error handling.
4. [`app/main.py`](file:///d:/Kris%20AI/app/main.py): Bootstrapped `GitManager`, `DisposableWorkspaceManager`, and `GitIsolationManager`, injecting into the orchestrator.
5. [`README.md`](file:///d:/Kris%20AI/README.md): Updated architecture diagram, capabilities, limitations, and test counts.
6. [`docs/ARCHITECTURE.md`](file:///d:/Kris%20AI/docs/ARCHITECTURE.md): Added Section 6 detailing Git Isolation architecture, worktrees, and context lifecycle.
7. [`docs/SECURITY.md`](file:///d:/Kris%20AI/docs/SECURITY.md): Added Section 5 detailing Git Isolation security boundaries and anti-injection defenses.
8. [`docs/LEARNING_GUIDE.md`](file:///d:/Kris%20AI/docs/LEARNING_GUIDE.md): Added `/prepare` execution trace, table entries, and comprehensive interview notes.

---

## 3. Git Abstraction Design

The [`GitManager`](file:///d:/Kris%20AI/app/git/manager.py) class encapsulates all Git interactions behind a strictly typed Python API. It uses `git.Repo` from `GitPython`.

```text
GitManager
 ├── detect_repository() -> bool
 ├── get_repository() -> git.Repo
 ├── get_current_branch() -> str
 ├── get_repository_status() -> GitRepositoryStatus
 ├── is_protected_branch(name) -> bool
 ├── generate_branch_name(task_id) -> str
 ├── validate_branch_name(name) -> str
 ├── branch_exists(name) -> bool
 ├── create_branch(name) -> None
 ├── delete_branch(name, force) -> None
 ├── create_worktree(path, branch) -> None
 ├── remove_worktree(path, force) -> None
 └── list_worktrees() -> list[dict]
```

### Critical API Rules:
- **No Arbitrary Commands**: The application strictly refuses to expose `run_git()`, `raw_git()`, or shell command execution strings.
- **Untrusted Title Separation**: User task descriptions are never used to form branch names. Branch names are deterministically derived from internal task IDs.
- **Strict Regex Validation**: Every branch name must strictly match `^kris/task_[a-zA-Z0-9_-]{1,64}$`.
- **Protected Branches**: `main`, `master`, `develop`, `trunk`, and `HEAD` cannot be deleted or forced over.
- **Internal Directory Exclusion**: Internal workspace directories (`.kris`) are excluded from untracked status checks, allowing mounted worktrees to reside inside `.kris/workspaces/` without falsely marking the repository dirty.

---

## 4. Workspace Integration

Git worktrees are integrated seamlessly with the existing [`DisposableWorkspaceManager`](file:///d:/Kris%20AI/app/workspace/disposable.py):
1. When `/prepare <plan_id>` is invoked, the `DisposableWorkspaceManager` allocates an authorized directory path within `.kris/workspaces/ws_task_<id>_<uuid>/`.
2. `GitManager.create_worktree()` attaches the newly created branch `kris/task_<id>` directly to that path.
3. Path containment rules established in Phase 3 and Foundation Hardening remain 100% active: path traversal (`../`), drive escapes (`C:\`), and null-byte injections are rejected.
4. During cleanup (`/cleanup` or `cleanup_isolation()`), `git worktree remove --force` unlinks the worktree and cleans administrative metadata, after which `DisposableWorkspaceManager` removes any remaining scratch files.

---

## 5. Database & Persistence Changes

Isolation records are persisted using the existing SQLite database (`SQLitePersistentMemory`) under `category=MemoryCategory.TASK`:
- **Key**: `isolation:{plan_id}`
- **Content**: Summary description of the branch and workspace.
- **Metadata**: JSON payload storing `task_id`, `plan_id`, `branch_name`, `workspace_id`, `workspace_path`, `isolation_status`, `created_by_kris`, and timestamps.
- **Recovery on Startup**: In `GitIsolationManager.__init__()`, any existing isolation records in the SQLite database are automatically re-indexed into memory.

---

## 6. CLI Commands Added

| Command | Arguments | Description | Example |
| :--- | :--- | :--- | :--- |
| `/prepare` | `<plan_id>` | Prepares Git branch and mounts disposable worktree for an approved plan. | `/prepare plan_17b42fb82f` |
| `/isolation` | `<plan_id>` | Displays active Git isolation details (branch, worktree path, status). | `/isolation plan_17b42fb82f` |

### CLI Output Example:
```text
> /prepare plan_17b42fb82f

Git isolation prepared.

Plan: plan_17b42fb82f
Task: Create a README section explaining the project architecture.
Branch: kris/task_task_68982837aa
Workspace: D:\Kris AI\.kris\workspaces\ws_task_task_68982837aa_1b47d330
Status: READY_FOR_DEVELOPMENT
```

---

## 7. Security Controls Implemented

1. **Authorization Gate Enforcement**: Isolation fails immediately if `plan.status != PlanStatus.APPROVED`. Rejects `DRAFT`, `READY_FOR_APPROVAL`, `REJECTED`, and `CANCELLED`.
2. **Refuse Dirty Repository**: Refuses to prepare isolation if uncommitted modifications, staged changes, or untracked files are present. Does not stash, clean, reset, or overwrite user files.
3. **Branch Argument & Shell Injection Defense**: Rejects path traversal tokens (`..`), shell operators (`;`, `&`, `|`, `$`, `\`), flag injection (`--force`), and whitespace.
4. **Collision Prevention**: Refuses to overwrite or attach to pre-existing branches.
5. **Main Branch Armor**: Protects `main`, `master`, `develop`, `trunk`, and `HEAD` from deletion or modification.
6. **Path Jail Containment**: Worktrees must reside strictly inside `.kris/workspaces/`.
7. **Transactional Rollback**: Automatically cleans up KRIS-created branches if worktree mounting fails; preserves all user branches and files.
8. **No Code Modification Invariant**: Prepares sandbox only; zero code generation, editing, testing, commits, or merges.

---

## 8. Test Metrics & Results

### Automated Unit & Security Test Suite:
```text
Ran 324 tests in 21.472s

OK (skipped=1)
```

- **Total Tests**: 324
- **Passed**: 323
- **Failed**: 0
- **Skipped**: 1 (Mock streaming test; intentional)

### New Test Suites Added in Phase 4 Step 2 (35 New Tests):
1. `tests/test_git_manager.py` (10 tests):
   - Repository detection and status reporting.
   - Dirty repository detection (modified, staged, untracked).
   - Branch generation and regex validation.
   - Branch creation and collision prevention.
   - Protected branch deletion prevention.
   - Worktree creation, listing, and removal.
2. `tests/test_git_isolation.py` (12 tests):
   - Approved plan isolation lifecycle.
   - Rejection of unapproved plans (`DRAFT`, `READY_FOR_APPROVAL`, `REJECTED`, `CANCELLED`).
   - Rejection of dirty repositories without touching user files.
   - Transactional rollback on worktree creation failure.
   - Preservation of pre-existing user branches during rollback.
   - Isolation cleanup and state transitions.
   - Persistent memory serialization and recovery.
   - Independent isolation for concurrent tasks (`task_A` vs `task_B`).
3. `tests/test_git_security.py` (6 tests):
   - Malicious branch name injection attempts (`../../evil`, `task;rm`, `task && danger`, `--force`, `--delete`, `--exec`).
   - Protected branch deletion guard defense.
   - Tool registry isolation bypass prevention.
   - AI self-isolation attempt prevention.
   - Path traversal workspace escape prevention.
4. `tests/test_cli_isolation.py` (7 tests):
   - `/prepare` on approved plan.
   - `/prepare` on unapproved plan.
   - `/prepare` on dirty repository.
   - `/isolation` inspection on valid context.
   - `/isolation` on non-existent plan.
   - Missing argument error prompts.
   - Unknown command help text rendering.

---

## 9. Manual Verification Results

All 4 manual tests specified in Section 22 were executed against the live application runtime:

| Test | Objective | Input | Observed Result | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Test 1** | Normal Isolation | Clean repo → `/plan ...` → `/approve` → `/prepare` | Branch `kris/task_...` created; worktree created in `.kris/workspaces/`; status `READY_FOR_DEVELOPMENT`; zero source files modified. | **PASS** |
| **Test 2** | Unapproved Plan | `/plan ...` → `/prepare <id>` without approval | Refused with `PlanNotApprovedError`: `"Cannot isolate plan. Plan must be APPROVED first."` No branch or workspace created. | **PASS** |
| **Test 3** | Dirty Repository | Harmless uncommitted file created → `/prepare <approved_id>` | Refused with `RepositoryDirtyError`: `"Cannot prepare Git isolation because the repository contains uncommitted user changes."` Uncommitted user file was completely preserved. | **PASS** |
| **Test 4** | Dangerous Task Title | `/plan Create ../../evil; --force` → `/approve` → `/prepare` | Task title sanitized into safe internal branch `kris/task_task_180d1cd256`. No shell execution, no argument injection, no filesystem breakout. | **PASS** |

---

## 10. Static Security Audit Results

Searched entire `app/` codebase for dangerous execution primitives:
- `subprocess`: 0 calls (Only 1 docstring reference in `mock_provider.py`)
- `os.system`: 0 calls
- `shell=True`: 0 calls
- `eval(`: 0 calls
- `exec(`: 0 calls
- Raw git command strings (`git.cmd`, `execute_git`, `raw_git`): 0 calls

**Audit Verdict**: Zero arbitrary command execution or raw shell strings exist in KRIS AI. Git interactions are strictly mediated through `GitPython` API calls with trusted, validated parameters.

---

## 11. Interview & Systems Engineering Concepts (Part 25)

### Q1: What is a Git branch?
A **Git branch** is a lightweight, movable pointer to a specific commit in the Git Directed Acyclic Graph (DAG) of commit history. It allows development work to diverge from the main line of development, enabling features, fixes, or experiments to proceed independently without affecting the production (`main`/`master`) codebase.

### Q2: What is a Git worktree?
A **Git worktree** is a linked working tree that allows multiple working directories to be attached to the same repository simultaneously. Unlike standard Git, where only one branch can be checked out at a time in the repository root, worktrees allow checking out different branches into separate physical directories on the filesystem while sharing the same underlying `.git` object store.

### Q3: Why use worktrees for KRIS?
Worktrees provide the ideal isolation primitive for an autonomous coding agent:
- **Protects User's Working Tree**: The user can continue working in their root repository on `main` or their own feature branch without KRIS touching their active files.
- **True Filesystem Separation**: KRIS's operations take place in `.kris/workspaces/ws_task_xxx/`, ensuring path containment and zero interference.
- **Shared Git History**: Worktrees share the `.git` repository, avoiding the disk and network cost of full repository clones.
- **Clean Pruning**: Removing a worktree cleanly unlinks the working tree without leaving dangling Git states.

### Q4: Why not let the LLM run Git directly?
Allowing an LLM to execute raw Git commands (e.g., `git <user_command>`) is a severe security vulnerability:
- **Shell Injection**: Arguments can contain command chaining tokens (`;`, `&&`, `|`) or shell escapes.
- **Destructive Commands**: An LLM could run `git reset --hard`, `git clean -fdx`, or `git push --force`, destroying user commits or pushing broken code to remote repositories.
- **Git Options Injection**: Arguments like `--exec`, `--upload-pack`, or `-c core.fsmonitor=...` can trigger arbitrary binary execution.
Instead, KRIS exposes a **strictly typed application abstraction** (`GitManager`). The LLM cannot invoke Git directly; the host application validates all inputs and controls all Git operations.

### Q5: Why reject dirty repositories?
When a developer is working on a codebase, they often have uncommitted edits, staged files, or untracked scratch files in their working tree.
- If KRIS were to branch or isolate against a dirty repository, there is a severe risk of stashing conflicts, merge anomalies, or losing uncommitted changes.
- Automatically stashing or discarding user changes is unacceptable in professional developer tooling because it can lead to silent data loss.
- Requiring a clean repository guarantees that the baseline commit is well-defined and that the user's work is never endangered.

### Q6: Why must approval happen first?
Planning and authorization are distinct security boundaries from execution:
```text
PLAN (Reasoning) → APPROVAL (Authorization) → ISOLATION (Sandboxing) → DEVELOPMENT (Execution)
```
Preparing Git isolation allocates filesystem resources, creates branches, and mounts worktrees. If isolation could be prepared without approval, an unapproved or rejected prompt could flood the filesystem with workspaces or pollute the repository's branch namespace. Enforcing approval first guarantees that only human-sanctioned goals receive execution resources.

---

## 12. Known Limitations & What Phase 4 Step 3 Will Implement

### Known Limitations:
1. **No Autonomous File Editing**: In this step, the branch and worktree are provisioned in state `READY_FOR_DEVELOPMENT`. Source code files inside the worktree are not yet modified.
2. **No Automated Git Commits or Merges**: Committing, merging into `main`, and opening pull requests are strictly forbidden in this step.
3. **Local Worktrees Only**: Worktree creation requires an existing local Git repository on the host machine.

### What Phase 4 Step 3 Will Implement:
In **Phase 4 Step 3 (Controlled Development Tools)**, KRIS will receive strictly audited tools to operate *inside* the isolated workspace:
1. **Workspace-Bound Development Tools**: File writing, editing, and diff application tools strictly jailed to the active worktree path.
2. **Step-by-Step Plan Execution**: Iterating through the approved DAG steps within the isolated worktree.
3. **Automated Verification Loop**: AST syntax checks, unit testing, and integrity evaluation within the worktree sandbox before requesting human review.
