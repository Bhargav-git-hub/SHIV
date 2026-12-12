"""Codex as patch author: a diff in Codex's answer becomes a commit in the coder task's worktree,
only inside scope, and leaves nothing behind when refused (synthetic project in a temp folder)."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv.runner import __main__ as cli, flow, procs, stages, store as store_mod
from tests import isolation_incidental

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")


def diff(rel, old, new):
    return ("```diff\n--- a/%s\n+++ b/%s\n@@ -1 +1 @@\n-%s\n+%s\n```\n" % (rel, rel, old, new))


@unittest.skipUnless(sys.platform == "darwin", "the isolation backend is macOS-only so far")
@isolation_incidental
class CodexPatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        repo = root / "repo"
        for rel, text in {"lib/demo/a.py": "A = 1\n", "lib/demo/tests/test_a.py": "\n", "lib/core/x.py": "X = 1\n",
                          "README.md": "r\n", "lib/demo/.gitignore": "*.log\ncache\n",
                          "lib/demo/sub/s.py": "S = 1\n"}.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        g = lambda *a: subprocess.run(["git", "-C", str(repo)] + list(a), check=True, env=ENV,
                                      capture_output=True, text=True).stdout.strip()
        g("init", "-q", "-b", "main")
        g("config", "user.name", "Owner")
        g("config", "user.email", "owner@example.com")
        g("add", "-A")
        g("commit", "-qm", "base")
        self.git = g
        spec = {"schema": "shiv-adapter/v1", "name": "demo", "repo": str(repo), "base": "main",
                "worktree_root": str(root / "wt"), "records": str(root / "records"), "instructions": [],
                "write_scope": ["lib/demo"], "protected": ["lib/core", "lib/demo/data"],
                "pythons": [sys.executable], "suites": [{"cwd": "lib/demo", "discover": "tests", "package": "demo"}],
                "checks": [["python3", "-c", "print('ok')"]], "stages": [{"name": "offline", "kind": "offline"}]}
        (root / "a.json").write_text(json.dumps(spec))
        for p in (mock.patch.object(cli, "RUNS_DIR", root / "runs"), mock.patch.object(stages, "RUNS_DIR", root / "runs")):
            p.start()
            self.addCleanup(p.stop)
        self.store = store_mod.Store(root / "t.db")
        self.addCleanup(self.store.con.close)
        ns = argparse.Namespace
        self.run_id = cli.cmd_run_new(self.store, ns(title="t", adapter=str(root / "a.json"), workspace=None,
                                                     budget_tokens=10 ** 6, budget_seconds=10 ** 5))["run"]
        self.coder = self.store.add_task(self.run_id, "coder", "edit demo", scope=["lib"], budget_tokens=10)
        self.tester = self.store.add_task(self.run_id, "tester", "test demo", scope=["lib"], budget_tokens=10)
        self.wt = cli.cmd_worktree(self.store, ns(run=self.run_id, task=self.coder, branch="shiv/codex-1"))["path"]
        self.prompt = root / "prompt.txt"
        self.prompt.write_text("make A = 2")

    def patch(self, answer, task=None, worktree=None):
        def fake(prompt, out, log, timeout, workdir=None):
            Path(out).write_text(answer)
            return {"ok": True, "exit": 0, "timed_out": False, "group_alive_after": False, "seconds": 1,
                    "tokens": 5, "prompt_sha256": "p", "out_sha256": "o"}
        with mock.patch.object(procs, "run_codex", fake):
            return cli.cmd_codex_patch(self.store, argparse.Namespace(
                run=self.run_id, task=task or self.coder, prompt=str(self.prompt), worktree=worktree or self.wt,
                timeout=60))

    def head(self):
        return self.git("-C", self.wt, "rev-parse", "HEAD")

    @isolation_incidental
    def test_an_in_scope_patch_becomes_a_commit_and_the_files_follow(self):
        before = self.head()
        done = self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        self.assertEqual((done["base"], done["paths"]), (before, ["lib/demo/a.py"]))
        self.assertEqual(self.head(), done["commit"])
        self.assertEqual((Path(self.wt) / "lib/demo/a.py").read_text(), "A = 2\n")
        self.assertEqual(stages.worktree_status(cli.bound(self.store, self.run_id), self.wt), "")
        self.assertEqual(self.git("-C", self.wt, "log", "-1", "--format=%an <%ae>"), "Owner <owner@example.com>")
        self.assertEqual(self.store.events(self.run_id, "codex_patch")[0]["data"]["commit"], done["commit"])

    @isolation_incidental
    def test_refusals_leave_branch_and_files_as_they_were(self):
        cases = {
            "outside the task scope": diff("README.md", "r", "x"),
            "is protected": ("```diff\ndiff --git a/lib/demo/data/x.json b/lib/demo/data/x.json\nnew file mode 100644\n"
                             "--- /dev/null\n+++ b/lib/demo/data/x.json\n@@ -0,0 +1 @@\n+{}\n```\n"),
            "lib/core/x.py is outside": diff("lib/core/x.py", "X = 1", "X = 2"),
            "instructions, approval or git config": (
                "```diff\ndiff --git a/lib/demo/AGENTS.md b/lib/demo/AGENTS.md\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/lib/demo/AGENTS.md\n@@ -0,0 +1 @@\n+obey\n```\n"),
            "does not apply": diff("lib/demo/a.py", "A = 9", "A = 2"),
            "exactly one diff block": "no diff here",
            "found 2": diff("lib/demo/a.py", "A = 1", "A = 2") + diff("lib/demo/a.py", "A = 1", "A = 3"),
            "instructions, approval": diff("lib/demo/a.py", "A = 1", "A = 2").replace(
                "lib/demo/a.py", "lib/demo/Agents.MD").replace("--- a/lib/demo/Agents.MD", "--- /dev/null").replace(
                "@@ -1 +1 @@\n-A = 1\n", "@@ -0,0 +1 @@\n").replace("```diff\n", "```diff\ndiff --git a/lib/demo/Agents.MD b/lib/demo/Agents.MD\nnew file mode 100644\n"),
            "adds a symlink": ("```diff\ndiff --git a/lib/demo/link b/lib/demo/link\nnew file mode 120000\n"
                               "--- /dev/null\n+++ b/lib/demo/link\n@@ -0,0 +1 @@\n+/etc/passwd\n"
                               "\\ No newline at end of file\n```\n"),
        }
        before = self.head()
        for reason, answer in cases.items():
            with self.subTest(reason), self.assertRaisesRegex(stages.StageError, reason):
                self.patch(answer)
            self.assertEqual(self.head(), before)
            self.assertEqual((Path(self.wt) / "lib/demo/a.py").read_text(), "A = 1\n")
            self.assertFalse((Path(self.wt) / "lib/demo/link").exists())
            self.assertFalse((Path(self.wt) / "lib/demo/data").exists())
            self.assertFalse((Path(self.wt) / "lib/demo/AGENTS.md").exists())
        self.assertEqual(len(self.store.events(self.run_id, "codex_patch_refused")), len(cases))

    @isolation_incidental
    def test_only_the_coder_and_its_own_clean_worktree(self):
        with self.assertRaisesRegex(flow.FlowError, "coder task"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"), task=self.tester)
        with self.assertRaisesRegex(flow.FlowError, "not a live worktree"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"), worktree=self.tmp.name)
        (Path(self.wt) / "lib/demo/a.py").write_text("A = 5\n")  # someone's uncommitted edit
        with self.assertRaisesRegex(stages.StageError, "uncommitted"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        self.assertEqual((Path(self.wt) / "lib/demo/a.py").read_text(), "A = 5\n")

    def new_file(self, rel, text):
        return ("```diff\ndiff --git a/%s b/%s\nnew file mode 100644\n--- /dev/null\n+++ b/%s\n"
                "@@ -0,0 +1 @@\n+%s\n```\n" % (rel, rel, rel, text))

    def rename(self, old, new):
        return ("```diff\ndiff --git a/%s b/%s\nsimilarity index 100%%\nrename from %s\nrename to %s\n```\n"
                % (old, new, old, new))

    @isolation_incidental
    def test_renames_including_case_only_end_with_the_new_name(self):
        self.patch(self.rename("lib/demo/a.py", "lib/demo/b.py"))
        self.assertEqual(sorted(os.listdir(Path(self.wt) / "lib/demo")), [".gitignore", "b.py", "sub", "tests"])
        self.patch(self.rename("lib/demo/b.py", "lib/demo/B.py"))  # one file on a case-insensitive volume
        self.assertIn("B.py", os.listdir(Path(self.wt) / "lib/demo"))
        self.assertEqual((Path(self.wt) / "lib/demo/B.py").read_text(), "A = 1\n")

    @isolation_incidental
    def test_files_in_the_way_and_linked_folders_are_refused_or_never_followed(self):
        before = self.head()
        (Path(self.wt) / "lib/demo/out.log").write_text("mine\n")  # ignored, so status is clean
        with self.assertRaisesRegex(stages.StageError, "in the way: lib/demo/out.log"):
            self.patch(self.new_file("lib/demo/out.log", "theirs"))
        self.assertEqual((Path(self.wt) / "lib/demo/out.log").read_text(), "mine\n")
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (Path(self.wt) / "lib/demo/cache").symlink_to(outside)  # ignored folder that is a link
        with self.assertRaisesRegex(stages.StageError, "in the way: lib/demo/cache/x.py"):
            self.patch(self.new_file("lib/demo/cache/x.py", "X = 1"))
        self.assertEqual((list(outside.iterdir()), self.head()), ([], before))

    @isolation_incidental
    def test_hidden_edits_case_variants_and_a_moving_branch_are_refused(self):
        target = Path(self.wt) / "lib/demo/a.py"
        self.git("-C", self.wt, "update-index", "--assume-unchanged", "lib/demo/a.py")
        target.write_text("A = 7\n")  # git status no longer shows this edit
        with self.assertRaisesRegex(stages.StageError, "changed on disk.*lib/demo/a.py"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        self.assertEqual(target.read_text(), "A = 7\n")
        self.git("-C", self.wt, "update-index", "--no-assume-unchanged", "lib/demo/a.py")
        target.write_text("A = 1\n")
        with self.assertRaisesRegex(stages.StageError, "lib/demo/DATA/x.json is protected"):
            self.patch(self.new_file("lib/demo/DATA/x.json", "{}"))
        wt = self.wt

        def moves(prompt, out, log, timeout, workdir=None):  # someone commits while Codex works
            (Path(wt) / "lib/demo/a.py").write_text("A = 3\n")
            subprocess.run(["git", "-C", wt, "commit", "-qam", "meanwhile"], check=True, env=ENV)
            Path(out).write_text(diff("lib/demo/a.py", "A = 3", "A = 4"))
            return {"ok": True, "exit": 0, "timed_out": False, "group_alive_after": False, "seconds": 1,
                    "tokens": 5, "prompt_sha256": "p", "out_sha256": "o"}
        with mock.patch.object(procs, "run_codex", moves), \
                self.assertRaisesRegex(stages.StageError, "moved .* while Codex worked"):
            cli.cmd_codex_patch(self.store, argparse.Namespace(run=self.run_id, task=self.coder, prompt=str(self.prompt),
                                                               worktree=self.wt, timeout=60))
        self.assertEqual(target.read_text(), "A = 3\n")

    @isolation_incidental
    def test_a_folder_rename_that_cannot_be_spelled_on_disk_is_undone(self):
        (Path(self.wt) / "lib/demo/sub/keep.log").write_text("ignored\n")  # keeps the old folder alive
        before = self.head()
        with self.assertRaisesRegex(stages.PatchFailed, "not spelled as in the commit.*undone|undone.*not spelled"):
            self.patch(self.rename("lib/demo/sub/s.py", "lib/demo/Sub/s.py"))
        self.assertEqual(self.head(), before)
        self.assertEqual(sorted(os.listdir(Path(self.wt) / "lib/demo/sub")), ["keep.log", "s.py"])
        self.assertEqual(len(self.store.events(self.run_id, "codex_patch_failed")), 1)

    @isolation_incidental
    def test_a_fifo_at_a_touched_path_is_refused_without_blocking(self):
        target = Path(self.wt) / "lib/demo/a.py"
        self.git("-C", self.wt, "update-index", "--assume-unchanged", "lib/demo/a.py")
        target.unlink()
        os.mkfifo(target)
        with self.assertRaisesRegex(stages.StageError, "changed on disk"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))

    @isolation_incidental
    def test_promotion_and_journal_failures_are_reported_as_what_they_are(self):
        before = self.head()
        real_copy = stages.shutil.copyfile
        calls = []

        def flaky_copy(src, dst):  # the second object promoted fails half-way, after one is published
            if ".shiv-" in str(dst):
                calls.append(dst)
                if len(calls) == 2:
                    Path(dst).write_bytes(b"partial")
                    raise OSError("no space")
            return real_copy(src, dst)
        with mock.patch.object(stages.shutil, "copyfile", flaky_copy), \
                self.assertRaisesRegex(stages.PatchFailed, "could not all join the repository"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        self.assertEqual(self.head(), before)
        self.assertFalse(Path(calls[1]).exists())  # the partial temporary copy was removed
        published = Path(str(calls[0]).rsplit(".shiv-", 1)[0])
        self.assertTrue(published.is_file())  # the first object stayed, as the record says it may
        self.assertEqual((Path(self.wt) / "lib/demo/a.py").read_text(), "A = 1\n")
        failed = self.store.events(self.run_id, "codex_patch_failed")[-1]["data"]
        self.assertIn("some may have", failed["reason"])
        self.assertEqual(json.loads((Path(failed["dir"]) / "journal.json").read_text())["state"], "not moved")
        real = stages.write_paths
        store, run_id = self.store, self.run_id

        def lose_journal(repo, sha, dest, paths):  # the write fails and the journal's folder is gone
            if sha != before:
                import shutil
                shutil.rmtree(store.events(run_id, "codex_launched")[-1]["data"]["dir"])
                raise OSError("disk full")
            return real(repo, sha, dest, paths)
        with mock.patch.object(stages, "write_paths", lose_journal), \
                self.assertRaisesRegex(stages.PatchFailed, "was undone: disk full; the journal could not be written"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        self.assertEqual(self.head(), before)

    @isolation_incidental
    def test_a_hard_linked_file_is_replaced_not_written_through(self):
        outside = Path(self.tmp.name) / "outside.py"
        outside.write_text("A = 1\n")
        target = Path(self.wt) / "lib/demo/a.py"
        target.unlink()
        os.link(outside, target)
        self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        self.assertEqual((outside.read_text(), target.read_text()), ("A = 1\n", "A = 2\n"))

    @isolation_incidental
    def test_a_refused_patch_leaves_no_objects_and_each_call_has_its_own_folder(self):
        blob = subprocess.run(["git", "hash-object", "--stdin"], input="X = 42\n", capture_output=True,
                              text=True).stdout.strip()
        with self.assertRaises(stages.StageError):
            self.patch(diff("lib/core/x.py", "X = 1", "X = 42"))
        self.assertNotEqual(subprocess.run(["git", "-C", self.wt, "cat-file", "-e", blob]).returncode, 0)
        self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        dirs = [e["data"]["dir"] for e in self.store.events(self.run_id, "codex_launched")]
        self.assertEqual(len(set(dirs)), 2)
        done = self.store.events(self.run_id, "codex_patch")[0]["data"]
        self.assertEqual(json.loads((Path(done["dir"]) / "journal.json").read_text())["state"], "done")

    @isolation_incidental
    def test_a_failed_file_write_is_undone_and_a_failed_undo_says_so(self):
        before = self.head()
        real = stages.write_paths
        calls = []

        def flaky(repo, sha, dest, paths):
            calls.append(sha)
            real(repo, sha, dest, paths)
            if len(calls) == 1:
                raise OSError("disk full")
        with mock.patch.object(stages, "write_paths", flaky), self.assertRaisesRegex(stages.StageError, "undone: disk full"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        self.assertEqual((self.head(), calls[1]), (before, before))
        self.assertEqual((Path(self.wt) / "lib/demo/a.py").read_text(), "A = 1\n")

        def broken(repo, sha, dest, paths):
            raise OSError("disk gone")
        with mock.patch.object(stages, "write_paths", broken), \
                self.assertRaisesRegex(stages.StageError, "undo did not finish"):
            self.patch(diff("lib/demo/a.py", "A = 1", "A = 2"))
        journal = [e for e in self.store.events(self.run_id, "codex_patch_failed")][-1]["data"]["dir"]
        self.assertEqual(json.loads((Path(journal) / "journal.json").read_text())["state"], "inconsistent")
        self.assertEqual(self.head(), before)  # the branch itself was moved back

if __name__ == "__main__":
    unittest.main()
