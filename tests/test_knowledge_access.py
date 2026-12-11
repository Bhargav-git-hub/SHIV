"""shiv.knowledge access: knowledge folders and never-read paths as Claude Code permissions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import knowledge


class Access(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "shiv"
        self.home.mkdir()
        for p in (mock.patch.object(knowledge, "SHIV_HOME", self.home),
                  mock.patch.object(knowledge, "APPLIED", self.home / "knowledge" / "applied.json")):
            p.start()
            self.addCleanup(p.stop)
        for d in ("docs/repo", "bench", "other"):
            (self.base / d).mkdir(parents=True)

    def config(self, roots, deny=()):
        (self.home / "config.json").write_text(json.dumps({"roots": roots, "deny": list(deny)}))

    def test_nested_and_missing_roots_are_dropped_and_deny_rules_combine(self):
        b = self.base
        self.config([str(b / "docs"), str(b / "docs/repo"), str(b / "bench"), str(b / "missing")],
                    ["~/.codex/auth.json", "Read(~/.codex/sessions/**)"])
        got = knowledge.access()
        self.assertEqual(got["additionalDirectories"], [str((b / "bench").resolve()), str((b / "docs").resolve())])
        self.assertIn("Read(~/.codex/auth.json)", got["deny"])
        self.assertIn("Read(~/.codex/sessions/**)", got["deny"])
        self.assertIn("Read(**/.git-credentials)", got["deny"])
        self.assertEqual(len(got["deny"]), len(set(got["deny"])))

    def test_apply_keeps_other_settings_and_replaces_only_its_own_entries(self):
        b = self.base
        settings = b / "settings.local.json"
        settings.write_text(json.dumps({"hooks": {"SessionStart": []},
                                        "permissions": {"additionalDirectories": ["/mine"], "deny": ["Read(/mine/x)"]}}))
        self.config([str(b / "docs"), str(b / "bench")], ["~/.codex/auth.json"])
        knowledge.apply_access(settings)
        data = json.loads(settings.read_text())
        self.assertEqual(data["hooks"], {"SessionStart": []})
        self.assertEqual(data["permissions"]["additionalDirectories"][0], "/mine")
        self.assertIn(str((b / "docs").resolve()), data["permissions"]["additionalDirectories"])
        self.config([str(b / "other")], [])  # the knowledge config changes
        knowledge.apply_access(settings)
        perms = json.loads(settings.read_text())["permissions"]
        self.assertEqual(perms["additionalDirectories"], ["/mine", str((b / "other").resolve())])
        self.assertIn("Read(/mine/x)", perms["deny"])
        self.assertNotIn("Read(~/.codex/auth.json)", perms["deny"])
        self.assertIn("Read(**/.env)", perms["deny"])


if __name__ == "__main__":
    unittest.main()
