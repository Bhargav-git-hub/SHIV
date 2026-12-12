import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from shiv import knowledge, setup as shiv_setup, vscode
from shiv.runner import stages
from tests import isolation_incidental


GUARD = Path(shiv_setup.__file__).resolve().parents[1] / "scripts" / "check_clean.py"


class TemporaryFiles(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.home = self.root / "runtime"

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


@isolation_incidental
class GitTests(TemporaryFiles):
    def setUp(self):
        super().setUp()
        git = shutil.which("git")
        if git is None:
            self.skipTest("git is required")
        self.git_executable = git
        self.repo = self.root / "repo"
        self.repo.mkdir()
        account = self.root / "account"
        account.mkdir()
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_")
        }
        self.env.update(
            HOME=str(account),
            XDG_CONFIG_HOME=str(account),
            SHIV_HOME=str(self.home),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
        )
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        self.git("config", "user.name", "Shiv Test")
        self.git("config", "user.email", "shiv-test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "tag.gpgsign", "false")

    def git(self, *args):
        return subprocess.run(
            [self.git_executable, "-C", str(self.repo), *args],
            env=self.env, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit_file(self, path, contents):
        self.write(f"repo/{path}", contents)
        self.git("add", "--", path)
        self.git("commit", "-qm", "Update fixture")
        return self.git("rev-parse", "HEAD")

    def test_history_rejects_denylisted_text_in_deleted_file(self):
        self.write("runtime/denylist.txt", "shivfixtureterm\n")
        self.commit_file("notes.md", "Fixture text: shivfixtureterm\n")
        self.git("rm", "--", "notes.md")
        self.git("commit", "-qm", "Remove fixture notes")
        result = subprocess.run(
            [sys.executable, str(GUARD), "--history", "refs/heads/main"],
            cwd=self.repo, env=self.env, capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("notes.md", result.stderr)
        self.assertIn("denylisted", result.stderr)

    def test_export_checks_and_bundles_the_requested_branch(self):
        clean_tip = self.commit_file("README.md", "Clean fixture\n")
        self.git("branch", "release", clean_tip)
        self.write("runtime/denylist.txt", "shivfixtureterm\n")
        self.commit_file("notes.md", "Fixture text: shivfixtureterm\n")
        self.git("tag", "release")
        scripts = self.repo / "scripts"
        scripts.mkdir()
        shutil.copyfile(GUARD, scripts / "check_clean.py")
        bundle = self.root / "release.bundle"
        with mock.patch.dict(os.environ, self.env, clear=True):
            with mock.patch.object(shiv_setup, "REPO_ROOT", self.repo):
                result = shiv_setup.export(bundle, branch="release")
        self.assertEqual(result["refs"], ["refs/heads/release"])
        self.assertEqual(result["commit"], clean_tip)
        self.assertEqual(
            self.git("bundle", "list-heads", str(bundle)),
            f"{clean_tip} refs/heads/release",
        )

    @isolation_incidental
    def test_worktree_uses_base_and_refuses_dirty_removal(self):
        base = self.commit_file("README.md", "Base\n")
        self.commit_file("README.md", "Later tip\n")
        worktree_root = self.root / "worktrees"
        worktree_root.mkdir()
        adapter = {
            "repo": str(self.repo),
            "worktree_root": str(worktree_root),
            "base_sha": base,
        }
        with mock.patch.dict(os.environ, self.env, clear=True):
            created = stages.make_worktree(adapter, "review/task", "task-1")
            path = Path(created["path"])
            self.assertEqual(created["task"], "task-1")
            self.assertEqual(created["base_sha"], base)
            self.assertEqual(path.parent, worktree_root)
            readme = path / "README.md"
            self.assertEqual(readme.read_text(encoding="utf-8"), "Base\n")
            readme.write_text("Local edit\n", encoding="utf-8")
            with self.assertRaises(stages.StageError):
                stages.remove_worktree(adapter, str(path))
            self.assertEqual(readme.read_text(encoding="utf-8"), "Local edit\n")
            readme.write_text("Base\n", encoding="utf-8")
            stages.remove_worktree(adapter, str(path))
            self.assertFalse(path.exists())


class KnowledgeTests(TemporaryFiles):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.multiple(
            knowledge, SHIV_HOME=self.home,
            INDEX=self.home / "knowledge" / "index.json",
        ))

    def configure(self, *sources):
        self.write("runtime/config.json", json.dumps({"knowledge": sources}))

    def test_policy_precedes_reference_and_brief_uses_current_hash(self):
        reference = self.write("docs/a-reference.md", "# Reference\n")
        policy = self.write("docs/z-policy.md", "# Policy\nVerified 2020-01-01\n")
        self.configure(
            {"glob": str(reference), "kind": "reference"},
            {"glob": str(policy), "kind": "policy", "required": True},
        )
        knowledge.build(today=dt.date(2020, 1, 1))
        updated = b"# Policy\nVerified 2020-01-01\nUpdated text\n"
        policy.write_bytes(updated)
        report = knowledge.check(today=dt.date(2020, 3, 1))
        self.assertIn(str(policy), report["changed"])
        self.assertIn(str(policy), [item["path"] for item in report["stale_markers"]])
        _, used = knowledge.brief()
        self.assertEqual([item["path"] for item in used], [str(policy), str(reference)])
        self.assertEqual(used[0]["sha256"], hashlib.sha256(updated).hexdigest())

    def test_overlapping_sources_preserve_required_status(self):
        policy = self.write("docs/policy.md", "# Policy\n")
        self.configure(
            {"glob": str(policy), "kind": "policy"},
            {"glob": str(policy), "kind": "policy", "required": True},
        )
        knowledge.build()
        policy.unlink()
        with self.assertRaises(knowledge.KnowledgeError):
            knowledge.brief()

    def test_links_stay_within_the_originating_source_root(self):
        first = self.write(
            "first/index.md",
            "# First\n[Local](local.md)\n[Other](../second/extra.md)\n",
        )
        local = self.write("first/local.md", "# Local reference\n")
        second = self.write("second/index.md", "# Second\n")
        extra = self.write("second/extra.md", "# Extra reference\n")
        self.configure(
            {"glob": str(first), "root": str(first.parent)},
            {"glob": str(second), "root": str(second.parent)},
        )
        knowledge.build()
        _, used = knowledge.brief(linked=True)
        paths = {item["path"] for item in used}
        self.assertIn(str(local), paths)
        self.assertIn(str(second), paths)
        self.assertNotIn(str(extra), paths)


class SetupAndWorkspaceTests(TemporaryFiles):
    def test_setup_check_leaves_missing_runtime_and_hooks_untouched(self):
        repo = self.root / "repo"
        hooks = repo / ".git" / "hooks"
        hooks.mkdir(parents=True)
        git = shutil.which("git")
        with mock.patch.multiple(shiv_setup, SHIV_HOME=self.home, REPO_ROOT=repo):
            with mock.patch.object(
                shiv_setup.shutil, "which",
                side_effect=lambda name: git if name == "git" else None,
            ):
                rows = shiv_setup.setup(check=True)
        status = {row["step"]: row["status"] for row in rows}
        self.assertEqual(status["runtime folder"], "missing")
        self.assertFalse(self.home.exists())
        self.assertEqual(list(hooks.iterdir()), [])

    def test_workspace_shows_the_latest_creation_at_a_reused_path(self):
        records = self.root / "records"
        path = self.root / "worktrees" / "feature-one"
        path.mkdir(parents=True)
        events = [
            ("adapter_bound", {"records": str(records)}),
            ("worktree_created", {"path": str(path), "branch": "feature/one"}),
            ("worktree_removed", {"path": str(path)}),
            ("worktree_created", {"path": str(path), "branch": "feature-one"}),
        ]

        def read_events(run_id, kind=None):
            self.assertEqual(run_id, "run-test")
            return [
                {"kind": event, "type": event, "seq": seq, "data": data}
                for seq, (event, data) in enumerate(events)
                if kind is None or kind == event
            ]

        store = SimpleNamespace(events=read_events)
        with mock.patch.object(vscode.subprocess, "Popen") as launch:
            result = vscode.open_run("run-test", launch=False, store=store)
        launch.assert_not_called()
        document = json.loads(Path(result["workspace"]).read_text(encoding="utf-8"))
        folders = [folder for folder in document["folders"] if folder["path"] == str(path)]
        self.assertEqual(len(folders), 1)
        self.assertNotIn("feature/one", folders[0]["name"])
        self.assertEqual(document["settings"]["task.allowAutomaticTasks"], "off")


if __name__ == "__main__":
    unittest.main()
