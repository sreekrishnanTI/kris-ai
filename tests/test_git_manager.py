"""Unit and security tests for GitManager abstraction (Phase 4 Step 2).

Verifies safe repository status inspection, deterministic branch naming,
branch creation, worktree mounting, and main branch protection.
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

import git

from app.core.config import PROJECT_ROOT
from app.git.exceptions import (
    BranchExistsError,
    BranchNameInvalidError,
    MainBranchProtectionError,
    RepositoryNotFoundError,
    WorktreeError,
)
from app.git.manager import GitManager


class TestGitManager(unittest.TestCase):
    """Test suite covering GitManager operations and safety constraints."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="kris_git_test_")
        self.repo_dir = Path(self.temp_dir) / "repo"
        self.repo_dir.mkdir(parents=True, exist_ok=True)

        # Initialize a test git repository with an initial commit
        self.repo = git.Repo.init(self.repo_dir)
        init_file = self.repo_dir / "README.md"
        init_file.write_text("# Test Repo\n", encoding="utf-8")
        self.repo.index.add(["README.md"])
        self.repo.index.commit("Initial commit")

        self.git_manager = GitManager(project_root=self.repo_dir)

    def tearDown(self) -> None:
        try:
            self.repo.close()
        except Exception:
            pass
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_detect_repository_success_and_failure(self) -> None:
        """Verify detect_repository identifies valid git repo and rejects non-git directory."""
        self.assertTrue(self.git_manager.detect_repository())

        non_git_dir = Path(self.temp_dir) / "empty_dir"
        non_git_dir.mkdir(parents=True, exist_ok=True)
        bad_manager = GitManager(project_root=non_git_dir)
        self.assertFalse(bad_manager.detect_repository())

        with self.assertRaises(RepositoryNotFoundError):
            bad_manager.get_repository()

    def test_get_repository_status_clean(self) -> None:
        """Verify clean repository reports is_clean=True with correct branch."""
        status = self.git_manager.get_repository_status()
        self.assertTrue(status.is_clean)
        self.assertFalse(status.has_untracked_files)
        self.assertFalse(status.has_modified_files)
        self.assertFalse(status.has_staged_files)
        self.assertIn("clean", status.uncommitted_summary.lower())

    def test_get_repository_status_dirty_untracked(self) -> None:
        """Verify untracked files report is_clean=False with summary."""
        untracked = self.repo_dir / "untracked.txt"
        untracked.write_text("user notes", encoding="utf-8")

        status = self.git_manager.get_repository_status()
        self.assertFalse(status.is_clean)
        self.assertTrue(status.has_untracked_files)
        self.assertIn("1 untracked file(s)", status.uncommitted_summary)

    def test_get_repository_status_dirty_modified(self) -> None:
        """Verify modified files report is_clean=False with summary."""
        readme = self.repo_dir / "README.md"
        readme.write_text("# Modified\n", encoding="utf-8")

        status = self.git_manager.get_repository_status()
        self.assertFalse(status.is_clean)
        self.assertTrue(status.has_modified_files)
        self.assertIn("1 modified file(s)", status.uncommitted_summary)

    def test_branch_name_generation(self) -> None:
        """Verify deterministic branch name generation from task identifiers."""
        self.assertEqual(
            self.git_manager.generate_branch_name("task_8f31c2"),
            "kris/task_task_8f31c2",
        )
        self.assertEqual(
            self.git_manager.generate_branch_name("8f31c2"),
            "kris/task_8f31c2",
        )

    def test_branch_name_validation(self) -> None:
        """Verify valid branch names succeed and invalid names raise BranchNameInvalidError."""
        valid_names = [
            "kris/task_123",
            "kris/task_auth-feature",
            "kris/task_refactor_db_99",
        ]
        for name in valid_names:
            with self.subTest(name=name):
                # Should not raise
                self.git_manager.validate_branch_name(name)

        invalid_names = [
            "",
            "main",
            "master",
            "feature/my-branch",
            "kris/task_../../evil",
            "kris/task_foo;rm -rf",
            "kris/task_--force",
            "kris/task_test & bad",
            "kris/task_test|pipe",
            "kris/task_test\\backslash",
        ]
        for name in invalid_names:
            with self.subTest(name=name):
                with self.assertRaises(BranchNameInvalidError):
                    self.git_manager.validate_branch_name(name)

    def test_create_branch_and_collision_prevention(self) -> None:
        """Verify branch creation succeeds and duplicate creation raises BranchExistsError."""
        branch_name = "kris/task_test_create"
        created = self.git_manager.create_branch(branch_name)
        self.assertEqual(created, branch_name)
        self.assertTrue(self.git_manager.branch_exists(branch_name))

        # Collision check: cannot re-create existing branch
        with self.assertRaises(BranchExistsError):
            self.git_manager.create_branch(branch_name)

    def test_main_branch_protection(self) -> None:
        """Verify main and master branches cannot be deleted under any circumstances."""
        for branch in ["main", "master", "develop", "HEAD", "refs/heads/master"]:
            with self.subTest(branch=branch):
                with self.assertRaises(MainBranchProtectionError):
                    self.git_manager.delete_branch(branch, force=True)

    def test_delete_branch_success(self) -> None:
        """Verify non-protected task branches can be deleted cleanly."""
        branch_name = "kris/task_delete_me"
        self.git_manager.create_branch(branch_name)
        self.assertTrue(self.git_manager.branch_exists(branch_name))

        self.git_manager.delete_branch(branch_name, force=True)
        self.assertFalse(self.git_manager.branch_exists(branch_name))

    def test_worktree_lifecycle(self) -> None:
        """Verify creating, listing, and removing a Git worktree."""
        branch_name = "kris/task_worktree_test"
        self.git_manager.create_branch(branch_name)

        wt_dir = Path(self.temp_dir) / "worktree_dir"
        wt_path = self.git_manager.create_worktree(wt_dir, branch_name)

        self.assertTrue(wt_path.exists())
        self.assertTrue((wt_path / "README.md").exists())

        worktrees = self.git_manager.list_worktrees()
        self.assertGreaterEqual(len(worktrees), 2)
        paths = [w["path"].replace("\\", "/").lower() for w in worktrees]
        self.assertIn(str(wt_dir).replace("\\", "/").lower(), paths)

        # Remove worktree
        self.git_manager.remove_worktree(wt_path, force=True)
        self.assertFalse(wt_path.exists())


if __name__ == "__main__":
    unittest.main()
