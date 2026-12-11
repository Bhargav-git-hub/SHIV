#!/usr/bin/env python3
"""Write receipts for OpenShiv sessions: a PreToolUse and PostToolUse hook on Edit and Write.

For a file that matches one of the "receipts" patterns in $SHIV_HOME/config.json ("writes"), the
pre hook appends {"phase": "pending", "path", "before"} and the post hook {"phase": "done", "path",
"after"} ({"phase": "failed"} when the tool call failed) to $SHIV_HOME/writes.log, with sha256 of the
file before and after ("absent" if it did not exist), all carrying the tool call's id, so a pending
line with no later line of the same id marks a write whose outcome was never recorded. If the config or the log cannot be used, the pre hook blocks the write
(exit 2, reason on stderr): a receipt that cannot be written must not become a silent write. The post
hook cannot block; it reports the problem on stderr.

  python3 -I scripts/write_receipt.py pre|post|failed      (reads the hook input on stdin)
"""
import fnmatch
import hashlib
import json
import os
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv"))
PHASES = {"pre": "pending", "post": "done", "failed": "failed"}


def patterns():
    cfg = json.loads((HOME / "config.json").read_text())  # an unreadable config is an error, not "no receipts"
    return [os.path.expanduser(p) for p in (cfg.get("writes") or {}).get("receipts", [])]


def digest(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except FileNotFoundError:
        return "absent"
    except OSError as exc:
        return "unreadable: %s" % type(exc).__name__


def main(argv):
    phase = argv[1] if len(argv) > 1 else ""
    try:
        event = json.load(sys.stdin)
        path = os.path.abspath(os.path.expanduser(str((event.get("tool_input") or {}).get("file_path") or "")))
        if phase not in PHASES or not (event.get("tool_input") or {}).get("file_path"):
            return 0
        if not any(fnmatch.fnmatch(path, p) for p in patterns()):
            return 0
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "phase": PHASES[phase],
                 "id": event.get("tool_use_id"), "path": path, "tool": event.get("tool_name"),
                 "session": event.get("session_id"), ("before" if phase == "pre" else "after"): digest(path)}
        with open(HOME / "writes.log", "a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")
    except Exception as exc:
        print("OpenShiv write receipt failed (%s: %s)%s" % (type(exc).__name__, exc,
              "; the write is blocked" if phase == "pre" else "; the write's outcome is not recorded"),
              file=sys.stderr)
        return 2 if phase == "pre" else 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
