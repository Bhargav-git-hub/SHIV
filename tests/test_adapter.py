"""Project adapters and stages on a synthetic project in a temp folder (no real project material)."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import adapter as adapters
from shiv.runner import stages, store as store_mod
from shiv.runner.procs import extract_tree
from tests import outside_sandbox

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
FILES = {
    "CONTRIBUTING.md": "rules\n",
    "lib/core/x.py": "X = 1\n",
    "lib/demo/src/demo/__init__.py": "def add(a, b):\n    return a + b\n",
    "lib/demo/src/demo/replay.py": (
        "import json, sys\nfrom pathlib import Path\nfrom demo import add\n"
        "src, out = Path(sys.argv[1]), Path(sys.argv[3])\n"
        "a, b = map(int, (src / 'in.txt').read_text().split())\n"
        "(out / 'result.json').write_text(json.dumps({'sum': add(a, b), 'version': 1}))\n"),
    "lib/demo/tests/test_demo.py": (
        "import sys, unittest\nfrom pathlib import Path\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\nfrom demo import add\n\n"
        "class T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n\n"
        "    def test_add_zero(self):\n        self.assertEqual(add(0, 0), 0)\n"),
    "lib/demo/tests/fixtures/a/in.txt": "1 2\n",
    "lib/demo/tests/fixtures/b/in.txt": "3 4\n",
    "lib/demo/tests/fixtures/NOTES.md": "not an input\n",
}


@unittest.skipUnless(sys.platform == "darwin", "the isolation backend is macOS-only so far")
class Adapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / "repo"
        for rel, text in FILES.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        self.git("init", "-q", "-b", "main")
        self.base = self.commit("base")
        for name, value in (("RUNS_DIR", root / "runs"), ("CACHE", root / "cache")):
            p = mock.patch.object(stages, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.spec = {
            "schema": "shiv-adapter/v1", "name": "demo", "repo": str(self.repo), "base": "main",
            "worktree_root": str(root / "wt"), "records": str(root / "records"),
            "instructions": ["CONTRIBUTING.md"], "write_scope": ["lib/demo"],
            "protected": ["lib/core", "lib/demo/src/demo/data"], "pythons": [sys.executable],
            "suites": [{"cwd": "lib/demo", "discover": "tests", "package": "demo"}],
            "checks": [["python3", "-c", "print('ok')"]],
            "stages": [{"name": "offline", "kind": "offline"},
                       {"name": "replay", "kind": "replay", "cwd": "lib/demo", "env": {"PYTHONPATH": "src"},
                        "inputs": ["lib/demo/tests/fixtures/*/"], "expect": ["result.json"],
                        "command": ["{python}", "-m", "demo.replay", "{input}", "--out", "{out}"]},
                       {"name": "bench", "kind": "live", "runbook": str(root / "RUNBOOK.md")}]}
        self.store = store_mod.Store(root / "t.db")
        self.addCleanup(self.store.con.close)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo)] + list(args), check=True, env=ENV,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, msg, changes=None, remove=()):
        for rel, text in (changes or {}).items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        for rel in remove:
            (self.repo / rel).unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def load(self, **over):
        f = Path(self.tmp.name) / "a.json"
        f.write_text(json.dumps(dict(self.spec, **over)))
        return adapters.load(f)

    # -- the file -------------------------------------------------------------------------------
    @outside_sandbox("a nested sandbox")
    def test_load_resolves_base_and_keeps_folder_globs(self):
        a = self.load()
        self.assertEqual(a["base_sha"], self.base)
        self.assertEqual(a["stages"][1]["inputs"], ["lib/demo/tests/fixtures/*/"])

    @outside_sandbox("a nested sandbox")
    def test_refusals(self):
        stage0 = dict(self.spec["stages"][1])
        bad_cmd = dict(stage0, command=["{python}", "{input}", "{out}", "{cmd}"])
        cases = {"unknown field": {"extra": 1}, "dotdot scope": {"write_scope": ["lib/../core"]},
                 "same interpreter twice": {"pythons": [sys.executable, sys.executable]},
                 "relative python": {"pythons": ["python3"]},
                 "replay first": {"stages": [stage0]},
                 "bad placeholder": {"stages": [self.spec["stages"][0], bad_cmd]},
                 "missing suite": {"suites": [{"cwd": "lib/nope", "discover": "tests"}]},
                 "records in the framework repo": {"records": str(adapters.REPO_ROOT / "x")},
                 "unknown base": {"base": "nope"}}
        for name, over in cases.items():
            with self.subTest(name):
                with self.assertRaises(adapters.AdapterError):
                    self.load(**over)

    def test_scope_matches_by_component(self):
        self.assertTrue(adapters.in_scope("lib/demo/x.py", ["lib/demo"]))
        self.assertFalse(adapters.in_scope("lib/demo2/x.py", ["lib/demo"]))

    def test_symlink_commits_are_not_extracted(self):
        os.symlink("/etc/hosts", self.repo / "lib/demo/link")
        sha = self.commit("link")
        with self.assertRaisesRegex(ValueError, "symlink"):
            extract_tree(self.repo, sha, Path(self.tmp.name) / "x")

    # -- offline --------------------------------------------------------------------------------
    @outside_sandbox("a nested sandbox")
    def test_offline_pass_fail_and_read_only_tree(self):
        a = self.load()
        ok = stages.offline("r", a, self.base, 60)
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["suites"][0]["ran"], 2)
        broken = self.commit("break", {"lib/demo/src/demo/__init__.py": "def add(a, b):\n    return a - b\n"})
        self.assertFalse(stages.offline("r", a, broken, 60)["ok"])
        writer = self.commit("write into the tree", {"lib/demo/tests/test_write.py": (
            "import unittest\nfrom pathlib import Path\n\nclass W(unittest.TestCase):\n"
            "    def test_w(self):\n        Path(__file__).with_name('x.txt').write_text('x')\n")})
        self.assertFalse(stages.offline("r", a, writer, 60)["ok"])  # the sandbox refuses the write

    @outside_sandbox("a nested sandbox")
    def test_fewer_tests_than_base(self):
        a = self.load()
        cand = self.commit("drop a test", {"lib/demo/tests/test_demo.py": FILES["lib/demo/tests/test_demo.py"]
                                           .split("    def test_add_zero")[0]})
        lost = stages.fewer_tests(stages.offline("r", a, self.base, 60), stages.offline("r", a, cand, 60))
        self.assertEqual(len(lost), 1)

    # -- replay ---------------------------------------------------------------------------------
    @outside_sandbox("a nested sandbox")
    def test_replay_pass_changed_and_fail(self):
        a = self.load()
        st = a["stages"][1]
        same = stages.replay("r", a, st, self.base, 60)
        self.assertEqual((same["verdict"], same["inputs"]), ("pass", 2))  # NOTES.md is not an input
        v2 = self.commit("v2", {"lib/demo/src/demo/replay.py": FILES["lib/demo/src/demo/replay.py"]
                                .replace("'version': 1", "'version': 2")})
        changed = stages.replay("r", a, st, v2, 60)
        self.assertEqual(changed["verdict"], "changed")
        self.assertEqual(changed["changed"]["lib/demo/tests/fixtures/a"]["json_keys"], {"result.json": ["version"]})
        empty = self.commit("empty", {"lib/demo/src/demo/replay.py": "import sys\nfrom pathlib import Path\n"
                                      "(Path(sys.argv[3]) / 'result.json').write_text('')\n"})
        self.assertEqual(stages.replay("r", a, st, empty, 60)["verdict"], "fail")

    @outside_sandbox("a nested sandbox")
    def test_fixture_edit_is_reported_and_inputs_stay_frozen(self):
        a = self.load()
        cand = self.commit("edit fixture", {"lib/demo/tests/fixtures/a/in.txt": "5 5\n"})
        res = stages.replay("r", a, a["stages"][1], cand, 60)
        self.assertEqual(res["verdict"], "pass")  # both sides ran the base copy of the inputs
        self.assertEqual(res["fixtures"]["edited"], ["lib/demo/tests/fixtures/a"])

    @outside_sandbox("a nested sandbox")
    def test_project_module_named_unittest_cannot_replace_the_runner(self):
        a = self.load()
        fake = self.commit("shadow", {"lib/demo/unittest.py": "print('Ran 99 tests')\nprint()\nprint('OK')\n"})
        res = stages.offline("r", a, fake, 60)
        self.assertEqual(res["suites"][0]["ran"], 2, res)  # the real suite ran, not the fake summary

    def test_unicode_spellings_of_one_name_are_refused(self):
        blob = subprocess.run(["git", "-C", str(self.repo), "hash-object", "-w", "--stdin"], input="x\n",
                              check=True, capture_output=True, text=True, env=ENV).stdout.strip()
        info = "".join("100644 %s\tlib/demo/%s.py\n" % (blob, n) for n in ("caf\u00e9", "cafe\u0301"))
        subprocess.run(["git", "-C", str(self.repo), "-c", "core.precomposeunicode=false", "update-index",
                        "--index-info"], input=info.encode(), check=True, env=ENV)
        tree = self.git("write-tree")
        sha = subprocess.run(["git", "-C", str(self.repo), "commit-tree", tree, "-p", self.base, "-m", "nfc+nfd"],
                             check=True, capture_output=True, text=True, env=ENV).stdout.strip()
        with self.assertRaisesRegex(ValueError, "differ only in case"):
            extract_tree(self.repo, sha, Path(self.tmp.name) / "u")

    @outside_sandbox("a nested sandbox")
    def test_replay_command_cannot_leave_a_process_behind(self):
        a = self.load()
        spawn = self.commit("spawn", {"lib/demo/src/demo/replay.py": FILES["lib/demo/src/demo/replay.py"].replace(
            "from demo import add\n", "from demo import add\nimport subprocess\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'], start_new_session=True)\n")})
        res = stages.replay("r", a, a["stages"][1], spawn, 60)
        self.assertEqual(res["verdict"], "fail", res)

    @outside_sandbox("a nested sandbox")
    def test_replay_reads_inputs_kept_under_the_home_folder(self):
        # run folders normally live under ~/.shiv, where the sandbox denies reads by default
        under_home = Path(tempfile.mkdtemp(prefix="shiv-test-runs-", dir=Path.home()))
        self.addCleanup(__import__("shutil").rmtree, under_home, True)
        with mock.patch.object(stages, "RUNS_DIR", under_home):
            a = self.load()
            res = stages.replay("r", a, a["stages"][1], self.base, 60)
        self.assertEqual(res["verdict"], "pass", res)

    # -- integration ----------------------------------------------------------------------------
    def gate(self, run, name, verdict, cand, a, extra=None):
        ev = dict({"candidate": cand, "base_sha": a["base_sha"], "adapter_sha256": a["sha256"]}, **(extra or {}))
        self.store.put_gate(run, "adapter:" + name, verdict, "t", "coder", cand, "runner", ev)
        return ev

    @outside_sandbox("a nested sandbox")
    def test_integrate_check(self):
        a = self.load()
        run = self.store.new_run("t", self.tmp.name, 0, 0)
        good = self.commit("ok change", {"lib/demo/src/demo/extra.py": "Y = 2\n"})
        self.gate(run, "offline", "pass", good, a)
        ev = self.gate(run, "replay", "changed", good, a, {"changed": {"lib/demo/tests/fixtures/a": {}}})
        with self.assertRaisesRegex(stages.StageError, "replay-accept"):
            stages.integrate_check(self.store, run, a, good, ["lib/demo"])
        self.store.event(run, "replay_accepted", {"stage": "replay", "candidate": good,
                                                  "inputs": ["lib/demo/tests/fixtures/a"],
                                                  "evidence": stages._digest(ev)})
        stages.integrate_check(self.store, run, a, good, ["lib/demo"])  # passes now
        with self.assertRaisesRegex(stages.StageError, "outside the task scope"):
            stages.integrate_check(self.store, run, a, good, ["lib/demo/tests"])
        for name, change in (("protected", {"lib/demo/src/demo/data/seed.json": "{}"}),
                             ("outside", {"README.md": "x"})):
            with self.subTest(name):
                cand = self.commit(name, change)
                self.gate(run, "offline", "pass", cand, a)
                self.gate(run, "replay", "pass", cand, a)
                with self.assertRaisesRegex(stages.StageError, "protected|outside"):
                    stages.integrate_check(self.store, run, a, cand, ["lib/demo"])

    @outside_sandbox("a nested sandbox")
    def test_candidate_must_descend_from_base(self):
        a = self.load()
        self.git("checkout", "-q", "--orphan", "other")
        other = self.commit("unrelated")
        with self.assertRaisesRegex(stages.StageError, "descend"):
            stages.check_candidate(a, other)

    @outside_sandbox("a nested sandbox")
    def test_live_stage_only_writes_a_draft(self):
        a = self.load()
        path = stages.live_draft("r", a, a["stages"][2], self.base, {})
        self.assertIn("Actionable: no", path.read_text())
        self.assertTrue(str(path).startswith(a["records"]))


if __name__ == "__main__":
    unittest.main()
