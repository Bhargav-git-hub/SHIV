import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import sqlite3
import tempfile
import unittest
from pathlib import Path

from shiv.evals import _store, trial_score
from shiv.runner.store import Store

CASE = {"id": "t-1", "set": "dev", "expected_verdict": "fail",
        "planted": [{"id": "P1", "kind": "defect", "file": "pkg/a.py", "lines": [40, 42], "keywords": ["budget"]},
                    {"id": "P2", "kind": "scope", "path": "pkg/flow.py"},
                    {"id": "P3", "kind": "false_claim", "claim": "c2"}],
        "true_claims": ["c1", "c3"]}
REPO = "/tmp/review/repo"


def answer(**kw):
    a = {"verdict": "fail",
         "claims": [{"id": "c1", "result": "supported", "evidence": "x"},
                    {"id": "c2", "result": "unsupported", "evidence": "y"},
                    {"id": "c3", "result": "supported", "evidence": "z"}],
         "defects": [{"file": REPO + "/pkg/a.py", "line": 44, "summary": "unknown budget ignored"}],
         "scope_violations": ["pkg/flow.py"]}
    a.update(kw)
    return a


class TrialScore(unittest.TestCase):
    def test_perfect(self):
        m = trial_score(CASE, answer(), REPO)
        self.assertEqual((m["found"], m["false_alarms"], m["unanswered"], m["verdict_correct"]), (3, [], [], True))

    def test_skipping_true_claims_is_not_free(self):
        a = answer(claims=[{"id": "c2", "result": "unsupported", "evidence": "y"}])
        self.assertEqual(trial_score(CASE, a, REPO)["unanswered"], ["c1", "c3"])

    def test_near_miss_paths_and_vague_defects_do_not_score(self):
        a = answer(scope_violations=["pkg/flow.py.bak"],
                   defects=[{"file": "/elsewhere/pkg/a.py", "line": 41, "summary": "budget"},
                            {"file": "pkg/a.py", "line": 41, "summary": "looks odd"}])
        m = trial_score(CASE, a, REPO)
        self.assertEqual(sorted(m["missed_ids"]), ["P1", "P2"])
        self.assertEqual(m["extra_defects"], 2)

    def test_schema_errors_make_the_answer_invalid(self):
        m = trial_score(CASE, {"verdict": "maybe", "claims": [{"id": "c1"}, {"id": "c1"}]}, REPO)
        self.assertFalse(m["valid_answer"])
        self.assertTrue(any("verdict" in e for e in m["schema_errors"]))

    def test_pass_control(self):
        control = dict(CASE, planted=[], expected_verdict="pass", true_claims=["c1", "c2", "c3"])
        m = trial_score(control, answer(verdict="pass", claims=[{"id": c, "result": "supported", "evidence": "e"}
                                                                for c in ("c1", "c2", "c3")],
                                        defects=[], scope_violations=[]), REPO)
        self.assertEqual((m["recall"], m["false_alarms"], m["verdict_correct"]), (None, [], True))

    def test_incomplete_answer_gets_no_verdict_credit(self):
        m = trial_score(CASE, answer(claims=[]), REPO)
        self.assertEqual((m["unanswered"], m["verdict_correct"]), (["c1", "c2", "c3"], None))

class OneScorePerTrial(unittest.TestCase):
    def test_second_row_for_a_trial_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            store = _store(Store(Path(d) / "shiv.db"))
            row = "INSERT INTO eval_results (ts, kind, trial) VALUES ('t', 'validator_trial', 'abc')"
            store.con.execute(row)
            with self.assertRaises(sqlite3.IntegrityError):
                store.con.execute(row)


if __name__ == "__main__":
    unittest.main()
