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
                  mock.patch.object(knowledge, "APPLIED", self.home / "knowledge" / "applied.json"),
                  mock.patch.object(knowledge, "WALLS_READ_LIST", self.base / "no-walls.json")):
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
        self.assertEqual(got["additionalDirectories"], [])  # a working folder would open it to edits
        self.assertEqual(got["allow"], ["Read(/%s/**)" % (b / "bench").resolve(), "Read(/%s/**)" % (b / "docs").resolve()])
        self.assertTrue(got["allow"][0].startswith("Read(//"))
        self.assertIn("Read(~/.codex/auth.json)", got["deny"])
        self.assertIn("Read(~/.codex/sessions/**)", got["deny"])
        self.assertIn("Read(//**/.git-credentials)", got["deny"])
        self.assertEqual(len(got["deny"]), len(set(got["deny"])))
        self.assertEqual(got["sandbox"]["filesystem"]["denyWrite"], [])
        self.assertEqual({k: got["user_sandbox_filesystem"][k] for k in ("allowWrite", "denyWrite")},
                         {"allowWrite": [str(self.home)], "denyWrite": [str(self.home / c) for c in knowledge.CONTROL_FILES]})
        self.assertEqual(got["ask"], ["Bash(dangerouslyDisableSandbox:true)"])
        self.assertIs(got["sandbox"]["autoAllowBashIfSandboxed"], False)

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
        self.assertEqual(data["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"], "block")
        self.assertEqual(data["permissions"]["additionalDirectories"], ["/mine"])
        self.assertIn("Read(/%s/**)" % (b / "docs").resolve(), data["permissions"]["allow"])
        self.assertTrue(data["sandbox"]["enabled"])
        self.config([str(b / "other")], [])  # the knowledge config changes
        knowledge.apply_access(settings)
        perms = json.loads(settings.read_text())["permissions"]
        self.assertEqual(perms["additionalDirectories"], ["/mine"])
        self.assertEqual(perms["allow"], ["Read(/%s/**)" % (b / "other").resolve()])
        self.assertIn("Read(/mine/x)", perms["deny"])
        self.assertNotIn("Read(~/.codex/auth.json)", perms["deny"])
        self.assertIn("Read(//**/.env)", perms["deny"])
        data = json.loads(settings.read_text())
        data["sandbox"]["enabled"] = False  # changed by hand: the next apply must not undo it
        settings.write_text(json.dumps(data))
        with self.assertRaises(knowledge.KnowledgeError):
            knowledge.apply_access(settings)
        self.assertFalse(json.loads(settings.read_text())["sandbox"]["enabled"])


    def test_write_rules_and_receipt_hooks_merge_and_update(self):
        b = self.base
        settings = b / "settings.local.json"
        hook_mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/bin/true"}]}
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [hook_mine], "SessionStart": []},
                                        "permissions": {"allow": ["Edit(/mine/**)"]}}))
        self.config([str(b / "docs")], [], {"allow": ["~/notes/**"], "ask": ["~/.claude/skills/**", "//**/AGENTS.md"],
                                            "deny": ["~/.codex/auth.json"], "receipts": ["~/notes/*"]})
        out = knowledge.apply_access(settings)
        self.assertEqual((out["allow"], out["ask"], out["receipt_hooks"]), (2, 3, True))
        data = json.loads(settings.read_text())
        self.assertEqual(data["permissions"]["allow"], ["Edit(/mine/**)", "Read(/%s/**)" % (b / "docs").resolve(),
                                                        "Edit(~/notes/**)"])
        self.assertEqual(data["permissions"]["ask"], ["Edit(~/.claude/skills/**)", "Edit(//**/AGENTS.md)",
                                                      "Bash(dangerouslyDisableSandbox:true)"])
        self.assertEqual(data["sandbox"]["filesystem"]["denyWrite"], ["~/.claude/skills/**", "/**/AGENTS.md",
                                                                      "~/.codex/auth.json"])
        self.assertEqual(knowledge.receipt_patterns({"writes": {"receipts": ["/tmp/./notes/*"]}}), ["/tmp/notes/*"])
        self.assertEqual(data["hooks"]["PreToolUse"][2]["matcher"], "Edit|Write|MultiEdit|NotebookEdit")
        self.assertIn("Edit(~/.codex/auth.json)", data["permissions"]["deny"])
        pre = data["hooks"]["PreToolUse"]
        self.assertEqual(pre[0], hook_mine)
        self.assertTrue(pre[1]["hooks"][0]["args"][-1].endswith("read_guard.py"))
        self.assertEqual(pre[2]["hooks"][0]["args"][-1], "pre")
        self.assertEqual(pre[2]["hooks"][0]["onFailure"], "block")
        self.assertEqual(data["hooks"]["PostToolUse"][0]["hooks"][0]["args"][-1], "post")
        self.assertEqual(data["hooks"]["PostToolUseFailure"][0]["hooks"][0]["args"][-1], "failed")
        self.config([str(b / "docs")], [], {})  # writes removed from the config
        knowledge.apply_access(settings)
        data = json.loads(settings.read_text())
        self.assertEqual(data["permissions"]["allow"], ["Edit(/mine/**)", "Read(/%s/**)" % (b / "docs").resolve()])
        self.assertEqual(data["permissions"]["ask"], ["Bash(dangerouslyDisableSandbox:true)"])
        self.assertEqual(data["hooks"]["SessionStart"], [])
        self.assertEqual(data["hooks"]["PreToolUse"][0], hook_mine)
        self.assertEqual(len(data["hooks"]["PreToolUse"]), 2)  # yours + the read guard
        self.assertNotIn("PostToolUse", data["hooks"])
        self.assertNotIn("PostToolUseFailure", data["hooks"])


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

    def test_a_rejected_config_leaves_populated_settings_and_ledger_byte_for_byte(self):
        b = self.base
        settings, user = b / "settings.local.json", b / "settings.json"
        settings.write_text(json.dumps({"permissions": {"allow": ["Edit(/mine/**)"]}, "hooks": {"SessionStart": []}}))
        user.write_text(json.dumps({"model": "opus"}))
        self.config([str(b / "docs")], ["~/.codex/auth.json"], {"allow": ["~/notes/**"], "receipts": ["~/notes/*"]})
        knowledge.apply_access(settings, user)
        before = (settings.read_bytes(), user.read_bytes(), knowledge.APPLIED.read_bytes())
        for bad in ({"writes": {"receipts": "~/notes/*"}}, {"deny": ["Read("]}, {"writes": []}):
            (self.home / "config.json").write_text(json.dumps(bad))
            with self.assertRaises(knowledge.KnowledgeError, msg=bad):
                knowledge.apply_access(settings, user)
            self.assertEqual((settings.read_bytes(), user.read_bytes(), knowledge.APPLIED.read_bytes()), before)

    def test_user_settings_get_the_runtime_folder_and_read_tools_and_keep_their_own_entries(self):
        b = self.base
        settings, user = b / "settings.local.json", b / "settings.json"
        user.write_text(json.dumps({"model": "opus", "sandbox": {"filesystem": {"allowWrite": ["~/.kube"]}},
                                    "permissions": {"allow": ["Bash(ls)"]}}))
        walls = b / "walls.json"
        walls.write_text(json.dumps(["mcp__srv_Jira__jira_search", "mcp__shiv-isolated__run", "Bash(rm *)",
                                     "mcp__srv_Jira__jira_get_issue"]))
        p = mock.patch.object(knowledge, "WALLS_READ_LIST", walls)
        p.start()
        self.addCleanup(p.stop)
        self.config([str(b / "docs")])
        knowledge.apply_access(settings, user)
        self.assertEqual(json.loads(user.read_text())["permissions"]["allow"],
                         ["Bash(ls)", "mcp__srv_Jira__jira_get_issue", "mcp__srv_Jira__jira_search"])
        walls.write_text(json.dumps(["mcp__srv_Jira__jira_search"]))  # the walls drop a tool
        knowledge.apply_access(settings, user)
        self.assertEqual(json.loads(user.read_text())["permissions"]["allow"], ["Bash(ls)", "mcp__srv_Jira__jira_search"])
        fs = json.loads(user.read_text())["sandbox"]["filesystem"]
        self.assertEqual(fs["allowWrite"], ["~/.kube", str(self.home)])
        self.assertIn(str(self.home / "*.json"), fs["denyWrite"])
        knowledge.apply_access(settings, user)  # again: nothing doubles
        self.assertEqual(json.loads(user.read_text())["sandbox"]["filesystem"], fs)
        self.assertEqual(json.loads(user.read_text())["model"], "opus")
        with self.assertRaises(knowledge.KnowledgeError):
            knowledge.apply_access(settings, b / "." / "settings.local.json")

    def test_command_line_connector_rules_go_to_the_user_settings(self):
        from shiv import connectors
        b = self.base
        settings, user = b / "settings.local.json", b / "settings.json"
        p = mock.patch.object(connectors, "SHIV_HOME", self.home)
        p.start()
        self.addCleanup(p.stop)
        cfg = {"roots": [str(b / "docs")], "connectors": {"clis": {"tool": {
            "check": ["tool", "whoami"], "principal_field": "email", "allow": ["Bash(tool list *)"],
            "ask": ["Bash(tool *create*)"], "hosts": ["api.example.com"], "unsandboxed": ["tool *"]}}}}
        (self.home / "config.json").write_text(json.dumps(cfg))
        knowledge.apply_access(settings, user)
        data = json.loads(user.read_text())
        self.assertEqual((data["permissions"]["allow"], data["permissions"]["ask"]), (["Bash(tool list *)"], ["Bash(tool *create*)"]))
        self.assertEqual((data["sandbox"]["network"]["allowedDomains"], data["sandbox"]["excludedCommands"]),
                         (["api.example.com"], ["tool *"]))
        cfg["connectors"]["clis"]["tool"]["ask"] = "Bash(x)"  # not a list: refused, nothing written
        (self.home / "config.json").write_text(json.dumps(cfg))
        before = user.read_bytes()
        with self.assertRaises(knowledge.KnowledgeError):
            knowledge.apply_access(settings, user)
        self.assertEqual(user.read_bytes(), before)

    def test_wrong_field_types_and_an_older_ledger_write_nothing(self):
        b = self.base
        settings = b / "settings.local.json"
        settings.write_text("{}")
        for cfg in ({"roots": [str(b / "docs")], "deny": "abc"}, {"roots": str(b / "docs")},
                    {"writes": {"allow": "~/x"}}, {"writes": {"alow": []}}, {"writes": []}, {"deny": [""]},
                    {"deny": ["Read("]}, {"deny": ["Read(~/a) Read(~/b)"]}, {"writes": {"ask": ["Bash(rm *)"]}},
                    {"deny": ["~/a\n~/b"]}, {"roots": ["Read(~/x)"]}, {"deny": ["Edit(~/x)"]},
                    {"writes": {"allow": ["Read(~/x)"]}}, {"writes": {"receipts": ["notes/*"]}},
                    {"writes": {"receipts": ["Edit(~/x)"]}}):
            (self.home / "config.json").write_text(json.dumps(cfg))
            with self.assertRaises(knowledge.KnowledgeError, msg=cfg):
                knowledge.apply_access(settings)
        self.config([str(b / "docs")], ["Read(~/.codex/sessions/**)", "~/plain path/x"])
        self.assertIn("Read(~/plain path/x)", knowledge.access()["deny"])
        knowledge.APPLIED.parent.mkdir(parents=True)
        knowledge.APPLIED.write_text(json.dumps({str(settings.resolve()): {"deny": ["Read(/theirs)"]}}))
        with self.assertRaises(knowledge.KnowledgeError):
            knowledge.apply_access(settings)
        self.assertEqual(settings.read_text(), "{}")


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

    def hook(self, home, phase, path, call="t1", tool="Write", key="file_path"):
        import os
        import subprocess
        return subprocess.run(["/usr/bin/python3", "-I", str(self.HOOK), phase], capture_output=True, text=True,
                              env=dict(os.environ, SHIV_HOME=home),
                              input=json.dumps({"tool_name": tool, "tool_use_id": call,
                                                "tool_input": {key: str(path)}}))

    def test_pending_then_done_with_the_call_id_for_matching_paths_only(self):
        import hashlib
        with tempfile.TemporaryDirectory() as home:
            target = Path(home, "notes", "a.md")
            target.parent.mkdir()
            Path(home, "config.json").write_text(json.dumps({"writes": {"receipts": [str(target.parent) + "/*"]}}))
            self.assertEqual(self.hook(home, "pre", target).returncode, 0)
            target.write_text("new\n")
            self.assertEqual(self.hook(home, "post", target).returncode, 0)
            self.assertEqual(self.hook(home, "pre", Path(home, "elsewhere.md")).returncode, 0)
            self.assertEqual(self.hook(home, "failed", target, "t2").returncode, 0)
            self.assertEqual(self.hook(home, "pre", target, "t3", "NotebookEdit", "notebook_path").returncode, 0)
            lines = [json.loads(l) for l in Path(home, "writes.log").read_text().splitlines()]
        self.assertEqual([(l["phase"], l["id"], l.get("before"), l.get("after")) for l in lines],
                         [("pending", "t1", "absent", None), ("done", "t1", None, hashlib.sha256(b"new\n").hexdigest()),
                          ("failed", "t2", None, hashlib.sha256(b"new\n").hexdigest()),
                          ("pending", "t3", hashlib.sha256(b"new\n").hexdigest(), None)])

    def test_a_pattern_with_dot_segments_still_matches_the_event_path(self):
        with tempfile.TemporaryDirectory() as home:
            target = Path(home, "notes", "a.md")
            target.parent.mkdir()
            Path(home, "config.json").write_text(json.dumps({"writes": {"receipts": [home + "/./notes/*"]}}))
            self.assertEqual(self.hook(home, "pre", target).returncode, 0)
            line = json.loads(Path(home, "writes.log").read_text())
        self.assertEqual((line["phase"], line["path"]), ("pending", str(target)))

    def test_a_receipt_that_cannot_be_written_blocks_the_write(self):
        with tempfile.TemporaryDirectory() as home:
            target = Path(home, "a.md")
            Path(home, "config.json").write_text(json.dumps({"writes": {"receipts": [str(target)]}}))
            Path(home, "writes.log").mkdir()  # the log path cannot be opened for appending
            pre, post = self.hook(home, "pre", target), self.hook(home, "post", target)
            self.assertEqual((pre.returncode, "blocked" in pre.stderr), (2, True))
            self.assertEqual(post.returncode, 1)
            Path(home, "config.json").write_text("{ not json")
            self.assertEqual(self.hook(home, "pre", target).returncode, 2)
            Path(home, "config.json").write_text(json.dumps({"writes": {"receipts": str(target)}}))
            self.assertEqual(self.hook(home, "pre", target).returncode, 2)  # a string, not a list
            for cfg in ({"writes": []}, {"writes": {"receipts": ["a.md"]}}, []):  # not objects; relative
                Path(home, "config.json").write_text(json.dumps(cfg))
                self.assertEqual(self.hook(home, "pre", target).returncode, 2, cfg)


if __name__ == "__main__":
    unittest.main()
