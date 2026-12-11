"""shiv.publish: the publish copy (a bare clone) gets this repo's commits, checked before anything is
written to it, under the approved personal identity, with its own LICENSE kept."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from shiv import publish

REAL_GUARD = Path(__file__).resolve().parents[1] / "scripts" / "check_clean.py"
REMOTE = "https://example.org/me/SHIV.git"


def git(cwd, *args, env=None):
    return subprocess.run(["git", "-C", str(cwd)] + list(args), capture_output=True, text=True, check=True,
                          env=env).stdout


class Publish(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home = base / "home"
        (self.home / "publish").mkdir(parents=True)
        (self.home / "denylist.txt").write_text("secretcorp\n")
        old = os.environ.get("SHIV_HOME")
        os.environ["SHIV_HOME"] = str(self.home)
        self.addCleanup(lambda: os.environ.__setitem__("SHIV_HOME", old) if old else os.environ.pop("SHIV_HOME"))
        # The owner's GitHub repo: one LICENSE commit; the publish copy is a bare clone of it.
        seed = base / "github"
        seed.mkdir()
        git(seed, "init", "-q", "-b", "main")
        (seed / "LICENSE").write_text("MIT, the owner's\n")
        git(seed, "add", "-A")
        git(seed, "-c", "user.name=GitHub", "-c", "user.email=noreply@github.com", "commit", "-q", "-m", "Initial commit")
        self.dst = base / "SHIV.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(self.dst)], check=True)
        git(self.dst, "remote", "set-url", "origin", REMOTE)
        git(self.dst, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        git(self.dst, "update-ref", "refs/remotes/origin/main", "refs/heads/main")
        git(self.dst, "config", "user.name", "Work Name")  # what a global config could say; never used
        git(self.dst, "config", "user.email", "work@example.com")
        self.config(self.dst)
        self.src = base / "mac"
        self.src.mkdir()
        git(self.src, "init", "-q", "-b", "main")
        git(self.src, "config", "user.name", "Work Name")
        git(self.src, "config", "user.email", "work@example.com")
        (self.src / "scripts").mkdir()
        shutil.copy(REAL_GUARD, self.src / "scripts" / "check_clean.py")
        (self.src / "a.txt").write_text("one\n")
        (self.src / "LICENSE").write_text("a different license\n")
        (self.src / "docs").mkdir()
        (self.src / "docs" / "b.md").write_text("two\n")
        self.commit("First change for project secretcorp")  # titles never reach the publish copy

    def config(self, target, remote=REMOTE):
        (self.home / "publish" / "config.json").write_text(json.dumps(
            {"target": str(target), "remote": remote, "branch": "main", "name": "personal", "email": "me@example.org"}))

    def commit(self, subject, env=None):
        git(self.src, "add", "-A")
        git(self.src, "commit", "-q", "-m", subject, env=env)
        return git(self.src, "rev-parse", "HEAD").strip()

    def sync(self):
        return publish.sync(quiet=True, source=self.src)

    def files(self):
        return sorted(git(self.dst, "ls-tree", "-r", "--name-only", "main").split())

    def show(self, path):
        return git(self.dst, "show", "main:" + path)

    def objects(self):
        return git(self.dst, "cat-file", "--batch-all-objects", "--batch-check")

    def test_publishes_the_commit_with_the_personal_identity_and_keeps_the_license(self):
        head = git(self.src, "rev-parse", "HEAD").strip()
        self.assertEqual(self.sync(), 0)
        self.assertEqual(self.files(), ["LICENSE", "a.txt", "docs/b.md", "scripts/check_clean.py"])
        self.assertEqual((self.show("LICENSE"), self.show("a.txt")), ("MIT, the owner's\n", "one\n"))
        log = git(self.dst, "log", "-1", "--format=%an <%ae>|%cn <%ce>|%B", "main")
        self.assertTrue(log.startswith("personal <me@example.org>|personal <me@example.org>|OpenShiv update"))
        everything = git(self.dst, "log", "--format=%an %ae %cn %ce %B", "main")
        for leak in ("work@example.com", "Work Name", "secretcorp", head):
            self.assertNotIn(leak, everything)
        reflog = git(self.dst, "reflog", "show", "--format=%gn <%ge>", "main")  # a bare clone keeps none by default
        self.assertNotIn("work@example.com", reflog)
        self.assertTrue(set(reflog.split("\n")) <= {"", "personal <me@example.org>"})
        self.assertEqual(git(self.dst, "log", "-1", "--format=%G?", "main").strip(), "N")  # not signed
        self.assertEqual(json.loads((self.home / "publish" / "state.json").read_text())["source"], head)
        self.assertEqual(publish.status(source=self.src)["not_pushed"], 1)
        self.assertEqual(self.sync(), 0)  # nothing new
        self.assertEqual(git(self.dst, "rev-list", "--count", "main").strip(), "2")

    def test_deletions_follow_and_the_message_counts_changes(self):
        self.sync()
        (self.src / "a.txt").unlink()
        self.commit("Remove a")
        (self.src / "c.txt").write_text("three\n")
        self.commit("Add c")
        self.sync()
        self.assertEqual(self.files(), ["LICENSE", "c.txt", "docs/b.md", "scripts/check_clean.py"])
        self.assertTrue(git(self.dst, "log", "-1", "--format=%B", "main").startswith("OpenShiv update: 2 changes from this Mac"))
        self.assertEqual(publish.status(source=self.src)["unsynced_commits"], 0)

    def test_a_denylisted_file_is_refused_before_anything_is_written(self):
        self.sync()
        before, objects = git(self.dst, "rev-parse", "main"), self.objects()
        (self.src / "notes.md").write_text("about SecretCorp\n")
        self.commit("Add notes")
        with self.assertRaises(publish.Refused):
            self.sync()
        self.assertEqual((git(self.dst, "rev-parse", "main"), self.objects()), (before, objects))

    def test_attribute_files_are_refused(self):
        (self.src / ".gitattributes").write_text("*.txt filter=x\n")
        self.commit("Add attributes")
        with self.assertRaises(publish.Refused):
            self.sync()

    def test_replacement_refs_do_not_change_what_is_published(self):
        blob = git(self.src, "rev-parse", "HEAD:a.txt").strip()
        other = subprocess.run(["git", "-C", str(self.src), "hash-object", "-w", "--stdin"], input="swapped\n",
                               capture_output=True, text=True, check=True).stdout.strip()
        git(self.src, "replace", blob, other)
        self.assertEqual(self.sync(), 0)
        self.assertEqual(self.show("a.txt"), "one\n")

    def test_refuses_an_unapproved_copy(self):
        self.config(self.dst, remote="https://example.org/someone-else/SHIV.git")
        with self.assertRaises(publish.Refused):
            self.sync()
        self.config(self.src)  # not bare, and this repo itself
        with self.assertRaises(publish.Refused):
            self.sync()
        checkout = Path(self.tmp.name) / "checkout"
        subprocess.run(["git", "clone", "-q", str(self.dst), str(checkout)], check=True)
        git(checkout, "remote", "set-url", "origin", REMOTE)
        self.config(checkout)  # a clone with a checkout is refused too
        with self.assertRaises(publish.Refused):
            self.sync()
        self.assertEqual(git(self.src, "status", "--porcelain"), "")

    def test_the_branch_moves_only_from_the_tip_read(self):
        real = publish.git

        def racing(cwd, *args, **kw):  # someone moves the branch just before the update
            if args[:1] == ("update-ref",) and Path(cwd) == self.dst:
                real(self.dst, "update-ref", "refs/heads/main", git(self.dst, "rev-parse", "main~0").strip())
                tip = real(self.dst, "commit-tree", real(self.dst, "rev-parse", "main^{tree}").decode().strip(),
                           "-p", "main", data=b"elsewhere\n").decode().strip()
                real(self.dst, "update-ref", "refs/heads/main", tip)
            return real(cwd, *args, **kw)
        publish.git = racing
        try:
            with self.assertRaises(RuntimeError):
                self.sync()
        finally:
            publish.git = real
        self.assertEqual(git(self.dst, "log", "-1", "--format=%B", "main").strip(), "elsewhere")

    def test_a_symbolic_branch_is_never_followed(self):
        tip = git(self.dst, "rev-parse", "main").strip()
        git(self.dst, "update-ref", "refs/heads/other", tip)
        git(self.dst, "symbolic-ref", "refs/heads/main", "refs/heads/other")  # same tip, other branch
        with self.assertRaises(publish.Refused):
            self.sync()
        self.assertEqual(git(self.dst, "rev-parse", "refs/heads/other").strip(), tip)

    def test_a_sync_run_from_the_hook_ignores_gits_variables(self):
        script = Path(self.tmp.name) / "hook.py"
        script.write_text("import sys\nsys.path.insert(0, %r)\nfrom pathlib import Path\nfrom shiv import publish\n"
                          "sys.exit(publish.sync(quiet=True, source=Path(%r)))\n"
                          % (str(Path(publish.__file__).parents[1]), str(self.src)))
        hook = self.src / ".git" / "hooks" / "post-commit"
        hook.write_text('#!/bin/sh\nexec "%s" "%s"\n' % (sys.executable, script))
        hook.chmod(0o755)
        (self.src / "d.txt").write_text("four\n")
        env = dict(os.environ, GIT_AUTHOR_NAME="Work Name", GIT_AUTHOR_EMAIL="work@example.com",
                   GIT_COMMITTER_NAME="Work Name", GIT_COMMITTER_EMAIL="work@example.com")
        self.commit("Add d", env=env)
        self.assertIn("d.txt", self.files())
        self.assertEqual(git(self.dst, "log", "-1", "--format=%an <%ae> %cn <%ce>", "main").strip(),
                         "personal <me@example.org> personal <me@example.org>")
        self.assertEqual(git(self.src, "status", "--porcelain"), "")

    def test_without_a_config_quiet_does_nothing(self):
        (self.home / "publish" / "config.json").unlink()
        self.assertEqual(publish.sync(quiet=True, source=self.src), 0)
        self.assertEqual(publish.status(source=self.src), {"publish_copy": None})


if __name__ == "__main__":
    unittest.main()
