import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import getpass
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from tests import directory_services, outside_sandbox

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install_walls.sh"


class InstallWallsDryRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_dry(self, allow, *args):
        shiv = Path(self.tmp.name) / "shiv"
        shiv.mkdir(exist_ok=True)
        (shiv / "auto_tools.json").write_text(json.dumps(allow))
        (shiv / "tool_policy.json").write_text(json.dumps({"hardware_commands": {"benchtool": ["exec"]}}))
        (shiv / "ask_rules.json").write_text(json.dumps(["Bash(git push *)"]))
        env = dict(os.environ, SHIV_HOME=str(shiv), TMPDIR=self.tmp.name,
                   SHIV_REPO=str(SCRIPT.parents[1]), USER=getpass.getuser())  # the script reads USER
        return subprocess.run(["bash", str(SCRIPT), *(args or ("--dry-run",))], capture_output=True,
                              text=True, env=env)

    @outside_sandbox("Directory Services (dscl)", directory_services)
    def test_dry_run_writes_wall_and_managed_settings(self):
        r = self.run_dry(["mcp__s__jira_search"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MCP tools that run without asking: +1", r.stdout)   # the change summary
        base = Path(self.tmp.name) / "shiv-dryrun" / "Library" / "Application Support"
        managed = json.loads((base / "ClaudeCode" / "managed-settings.json").read_text())
        hooks = [h["hooks"][0] for h in managed["hooks"]["PreToolUse"]]
        self.assertEqual([(h["command"], h["args"][0]) for h in hooks], [("/usr/bin/python3", "-I")] * 2)
        for rule in ("Bash(git push *)", "WebFetch", "Edit(**/.mcp.json)"):
            self.assertIn(rule, managed["permissions"]["ask"])
        state = json.loads((base / "OpenShiv" / "installed.json").read_text())
        self.assertEqual(state["hooks"], managed["hooks"]["PreToolUse"])
        self.assertTrue((base / "OpenShiv" / "install_walls.sh").exists())

    # The installer's own Python, unchanged, run against a dry-run root that a test can seed.
    def run_py(self, root, repo=None, owner_home="/nowhere", allow=("mcp__s__jira_search",), policy=None):
        py = SCRIPT.read_text().split("<<'PYEOF'\n", 1)[1].rsplit("\nPYEOF", 1)[0]
        shiv = Path(self.tmp.name) / "shiv"
        shiv.mkdir(exist_ok=True)
        (shiv / "auto_tools.json").write_text(json.dumps(list(allow)))
        (shiv / "tool_policy.json").write_text(json.dumps(policy or {"hardware_commands": {"benchtool": ["exec"]}}))
        (shiv / "ask_rules.json").write_text(json.dumps(["Bash(git push *)"]))
        return subprocess.run(["/usr/bin/python3", "-I", "-", "dry", str(repo or SCRIPT.parents[1]), str(shiv),
                               str(root), str(SCRIPT), owner_home], input=py, capture_output=True, text=True)

    def seed_old_install(self, root, shared=False):
        base = root / "Library" / "Application Support"
        old = base / "AgentShiv"
        old.mkdir(parents=True)
        old_hook = {"matcher": "Bash", "hooks": [{
            "type": "command", "command": "/usr/bin/python3",
            "args": ["-I", "/Library/Application Support/AgentShiv/bash_gate.py"],
            "timeout": 10, "onFailure": "block", "statusMessage": "Agent Shiv gate"}]}
        other = {"matcher": "Read", "hooks": [{"type": "command", "command": "/bin/true"}]}
        (old / "installed.json").write_text(json.dumps({"ask_added": ["Bash(old *)"], "hooks": [old_hook]}))
        (old / "bash_gate.py").write_text("# installed under the former name\n")
        entries = [other, old_hook]
        if shared:  # another tool's hook added into our entry
            entries = [dict(old_hook, hooks=old_hook["hooks"] + other["hooks"])]
        (base / "ClaudeCode").mkdir()
        (base / "ClaudeCode" / "managed-settings.json").write_text(json.dumps(
            {"hooks": {"PreToolUse": entries}, "permissions": {"ask": ["Bash(old *)", "Bash(org *)"]}}))
        return base, old, other

    def test_moves_walls_and_never_deletes_the_former_folder(self):
        root = Path(self.tmp.name) / "root"
        base, old, other = self.seed_old_install(root)
        r = self.run_py(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Moves the walls from /Library/Application Support/AgentShiv", r.stdout)
        self.assertIn("Remove it by hand only after", r.stdout)
        self.assertNotIn("rm -rf", r.stdout.splitlines()[0])  # no ready-made removal command
        managed = json.loads((base / "ClaudeCode" / "managed-settings.json").read_text())
        pre = managed["hooks"]["PreToolUse"]
        self.assertEqual(pre[0], other)
        self.assertEqual([h["hooks"][0]["args"][1] for h in pre[1:]],
                         ["/Library/Application Support/OpenShiv/mcp_gate.py",
                          "/Library/Application Support/OpenShiv/bash_gate.py"])
        for g in ("mcp_gate.py", "bash_gate.py"):  # the gates the new hooks name are in place
            self.assertTrue((base / "OpenShiv" / g).exists())
        self.assertIn("Bash(org *)", managed["permissions"]["ask"])
        self.assertNotIn("Bash(old *)", managed["permissions"]["ask"])
        self.assertEqual(json.loads((base / "OpenShiv" / "installed.json").read_text())["hooks"], pre[1:])
        self.assertEqual(sorted(p.name for p in (base / "OpenShiv").iterdir()),  # no temp files left
                         ["auto_tools.json", "bash_gate.py", "install_walls.sh", "installed.json", "mcp_gate.py",
                          "tool_policy.json"])
        r = self.run_py(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("nothing to change", r.stdout)
        self.assertTrue((old / "bash_gate.py").exists())  # left for the owner to remove
        self.assertEqual(sorted(p.name for p in old.iterdir()), ["bash_gate.py", "installed.json.retired"])

    def test_a_hook_still_naming_the_old_folder_keeps_it(self):
        root = Path(self.tmp.name) / "root"
        base, old, other = self.seed_old_install(root)
        self.assertEqual(self.run_py(root).returncode, 0)
        managed = base / "ClaudeCode" / "managed-settings.json"
        data = json.loads(managed.read_text())
        data["hooks"]["PreToolUse"].append({"matcher": "Read", "hooks": [{
            "type": "command", "command": "/usr/bin/python3",
            "args": ["/Library/Application Support//AgentShiv/./bash_gate.py"]}]})  # written oddly, still works
        managed.write_text(json.dumps(data))
        r = self.run_py(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("still names /Library/Application Support/AgentShiv", r.stdout)
        self.assertTrue(old.exists())

    def test_another_tools_hook_in_a_shared_entry_stays(self):
        root = Path(self.tmp.name) / "root"
        base, old, other = self.seed_old_install(root, shared=True)
        r = self.run_py(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        pre = json.loads((base / "ClaudeCode" / "managed-settings.json").read_text())["hooks"]["PreToolUse"]
        self.assertEqual(pre[0]["hooks"], other["hooks"])
        self.assertNotIn("AgentShiv", json.dumps(pre))

    def test_edit_rules_use_claude_code_path_syntax(self):
        root = Path(self.tmp.name) / "root"
        repo = SCRIPT.parents[1]
        r = self.run_py(root, owner_home=str(repo.parent))
        self.assertEqual(r.returncode, 0, r.stderr)
        ask = json.loads((root / "Library" / "Application Support" / "ClaudeCode" / "managed-settings.json")
                         .read_text())["permissions"]["ask"]
        self.assertIn("Edit(~/%s/scripts/bash_gate.py)" % repo.name, ask)
        root2 = Path(self.tmp.name) / "root2"
        r = self.run_py(root2, owner_home="/nowhere")
        ask = json.loads((root2 / "Library" / "Application Support" / "ClaudeCode" / "managed-settings.json")
                         .read_text())["permissions"]["ask"]
        self.assertIn("Edit(/%s/scripts/bash_gate.py)" % repo, ask)  # // = filesystem root

    def test_installs_itself_and_shows_every_byte(self):
        import shutil
        repo = Path(self.tmp.name) / "repo"
        shutil.copytree(SCRIPT.parents[1] / "scripts", repo / "scripts")
        (repo / "scripts" / "install_walls.sh").write_text("# changed in the checkout\n")
        gate = repo / "scripts" / "bash_gate.py"
        gate.write_text(gate.read_text() + "# \u202ereversed\n")
        root = Path(self.tmp.name) / "root"
        r = self.run_py(root, repo=repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        wall = root / "Library" / "Application Support" / "OpenShiv"
        self.assertEqual((wall / "install_walls.sh").read_bytes(), SCRIPT.read_bytes())
        self.assertIn("\\xe2\\x80\\xaereversed", r.stdout)  # the bytes of U+202E, shown as bytes
        self.assertNotIn("\u202e", r.stdout)
        import hashlib
        self.assertIn("sha256 %s bash_gate.py" % hashlib.sha256(gate.read_bytes()).hexdigest(), r.stdout)

    def test_remote_commands_are_validated_shown_and_installed(self):
        root = Path(self.tmp.name) / "root-rc"
        hw = {"benchtool": ["exec"]}
        r = self.run_py(root, policy={"hardware_commands": hw, "remote_commands": {"platformcli": ["fire", "rm"]}})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("remote-state commands", r.stdout)
        wall = json.loads((root / "Library" / "Application Support" / "OpenShiv" / "tool_policy.json").read_text())
        self.assertEqual(wall, {"hardware_commands": hw, "remote_commands": {"platformcli": ["fire", "rm"]}})
        for bad in ({"platformcli": "fire"}, {"platformcli": []}, ["platformcli"]):
            r = self.run_py(Path(self.tmp.name) / "root-bad", policy={"hardware_commands": hw, "remote_commands": bad})
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertIn("remote_commands", r.stderr + r.stdout)

    @outside_sandbox("Directory Services (dscl)", directory_services)
    def test_invalid_allowlist_refused(self):
        r = self.run_dry({"mcp__s__teams_send_chat_message": False})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refusing", r.stderr + r.stdout)

    @outside_sandbox("Directory Services (dscl)", directory_services)
    def test_preview_escapes_control_characters(self):
        import shutil
        repo = Path(self.tmp.name) / "repo"
        shutil.copytree(SCRIPT.parents[1] / "scripts", repo / "scripts")
        gate = repo / "scripts" / "mcp_gate.py"
        gate.write_text(gate.read_text() + "# \x1b[2Jhidden\n")
        shiv = Path(self.tmp.name) / "shiv"
        shiv.mkdir(exist_ok=True)
        (shiv / "auto_tools.json").write_text(json.dumps(["mcp__s__jira_search"]))
        (shiv / "tool_policy.json").write_text(json.dumps({"hardware_commands": {"benchtool": ["exec"]}}))
        (shiv / "ask_rules.json").write_text(json.dumps(["Bash(git push *)"]))
        env = dict(os.environ, SHIV_HOME=str(shiv), TMPDIR=self.tmp.name, SHIV_REPO=str(repo),
                   USER=getpass.getuser())
        r = subprocess.run(["bash", str(SCRIPT), "--dry-run"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("\x1b", r.stdout)
        self.assertIn("\\x1b[2Jhidden", r.stdout)

    def test_extra_arguments_rejected(self):
        r = self.run_dry(["mcp__s__jira_search"], "--dry-run", "extra")
        self.assertEqual(r.returncode, 2)

    def test_unknown_argument_rejected(self):
        r = self.run_dry(["mcp__s__jira_search"], "--instal")
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
