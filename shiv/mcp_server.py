"""OpenShiv connector for the Claude desktop app: a read-only MCP server over stdio.

Offers the same telemetry as the web monitor, so agents can be checked from the Claude app by asking
("how are my agents doing?"). Newline-delimited JSON-RPC 2.0 on stdin/stdout; standard library only;
reads the local telemetry DB and re-collects transcripts before answering. Never writes outside
$SHIV_HOME and never sends data anywhere itself.

Register in ~/Library/Application Support/Claude/claude_desktop_config.json under "mcpServers":
  "shiv-monitor": {"command": "<python3>", "args": ["-m", "shiv.mcp_server"],
                 "env": {"PYTHONPATH": "<path to the repo>"}}
"""
from __future__ import annotations

import json
import sys

from shiv.monitor.server import _rows, summary
from shiv.telemetry.collect import DEFAULT_DB, DEFAULT_PROJECTS, collect

SERVER_INFO = {"name": "shiv-monitor", "version": "0.1.0"}
TOOLS = [
    {"name": "shiv_summary",
     "description": "OpenShiv's own agents only: per Shiv run its Claude subagents and Codex runs, "
                    "validator trial engine runs, engine checks; totals of tokens and known cost.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "shiv_session_agents",
     "description": "Agents OpenShiv launched within one Claude Code session (others are never shown): "
                    "role, task, model, time, tokens, tool counts, files written.",
     "inputSchema": {"type": "object", "properties": {
         "session": {"type": "string", "description": "Session id or its first characters."}}}},
    {"name": "shiv_runs",
     "description": "OpenShiv runs: stage, gates (verdict, judge, candidate commit), tasks and "
                    "budget use (reserved vs observed).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "shiv_tools",
     "description": "Tools OpenShiv can use on this Mac (Claude + Codex: plugins, skills, agents, MCP "
                    "servers, CLIs), optionally only those one org function may use, plus the gate rule.",
     "inputSchema": {"type": "object", "properties": {"function": {"type": "string",
                     "description": "architect, coder, tester, validator, evaluator or orchestrator"}}}},
    {"name": "shiv_evals",
     "description": "OpenShiv evals: per-run role scores (tester catch rate, coder first-pass, cost) and "
                    "validator trial results (planted problems found, false alarms).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "shiv_agent",
     "description": "Full telemetry of one agent OpenShiv launched: tokens by kind, tools used, files read and written.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
]


FRESH = {"collected_at": None, "collect_error": None}


def _refresh():
    import time
    try:
        collect(DEFAULT_PROJECTS, DEFAULT_DB)
        FRESH.update(collected_at=time.strftime("%Y-%m-%d %H:%M:%S"), collect_error=None)
    except Exception as exc:  # answer from the last good data, and say so
        FRESH["collect_error"] = type(exc).__name__ + " (answer uses older data)"


def _session_id(prefix):
    """The session of OpenShiv's own agents that `prefix` names (the latest when empty); a session
    with no Shiv agent never matches."""
    from shiv.monitor.roster import shiv_agent_ids
    ours = shiv_agent_ids(DEFAULT_DB)
    rows = sorted((r for r in _rows(DEFAULT_DB) if r["id"] in ours), key=lambda r: r["started"] or "", reverse=True)
    sessions = list(dict.fromkeys(r["session"] for r in rows))
    if not prefix:
        return sessions[0] if sessions else None
    matches = [s for s in sessions if s.startswith(prefix)]
    return matches[0] if len(matches) == 1 else None


BASIS = ("observed from Claude Code transcripts: tokens counted once per model response, "
         "times are transcript spans, file paths are those named in tool inputs, null = unknown")


def call_tool(name, args):
    data = _call(name, args)
    if isinstance(data, dict):
        data = dict(data, freshness=dict(FRESH), basis=BASIS)
    return data


def _call(name, args):
    _refresh()
    if name == "shiv_summary":
        return summary(DEFAULT_DB)
    if name == "shiv_session_agents":
        session = _session_id(args.get("session") or "")
        if not session:
            return {"error": "no single session matches %r" % args.get("session")}
        from shiv.monitor.roster import shiv_agent_ids
        ours = shiv_agent_ids(DEFAULT_DB)
        rows = [r for r in _rows(DEFAULT_DB, "WHERE session=? ORDER BY started", (session,)) if r["id"] in ours]
        keep = ("id", "parent", "link", "role", "description", "model", "duration_s",
                "output_tokens", "input_tokens", "cache_creation_tokens", "finished")
        compact = []
        for row in rows:  # minimal projection; shiv_agent gives one full record on request
            c = {k: row[k] for k in keep}
            c.update(tool_calls=sum(row["tool_calls"].values()),
                     files_written=len(row["files_written"]), files_read=len(row["files_read"]))
            compact.append(c)
        return {"session": session, "agents": compact}
    if name == "shiv_tools":
        from shiv import tools as reg
        found = reg.scan()
        if args.get("function"):
            found = reg.for_function(args["function"], found)
        return {"count": len(found), "tools": [t["id"] + " [" + t["host"] + "]" for t in found],
                "gate": "actions whose name contains a gated verb (send, create, push, merge, run, "
                        "login, ...) or match a hardware pattern need the owner's explicit yes"}
    if name == "shiv_evals":
        from shiv import evals
        from shiv.runner.store import Store
        results = evals.report()
        for r in results:
            r["metrics"] = json.loads(r["metrics"])
        return {"roles": evals.role_scores(Store()), "trials": results}
    if name == "shiv_runs":
        from shiv.monitor.server import runs_view
        return {"runs": [{"run": r["run"], "gates": r["gates"],
                          "tasks": [{k: t[k] for k in ("id", "role", "title", "state", "budget_tokens")}
                                    for t in r["tasks"]],
                          "budget": {k: r["budget"][k] for k in ("limits", "observed", "reserved_tokens",
                                                                 "over", "enforcement")}}
                         for r in runs_view(DEFAULT_DB)]}
    if name == "shiv_agent":
        from shiv.monitor.roster import shiv_agent_ids
        if args["id"] not in shiv_agent_ids(DEFAULT_DB):
            return {"error": "no OpenShiv agent %r" % args["id"]}
        rows = _rows(DEFAULT_DB, "WHERE id=?", (args["id"],))
        return rows[0] if rows else {"error": "no agent %r" % args["id"]}
    raise KeyError(name)


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # notification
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
        try:
            data = call_tool(params.get("name"), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": json.dumps(data, indent=1)}]}
        except KeyError as exc:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool %s" % exc}}
        except Exception as exc:  # no internal details or paths in the reply
            result = {"content": [{"type": "text", "text": "error: %s" % type(exc).__name__}],
                      "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle(json.loads(line))
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
