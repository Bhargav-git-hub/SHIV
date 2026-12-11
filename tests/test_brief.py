import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import brief
from shiv.runner import store as store_mod


class Brief(unittest.TestCase):
    def test_footer_and_resume(self):
        with tempfile.TemporaryDirectory() as home:
            runs = Path(home) / "runs"
            with mock.patch.object(store_mod, "RUNS_DIR", runs), mock.patch.object(brief, "RUNS_DIR", runs), \
                    mock.patch.object(brief, "SHIV_HOME", Path(home)):
                s = store_mod.Store(Path(home) / "shiv.db")
                run = s.new_run("t", "/w", 1000, 100)
                ceo = s.add_task(run, "orchestrator", "ceo", depth=0, scope=["."], budget_tokens=1000, budget_seconds=100)
                task = s.add_task(run, "coder", "c", parent=ceo, scope=["src/a.py"], budget_tokens=10, budget_seconds=5)
                text = brief.footer(s, task)
                self.assertNotIn("$", text)  # every placeholder filled
                for part in ("src/a.py", str(runs / run / "returns" / (task + ".json")), "10 tokens / 5 s", "partial"):
                    self.assertIn(part, text)
                self.assertIn(run, brief.resume(s))


if __name__ == "__main__":
    unittest.main()
