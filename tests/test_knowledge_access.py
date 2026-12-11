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

    def config(self, roots, deny=(), writes=None):
        (self.home / "config.json").write_text(json.dumps({"roots": roots, "deny": list(deny), "writes": writes or {}}))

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
        self.assertEqual(data["hooks"]["SessionStart"], [])
        self.assertTrue(data["hooks"]["PreToolUse"][0]["hooks"][0]["args"][-1].endswith("read_guard.py"))
        self.assertEqual(data["permissions"]["additionalDirectories"][0], "/mine")
        self.assertIn(str((b / "docs").resolve()), data["permissions"]["additionalDirectories"])
        self.config([str(b / "other")], [])  # the knowledge config changes
        knowledge.apply_access(settings)
        perms = json.loads(settings.read_text())["permissions"]
        self.assertEqual(perms["additionalDirectories"], ["/mine", str((b / "other").resolve())])
        self.assertIn("Read(/mine/x)", perms["deny"])
        self.assertNotIn("Read(~/.codex/auth.json)", perms["deny"])
        self.assertIn("Read(**/.env)", perms["deny"])


    def test_write_rules_and_receipt_hooks_merge_and_update(self):
        b = self.base
        settings = b / "settings.local.json"
        hook_mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/bin/true"}]}
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [hook_mine], "SessionStart": []},
                                        "permissions": {"allow": ["Edit(/mine/**)"]}}))
        self.config([str(b / "docs")], [], {"allow": ["~/notes/**"], "ask": ["~/.claude/skills/**"],
                                            "deny": ["~/.codex/auth.json"], "receipts": ["~/notes/*"]})
        out = knowledge.apply_access(settings)
        self.assertEqual((out["allow"], out["ask"], out["receipt_hooks"]), (1, 1, True))
        data = json.loads(settings.read_text())
        self.assertEqual(data["permissions"]["allow"], ["Edit(/mine/**)", "Edit(~/notes/**)"])
        self.assertEqual(data["permissions"]["ask"], ["Edit(~/.claude/skills/**)"])
        self.assertIn("Edit(~/.codex/auth.json)", data["permissions"]["deny"])
        pre = data["hooks"]["PreToolUse"]
        self.assertEqual(pre[0], hook_mine)
        self.assertTrue(pre[1]["hooks"][0]["args"][-1].endswith("read_guard.py"))
        self.assertEqual(pre[2]["hooks"][0]["args"][-1], "pre")
        self.assertEqual(data["hooks"]["PostToolUse"][0]["hooks"][0]["args"][-1], "post")
        self.config([str(b / "docs")], [], {})  # writes removed from the config
        knowledge.apply_access(settings)
        data = json.loads(settings.read_text())
        self.assertEqual(data["permissions"]["allow"], ["Edit(/mine/**)"])
        self.assertNotIn("ask", data["permissions"])
        self.assertEqual(data["hooks"]["SessionStart"], [])
        self.assertEqual(data["hooks"]["PreToolUse"][0], hook_mine)
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 2)  # yours + the read guard
        self.assertNotIn("PostToolUse", data["hooks"])


    def test_an_entry_that_was_already_there_survives_and_a_bad_config_writes_nothing(self):
        b = self.base
        settings = b / "settings.local.json"
        settings.write_text(json.dumps({"permissions": {"deny": ["Read(~/.codex/auth.json)"]}}))
        self.config([str(b / "docs")], ["~/.codex/auth.json"])
        knowledge.apply_access(settings)
        self.config([str(b / "docs")], [])  # the config drops the rule that was already there
        knowledge.apply_access(b / "." / "settings.local.json")  # another spelling of the same file
        self.assertIn("Read(~/.codex/auth.json)", json.loads(settings.read_text())["permissions"]["deny"])
        before = settings.read_text()
        (self.home / "config.json").write_text("{ not json")
        with self.assertRaises(knowledge.KnowledgeError):
            knowledge.apply_access(settings)
        self.assertEqual(settings.read_text(), before)


class ReadGuard(unittest.TestCase):
    GUARD = Path(__file__).resolve().parents[1] / "scripts" / "read_guard.py"

    def run_guard(self, command, config):
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as home:
            if config is not None:
                Path(home, "config.json").write_text(config)
            r = subprocess.run(["/usr/bin/python3", "-I", str(self.GUARD)], capture_output=True, text=True,
                               input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                               env=dict(os.environ, SHIV_HOME=home))
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else "allowed"

    def test_commands_naming_denied_paths_ask(self):
        cfg = json.dumps({"deny": ["~/.codex/auth.json", "~/.claude/projects/**/*.jsonl"]})
        for command in ("cat ~/.codex/auth.json", "cd ~/.codex && cat auth.json", "cat ~/.claude/.credentials.json",
                        "grep x ~/.claude/projects/p/s.jsonl", "cat repo/.env"):
            self.assertEqual(self.run_guard(command, cfg), "ask", command)
        self.assertEqual(self.run_guard("ls ~/Documents && git status", cfg), "allowed")
        self.assertEqual(self.run_guard("ls", "{ not json"), "ask")
        self.assertEqual(self.run_guard("ls", None), "ask")


class WriteReceipt(unittest.TestCase):
    HOOK = Path(__file__).resolve().parents[1] / "scripts" / "write_receipt.py"

    def test_pending_then_done_for_matching_paths_only(self):
        import hashlib
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as home:
            target = Path(home, "notes", "a.md")
            target.parent.mkdir()
            Path(home, "config.json").write_text(json.dumps({"writes": {"receipts": [str(target.parent) + "/*"]}}))
            env = dict(os.environ, SHIV_HOME=home)

            def hook(phase, path):
                subprocess.run(["/usr/bin/python3", "-I", str(self.HOOK), phase], check=True, env=env,
                               input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(path)}}), text=True)
            hook("pre", target)
            target.write_text("new\n")
            hook("post", target)
            hook("pre", Path(home, "elsewhere.md"))
            lines = [json.loads(l) for l in Path(home, "writes.log").read_text().splitlines()]
        self.assertEqual([(l["phase"], l.get("before"), l.get("after")) for l in lines],
                         [("pending", "absent", None), ("done", None, hashlib.sha256(b"new\n").hexdigest())])


if __name__ == "__main__":
    unittest.main()
