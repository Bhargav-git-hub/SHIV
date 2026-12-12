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
from tests import outside_sandbox


@outside_sandbox("a nested sandbox")
class RunUnittest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
