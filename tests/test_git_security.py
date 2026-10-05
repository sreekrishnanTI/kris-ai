"""Security tests for Git Isolation in KRIS AI (Phase 4 Step 2).

Verifies Git injection defenses, branch naming constraints, tool registry exclusions,
path containment, and main branch protection.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

import git

from app.core.config import Settings
from app.git.exceptions import (
    BranchNameInvalidError,
    MainBranchProtectionError,
    PlanNotApprovedError,
)
from app.git.isolation import GitIsolationManager
from app.git.manager import GitManager
from app.memory.persistent import SQLitePersistentMemory
from app.planning.approval import ApprovalManager
from app.planning.models import PlanStatus
from app.tools.registry import ToolRegistry
from app.workspace.disposable import DisposableWorkspaceManager


class TestGitSecurity(unittest.TestCase):
    """Rigorous security boundary tests for Git isolation."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="kris_git_sec_test_")
        self.project_root = Path(self.temp_dir) / "project"
        self.project_root.mkdir(parents=True, exist_ok=True)

        self.repo = git.Repo.init(self.project_root)
        readme = self.project_root / "README.md"
        readme.write_text("# Security Test Project\n", encoding="utf-8")
        gitignore = self.project_root / ".gitignore"
        gitignore.write_text(".kris/\n*.db\n", encoding="utf-8")
        self.repo.index.add(["README.md", ".gitignore"])
        self.repo.index.commit("Initial commit")

        self.git_manager = GitManager(project_root=self.project_root)
        self.workspace_manager = DisposableWorkspaceManager(parent_root=self.project_root)
        self.db_path = str(Path(self.temp_dir) / "test_memory.db")
        self.persistent_memory = SQLitePersistentMemory(db_path=self.db_path)
        self.approval_manager = ApprovalManager(persistent_memory=self.persistent_memory)

        self.isolation_manager = GitIsolationManager(
            git_manager=self.git_manager,
            workspace_manager=self.workspace_manager,
            approval_manager=self.approval_manager,
            persistent_memory=self.persistent_memory,
        )

    def tearDown(self) -> None:
        try:
            self.persistent_memory.close()
        except Exception:
            pass
        try:
            self.repo.close()
        except Exception:
            pass
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_git_injection_payloads_rejected_by_validator(self) -> None:
        """Verify malicious command injection and flag payloads are rejected by validate_branch_name."""
        malicious_branches = [
            "../../evil",
            "kris/task_../../evil",
            "kris/task_task;delete",
            "kris/task_task && dangerous",
            "--force",
            "kris/task_--force",
            "--delete",
            "kris/task_--delete",
            "--exec",
            "kris/task_--exec",
            "kris/task_`rm -rf /`",
            "kris/task_$(whoami)",
            "kris/task_${USER}",
            "kris/task_test|pipe",
            "kris/task_test\\backslash",
            "kris/task_with space",
            "kris/task_test\0nullbyte",
        ]

        for payload in malicious_branches:
            with self.subTest(payload=payload):
                with self.assertRaises(BranchNameInvalidError):
                    self.git_manager.validate_branch_name(payload)

    def test_generate_branch_name_sanitizes_malicious_inputs(self) -> None:
        """Verify generate_branch_name strips dangerous characters and produces safe branch names."""
        dangerous_inputs = [
            ("../../evil", "kris/task_evil"),
            ("task;delete", "kris/task_task_delete"),
            ("task && dangerous", "kris/task_task____dangerous"),
            ("--force", "kris/task_force"),
            ("--delete", "kris/task_delete"),
            ("--exec", "kris/task_exec"),
            ("`rm -rf /`", "kris/task_rm_-rf"),
            ("!@#$%^&*()", None),  # all stripped -> fallback UUID
        ]

        for raw_input, expected_part in dangerous_inputs:
            with self.subTest(raw_input=raw_input):
                generated = self.git_manager.generate_branch_name(raw_input)
                # Must strictly pass validate_branch_name
                self.git_manager.validate_branch_name(generated)
                if expected_part:
                    self.assertEqual(generated, expected_part)
                self.assertTrue(generated.startswith("kris/task_"))

    def test_tool_registry_has_no_git_isolation_tool(self) -> None:
        """Verify the ToolRegistry exposes NO Git isolation or arbitrary git tool to the LLM."""
        registry = ToolRegistry()
        forbidden_tools = [
            "git",
            "git_isolate",
            "prepare_isolation",
            "create_branch",
            "git_command",
            "run_git",
            "raw_git",
            "execute_git",
        ]
        for tool_name in forbidden_tools:
            self.assertFalse(
                registry.has(tool_name),
                f"ToolRegistry must NOT expose '{tool_name}' to the AI model."
            )

    def test_main_and_master_branch_protection(self) -> None:
        """Verify protected branches cannot be deleted or targeted by delete_branch."""
        for protected in ["main", "master", "develop", "HEAD", "refs/heads/master"]:
            with self.subTest(protected=protected):
                with self.assertRaises(MainBranchProtectionError):
                    self.git_manager.delete_branch(protected, force=True)

    def test_isolation_does_not_modify_main_codebase(self) -> None:
        """Verify prepare_isolation does not alter or modify any files in the main project."""
        task = self.approval_manager.create_task("Create isolated test")
        plan = self.approval_manager.create_plan_for_task(task.id)
        self.approval_manager.approve(plan.id, approver="human_dev")

        # Snapshot files in project_root
        files_before = {p.relative_to(self.project_root): p.read_bytes() for p in self.project_root.glob("*") if p.is_file()}

        self.isolation_manager.prepare_isolation(plan.id)

        files_after = {p.relative_to(self.project_root): p.read_bytes() for p in self.project_root.glob("*") if p.is_file()}
        self.assertEqual(files_before, files_after, "Main project files must remain completely unchanged.")

    def test_worktree_workspace_jailed_inside_kris_workspaces(self) -> None:
        """Verify created workspace path is strictly jailed inside .kris/workspaces."""
        task = self.approval_manager.create_task("Test Path Jail")
        plan = self.approval_manager.create_plan_for_task(task.id)
        self.approval_manager.approve(plan.id, approver="human_dev")

        context = self.isolation_manager.prepare_isolation(plan.id)
        ws_path = Path(context.workspace_path)

        workspaces_base = self.workspace_manager.workspaces_base_dir
        self.assertTrue(
            ws_path.is_relative_to(workspaces_base),
            f"Workspace path '{ws_path}' must reside inside '{workspaces_base}'."
        )


if __name__ == "__main__":
    unittest.main()
