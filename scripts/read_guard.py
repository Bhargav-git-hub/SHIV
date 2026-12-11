#!/usr/bin/env python3
"""Read guard for OpenShiv sessions: a PreToolUse hook on Bash.

The file tools and Claude Code's shell sandbox refuse the knowledge config's denied paths
(credentials, transcripts, caches). This hook asks the owner before a command whose text mentions
every literal piece of a denied path, for example both ".codex" and "auth.json". Inside the sandbox
it is a second check; for a command the owner lets run outside the sandbox it is the only one. It
reads the command text only, so a command that builds a path another way is not caught there. An
unreadable config makes every command ask.

  python3 -I scripts/read_guard.py      (reads the hook input on stdin)
"""
import json
import os
import re
import sys
from pathlib import Path

HOME = Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def rules():
    from shiv.knowledge import ALWAYS_DENY
    cfg = json.loads((HOME / "config.json").read_text())
    denied = list(ALWAYS_DENY) + [d if d.startswith("Read(") else "Read(%s)" % d for d in cfg.get("deny") or []]
    return [r[len("Read("):-1] for r in denied if r.startswith("Read(") and r.endswith(")")]


def pieces(pattern):
    """The literal parts of a path pattern: "~/.codex/auth.json" -> [".codex", "auth.json"]."""
    return [p for p in re.split(r"[/*]+", pattern) if p and p not in ("~", ".")]


def decision(command):
    """The deny rule a command's text names, or None."""
    for rule in rules():
        parts = pieces(rule)
        if parts and all(p in command for p in parts):
            return rule
    return None


def ask(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                             "permissionDecisionReason": "OpenShiv read guard: " + reason}}))


def main():
    try:
        event = json.load(sys.stdin)
        command = str((event.get("tool_input") or {}).get("command") or "")
    except (ValueError, AttributeError):
        ask("unreadable hook input")
        return 0
    try:
        hit = decision(command)
    except Exception:  # an unreadable config never means "allowed"
        ask("the knowledge config cannot be read")
        return 0
    if hit:
        ask("the command names a denied path (%s)" % hit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
