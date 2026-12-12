import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from shiv.runner.procs import expected_tests, run_unittest
from tests import isolation_incidental, outside_sandbox


@isolation_incidental
class RunUnittest(unittest.TestCase):
    @isolation_incidental
    def test_failing_subtest_counts_as_failed_not_missing(self):
        with tempfile.TemporaryDirectory() as wt:
            suite = Path(wt) / "acc"
            suite.mkdir()
            (suite / "__init__.py").touch()
            (suite / "test_x.py").write_text(textwrap.dedent("""
                import unittest
                class T(unittest.TestCase):
                    def test_ok(self):
                        pass
                    def test_sub(self):
                        for v in (1, 2):
                            with self.subTest(v=v):
                                self.assertEqual(v, 1)
            """))
            r = run_unittest(wt, "acc", 60, expected=expected_tests(suite))
            self.assertEqual((r["ran"], r["failed"], r["missing"], r["problems"], r["ok"]),
                             (2, ["T.test_sub"], [], [], False))


@unittest.skipUnless(sys.platform == "darwin", "sandbox detection is macOS-only so far")
@outside_sandbox("a nested sandbox")
class SandboxDetection(unittest.TestCase):
    def test_tests_skip_only_inside_a_sandbox(self):
        import tests
        from shiv.runner.procs import run_isolated
        self.assertFalse(tests.INSIDE_SANDBOX)
        root = Path(tests.__file__).resolve().parents[1]
        res = run_isolated(["python3", "-c", "import tests; print(tests.INSIDE_SANDBOX)"], root, [], 120,
                           env={"PATH": "%s:/usr/bin:/bin" % Path(sys.executable).parent})
        self.assertEqual((res["exit"], res["problems"]), (0, []), res["output"])
        self.assertEqual(res["output"].strip().splitlines()[-1:], ["True"], res["output"])


class IsolationIncidental(unittest.TestCase):
    def test_only_marked_tests_run_unwrapped_and_only_inside_a_sandbox(self):
        import tests
        from unittest import mock
        from shiv.runner import procs
        wrap = mock.Mock(side_effect=lambda cmd, *a, **k: ["wrapped"] + list(cmd))  # no real sandbox here
        for inside in (True, False):
            seen = []

            class Probe(unittest.TestCase):
                def setUp(self):
                    seen.append((self._testMethodName, procs.isolate(["x"], [])))

                @tests.isolation_incidental
                def test_marked(self):
                    seen.append(("in test_marked", procs.isolate(["x"], [])))

                def test_unmarked(self):
                    seen.append(("in test_unmarked", procs.isolate(["x"], [])))
            with mock.patch.object(tests, "INSIDE_SANDBOX", inside), \
                    mock.patch.object(procs, "qualified", lambda: True), mock.patch.object(procs, "_wrap", wrap):
                probe = tests.isolation_incidental(Probe)
                result = unittest.TestResult()
                unittest.TestSuite([probe("test_marked"), probe("test_unmarked")]).run(result)
            self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
            marked = ["x"] if inside else ["wrapped", "x"]
            self.assertEqual(seen, [("test_marked", marked), ("in test_marked", marked),
                                    ("test_unmarked", ["wrapped", "x"]), ("in test_unmarked", ["wrapped", "x"])],
                             "inside=%s" % inside)


if __name__ == "__main__":
    unittest.main()
