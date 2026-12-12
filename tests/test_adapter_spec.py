import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from shiv.adapter import AdapterError, in_scope, load
from shiv.runner import stages
from shiv.runner.procs import extract_tree
from shiv.runner.store import Store
from tests import isolation_incidental, outside_sandbox


SMOKE = textwrap.dedent("""\
    import unittest

    class Smoke(unittest.TestCase):
        def test_one(self):
            self.assertTrue(True)
""")

TWO_TESTS = SMOKE + textwrap.indent(
    "\ndef test_two(self):\n    self.assertEqual(2 + 2, 4)\n", "    "
)

REPLAYER = textwrap.dedent("""\
    import json
    from pathlib import Path
    import sys

    fixture, output = map(Path, sys.argv[1:])
    value = (fixture / "value.txt").read_text(encoding="utf-8").strip()
    if value == "bad":
        raise SystemExit(23)
    record = {"fixture": value, "revision": 1}
    (output / "record.json").write_text(json.dumps(record), encoding="utf-8")
""")


@unittest.skipUnless(sys.platform == "darwin", "requires the macOS isolation backend")
@isolation_incidental
class AdapterSpecTests(unittest.TestCase):
    one = "app/fixtures/one"
    two = "app/fixtures/two"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="shiv-adapter-spec-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "project"
        self.records = self.root / "records"
        self.repo.mkdir()
        self.records.mkdir()

        git_env = {key: value for key, value in os.environ.items()
                   if not key.startswith("GIT_")}
        git_env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_AUTHOR_NAME="Adapter Spec",
            GIT_AUTHOR_EMAIL="adapter-spec@example.invalid",
            GIT_COMMITTER_NAME="Adapter Spec",
            GIT_COMMITTER_EMAIL="adapter-spec@example.invalid",
        )
        self.git_env = git_env
        self.git("init", "-q")
        self.write("CONTRIBUTING.md", "Run the project suites before integration.\n")
        self.write(".gitattributes", "app/raw.txt filter=adapter-spec\n")
        self.write("app/raw.txt", "recorded blob\n")
        self.write("app/tests/test_smoke.py", TWO_TESTS)
        self.write("app/other_tests/test_smoke.py", SMOKE)
        self.write("app/protected/keep.txt", "protected\n")
        self.write("app_other/shared.txt", "outside scope\n")
        self.write(f"{self.one}/value.txt", "first\n")
        self.write(f"{self.two}/value.txt", "second\n")
        self.write("app/fixtures/not_a_directory", "a regular file\n")
        self.write("app/replay.py", REPLAYER)
        self.base = self.commit("base")
        self.git("branch", "spec-base", self.base)

        self.runbook = self.root / "RUNBOOK.md"
        self.runbook.write_text("# Owner runbook\n", encoding="utf-8")
        self.adapter_path = self.root / "shiv-adapter.json"
        self.config = {
            "schema": "shiv-adapter/v1",
            "name": "adapter-spec",
            "repo": str(self.repo),
            "base": "refs/heads/spec-base",
            "worktree_root": str(self.root / "worktrees"),
            "records": str(self.records),
            "instructions": ["CONTRIBUTING.md"],
            "write_scope": ["app"],
            "protected": ["app/protected"],
            "pythons": [sys.executable],
            "suites": [{"cwd": "app", "discover": "tests"}],
            "checks": [],
            "stages": [
                {"name": "offline", "kind": "offline"},
                {
                    "name": "replay",
                    "kind": "replay",
                    "cwd": "app",
                    "command": ["{python}", "replay.py", "{input}", "{out}"],
                    "inputs": ["app/fixtures/*/"],
                    "expect": ["record.json"],
                },
                {"name": "bench", "kind": "live", "runbook": str(self.runbook)},
            ],
        }
        self.adapter = self.load_config()
        directories = patch.multiple(
            stages, RUNS_DIR=self.root / "runner-runs", CACHE=self.root / "cache"
        )
        directories.start()
        self.addCleanup(directories.stop)
        self.store = Store(self.root / "store.sqlite")
        self.run = self.store.new_run("Adapter spec", str(self.records), 0, 0)

    def git(self, *args):
        proc = subprocess.run(
            ["git", "-C", str(self.repo), "-c", "core.hooksPath=/dev/null", *args],
            env=self.git_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def write(self, relative, text):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def load_config(self, config=None):
        data = self.config if config is None else config
        self.adapter_path.write_text(json.dumps(data), encoding="utf-8")
        return load(self.adapter_path)

    def replay(self, candidate, *, timeout=30, extra_input=None):
        return stages.replay(
            self.run, self.adapter, self.adapter["stages"][1], candidate,
            timeout=timeout, extra_input=extra_input,
        )

    def gate(self, stage, candidate, verdict="pass", **details):
        evidence = {
            "base_sha": self.base,
            "candidate": candidate,
            "adapter_sha256": self.adapter["sha256"],
            "pythons": [entry["version"] for entry in self.adapter["pythons"]],
        }
        if stage.startswith("replay"):
            evidence["input_manifest"] = stages._digest({"fixture": "digest"})
        evidence.update(details)
        self.store.put_gate(
            self.run, "adapter:" + stage, verdict, None, "runner",
            candidate, "runner", evidence,
        )
        return evidence

    def accept(self, candidate, inputs, evidence):
        self.store.event(self.run, "replay_accepted", {
            "stage": "replay",
            "candidate": candidate,
            "inputs": inputs,
            "reason": "The output change is intended.",
            "evidence": stages._digest(evidence),
        })

    def integrate(self, candidate):
        stages.integrate_check(self.store, self.run, self.adapter, candidate, ["app"])

    @isolation_incidental
    def test_adapter_validation(self):
        self.assertEqual(self.adapter["base_sha"], self.base)
        self.assertTrue(in_scope("app/parser/record.py", ["app/parser"]))
        self.assertTrue(in_scope("app/parser", ["app/parser"]))
        self.assertFalse(in_scope("app/parser2/record.py", ["app/parser"]))

        def rejects(change):
            config = copy.deepcopy(self.config)
            change(config)
            with self.assertRaises(AdapterError):
                self.load_config(config)

        with self.subTest(case="unknown top-level field"):
            rejects(lambda config: config.update(protect=[]))
        with self.subTest(case="unknown suite field"):
            rejects(lambda config: config["suites"][0].update(discovery="tests"))
        with self.subTest(case="unknown stage field"):
            rejects(lambda config: config["stages"][1].update(expected=["record.json"]))
        with self.subTest(case="duplicate stage name"):
            rejects(lambda config: config["stages"][2].update(name="replay"))
        with self.subTest(case="offline must be first"):
            rejects(lambda config: config["stages"].reverse())
        with self.subTest(case="unknown placeholder"):
            rejects(lambda config: config["stages"][1]["command"].append("{typo}"))
        with self.subTest(case="unsafe scope"):
            rejects(lambda config: config.update(write_scope=["app/../app_other"]))
        with self.subTest(case="worktrees inside project"):
            rejects(lambda config: config.update(worktree_root=str(self.repo / "trees")))
        with self.subTest(case="same interpreter twice"):
            rejects(lambda config: config.update(pythons=[sys.executable, sys.executable]))
        with self.subTest(case="instruction only in working tree"):
            self.write("UNCOMMITTED.md", "not in the base commit\n")
            rejects(lambda config: config.update(instructions=["UNCOMMITTED.md"]))

    @isolation_incidental
    def test_root_cwd_and_known_placeholders_in_arguments_are_valid(self):
        config = copy.deepcopy(self.config)
        config["suites"] = [{"cwd": ".", "discover": "app/tests"}]
        config["stages"][1].update(
            cwd=".", command=["{python}", "app/replay.py", "{input}", "--out={out}"]
        )
        self.load_config(config)

    @isolation_incidental
    def test_check_candidate_accepts_base_and_refuses_an_unrelated_commit(self):
        self.assertEqual(stages.check_candidate(self.adapter, self.base), self.base)
        tree_id = self.git("rev-parse", self.base + "^{tree}")
        unrelated = self.git("commit-tree", tree_id, "-m", "unrelated root")
        with self.assertRaises(stages.StageError):
            stages.check_candidate(self.adapter, unrelated)

    @isolation_incidental
    def test_extract_uses_blobs_without_checkout_filters(self):
        self.git("config", "filter.adapter-spec.smudge", "false")
        self.git("config", "filter.adapter-spec.required", "true")
        destination = self.root / "extraction"
        destination.mkdir()
        extract_tree(self.repo, self.base, destination)
        self.assertEqual((destination / "app/raw.txt").read_bytes(), b"recorded blob\n")
        self.assertFalse((destination / ".git").exists())

    @isolation_incidental
    def test_links_are_refused_by_extraction_and_integration(self):
        link = self.repo / "app/link"
        link.symlink_to("raw.txt")
        symlink_commit = self.commit("add symlink")
        link.unlink()
        self.git("add", "-A")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},app/submodule")
        self.git("commit", "-qm", "replace symlink with submodule")
        submodule_commit = self.git("rev-parse", "HEAD")
        self.git("config", "diff.ignoreSubmodules", "all")

        for kind, candidate in [("symlink", symlink_commit), ("submodule", submodule_commit)]:
            with self.subTest(kind=kind):
                destination = self.root / kind
                destination.mkdir()
                with self.assertRaises((ValueError, stages.StageError)):
                    extract_tree(self.repo, candidate, destination)
                self.gate("offline", candidate)
                self.gate("replay", candidate)
                with self.assertRaises(stages.StageError):
                    self.integrate(candidate)

    @outside_sandbox("a nested sandbox")
    def test_offline_uses_candidate_imports_and_isolates_checks(self):
        package = "shiv_adapter_spec_local_package"
        self.write(f"app/{package}/__init__.py", "ANSWER = 42\n")
        self.write("app/tests/test_smoke.py", textwrap.dedent(f"""\
            import unittest
            from {package} import ANSWER

            class Smoke(unittest.TestCase):
                def test_candidate_package(self):
                    self.assertEqual(ANSWER, 42)
        """))
        self.write("app/check.py", textwrap.dedent("""\
            import os
            from pathlib import Path
            import socket
            import sys

            assert sys.argv[1:] == ["python3"]
            assert Path("app/__pycache__/keep.txt").read_text() == "tracked\\n"
            try:
                with Path("app/raw.txt").open("a"):
                    pass
            except PermissionError:
                pass
            else:
                raise AssertionError("extracted source is writable")

            (Path(os.environ["HOME"]) / "writable.txt").write_text("ok")
            try:
                with socket.socket() as server:
                    server.bind(("127.0.0.1", 0))
            except PermissionError:
                pass
            else:
                raise AssertionError("local network bind succeeded")
        """))
        self.write("app/__pycache__/keep.txt", "tracked\n")
        candidate = self.commit("candidate package and offline check")
        self.config["suites"][0]["package"] = package
        self.config["checks"] = [["python3", "app/check.py", "python3"]]
        adapter = self.load_config()
        result = stages.offline(self.run, adapter, candidate, timeout=30)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["suites"][0]["ran"], 1)
        self.assertEqual(len(result["checks"]), 1)

    @isolation_incidental
    def test_offline_refuses_package_importable_from_bare_interpreter(self):
        self.config["suites"][0]["package"] = "json"
        result = stages.offline(self.run, self.load_config(), self.base, timeout=30)
        self.assertFalse(result["ok"], result)
        self.assertIn("json is importable outside the tree", " ".join(result["suites"][0]["problems"]), result)

    @isolation_incidental
    def test_fewer_tests_distinguishes_suites_with_same_cwd(self):
        self.config["suites"].append({"cwd": "app", "discover": "other_tests"})
        adapter = self.load_config()
        self.write("app/tests/test_smoke.py", SMOKE)
        candidate = self.commit("remove one of two tests")
        baseline = stages.offline(self.run, adapter, self.base, timeout=30)
        result = stages.offline(self.run, adapter, candidate, timeout=30)
        self.assertTrue(baseline["ok"], baseline)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(stages.fewer_tests(baseline, result)), 1)

    @isolation_incidental
    def test_replay_freezes_base_inputs_and_reports_candidate_fixture_changes(self):
        self.write(f"{self.one}/value.txt", "edited in candidate\n")
        added = "app/fixtures/added"
        self.write(f"{added}/value.txt", "candidate only\n")
        candidate = self.commit("edit and add fixtures")
        result = self.replay(candidate)
        self.assertEqual(result["verdict"], "pass", result)
        self.assertEqual(result["inputs"], 2)
        self.assertEqual(result["fixtures"]["edited"], [self.one])
        self.assertEqual(result["fixtures"]["added"], [added])
        baseline = self.replay(self.base)
        self.assertEqual(result["input_manifest"], baseline["input_manifest"])

    @isolation_incidental
    def test_replay_keeps_input_ids_aligned_when_globs_overlap(self):
        self.config["stages"][1]["inputs"] = ["app/fixtures/on*/", "app/fixtures/*/"]
        self.adapter = self.load_config()
        self.write("app/replay.py", REPLAYER.replace(
            '"revision": 1', '"revision": 2 if value == "second" else 1'
        ))
        candidate = self.commit("change output for second fixture only")
        result = self.replay(candidate)
        self.assertEqual(result["verdict"], "changed", result)
        self.assertEqual(result["inputs"], 2)
        self.assertEqual(set(result["changed"]), {self.two})
        self.assertEqual(result["changed"][self.two]["files"], ["record.json"])
        self.assertEqual(result["changed"][self.two]["json_keys"], {"record.json": ["revision"]})

    @isolation_incidental
    def test_replay_executes_candidate_only_inputs(self):
        added = "app/fixtures/added"
        self.write(f"{added}/value.txt", "bad\n")
        result = self.replay(self.commit("add a fixture that exits nonzero"))
        self.assertEqual(result["fixtures"]["added"], [added])
        self.assertIn(added, result["failed"], result)
        self.assertNotIn(added, result["changed"])

    @outside_sandbox("a nested sandbox")
    def test_replay_source_and_frozen_input_are_read_only(self):
        checks = textwrap.dedent("""\
            for path in (Path("replay.py"), fixture / "value.txt"):
                try:
                    with path.open("a"):
                        pass
                except PermissionError:
                    continue
                raise AssertionError(f"{path} is writable")
        """)
        self.write("app/replay.py", REPLAYER.replace("record = ", checks + "record = "))
        result = self.replay(self.commit("check sandbox write boundaries"))
        self.assertEqual(result["verdict"], "pass", result)

    @isolation_incidental
    def test_replay_reports_exit_and_bad_expected_outputs_as_failures(self):
        scripts = {
            "nonzero": "raise SystemExit(23)\n",
            "absent": "pass\n",
            "empty": (
                "from pathlib import Path\nimport sys\n"
                "Path(sys.argv[2], 'record.json').touch()\n"
            ),
        }
        for case, script in scripts.items():
            with self.subTest(case=case):
                self.write("app/replay.py", script)
                result = self.replay(self.commit(case))
                self.assertEqual(result["verdict"], "fail", result)
                self.assertEqual(set(result["failed"]), {self.one, self.two})
                self.assertEqual(result["changed"], {})

    @isolation_incidental
    def test_no_match_is_an_error_even_when_other_globs_match(self):
        self.config["stages"][1]["inputs"].append("app/fixtures/not_a_directory/")
        self.adapter = self.load_config()
        with self.assertRaises(stages.StageError):
            self.replay(self.base)

    @isolation_incidental
    def test_absolute_globs_and_literal_capture_folder(self):
        captures = self.root / "captures"
        capture = captures / "capture[1]"
        capture.mkdir(parents=True)
        value = capture / "value.txt"
        value.write_text("capture\n", encoding="utf-8")
        self.config["stages"][1]["inputs"] = [str(captures / "*") + "/"]
        self.adapter = self.load_config()

        initial = self.replay(self.base)
        self.assertEqual(initial["verdict"], "pass", initial)
        self.assertEqual(initial["inputs"], 1)
        value.write_text("updated capture\n", encoding="utf-8")
        updated = self.replay(self.base)
        self.assertEqual(updated["verdict"], "pass", updated)
        self.assertNotEqual(initial["input_manifest"], updated["input_manifest"])

        result = self.replay(self.base, extra_input=str(capture))
        self.assertEqual(result["verdict"], "pass", result)
        self.assertEqual(result["inputs"], 1)

    @isolation_incidental
    def test_base_timeout_can_be_retried(self):
        self.write("app/replay.py", "import time\ntime.sleep(2)\n" + REPLAYER)
        candidate = self.commit("slow but successful replay")
        self.config["base"] = candidate
        self.config["stages"][1]["inputs"] = [self.one + "/"]
        self.adapter = self.load_config()
        timed_out = self.replay(candidate, timeout=0.5)
        self.assertEqual(timed_out["verdict"], "fail", timed_out)
        self.assertIn(self.one, timed_out["failed"])
        retried = self.replay(candidate, timeout=30)
        self.assertEqual(retried["verdict"], "pass", retried)

    @isolation_incidental
    def test_integration_requires_same_candidate_and_ordinary_recorded_gates(self):
        self.write("app/allowed.txt", "candidate change\n")
        candidate = self.commit("in-scope change")
        self.gate("offline", candidate)
        self.gate("replay:capture", candidate)
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)
        self.gate("replay", self.base)
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)
        self.gate("replay", candidate, adapter_sha256="different-adapter")
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)
        self.gate("replay", candidate, verdict="fail")
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)
        self.gate("replay", candidate)
        self.integrate(candidate)

    @isolation_incidental
    def test_replay_acceptance_covers_exact_inputs_and_evidence(self):
        self.write("app/allowed.txt", "candidate change\n")
        candidate = self.commit("in-scope change")
        self.gate("offline", candidate)
        changed = {self.one: {"files": ["record.json"]}, self.two: {"files": ["record.json"]}}
        evidence = self.gate("replay", candidate, verdict="changed", changed=changed)
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)
        self.accept(candidate, [self.one], evidence)
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)
        replacement = self.gate(
            "replay", candidate, verdict="changed", changed=changed,
            input_manifest=stages._digest({"new": "manifest"}),
        )
        self.accept(candidate, [self.two, self.one], evidence)
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)
        self.accept(candidate, [self.two, self.one], replacement)
        self.integrate(candidate)

    @isolation_incidental
    def test_integration_checks_protected_paths_and_both_rename_ends(self):
        for source, target in [
            ("app/protected/keep.txt", "app/moved.txt"),
            ("app_other/shared.txt", "app/moved.txt"),
            ("app/raw.txt", "app_other/moved.txt"),
            ("app/raw.txt", "app/protected/moved.txt"),
        ]:
            with self.subTest(source=source, target=target):
                self.git("reset", "--hard", self.base)
                self.git("mv", source, target)
                candidate = self.commit("rename a file")
                self.gate("offline", candidate)
                self.gate("replay", candidate)
                with self.assertRaises(stages.StageError):
                    self.integrate(candidate)

    @isolation_incidental
    def test_integration_uses_pinned_base_and_refuses_adapter_edits(self):
        self.write("app/allowed.txt", "candidate change\n")
        candidate = self.commit("in-scope change")
        self.gate("offline", candidate)
        self.gate("replay", candidate)
        self.git("branch", "-D", "spec-base")
        self.integrate(candidate)
        with self.adapter_path.open("a", encoding="utf-8") as adapter_file:
            adapter_file.write("\n")
        with self.assertRaises(stages.StageError):
            self.integrate(candidate)

    @isolation_incidental
    def test_live_writes_owner_draft_with_stage_evidence(self):
        evidence = {
            "adapter:offline": {"candidate": self.base, "verdict": "pass"},
            "adapter:replay": {"candidate": self.base, "verdict": "changed"},
        }
        path = Path(stages.live_draft(
            self.run, self.adapter, self.adapter["stages"][2], self.base, evidence
        ))
        self.assertEqual(path.parent.resolve(), self.records / "runs" / self.run / "live")
        draft = path.read_text(encoding="utf-8")
        for expected in (self.base, str(self.runbook), "adapter:offline", "adapter:replay"):
            self.assertIn(expected, draft)


if __name__ == "__main__":
    unittest.main()
