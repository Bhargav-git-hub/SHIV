"""Role definitions: install links and the scorer's definition-tag check (temp folders only)."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import evals, tune
from shiv.runner.store import Store


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.defs = Path(self.tmp.name) / "agents"
        self.defs.mkdir()
        (self.defs / "shiv-x.md").write_text("---\nname: shiv-x\n---\nDefinition version: shiv-x/1\n")
        p = mock.patch.object(tune, "DEFINITIONS", self.defs)
        p.start()
        self.addCleanup(p.stop)
        self.agents = Path(self.tmp.name) / "runtime"
        p = mock.patch.dict(os.environ, {"SHIV_AGENT_DIR": str(self.agents)})
        p.start()
        self.addCleanup(p.stop)

    def test_links_once_and_is_idempotent(self):
        self.assertEqual(tune.install()[0]["action"], "linked")
        self.assertEqual(tune.install()[0]["action"], "already linked")
        self.assertTrue(tune.status()[0]["installed"])

    def test_never_replaces_a_foreign_file(self):
        self.agents.mkdir()
        (self.agents / "shiv-x.md").write_text("someone else's")
        with self.assertRaises(SystemExit):
            tune.install()
        self.assertEqual((self.agents / "shiv-x.md").read_text(), "someone else's")


class DefinitionTag(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        case = root / "cases" / "c1"
        case.mkdir(parents=True)
        (case / "case.json").write_text(json.dumps({"id": "c1", "set": "dev", "expected_verdict": "pass",
                                                    "planted": [], "true_claims": ["c1"]}))
        for f in ("spec.md", "report.md", "planted.patch"):
            (case / f).write_text("")
        self.defn = root / "shiv-v.md"
        self.defn.write_text("Definition version: shiv-v/2\n")
        self.root = root
        db = Store(root / "t.db")
        self.addCleanup(db.con.close)
        orig = evals._store
        patches = [mock.patch.object(evals, "CASES", root / "cases"),
                   mock.patch.object(evals, "TRIALS", root / "trials.json"),
                   mock.patch.object(evals, "_store", lambda store=None: orig(db))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def score(self, tag, definition):
        answer = {"verdict": "pass", "claims": [{"id": "c1", "result": "supported", "evidence": "e"}],
                  "defects": [], "scope_violations": []}
        if definition is not None:
            answer["definition"] = definition
        path = self.root / (tag + ".json")
        path.write_text(json.dumps(answer))
        index = json.loads(evals.TRIALS.read_text()) if evals.TRIALS.exists() else {}
        index[tag] = {"case_id": "c1", "case_rev": evals.case_rev(evals.CASES / "c1"), "set": "dev",
                      "repo": "", "candidate": "x", "answer": str(path), "scored": False, "harness": "h"}
        evals.TRIALS.write_text(json.dumps(index))
        return evals.trial_score_cmd(tag, "shiv-v", str(self.defn), [])["validity"]

    def test_right_missing_and_wrong_tags(self):
        self.assertEqual(self.score("t1", "shiv-v/2"), "valid")
        self.assertEqual(self.score("t2", None), "wrong definition")
        self.assertEqual(self.score("t3", "shiv-v/1"), "wrong definition")


if __name__ == "__main__":
    unittest.main()
