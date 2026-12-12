"""OpenShiv telemetry collector: Claude Code transcripts -> one SQLite table of agent runs.

Reads ~/.claude/projects/<project>/<session>.jsonl (the main agent of a session) and
<project>/<session>/subagents/agent-<id>.jsonl + .meta.json (each subagent). Stores an allowlist of
metadata: ids, parent links, role, task description, model, transcript time span, token totals,
tool-call counts and file paths named in tool inputs. Message text, prompts and tool outputs are
never stored.

What the numbers are (observed, not verified):
- One model response is often logged on several transcript rows that repeat the same usage; usage
  is counted once per response id. `responses` counts unique response ids.
- Usage that is absent stays unknown (NULL), never zero. `finished` is NULL when the runtime did
  not record it. Times are the transcript's first and last timestamps, not exact run times.
- File paths are those named in Read/Edit/Write-style tool inputs; shell commands can touch files
  the record cannot see.

Scope: every project under the projects dir, unless $SHIV_HOME/config.json lists
"include_projects" (and/or "exclude_projects") as directory names or globs.

Usage:  python3 -m shiv.telemetry.collect [--projects DIR] [--db PATH] [--rebuild]
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SHIV_HOME = Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv")).expanduser()
DEFAULT_PROJECTS = Path.home() / ".claude" / "projects"
DEFAULT_DB = SHIV_HOME / "shiv.db"
READ_TOOLS = {"Read", "NotebookRead", "Grep", "Glob"}
WRITE_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
AGENT_TOOLS = {"Agent", "Task"}
SCHEMA_VERSION = 2
USAGE_FIELDS = (("input", "input_tokens"), ("output", "output_tokens"),
                ("cache_read", "cache_read_input_tokens"),
                ("cache_creation", "cache_creation_input_tokens"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  id TEXT PRIMARY KEY, project TEXT, session TEXT, parent TEXT, link TEXT, kind TEXT, role TEXT,
  description TEXT, depth INTEGER, model TEXT, started TEXT, ended TEXT, duration_s REAL,
  input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
  cache_creation_tokens INTEGER, thinking_tokens INTEGER, responses INTEGER,
  tool_calls TEXT, files_read TEXT, files_written TEXT, finished INTEGER, tool_use_id TEXT,
  spawned TEXT, transcript TEXT, file_size INTEGER, file_mtime REAL, meta_mtime REAL,
  collected_at TEXT
);
CREATE INDEX IF NOT EXISTS agents_session ON agents(session);
"""


class UnsafeLocation(Exception):
    pass


def check_runtime_path(path):
    """Runtime data must never land inside the framework checkout."""
    resolved = Path(path).expanduser().resolve()
    if resolved == REPO_ROOT or REPO_ROOT in resolved.parents:
        raise UnsafeLocation("runtime path %s is inside the framework repo %s" % (resolved, REPO_ROOT))
    return resolved


def _ts(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _path_of(tool_input):
    for key in ("file_path", "notebook_path", "path"):
        if isinstance(tool_input, dict) and isinstance(tool_input.get(key), str):
            return tool_input[key]
    return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_transcript(path):
    """Summarise one transcript file. Unexpected record shapes are skipped, not fatal."""
    first = last = None
    model = None
    per_response = {}  # response id -> {field: max value seen}
    tools, reads, writes, spawned = {}, set(), set(), []
    seen_tool_ids = set()
    with open(path, encoding="utf-8", errors="replace") as handle:
        for n, line in enumerate(handle):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            stamp = _ts(entry.get("timestamp"))
            if stamp:
                first = stamp if first is None or stamp < first else first
                last = stamp if last is None or stamp > last else last
            message = entry.get("message")
            if entry.get("type") != "assistant" or not isinstance(message, dict):
                continue
            model = message.get("model") if isinstance(message.get("model"), str) else model
            rid = message.get("id") if isinstance(message.get("id"), str) else "row-%d" % n
            slot = per_response.setdefault(rid, {})
            u = message.get("usage")
            if isinstance(u, dict):
                for name, key in USAGE_FIELDS:
                    v = _int(u.get(key))
                    if v is not None:
                        slot[name] = max(slot.get(name, 0), v)
                details = u.get("output_tokens_details")
                if isinstance(details, dict) and _int(details.get("thinking_tokens")) is not None:
                    slot["thinking"] = max(slot.get("thinking", 0), _int(details["thinking_tokens"]))
            content = message.get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                tool_id = block.get("id")
                if tool_id in seen_tool_ids:  # same block repeated on another row
                    continue
                if tool_id:
                    seen_tool_ids.add(tool_id)
                name = str(block.get("name") or "?")
                tools[name] = tools.get(name, 0) + 1
                tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                target = _path_of(tool_input)
                if target and name in READ_TOOLS:
                    reads.add(target)
                if target and name in WRITE_TOOLS:
                    writes.add(target)
                if name in AGENT_TOOLS and isinstance(tool_id, str) and tool_id:
                    spawned.append({"tool_use_id": tool_id,
                                    "subagent_type": tool_input.get("subagent_type"),
                                    "description": tool_input.get("description")})
    usage = {}
    for name in ("input", "output", "cache_read", "cache_creation", "thinking"):
        values = [s[name] for s in per_response.values() if name in s]
        usage[name] = sum(values) if values else None  # unknown stays unknown
    return {
        "started": first.isoformat() if first else None,
        "ended": last.isoformat() if last else None,
        "duration_s": (last - first).total_seconds() if first and last else None,
        "model": model, "usage": usage, "responses": len(per_response), "tools": tools,
        "reads": sorted(reads), "writes": sorted(writes), "spawned": spawned,
    }


def _config():
    path = SHIV_HOME / "config.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        return {}


def _enrolled(name, config):
    include = config.get("include_projects") or ["*"]
    exclude = config.get("exclude_projects") or []
    return (any(fnmatch.fnmatch(name, g) for g in include)
            and not any(fnmatch.fnmatch(name, g) for g in exclude))


def discover(projects_dir, config=None):
    """Yield (project, session, kind, agent_id, transcript, meta_path) for enrolled transcripts."""
    config = _config() if config is None else config
    root = Path(projects_dir)
    if not root.is_dir():
        return
    for project in sorted(p for p in root.iterdir() if p.is_dir() and _enrolled(p.name, config)):
        for main in sorted(project.glob("*.jsonl")):
            session = main.stem
            yield project.name, session, "main", session, main, None
            # rglob: workflow agents sit one level down, in subagents/workflows/<run>/
            for sub in sorted((project / session / "subagents").rglob("agent-*.jsonl")):
                agent_id = sub.stem[len("agent-"):]
                meta = sub.with_name(sub.stem + ".meta.json")
                yield project.name, session, "subagent", agent_id, sub, meta if meta.exists() else None


def _open(db_path, rebuild=False):
    db_path = check_runtime_path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    con = sqlite3.connect(db_path)
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if rebuild or version < SCHEMA_VERSION:
        con.execute("DROP TABLE IF EXISTS agents")
        con.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
    con.executescript(SCHEMA)
    return con


def collect(projects_dir=DEFAULT_PROJECTS, db_path=DEFAULT_DB, rebuild=False):
    """Incrementally (re)collect enrolled transcripts into db_path. Returns (scanned, updated)."""
    con = _open(db_path, rebuild)
    known = {row[0]: (row[1], row[2], row[3]) for row in
             con.execute("SELECT id, file_size, file_mtime, meta_mtime FROM agents")}
    scanned = updated = 0
    now = datetime.now().isoformat(timespec="seconds")
    for project, session, kind, agent_id, transcript, meta_path in discover(projects_dir):
        scanned += 1
        stat = transcript.stat()
        meta_mtime = meta_path.stat().st_mtime if meta_path else None
        key = agent_id if kind == "main" else "%s/%s" % (session, agent_id)
        if known.get(key) == (stat.st_size, stat.st_mtime, meta_mtime):
            continue
        data = parse_transcript(transcript)
        meta = {}
        if meta_path:
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                meta = loaded if isinstance(loaded, dict) else {}
            except ValueError:
                meta = {}
        finished = None
        if kind == "subagent" and isinstance(meta.get("finished"), bool):
            finished = 1 if meta["finished"] else 0
        tool_use_id = meta.get("toolUseId") if isinstance(meta.get("toolUseId"), str) else None
        u = data["usage"]
        con.execute(
            "INSERT OR REPLACE INTO agents VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, project, session, None, "main" if kind == "main" else "unknown", kind,
             "main" if kind == "main" else (meta.get("agentType") or "unknown"),
             meta.get("description") if isinstance(meta.get("description"), str) else None,
             0 if kind == "main" else (_int(meta.get("spawnDepth")) or None),
             meta.get("model") or data["model"], data["started"], data["ended"],
             data["duration_s"], u["input"], u["output"], u["cache_read"], u["cache_creation"],
             u["thinking"], data["responses"], json.dumps(data["tools"]), json.dumps(data["reads"]),
             json.dumps(data["writes"]), finished, tool_use_id, json.dumps(data["spawned"]),
             str(transcript), stat.st_size, stat.st_mtime, meta_mtime, now))
        updated += 1
    _link(con)
    con.commit()
    con.close()
    return scanned, updated


def _link(con):
    """(Re)resolve parent links for every subagent: its toolUseId must match an Agent tool_use
    issued in the same session (main transcript or another subagent). Unresolved stays unknown."""
    issued = {}
    for agent_id, session, spawned in con.execute("SELECT id, session, spawned FROM agents"):
        for spawn in json.loads(spawned or "[]"):
            if spawn.get("tool_use_id"):
                issued[(session, spawn["tool_use_id"])] = agent_id
    for agent_id, session, tool_use_id in con.execute(
            "SELECT id, session, tool_use_id FROM agents WHERE kind='subagent'").fetchall():
        parent = issued.get((session, tool_use_id)) if tool_use_id else None
        con.execute("UPDATE agents SET parent=?, link=? WHERE id=?",
                    (parent, "tool_use" if parent else "unknown", agent_id))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--projects", default=str(DEFAULT_PROJECTS))
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--rebuild", action="store_true", help="drop and re-collect everything")
    args = parser.parse_args(argv)
    scanned, updated = collect(args.projects, args.db, args.rebuild)
    print("scanned %d transcripts, updated %d" % (scanned, updated))


if __name__ == "__main__":
    main()
