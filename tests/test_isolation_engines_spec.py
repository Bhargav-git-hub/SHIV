import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import engines, evals, isolated
from shiv.runner import procs


class ChunkOneTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.definition = self.root / "validator.md"
        self.definition.write_text(
            "---\nname: validator\n---\nCheck the evidence.\n",
            encoding="utf-8",
        )

    def enter(self, directory):
        previous = Path.cwd()
        os.chdir(directory)
        self.addCleanup(os.chdir, previous)

    def prepare_trial(self):
        repo = self.root / "repo"
        repo.mkdir()
        (self.root / "packet.txt").write_text("Synthetic packet", encoding="utf-8")
        answer = self.root / "answer.json"
        index = self.root / "trials.json"
        index.write_text(
            json.dumps({"trial": {"repo": str(repo), "answer": str(answer)}}),
            encoding="utf-8",
        )
        index_patch = mock.patch.object(evals, "TRIALS", index)
        run_patch = mock.patch.object(procs, "CURRENT_RUN", None)
        for patch in (index_patch, run_patch):
            patch.start()
            self.addCleanup(patch.stop)
        return index, answer

    def run_trial(self):
        return evals.trial_run(
            "trial", engine="fake", definition=str(self.definition)
        )

    def engine_result(self, answer, *, ok):
        return {
            "ok": ok,
            "text": json.dumps(answer),
            "engine": "fake",
            "kind": "codex",
            "model": None,
            "usage": None,
            "cost_usd": None,
            "exit": 0 if ok else 1,
            "timed_out": False,
            "seconds": 0.1,
        }

    def test_unqualified_backend_does_not_wrap_the_command(self):
        with mock.patch.object(procs, "qualified", return_value=False):
            with mock.patch.object(procs, "_wrap") as wrap:
                with self.assertRaises(procs.IsolationError):
                    procs.isolate(["python3", "-V"], [])
        wrap.assert_not_called()

    def test_bare_executable_does_not_add_home_to_readable_paths(self):
        home = self.root / "home"
        checkout = home / "checkout"
        checkout.mkdir(parents=True)
        self.enter(checkout)
        with (
            mock.patch.object(procs, "HOME_REAL", home),
            mock.patch.object(procs, "_backend", return_value="sandbox-exec"),
            mock.patch.object(procs, "_sbpl", wraps=procs._sbpl) as profile,
        ):
            procs._wrap(["python3", "-V"], [], readable=[checkout])

        args, kwargs = profile.call_args
        readable = kwargs["readable"] if "readable" in kwargs else args[3]
        self.assertIn(checkout, map(Path, readable))
        self.assertNotIn(home, map(Path, readable))

    def test_launcher_refuses_writable_checkout_root_and_parent(self):
        checkout = self.root / "checkout"
        checkout.mkdir()
        self.enter(checkout)
        for directory in (".", ".."):
            with self.subTest(directory=directory):
                with (
                    mock.patch.object(isolated, "run_isolated") as launch,
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    try:
                        code = isolated.main(
                            ["--write", directory, "--", "python3", "-V"]
                        )
                    except SystemExit as exc:
                        code = exc.code
                launch.assert_not_called()
                self.assertIsInstance(code, int)
                self.assertNotEqual(code, 0)

    def test_launcher_reports_containment_problem_as_failure(self):
        result = {"exit": 0, "output": "", "problems": ["a process remains alive"]}
        with (
            mock.patch.object(isolated, "run_isolated", return_value=result),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = isolated.main(["--", "python3", "-V"])
        self.assertIsInstance(code, int)
        self.assertNotEqual(code, 0)

    def test_policy_rejections_happen_before_engine_launch(self):
        cases = (
            ({"kind": "codex", "data": "public"}, False),
            ({"kind": "codex", "data": "company", "tools": False}, True),
            ({"kind": "command", "data": "company", "argv": ["fake"]}, False),
        )
        for config, needs_tools in cases:
            with self.subTest(config=config, needs_tools=needs_tools):
                with (
                    mock.patch.object(engines, "engine_for", return_value=("fake", config)),
                    mock.patch.object(engines, "run_limited") as launch,
                    mock.patch.object(engines, "isolate") as isolate,
                ):
                    with self.assertRaises(engines.EngineError):
                        engines.run(
                            "validator",
                            self.definition,
                            "Synthetic company packet",
                            self.root,
                            needs_tools=needs_tools,
                        )
                launch.assert_not_called()
                isolate.assert_not_called()

    def test_json_answer_selects_the_last_complete_object(self):
        reply = 'Draft {"verdict": "fail"}\nFinal {"verdict": "pass"}\nTrailing {'
        self.assertEqual(engines.json_answer(reply), {"verdict": "pass"})

    def test_failed_trial_reply_does_not_become_an_answer(self):
        _, answer = self.prepare_trial()
        result = self.engine_result({"verdict": "pass"}, ok=False)
        with mock.patch.object(engines, "run", return_value=result):
            try:
                self.run_trial()
            except (engines.EngineError, SystemExit):
                pass
        self.assertFalse(answer.exists())

    def test_trial_rerun_does_not_credit_old_answer_to_new_engine(self):
        index, answer = self.prepare_trial()
        old_answer = {"verdict": "fail"}
        new_answer = {"verdict": "pass"}
        answer.write_text(json.dumps(old_answer), encoding="utf-8")
        previous = json.loads(index.read_text(encoding="utf-8"))
        previous["trial"]["engine_run"] = {"engine": "previous"}
        index.write_text(json.dumps(previous), encoding="utf-8")

        with mock.patch.object(
            engines, "run", return_value=self.engine_result(new_answer, ok=True)
        ):
            try:
                self.run_trial()
            except (engines.EngineError, SystemExit):
                pass

        recorded = json.loads(index.read_text(encoding="utf-8"))
        current_engine = recorded["trial"]["engine_run"]["engine"]
        saved_answer = json.loads(answer.read_text(encoding="utf-8"))
        if current_engine == "fake":
            self.assertEqual(saved_answer, new_answer)
        else:
            self.assertEqual(current_engine, "previous")
            self.assertEqual(saved_answer, old_answer)


if __name__ == "__main__":
    unittest.main()
