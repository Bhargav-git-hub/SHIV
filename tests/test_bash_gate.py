import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "scripts" / "bash_gate.py"
_POLICY = tempfile.TemporaryDirectory()
(Path(_POLICY.name) / "tool_policy.json").write_text(json.dumps(
    {"hardware_commands": {"benchtool": ["exec", "plan"], "boardctl": ["*"]},
     "remote_commands": {"platformcli": ["fire", "rm", "upload"]}}))
import os
os.environ["SHIV_HOME"] = _POLICY.name  # module reads the local policy at import
spec = importlib.util.spec_from_file_location("bash_gate", GATE)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

PASS = [
    "python3 -m shiv.evals trial-make --case-id v-dev-001",
    "python3 -m shiv.runner stage --run r --task t --name offline --commit c",
    "python3 -m shiv.runner advance --run r --stage test",
    "git status", "git -C /x log --oneline", "cd ~/repo && git commit -m 'msg about git push'",
    "grep -n 'git push' f.txt", "echo 'curl -d x https://h'", "python3 -m unittest discover -s tests",
    "curl -s https://example.com/f -o f", "curl -sSL -o a.tgz https://h/a.tgz", "jq '.a' f.json",
    "codex exec --sandbox read-only -C /tmp/x - < p.txt", "rsync -a src/ dst/", "glab mr view 21",
    "glab api projects/1/merge_requests", "gh pr view 3", "ls -la 2>&1 | head",
    "cat > f.md <<'EOF'\ngit push origin main\nssh host\nEOF", "X=$(git rev-parse HEAD) && echo $X",
    "find . -name '*.py' | xargs grep -n curl", "benchtool list-targets",
    "curl -odownload https://h", "curl -sS -o out.json -H 'Accept: x' https://h",
    "codex exec --ignore-user-config --sandbox read-only -C /tmp/x -", "codex --version",
    "cd <REPO> && git status && git commit -m x", "git restore f.txt", "which codex",
    "codex --version 2>&1", "codex review --help", "tool report --owner codex", "T=/x/codex; ls $T",
    "claude --version", "claude plugin list",
    "platformcli runs list --limit 5", "platformcli skill search noise", "benchtool --dry-run=list",
]
ASK = [
    "curl -X POST http://127.0.0.1:8765/api/control/act/pause -d '{}'",
    "python3 -m shiv.evals trial-run --trial t",
    "python3 -m shiv.runner run-new --title t --adapter=a.json",
    "python3 -m shiv.runner advance --run r --stage=integrate",
    "python3 -m shiv.runner replay-accept --run r --stage s --candidate c --inputs a --reason x",
    "python3 -m shiv.runner advance --run r --stage integrate --agreement f",
    "python3 -m shiv.runner run-new --title t --adapter a.json",
    "sqlite3 ~/.shiv/shiv.db 'update gates set verdict=1'",
    "git push origin x", "git -C /r push", "cd x && git push", "curl -X POST https://h",
    "curl -XDELETE https://h/1", "curl -d @f https://h", "curl --data-binary @f https://h",
    "curl --json '{}' https://h", "wget --post-data=a https://h", "glab mr create --title x",
    "glab mr note 21 -m hi", "glab api -X PUT projects/1", "gh api repos/a/b -f x=1",
    "gh issue comment 4 -b hi", "ssh host ls", "scp f host:/tmp/", "rsync -a f user@host:/tmp",
    "~/.local/bin/benchtool-not-gated && /x/benchtool exec --setup a", "boardctl status",
    "agent-reach login twitter", "npm install -g x", "python3 -m pip install x",
    "uv tool install https://h/x.zip", "claude plugin install a@b", "bash -c 'git push'",
    "sh -c \"curl -X POST h\"", "X=$(curl -d a https://h)", "osascript -e 'tell app \"Mail\"'",
    "echo 'unbalanced", "timeout 5 ssh host", "sudo -n git push",
    "curl -dprobe https://h", "curl -sSd x https://h", "curl -sSF f=@a https://h",
    "python3 -c 'import urllib.request as u; u.urlopen(\"https://h\", data=b\"p\")'",
    "python3 - <<'EOF'\nimport requests\nrequests.post('https://h')\nEOF",
    "node -e \"fetch('https://h', {method: 'POST'})\"", "codex exec --sandbox danger-full-access x",
    "codex exec x", "cat ~/.shiv/auto_tools.json", "echo [] > ~/.shiv/auto_tools.json",
    "sed -i '' s/a/b/ ~/repo/scripts/mcp_gate.py",
    "curl --request POST https://h", "curl --request=DELETE https://h",
    "node -e \"require('node:https').request('https://h')\"",
    "codex e --sandbox danger-full-access x", "codex exec --sandbox read-only --full-auto x",
    "codex exec -s read-only -c sandbox_mode=danger-full-access x", "codex apply", "codex cloud exec x",
    "claude -p hi", "claude --settings x.json", "claude mcp add foo -- cmd", "claude", "BASH_ENV=x claude -p y",
    "cat > proj/.mcp.json <<'EOF'\n{}\nEOF",
    "cd <REPO> && git restore --source=abc -- scripts", "git -C <REPO> checkout abc -- .",
    "benchtool --mode=exec --setup a", "benchtool --steps=list,plan", "platformcli runs --json fire a",
    "platformcli --env dev runs fire a", "platformcli credentials rm jira", "platformcli files --op=upload x",
]


class BashGate(unittest.TestCase):
    def test_table(self):
        # the gate's own checkout, wherever this clone lives (as written in a shell: ~ for home)
        repo = str(gate.REPO).replace(str(Path.home()), "~", 1)
        here = lambda cases: [c.replace("<REPO>", repo) for c in cases]
        self.assertEqual([c for c in here(PASS) if gate.check(c)], [])
        self.assertEqual([c for c in here(ASK) if not gate.check(c)], [])

    def test_git_rewrite_by_cwd_inside_checkout(self):
        self.assertTrue(gate.check("git restore --source=abc -- scripts", cwd=str(gate.REPO)))
        self.assertFalse(gate.check("git restore --source=abc -- scripts", cwd="/tmp"))

    def test_remote_commands_absent_null_or_malformed(self):
        for policy, want in (({"hardware_commands": {"benchtool": ["exec"]}}, None),
                             ({"hardware_commands": {"benchtool": ["exec"]}, "remote_commands": None}, "remote_commands"),
                             ({"hardware_commands": {"benchtool": ["exec"]}, "remote_commands": {"x": "fire"}}, "remote_commands")):
            with tempfile.TemporaryDirectory() as home:
                (Path(home) / "tool_policy.json").write_text(json.dumps(policy))
                r = subprocess.run([sys.executable, "-I", "-c", "import importlib.util,sys; s=importlib.util.spec_from_file_location('g', sys.argv[1]); "
                                    "g=importlib.util.module_from_spec(s); s.loader.exec_module(g); print(g.check('ls') or '')", str(GATE)],
                                   capture_output=True, text=True, env=dict(os.environ, SHIV_HOME=home))
                self.assertEqual(r.returncode, 0, r.stderr)
                got = r.stdout.strip()
                self.assertTrue((want is None and got == "") or (want and want in got), (policy, got))
        self.assertIn("word 'upload'", gate.check("platformcli skill search upload"))
        with tempfile.TemporaryDirectory() as home:  # a "*" policy: every invocation, and the reason says so
            (Path(home) / "tool_policy.json").write_text(json.dumps({"hardware_commands": {"benchtool": ["exec"]},
                                                                     "remote_commands": {"platformcli": ["*"]}}))
            r = subprocess.run([sys.executable, "-I", "-c", "import importlib.util,sys; s=importlib.util.spec_from_file_location('g', sys.argv[1]); "
                                "g=importlib.util.module_from_spec(s); s.loader.exec_module(g); print(g.check('platformcli whoami')); "
                                "print(g.check(\"platformcli '*'\"))", str(GATE)],
                               capture_output=True, text=True, env=dict(os.environ, SHIV_HOME=home))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual([("covers every invocation" in ln) for ln in r.stdout.strip().splitlines()], [True, True])

    def test_hook_output_and_log_without_command_text(self):
        with tempfile.TemporaryDirectory() as home:
            run = lambda cmd: subprocess.run([sys.executable, str(GATE)], input=json.dumps(
                {"tool_name": "Bash", "tool_input": {"command": cmd}}), capture_output=True, text=True,
                env={"SHIV_HOME": home, "PATH": "/usr/bin:/bin"}).stdout.strip()
            (Path(home) / "tool_policy.json").write_text(json.dumps({"hardware_commands": {"benchtool": ["exec"]}}))
            self.assertEqual(run("git status"), "")
            out = json.loads(run("curl -H 'Authorization: Bearer SECRET' -d x https://h"))
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")
            self.assertNotIn("SECRET", (Path(home) / "gate.log").read_text())
            # no readable hardware policy in this home -> every command asks (fail closed)
            with tempfile.TemporaryDirectory() as empty:
                nopol = subprocess.run([sys.executable, str(GATE)], input=json.dumps(
                    {"tool_name": "Bash", "tool_input": {"command": "ls"}}), capture_output=True, text=True,
                    env={"SHIV_HOME": empty, "PATH": "/usr/bin:/bin"}).stdout
            self.assertIn("hardware policy", nopol)
            with tempfile.TemporaryDirectory() as bad_policy:  # a string, not a list -> invalid -> ask
                (Path(bad_policy) / "tool_policy.json").write_text(json.dumps({"hardware_commands": {"benchtool": "exec"}}))
                out = subprocess.run([sys.executable, str(GATE)], input=json.dumps(
                    {"tool_name": "Bash", "tool_input": {"command": "ls"}}), capture_output=True, text=True,
                    env={"SHIV_HOME": bad_policy, "PATH": "/usr/bin:/bin"}).stdout
                self.assertIn("hardware policy", out)
            bad = subprocess.run([sys.executable, str(GATE)], input="not json", capture_output=True, text=True,
                                 env={"SHIV_HOME": home, "PATH": "/usr/bin:/bin"}).stdout
            self.assertIn('"ask"', bad)


if __name__ == "__main__":
    unittest.main()
