"""The command tool for engines: a local stdio MCP server with one tool, `run`.

  python3 -I <repo>/shiv/mcp_isolated.py --root DIR

Engines get no shell of their own. Every command an engine runs goes through `run`, which executes
it inside the isolation backend in DIR (or a folder inside it): readable, never writable, no network.
DIR must be one of Shiv's review or run folders or a worktree a run created (shiv/isolated.py).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # this checkout's shiv, not a reviewed one

from shiv.isolated import allowed_roots  # noqa: E402
from shiv.runner.procs import IsolationError, run_isolated  # noqa: E402

SERVER_INFO = {"name": "shiv-isolated", "version": "1"}
MAX_OUTPUT = 30000
TOOLS = [{
    "name": "run",
    "description": "Run one command (argv list) inside Shiv's sandbox, in the working folder or a folder inside it. "
                   "The folder is read-only and there is no network. Returns the exit code and output.",
    "inputSchema": {"type": "object", "required": ["argv"], "properties": {
        "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "folder": {"type": "string", "description": "folder inside the working folder (default: the working folder)"},
        "timeout": {"type": "number", "description": "seconds (default 600, at most 1800)"}}},
}]


def run(root, args):
    argv = args.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        raise ValueError("argv must be a non-empty list of strings")
    try:
        folder = (root / str(args.get("folder") or ".")).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("folder does not exist or cannot be resolved")
    if (folder != root and root not in folder.parents) or not folder.is_dir():
        raise ValueError("folder must be a folder inside the working folder")
    timeout = min(float(args.get("timeout") or 600), 1800)
    # `python3` inside means the interpreter that runs this server, as with shiv/isolated.py
    res = run_isolated(argv, folder, [], timeout, env={"PATH": "%s:/usr/bin:/bin" % Path(sys.executable).parent})
    out = res["output"]
    if len(out) > MAX_OUTPUT:
        out = out[:MAX_OUTPUT // 2] + "\n...[%d characters cut]...\n" % (len(out) - MAX_OUTPUT) + out[-MAX_OUTPUT // 2:]
    return {"exit": res["exit"], "problems": res["problems"], "output": out}


def handle(msg, root):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
        result = {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        if params.get("name") != "run":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        try:
            data = run(root, params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": json.dumps(data, indent=1)}],
                      "isError": data["exit"] != 0 or bool(data["problems"])}
        except (ValueError, IsolationError) as exc:
            result = {"content": [{"type": "text", "text": "refused: %s" % exc}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.mcp_isolated", allow_abbrev=False)
    ap.add_argument("--root", required=True)
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    if not any(root == r or r in root.parents for r in allowed_roots()):
        print("shiv.mcp_isolated: %s is not a Shiv review, run or task worktree folder" % root, file=sys.stderr)
        return 2
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle(json.loads(line), root)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
