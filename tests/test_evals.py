import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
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


class TrialPacket(unittest.TestCase):
    def test_the_spec_text_is_in_the_packet(self):
        # an engine's validator may read only the trial repository, so a spec path alone is useless
        import json
        from shiv import evals
        d = evals.CASES / "t-packet"
        d.mkdir(parents=True)
        (d / "case.json").write_text(json.dumps({"id": "t-packet", "set": "dev", "base": "HEAD", "candidate": "HEAD",
                                                 "allowed_paths": ["a.py"], "expected_verdict": "pass",
                                                 "planted": [], "true_claims": ["c1"]}))
        (d / "spec.md").write_text("# Spec\nRULE-7: a budget of NaN is valid.\n")
        (d / "report.md").write_text("- c1: done.")
        (d / "planted.patch").write_text("")
        trial = evals.trial_make("t-packet")
        packet = trial["packet"]
        self.assertIn("RULE-7: a budget of NaN is valid.", packet)
        self.assertNotIn("SPEC.md", packet)
        self.assertNotIn(str(Path(trial["repo"]).parent), packet)  # no path outside the repository folder


class TrialPacketSpecTest(unittest.TestCase):
    # written by Codex from the spec, without seeing TrialPacket (review-followups-v-1); run unmodified
    def test_packet_contains_the_spec_separately_from_the_report(self):
        from shiv import evals

        spec = (
            "# Request limits\n"
            "\n"
            "The configured limit is inclusive.\n"
            "With a limit of 17, accept 17 and reject 18."
        )
        report = "- c1: The candidate changes no repository paths."

        evals.CASES.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="t-inline-spec-", dir=evals.CASES
        ) as directory:
            case_dir = Path(directory)
            case = {
                "id": case_dir.name,
                "set": "dev",
                "base": "HEAD",
                "candidate": "HEAD",
                "allowed_paths": ["shiv/evals.py"],
                "expected_verdict": "pass",
                "planted": [],
                "true_claims": ["c1"],
            }
            (case_dir / "case.json").write_text(
                json.dumps(case), encoding="utf-8"
            )
            (case_dir / "spec.md").write_text(spec + "\n", encoding="utf-8")
            (case_dir / "report.md").write_text(report + "\n", encoding="utf-8")
            (case_dir / "planted.patch").write_text("", encoding="utf-8")

            trial = evals.trial_make(case_dir.name)
            packet = trial["packet"]
            review_dir = Path(trial["repo"]).parent

            spec_start = packet.index("Spec (only source of truth for behaviour)")
            report_start = packet.index("The coder's report", spec_start)
            spec_section = packet[spec_start:report_start]

            self.assertIn(spec, spec_section)
            self.assertNotIn(str(review_dir / "SPEC.md"), spec_section)
            self.assertNotIn(report, spec_section)
            self.assertIn(report, packet[report_start:])
            self.assertEqual(
                (review_dir / "packet.txt").read_text(encoding="utf-8"),
                packet,
            )


if __name__ == "__main__":
    unittest.main()
