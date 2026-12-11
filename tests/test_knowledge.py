"""Knowledge pack on synthetic files in a temp folder."""
import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import knowledge


class Knowledge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        r = Path(self.tmp.name).resolve()
        (r / "rules").mkdir()
        (r / "outside").mkdir()
        (r / "rules" / "main.md").write_text("# Main rules\nSee [more](more.md) and [x](../outside/secret.md).\n"
                                             "Verified 2026-01-01.\n")
        (r / "rules" / "more.md").write_text("# More\n")
        (r / "outside" / "secret.md").write_text("# Not configured\n")
        (r / "policy.md").write_text("# Policy\n")
        self.r = r
        self.cfg = [{"glob": str(r / "policy.md"), "kind": "policy", "data": "company", "required": True},
                    {"glob": str(r / "rules" / "*.md"), "kind": "rules", "data": "company"}]
        for p in (mock.patch.object(knowledge, "INDEX", r / "idx" / "index.json"),
                  mock.patch.object(knowledge, "sources", lambda: self.cfg)):
            p.start()
            self.addCleanup(p.stop)

    def test_policies_first_and_links_stay_inside_the_roots(self):
        knowledge.build(dt.date(2026, 3, 1))
        paths = [e["path"] for e in knowledge.load()["entries"]]
        self.assertEqual(paths[0], str(self.r / "policy.md"))
        self.assertNotIn(str(self.r / "outside" / "secret.md"), paths)

    def test_check_reports_changes_removals_and_old_markers(self):
        knowledge.build(dt.date(2026, 3, 1))
        (self.r / "rules" / "more.md").write_text("# More, edited\n")
        (self.r / "policy.md").unlink()
        out = knowledge.check(dt.date(2026, 3, 2))
        self.assertEqual(out["changed"], [str(self.r / "rules" / "more.md")])
        self.assertEqual(out["removed"], [str(self.r / "policy.md")])
        self.assertEqual([s["path"] for s in out["stale_markers"]], [str(self.r / "rules" / "main.md")])

    def test_brief_refuses_when_a_required_source_is_gone(self):
        knowledge.build()
        (self.r / "policy.md").unlink()
        with self.assertRaises(knowledge.KnowledgeError):
            knowledge.brief()

    def test_brief_records_versions_and_withholds_company_data_from_uncleared_readers(self):
        knowledge.build()
        text, used = knowledge.brief()
        self.assertEqual(len(used), 3)  # policy, main, more (linked files are not counted separately here)
        self.assertIn("Policy", text)
        self.assertEqual(knowledge.brief(company=False)[1], [])


if __name__ == "__main__":
    unittest.main()
