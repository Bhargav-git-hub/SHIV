#!/usr/bin/env python3
"""Write receipts for OpenShiv sessions: PreToolUse, PostToolUse and PostToolUseFailure hooks on the
file tools (Edit, Write, MultiEdit, NotebookEdit). Shell commands leave no receipt.

For a file that matches one of the "receipts" patterns in $SHIV_HOME/config.json ("writes"), the
pre hook appends {"phase": "pending", "before"} to $SHIV_HOME/writes.log, then the post hook
{"phase": "done", "after"} or, when the tool call failed, {"phase": "failed", "after"}: sha256 of the
file ("absent" if it does not exist), with the path and the tool call's id. A pending line with no
later line of the same id means the call was refused or never finished; compare the file with
"before" to tell. If the config or the log cannot be used, the pre hook blocks the write (exit 2,
reason on stderr): a receipt that cannot be written must not become a silent write. The post hooks
cannot block; they report the problem on stderr.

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
    found = (cfg.get("writes") or {}).get("receipts", [])
    if not isinstance(found, list) or not all(isinstance(p, str) and p.strip() for p in found):
        raise ValueError("writes.receipts in config.json must be a list of paths")
    return [os.path.expanduser(p) for p in found]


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
        given = (event.get("tool_input") or {}).get("file_path") or (event.get("tool_input") or {}).get("notebook_path")
        if phase not in PHASES or not given:
            return 0
        path = os.path.abspath(os.path.expanduser(str(given)))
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
