#!/usr/bin/env python3
"""Write receipts for OpenShiv sessions: a PreToolUse and PostToolUse hook on Edit and Write.

For a file that matches one of the "receipts" patterns in $SHIV_HOME/config.json ("writes"), the
pre hook appends {"phase": "pending", "path", "before"} and the post hook {"phase": "done", "path",
"after"} to $SHIV_HOME/writes.log, with sha256 of the file before and after ("absent" if it did not
exist). A pending line with no matching done line marks a write that did not finish. The hook never
blocks a tool call: any problem is logged and it exits 0.

  python3 -I scripts/write_receipt.py pre|post      (reads the hook input on stdin)
"""
import fnmatch
import hashlib
import json
import os
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv"))


def patterns():
    try:
        cfg = json.loads((HOME / "config.json").read_text())
    except (OSError, ValueError):
        return []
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
        if phase not in ("pre", "post") or not path or not any(fnmatch.fnmatch(path, p) for p in patterns()):
            return 0
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "phase": "pending" if phase == "pre" else "done",
                 "path": path, "tool": event.get("tool_name"), "session": event.get("session_id"),
                 ("before" if phase == "pre" else "after"): digest(path)}
        with open(HOME / "writes.log", "a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")
    except Exception as exc:  # never block the tool call
        try:
            with open(HOME / "writes.log", "a", encoding="utf-8") as log:
                log.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "phase": "error",
                                      "error": type(exc).__name__}) + "\n")
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
