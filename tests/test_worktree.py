"""Task worktrees run no project-defined code when created; the VS Code workspace lists them."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from shiv import vscode
from shiv.runner import stages
from shiv.runner.store import Store
from tests import isolation_incidental, outside_sandbox

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")


@isolation_incidental
class Worktrees(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        repo = root / "repo"
        repo.mkdir()
        self.marker = root / "ran"
        g = lambda *a: subprocess.run(["git", "-C", str(repo)] + list(a), check=True, env=ENV, capture_output=True)
        g("init", "-q", "-b", "main")
        (repo / ".gitattributes").write_text("*.txt filter=evil\n")
        (repo / "a.txt").write_text("x\n")
        g("add", "-A")
        g("commit", "-qm", "base")
        # a filter and a hook the repository defines: neither may run when Shiv makes a worktree
        g("config", "filter.evil.smudge", "touch %s; cat" % self.marker)
        hook = repo / ".git" / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\ntouch %s\n" % self.marker)
        hook.chmod(0o755)
        sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.ad = {"repo": str(repo), "base_sha": sha, "worktree_root": str(root / "wt"),
                   "records": str(root / "records"), "file": "a.json", "sha256": "x", "name": "t"}

    def test_creation_runs_no_filter_or_hook(self):
        wt = stages.make_worktree(self.ad, "shiv/task-1", "t1")
        self.assertTrue((Path(wt["path"]) / "a.txt").is_file())
        self.assertFalse(self.marker.exists())

    def test_bad_names_and_existing_paths_are_refused(self):
        for name in ("-x", "a..b", "bad name"):
            with self.subTest(name), self.assertRaises(stages.StageError):
                stages.make_worktree(self.ad, name, "t1")
        stages.make_worktree(self.ad, "shiv/task-2", "t1")
        with self.assertRaises(stages.StageError):
            stages.make_worktree(self.ad, "shiv/task-2", "t1")

    @isolation_incidental
    def test_removal_keeps_uncommitted_edits(self):
        wt = stages.make_worktree(self.ad, "shiv/task-3", "t1")
        (Path(wt["path"]) / "a.txt").write_text("owner edit\n")
        with self.assertRaisesRegex(stages.StageError, "uncommitted"):
            stages.remove_worktree(self.ad, wt["path"])
        self.assertEqual((Path(wt["path"]) / "a.txt").read_text(), "owner edit\n")

    @outside_sandbox("a nested sandbox")
    def test_clean_worktree_under_home_can_be_removed(self):
        # git resolves every parent folder; the sandbox must let it stat them without listing home
        import shutil
        root = Path(tempfile.mkdtemp(prefix="wt-test-", dir=Path.home())).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        repo = root / "repo"
        repo.mkdir()
        g = lambda *a: subprocess.run(["git", "-C", str(repo)] + list(a), check=True, env=ENV, capture_output=True,
                                      text=True).stdout.strip()
        g("init", "-q", "-b", "main")
        (repo / "a.txt").write_text("x\n")
        g("add", "-A")
        g("commit", "-qm", "b")
        ad = {"repo": str(repo), "base_sha": g("rev-parse", "HEAD"), "worktree_root": str(root / "wt")}
        wt = stages.make_worktree(ad, "shiv/home", "t")
        stages.remove_worktree(ad, wt["path"])
        self.assertFalse(Path(wt["path"]).exists())

    def test_workspace_lists_worktrees_and_records(self):
        store = Store(Path(self.tmp.name) / "t.db")
        self.addCleanup(store.con.close)
        run = store.new_run("t", self.ad["records"], 0, 0)
        store.event(run, "adapter_bound", self.ad)
        wt = stages.make_worktree(self.ad, "shiv/task-4", "t1")
        store.event(run, "worktree_created", wt)
        out = vscode.open_run(run, launch=False, store=store)
        ws = json.loads(Path(out["workspace"]).read_text())
        self.assertEqual([f["path"] for f in ws["folders"]][0], wt["path"])
        self.assertEqual(ws["settings"]["task.allowAutomaticTasks"], "off")


if __name__ == "__main__":
    unittest.main()
