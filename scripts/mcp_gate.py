#!/usr/bin/env python3
"""PreToolUse gate for MCP tools (OpenShiv): fail closed.

An MCP tool runs without asking only if its exact name is in auto_tools.json, a reviewed list of
read-only tools. Anything else asks the owner: tools added later, a missing or invalid list,
unreadable hook input. Every ask is appended to ~/.shiv/gate.log (mode 600, never through a link).

Installed as a wall (/Library/Application Support/OpenShiv, root-owned) the gate ignores the
environment: config comes only from its own folder and the log from the real user's home.
Elsewhere (development, tests) both come from $SHIV_HOME. Standard library only.
"""
import json
import os
import pwd
import stat
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
WALL = _HERE.parts[:4] == ("/", "Library", "Application Support", "OpenShiv")
if WALL:
    CONF_HOME = _HERE
    LOG_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".shiv"
else:
    LOG_HOME = Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv"))
    CONF_HOME = LOG_HOME
WHERE = "wall" if WALL else "user"


def log(entry):
    try:
        home_st = os.lstat(LOG_HOME)
        if stat.S_ISLNK(home_st.st_mode) or not stat.S_ISDIR(home_st.st_mode) or home_st.st_uid != os.getuid():
            raise OSError("log folder is not a real directory of this user")
        fd = os.open(LOG_HOME / "gate.log",
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            if stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                os.fchmod(f.fileno(), 0o600)
                f.write(json.dumps(dict(entry, ts=time.strftime("%Y-%m-%dT%H:%M:%S%z"), gate=WHERE,
                                        decision="ask")) + "\n")
    except OSError:
        pass  # a link, a directory or no folder: the decision still stands, only the log is skipped


def ask(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                             "permissionDecisionReason": "OpenShiv gate: " + reason}}))


def main():
    try:
        data = json.load(sys.stdin)
        tool = data.get("tool_name") if isinstance(data, dict) else None
    except ValueError:
        tool = None
    if not isinstance(tool, str) or not tool:
        log({"tool": "<unreadable hook input>"})
        ask("unreadable hook input")
        return 0
    if not tool.startswith("mcp__"):
        return 0
    try:
        listed = json.loads((CONF_HOME / "auto_tools.json").read_text(encoding="utf-8"))
        allowed = set(listed) if isinstance(listed, list) and all(isinstance(x, str) for x in listed) else set()
    except (OSError, ValueError, TypeError):
        allowed = set()  # only a JSON array of exact names counts
    if tool not in allowed:
        log({"tool": tool})
        ask("%s is not on the reviewed read-only list" % tool)
    return 0


if __name__ == "__main__":
    sys.exit(main())
