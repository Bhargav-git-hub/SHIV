import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "scripts" / "mcp_gate.py"


def run(stdin, home):
    r = subprocess.run([sys.executable, str(GATE)], input=stdin, capture_output=True, text=True,
                       env={"SHIV_HOME": home, "PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    out = r.stdout.strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "pass"


class McpGate(unittest.TestCase):
    def test_fail_closed(self):
        with tempfile.TemporaryDirectory() as home:
            call = lambda name: json.dumps({"tool_name": name})
            self.assertEqual(run(call("mcp__s__teams_send_chat_message"), home), "ask")  # no list yet
            (Path(home) / "auto_tools.json").write_text(json.dumps(["mcp__s__jira_search"]))
            self.assertEqual(run(call("mcp__s__jira_search"), home), "pass")
            self.assertEqual(run(call("mcp__s__brand_new_tool"), home), "ask")
            self.assertEqual(run(call("Bash"), home), "pass")
            self.assertEqual(run("not json", home), "ask")
            self.assertEqual(run(json.dumps({"tool_name": None}), home), "ask")
            self.assertEqual(run("{}", home), "ask")
            self.assertEqual(len((Path(home) / "gate.log").read_text().splitlines()), 5)
            self.assertEqual(oct((Path(home) / "gate.log").stat().st_mode & 0o777), "0o600")
            # a JSON object (not a list) is not an allowlist
            (Path(home) / "auto_tools.json").write_text(json.dumps({"mcp__s__teams_send_chat_message": False}))
            self.assertEqual(run(call("mcp__s__teams_send_chat_message"), home), "ask")


if __name__ == "__main__":
    unittest.main()
