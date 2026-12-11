"""Tool registry: what Claude and Codex can use on this Mac, and which org function may use it.

Scans the local setups (no network):
  Claude  ~/.claude/settings.json enabled plugins (+ their skills/agents), ~/.claude/skills,
          ~/.claude/agents, project-level MCP servers in ~/.claude.json
  Codex   ~/.codex/config.toml (mcp_servers, plugins), ~/.codex/skills
  Both    ~/.agents/skills (read by Codex natively; linked into Claude)
  CLIs    names listed in the policy, found on PATH
  Hosted  connector servers that are not on disk (claude.ai connectors) come from
          $SHIV_HOME/connectors.txt, one server name per line.

Policy ($SHIV_HOME/tool_policy.json, local, never committed):
  {"clis": [...], "functions": {"<function>": ["<glob over tool ids>", ...]},
   "gated_verbs": [...], "hardware": [...]}
A tool action is "owner-gated" when its name contains a gated verb (send, create, push, ...) or
it matches a hardware pattern; Shiv never runs those without the owner's explicit yes.

Usage:  python3 -m shiv.tools [--function coder] [--json]
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import sys
import tomllib
from pathlib import Path

from shiv.telemetry.collect import SHIV_HOME

HOME = Path.home()
READ_VERBS = {"get", "list", "search", "read", "query", "find", "fetch", "check", "health",
              "describe", "view", "whoami", "status", "lookup", "show", "summarize", "inspect",
              "preview", "export", "diff", "validate", "compile", "explain", "score", "ping", "guide",
              "usage", "profiles", "info", "home", "discover", "unread", "suggestions"}
DEFAULT_GATED = ["add", "mark", "grant", "revoke", "send", "post", "reply", "create", "update", "delete", "remove", "transition",
                 "upload", "publish", "share", "schedule", "cancel", "retry", "run", "play",
                 "push", "merge", "approve", "write", "move", "rename", "comment", "set", "submit",
                 "fire", "login", "install"]


def _skills(folder, host, source):
    out = []
    for skill in sorted(Path(folder).glob("*/SKILL.md")) if Path(folder).is_dir() else []:
        out.append({"id": "skill:%s" % skill.parent.name, "kind": "skill", "host": host,
                    "source": source})
    return out


def _plugin_parts(install_path, name, host):
    root = Path(install_path)
    out = [{"id": "plugin:%s" % name, "kind": "plugin", "host": host, "source": str(root)}]
    out += [dict(t, id="skill:%s:%s" % (name.split("@")[0], t["id"].split(":", 1)[1]))
            for t in _skills(root / "skills", host, "plugin " + name)]
    for agent in sorted((root / "agents").glob("*.md")) + sorted((root / ".claude-plugin" / "agents").glob("*.md")):
        out.append({"id": "agent:%s:%s" % (name.split("@")[0], agent.stem), "kind": "agent",
                    "host": host, "source": "plugin " + name})
    return out


def scan(connectors_file=None):
    tools = []
    # Claude: plugins
    settings = _json(HOME / ".claude" / "settings.json")
    installed = _json(HOME / ".claude" / "plugins" / "installed_plugins.json").get("plugins", {})
    for name, on in (settings.get("enabledPlugins") or {}).items():
        if on:
            entries = installed.get(name) or [{}]
            tools += _plugin_parts(entries[0].get("installPath", ""), name, "claude")
    tools += _skills(HOME / ".claude" / "skills", "claude", "~/.claude/skills")
    for agent in sorted((HOME / ".claude" / "agents").glob("*.md")):
        tools.append({"id": "agent:%s" % agent.stem, "kind": "agent", "host": "claude",
                      "source": "~/.claude/agents"})
    for name in (_json(HOME / ".claude.json").get("mcpServers") or {}):
        tools.append({"id": "mcp:%s" % name, "kind": "mcp", "host": "claude", "source": "~/.claude.json"})
    # Codex
    cfg = HOME / ".codex" / "config.toml"
    codex = tomllib.loads(cfg.read_text(encoding="utf-8")) if cfg.exists() else {}
    for name in codex.get("mcp_servers") or {}:
        tools.append({"id": "mcp:%s" % name, "kind": "mcp", "host": "codex", "source": str(cfg)})
    plugins = codex.get("plugins") or {}
    for name in plugins if isinstance(plugins, dict) else plugins:
        tools.append({"id": "plugin:%s" % name, "kind": "plugin", "host": "codex", "source": str(cfg)})
    tools += _skills(HOME / ".codex" / "skills", "codex", "~/.codex/skills")
    tools += _skills(HOME / ".agents" / "skills", "both", "~/.agents/skills")
    # Hosted connectors (not on disk)
    path = Path(connectors_file or SHIV_HOME / "connectors.txt")
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                tools.append({"id": "mcp:%s" % line, "kind": "mcp", "host": "claude",
                              "source": "hosted connector"})
    # CLIs
    for name in policy().get("clis", []):
        where = shutil.which(name, path=os.pathsep.join([str(HOME / ".local" / "bin"), os.environ.get("PATH", "")]))
        if where:
            tools.append({"id": "cli:%s" % name, "kind": "cli", "host": "both", "source": where})
    # merge same id seen on both hosts
    merged = {}
    for t in tools:
        if t["id"] in merged and merged[t["id"]]["host"] != t["host"]:
            merged[t["id"]]["host"] = "both"
        merged.setdefault(t["id"], t)
    return sorted(merged.values(), key=lambda t: t["id"])


def policy():
    return _json(SHIV_HOME / "tool_policy.json")


def gate_for(action):
    """'owner' if the action needs the owner's explicit yes, else 'auto'.

    Default-deny: only a name with a read word and no gated word runs on its own.
    """
    pol = policy()
    if any(fnmatch.fnmatch(action.lower(), p) for p in pol.get("hardware", [])):
        return "owner"
    words = set(re.split(r"[^a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", action).lower()))
    if words & (set(DEFAULT_GATED) | set(pol.get("gated_verbs", []))):  # local list can only add
        return "owner"
    return "auto" if words & READ_VERBS else "owner"


def for_function(function, tools=None):
    patterns = (policy().get("functions") or {}).get(function, [])
    return [t for t in (tools or scan()) if any(fnmatch.fnmatch(t["id"], p) for p in patterns)]


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def matrix():
    """Where each tool can be used and what guards it. The orchestrator session (Claude Code) reaches
    the scanned tools under the managed walls; engines reach only their profile's tools."""
    from shiv import engines
    rows = {}
    for t in scan():
        gate = gate_for(t["id"]) if t["kind"] == "mcp" else "per tool"
        key = "%s %s (%s)" % (t["host"], t["kind"], gate)
        rows[key] = rows.get(key, 0) + 1
    engs, _ = engines.config()
    profiles = {}
    for name, e in sorted(engs.items()):
        if e["kind"] == "claude":
            use = {"review": engines.allowed_tools("review"), "edit": "review + edits inside the task worktree"}
            from shiv.monitor.control import walls_status
            walls = walls_status()
            guard = ("managed walls installed (%s); " % ", ".join("%s %s" % kv for kv in walls.items() if kv[0] != "installed")
                     if walls.get("installed") else "no walls detected on this machine; ") + \
                "user settings only, no MCP servers, commands only through shiv/isolated.py"
        elif e["kind"] == "codex":
            use = "none: text-only roles (no command broker for Codex)"
            guard = "codex sandbox; no connectors (--disable apps)"
        else:
            use, guard = "none (text in, text out)", "isolation backend; no network when local"
        profiles[name] = {"kind": e["kind"], "data": e.get("data"), "tools": use, "guard": guard}
    return {"orchestrator_session": rows, "engines": profiles,
            "owner_approval": "hardware and lab actions, messages, pushes and MRs ask the owner in Claude "
                              "Code (walls); engines have no route to them: no MCP, no remote tools",
            "editor": "VS Code shows runs read-only via shiv.vscode; it is a viewer, not an agent tool"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--function", help="only tools this org function may use")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--matrix", action="store_true", help="tools by host and gate, and what each engine may use")
    a = ap.parse_args(argv)
    if a.matrix:
        print(json.dumps(matrix(), indent=1))
        return 0
    tools = scan()
    if a.function:
        tools = for_function(a.function, tools)
    if a.json:
        print(json.dumps(tools, indent=1))
        return 0
    counts = {}
    for t in tools:
        counts[(t["kind"], t["host"])] = counts.get((t["kind"], t["host"]), 0) + 1
    for (kind, host), n in sorted(counts.items()):
        print("%-7s %-7s %d" % (kind, host, n))
    print("total", len(tools))
    return 0


if __name__ == "__main__":
    sys.exit(main())
