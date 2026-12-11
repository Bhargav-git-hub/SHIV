"""Runner admission (task-add) goes through validate_request; synthetic run in a temp DB only."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import argparse
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv.runner import flow, store as store_mod
from shiv.runner.__main__ import cmd_task_add


class TaskAdd(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patch = mock.patch.object(store_mod, "RUNS_DIR", Path(self.home.name) / "runs")
        patch.start()
        self.addCleanup(patch.stop)
        self.store = store_mod.Store(Path(self.home.name) / "test.db")
        self.addCleanup(self.store.con.close)
        self.run_id = self.store.new_run("t", self.home.name, 0, 0)
        self.ceo = self.add("orchestrator", scope=["."], budget_tokens=1000, budget_seconds=100)["task"]

    def add(self, role, parent=None, scope=("src",), depends_on=(), budget_tokens=100,
            budget_seconds=10.0):
        return cmd_task_add(self.store, argparse.Namespace(
            run=self.run_id, role=role, title="t", parent=parent, requested_by=None,
            scope=list(scope), depends_on=list(depends_on), budget_tokens=budget_tokens,
            budget_seconds=budget_seconds))

    def refused(self, code, **kwargs):
        before = len(self.store.tasks(self.run_id))
        with self.assertRaisesRegex(flow.FlowError, "^request refused: %s$" % code):
            self.add("coder", **kwargs)
        self.assertEqual(len(self.store.tasks(self.run_id)), before)  # nothing admitted

    def test_director_and_manager_admitted(self):
        director = self.add("coder", scope=["src"], budget_tokens=500, budget_seconds=50.0)
        self.assertEqual((director["depth"], director["rank"]), (1, "director"))
        manager = self.add("coder", parent=director["task"], scope=["src/a"], budget_tokens=500,
                           budget_seconds=50.0)
        self.assertEqual((manager["depth"], manager["rank"]), (2, "manager"))

    def test_nan_budget_refused(self):
        # argparse accepts "nan" for --budget-seconds (type=float).
        self.refused("budget_invalid", budget_seconds=float("nan"))

    def test_scope_outside_parent_refused(self):
        director = self.add("coder", scope=["src"])["task"]
        self.refused("scope_outside", parent=director, scope=["lib"])

    def test_malformed_ceo_refused(self):
        for kwargs in ({"budget_seconds": float("nan")}, {"budget_tokens": 0}, {"scope": ()}):
            fresh = self.store.new_run("t2", self.home.name, 0, 0)
            args = dict(scope=["."], budget_tokens=1000, budget_seconds=100.0)
            args.update(kwargs)
            with self.assertRaisesRegex(flow.FlowError, "^the CEO needs a scope and budgets above 0"):
                cmd_task_add(self.store, argparse.Namespace(
                    run=fresh, role="orchestrator", title="ceo", parent=None, requested_by=None,
                    depends_on=[], **{**args, "scope": list(args["scope"])}))
            self.assertEqual(self.store.tasks(fresh), [])


if __name__ == "__main__":
    unittest.main()
