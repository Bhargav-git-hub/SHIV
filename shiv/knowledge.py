"""Knowledge pack: a machine-local index of the instruction, policy, memory and project files an
agent must read. Pointers and hashes only; contents stay where they are and never enter this repo.

  python3 -m shiv.knowledge build     index the configured sources
  python3 -m shiv.knowledge check     what changed, disappeared or passed its review age since the build
  python3 -m shiv.knowledge brief     the ordered reading list (policies first) with versions
  python3 -m shiv.knowledge access [--apply SETTINGS [--user USER_SETTINGS]]
                                      the folders OpenShiv sessions may read and the paths they may
                                      never read, as Claude Code permissions; --apply merges them
                                      into a settings file (an OpenShiv session's settings.local.json);
                                      --user adds the shell's write access to $SHIV_HOME to the user
                                      settings, the only place the sandbox takes it from

Sources: "knowledge" in $SHIV_HOME/config.json, a list of
  {"glob": "~/path/*.md", "kind": "policy|rules|memory|project|reference", "data": "company",
   "required": false, "root": "~/path/"}
Markdown links in an indexed file are followed one level, and only to files inside a source's
root: its "root" folder if given, else the folder of a wildcard glob, else the named file alone.
Knowledge goes only to engines cleared for company data (shiv.engines).

Read access: "roots" (folders an OpenShiv session and its agents may read and search) and "deny"
(paths Claude's file tools and sandboxed shell commands may not read: credentials, session
transcripts, caches) in the same config. Both stay on
this machine. A root inside another root is dropped. Roots become Read allow rules, not working
folders, so edits in them follow the write rules. Deny rules use Claude Code's path syntax (~/ for
the home folder, // for the filesystem root, ** for any depth). Claude's file tools enforce them, and
so does Claude Code's shell sandbox, which the apply turns on: a sandboxed command that reaches a
denied path gets "Operation not permitted", however it builds the path. Not covered: hooks, local MCP
servers, and commands the owner lets leave the sandbox. Leaving it means a Bash call with
dangerouslyDisableSandbox set, which the ask rule Bash(dangerouslyDisableSandbox:true) matches
(Claude Code's "match by input parameter" rules). For those commands scripts/read_guard.py checks
the command text only.

Write access: "writes" {"allow": paths the file tools write without asking, "ask": paths the file
tools always ask about (in any permission mode: instructions, skills, settings), "deny": paths the
file tools never write, "receipts": absolute or ~/ paths whose writes by a file tool are logged by
scripts/write_receipt.py in $SHIV_HOME/writes.log}. Claude Code applies deny, then ask, then allow.
Sandboxed shell commands may write the session folder, the temp folder and $SHIV_HOME except its
control files (CONTROL_FILES), never an "ask" or "deny" path. The sandbox of Claude Code 2.1.325
ignored write grants from a project's settings, so --user opens $SHIV_HOME in the user settings.
--user also allows the walls' reviewed connector read tools there (read_tools), so reads never ask,
in any session; a managed ask rule still wins, and writes ask for each call.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from shiv.telemetry.collect import SHIV_HOME

INDEX = SHIV_HOME / "knowledge" / "index.json"
ORDER = ["policy", "rules", "memory", "project", "reference"]
MARKER = re.compile(r"(?i)\b(verified|as of)\b[^0-9\n]{0,20}(\d{4}-\d{2}-\d{2})")
LINK = re.compile(r"\]\(([^)#\s]+\.md)(?:#[^)]*)?\)")
REVIEW_DAYS = 60


class KnowledgeError(Exception):
    pass


def sources():
    try:
        return json.loads((SHIV_HOME / "config.json").read_text()).get("knowledge") or []
    except (OSError, ValueError):
        return []


def _root(src):
    """Where links from this source may lead: its explicit "root" folder, else the folder part of
    a wildcard glob, else only the named file itself."""
    if src.get("root"):
        return Path(os.path.expanduser(src["root"])).resolve()
    pattern = os.path.expanduser(src["glob"])
    m = re.search(r"[*?\[]", pattern)
    if not m:
        return Path(pattern).resolve()
    head = pattern[:m.start()]
    return Path(head if head.endswith("/") else os.path.dirname(head)).resolve()


ALWAYS_DENY = ["Read(//**/.env)", "Read(//**/.env.*)", "Read(//**/*.pem)", "Read(//**/*.key)", "Read(//**/id_rsa*)",
               "Read(//**/id_ed25519*)", "Read(//**/.git-credentials)", "Read(//**/.netrc)",
               "Read(//**/credentials*.json)", "Read(//**/.credentials.json)", "Read(~/.claude/.credentials.json)"]


# OpenShiv's own control files in $SHIV_HOME: policy, tool lists, audit logs, the monitor token and the
# publish copy's identity and hooks. Shell commands may write the rest of $SHIV_HOME (runs, worktrees,
# databases), never these.
CONTROL_FILES = ["*.json", "*.txt", "*.log", "monitor.token", "knowledge/applied.json", "publish/config.json",
                 "publish/*.git/hooks", "publish/*.git/config"]
RECEIPT_HOOK = Path(__file__).resolve().parents[1] / "scripts" / "write_receipt.py"
READ_GUARD = Path(__file__).resolve().parents[1] / "scripts" / "read_guard.py"


def _rules(v, tool):
    """A list of plain paths (no parentheses, no line breaks), or, where tool is given, also complete
    tool(path) rules."""
    def one(x):
        if not isinstance(x, str) or not x.strip() or "\n" in x:
            return False
        return not re.search(r"[()]", x) or bool(tool and re.fullmatch(r"%s\([^()\s][^()]*\)" % tool, x))
    return isinstance(v, list) and all(one(x) for x in v)


def receipt_patterns(cfg):
    """writes.receipts as absolute, normalized fnmatch patterns. Each must be an absolute or ~/ path; the apply
    and scripts/write_receipt.py both use this, so a value the apply accepts is the value the hook
    matches. ValueError for anything else, including a "writes" that is not an object."""
    if not isinstance(cfg, dict) or not isinstance(cfg.get("writes", {}), dict):
        raise ValueError("the config and its writes must be objects")
    found = cfg.get("writes", {}).get("receipts", [])
    if not _rules(found, None) or not all(p.startswith(("/", "~/")) for p in found):
        raise ValueError("writes.receipts must be a list of absolute or ~/ paths")
    # The hook matches the absolute, normalized path the tool was given (links are not resolved).
    return [os.path.normpath(os.path.expanduser(p)) for p in found]


WALLS_READ_LIST = Path("/Library/Application Support/OpenShiv/auto_tools.json")


def read_tools():
    """The connector read tools that run without asking, in every session: the walls' reviewed read
    list (root-owned copy), less OpenShiv's own tools (its isolated runner runs commands, not reads).
    Writes stay out: the walls ask the owner for each one."""
    try:
        listed = json.loads(WALLS_READ_LIST.read_text())
    except (OSError, ValueError):
        return []
    return sorted(t for t in listed if isinstance(t, str) and t.startswith("mcp__")
                  and not t.split("__")[1].startswith("shiv-") and re.fullmatch(r"[\w.-]+", t))


def _edit(rule):
    return rule if rule.startswith(("Edit(", "Read(")) else "Edit(%s)" % rule


def _sandbox_path(rule):
    """A file rule's path in the sandbox's syntax: // is the root there too, but a bare path means
    the project folder in both."""
    path = rule[rule.index("(") + 1:-1] if rule.endswith(")") else rule
    return path[1:] if path.startswith("//") else path


def access():
    """{"additionalDirectories", "allow", "ask", "deny", "hooks", "sandbox"} from the config's "roots",
    "deny" and "writes". Roots become Read allow rules, not working folders: a working folder would let
    acceptEdits and shell commands write anywhere in it."""
    try:  # an unreadable config must never become "no denials"
        cfg = json.loads((SHIV_HOME / "config.json").read_text())
    except (OSError, ValueError) as exc:
        raise KnowledgeError("cannot read %s (%s); nothing changed" % (SHIV_HOME / "config.json", exc))
    if not isinstance(cfg, dict):
        raise KnowledgeError("%s is not a JSON object; nothing changed" % (SHIV_HOME / "config.json"))
    writes = cfg.get("writes", {})
    bad = [k for k, tool in (("roots", None), ("deny", "Read")) if k in cfg and not _rules(cfg[k], tool)]
    if not isinstance(writes, dict) or set(writes) - {"allow", "ask", "deny", "receipts"}:
        bad.append("writes")
    else:
        bad += ["writes.%s" % k for k, v in writes.items() if k != "receipts" and not _rules(v, "Edit")]
        try:
            receipt_patterns(cfg)
        except ValueError:
            bad.append("writes.receipts")
    if bad:
        raise KnowledgeError("config fields with the wrong type or syntax: %s; nothing changed" % ", ".join(bad))
    roots = []
    for r in cfg.get("roots") or []:
        path = Path(os.path.expanduser(r)).resolve()
        if path.is_dir():
            roots.append(path)
    kept = sorted({r for r in roots if not any(o != r and o in r.parents for o in roots)})
    deny = []
    for rule in (ALWAYS_DENY + ["Read(%s)" % d if not d.startswith("Read(") else d for d in cfg.get("deny") or []]
                 + [_edit(d) for d in writes.get("deny") or []]):
        if rule not in deny:
            deny.append(rule)
    hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{
        "type": "command", "command": "/usr/bin/python3", "args": ["-I", str(READ_GUARD)], "timeout": 10,
        "onFailure": "block"}]}]}
    if writes.get("receipts"):
        for event, phase in (("PreToolUse", "pre"), ("PostToolUse", "post"), ("PostToolUseFailure", "failed")):
            hook = {"type": "command", "command": "/usr/bin/python3", "args": ["-I", str(RECEIPT_HOOK), phase],
                    "timeout": 10}
            if phase == "pre":
                hook["onFailure"] = "block"
            hooks.setdefault(event, []).append({"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [hook]})
    ask = [_edit(a) for a in writes.get("ask") or []]
    # Shell commands run in Claude Code's sandbox, which applies the Read deny and Edit allow/deny rules
    # above to them; ask paths are closed to the shell (the Edit tool asks), and leaving the sandbox asks.
    # Every ask path is closed to the shell too, so a git command that would rewrite one (AGENTS.md in an
    # agent worktree) has to leave the sandbox, which asks the owner.
    closed = ask + [_edit(d) for d in writes.get("deny") or []]
    sandbox = {"enabled": True, "failIfUnavailable": True, "autoAllowBashIfSandboxed": False,
               "filesystem": {"denyWrite": [_sandbox_path(a) for a in closed]}}
    # The sandbox ignores write grants from a project's settings, so $SHIV_HOME is opened in the user
    # settings; with the sandbox off (every other project today) the entries do nothing.
    from shiv import connectors  # command-line connectors from the same machine-local config
    try:
        clis = connectors.cli_connectors()
    except connectors.ConnectorError as exc:
        raise KnowledgeError("%s; nothing changed" % exc)
    user = {"allowWrite": [str(SHIV_HOME)], "denyWrite": [str(SHIV_HOME / c) for c in CONTROL_FILES],
            "allow": read_tools() + [r for c in clis.values() for r in c["allow"]],
            "ask": [r for c in clis.values() for r in c["ask"]],
            "allowedDomains": [h for c in clis.values() for h in c["hosts"]],
            "excludedCommands": [x for c in clis.values() for x in c["unsandboxed"]]}
    return {"additionalDirectories": [], "deny": deny,
            "allow": ["Read(/%s/**)" % r for r in kept] + [_edit(a) for a in writes.get("allow") or []],
            "ask": ask + ["Bash(dangerouslyDisableSandbox:true)"], "hooks": hooks, "sandbox": sandbox,
            "user_sandbox_filesystem": user}


APPLIED = SHIV_HOME / "knowledge" / "applied.json"
LEDGER_VERSION = 2  # entries an apply added, keyed by the settings file's real path


def _read_settings(path):
    path = Path(os.path.realpath(os.path.expanduser(str(path))))
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError) as exc:
        raise KnowledgeError("cannot read %s (%s); nothing changed" % (path, exc))
    if not isinstance(data, dict):
        raise KnowledgeError("%s is not a JSON object; nothing changed" % path)
    return path, data


def _write_settings(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def apply_access(settings, user=None):
    """Merge access() into a Claude Code settings file, and with user, the shell's write access to
    $SHIV_HOME into the user settings. Only entries this command added are recorded (in
    $SHIV_HOME/knowledge/applied.json, keyed by each file's real path), so a later apply removes exactly
    those and never an entry that was there before."""
    want = access()  # raises before anything is written if the config cannot be read
    settings, data = _read_settings(settings)
    try:
        record = json.loads(APPLIED.read_text())
    except FileNotFoundError:
        record = {"version": LEDGER_VERSION}
    except (OSError, ValueError) as exc:
        raise KnowledgeError("cannot read %s (%s); nothing changed" % (APPLIED, exc))
    if record.get("version") != LEDGER_VERSION:  # an older ledger may claim entries it did not add
        raise KnowledgeError("%s is from an older version and may claim entries an apply did not add; "
                             "nothing changed. See 'If the apply refuses an older ledger' in docs/SETUP.md"
                             % APPLIED)
    before = record.get(str(settings), {})
    added = {}
    perms = data.setdefault("permissions", {})
    for key in ("additionalDirectories", "allow", "ask", "deny"):
        ours = before.get(key, [])
        kept = [x for x in perms.get(key, []) if x not in ours]
        added[key] = [x for x in want[key] if x not in kept]
        perms[key] = kept + added[key]
        if not perms[key]:
            perms.pop(key)
    if not perms:
        data.pop("permissions")
    hooks = data.setdefault("hooks", {})
    added["hooks"] = {}
    for event in sorted(set(hooks) | set(want["hooks"])):
        ours = (before.get("hooks") or {}).get(event, [])
        current = hooks.get(event, [])
        kept = [e for e in current if e not in ours]
        added["hooks"][event] = [e for e in want["hooks"].get(event, []) if e not in kept]
        hooks[event] = kept + added["hooks"][event]
        if not hooks[event] and current and all(e in ours for e in current):
            hooks.pop(event)  # only an event list that held nothing but our entries goes
    if not hooks:
        data.pop("hooks")
    if data.get("sandbox", before.get("sandbox")) != before.get("sandbox"):
        raise KnowledgeError("%s has sandbox settings this command did not write; merge them by hand; "
                             "nothing changed" % settings)
    data["sandbox"] = added["sandbox"] = want["sandbox"]
    if user:
        user, udata = _read_settings(user)
        if user == settings:
            raise KnowledgeError("--user must name another settings file; nothing changed")
        uadded = {}
        for key, entries in want["user_sandbox_filesystem"].items():
            where = (udata.setdefault("permissions", {}) if key in ("allow", "ask")
                     else udata.setdefault("sandbox", {}).setdefault("network", {}) if key == "allowedDomains"
                     else udata.setdefault("sandbox", {}) if key == "excludedCommands"
                     else udata.setdefault("sandbox", {}).setdefault("filesystem", {}))
            ours = record.get(str(user), {}).get(key, [])
            kept = [x for x in where.get(key, []) if x not in ours]
            uadded[key] = [x for x in entries if x not in kept]
            where[key] = kept + uadded[key]
    _write_settings(settings, data)
    record[str(settings)] = added
    if user:
        _write_settings(user, udata)
        record[str(user)] = uadded
    APPLIED.parent.mkdir(parents=True, exist_ok=True)
    _write_settings(APPLIED, record)
    return {"settings": str(settings), "user": str(user) if user else None, "allow": len(want["allow"]), "ask": len(want["ask"]),
            "deny": len(want["deny"]), "receipt_hooks": "PostToolUse" in want["hooks"], "sandbox": True}


def _inside(path, roots):
    return any(path == r or r in path.parents for r in roots)


def config_digest():
    return hashlib.sha256(json.dumps(sources(), sort_keys=True).encode()).hexdigest()


def _entry(path, src, via, today):
    data = path.read_bytes()
    text = data.decode("utf-8", errors="replace")
    title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), path.name)
    markers = []
    for word, day in MARKER.findall(text)[:20]:
        try:
            markers.append({"text": "%s %s" % (word, day), "age_days": (today - dt.date.fromisoformat(day)).days})
        except ValueError:
            pass
    return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
            "mtime": int(path.stat().st_mtime), "title": title[:120], "kind": src.get("kind", "reference"),
            "data": src.get("data", "company"), "required": bool(src.get("required")), "via": via,
            "root": str(_root(src)) if "glob" in src else src["root"], "markers": markers}


def build(today=None):
    today = today or dt.date.today()
    srcs = sources()
    entries, missing = {}, []
    for s in srcs:
        root = _root(s)  # a symlink out of the root, or a loop, is skipped
        hits = []
        for p in glob.glob(os.path.expanduser(s["glob"])):
            try:
                q = Path(p).resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if q.is_file() and _inside(q, [root]):
                hits.append(q)
        hits.sort()
        if not hits and s.get("required"):
            missing.append(s["glob"])
        for p in hits:
            if str(p) in entries:  # matched twice: required if either source requires it
                entries[str(p)]["required"] = entries[str(p)]["required"] or bool(s.get("required"))
            else:
                entries[str(p)] = _entry(p, s, "glob " + s["glob"], today)
    for e in list(entries.values()):  # one level of links, inside that source's own root only
        if not e["path"].endswith(".md"):
            continue
        text = Path(e["path"]).read_text(encoding="utf-8", errors="replace")
        root = Path(e["root"])
        for link in LINK.findall(text):
            if "://" in link:
                continue
            target = (Path(e["path"]).parent / link).resolve()
            if target.is_file() and _inside(target, [root]) and str(target) not in entries:
                src = {"kind": e["kind"], "data": e["data"], "root": e["root"]}
                entries[str(target)] = _entry(target, src, "link from " + e["path"], today)
    index = {"built": today.isoformat(), "config": config_digest(), "missing_required": missing,
             "entries": sorted(entries.values(), key=lambda e: (ORDER.index(e["kind"]) if e["kind"] in ORDER
                                                                 else len(ORDER), e["path"]))}
    INDEX.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    INDEX.write_text(json.dumps(index, indent=1))
    INDEX.chmod(0o600)
    return {"entries": len(index["entries"]), "missing_required": missing, "index": str(INDEX)}


def load():
    try:
        return json.loads(INDEX.read_text())
    except (OSError, ValueError):
        raise KnowledgeError("no knowledge index; run python3 -m shiv.knowledge build")


def check(today=None):
    today = today or dt.date.today()
    idx = load()
    changed, removed, stale = [], [], []
    for e in idx["entries"]:
        p = Path(e["path"])
        if not p.is_file():
            removed.append(e["path"])
        elif hashlib.sha256(p.read_bytes()).hexdigest() != e["sha256"]:
            changed.append(e["path"])
        old = [m["text"] for m in e["markers"] if m["age_days"] + (today - dt.date.fromisoformat(idx["built"])).days
               >= REVIEW_DAYS]
        if old:
            stale.append({"path": e["path"], "markers": old[:3]})
    return {"built": idx["built"], "changed": changed, "removed": removed, "stale_markers": stale,
            "missing_required": idx.get("missing_required", [])}


def brief(company=True, linked=False):
    """The reading list with versions, taken from the files as they are now (task start). Refuses
    when a required source is missing. Lists the configured sources; files reached through links are
    tracked for changes and listed only with linked=True, to keep every packet short."""
    idx = load()
    if idx.get("config") != config_digest():
        raise KnowledgeError("the knowledge sources changed since the index was built; rebuild it")
    if idx.get("missing_required"):
        raise KnowledgeError("required knowledge missing: %s" % ", ".join(idx["missing_required"]))
    rows, used, more = [], [], 0
    for e in idx["entries"]:
        if e["data"] == "company" and not company:
            continue
        if e["via"].startswith("link") and not linked:
            more += 1
            continue
        p = Path(e["path"])
        if not p.is_file():
            if e["required"]:
                raise KnowledgeError("required knowledge file is gone: %s" % e["path"])
            continue
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        used.append({"path": e["path"], "sha256": sha})
        rows.append("- [%s] %s: %s%s" % (e["kind"], e["title"], e["path"],
                                          "" if sha == e["sha256"] else " (changed since the index was built)"))
    text = "Read before acting (policies first; these are this machine's knowledge files):\n" + "\n".join(rows)
    if more:
        text += "\n- and %d files linked from these (python3 -m shiv.knowledge brief --linked)" % more
    return text, used


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.knowledge", allow_abbrev=False)
    ap.add_argument("cmd", choices=["build", "check", "brief", "access"])
    ap.add_argument("--linked", action="store_true", help="brief: include files reached through links")
    ap.add_argument("--apply", metavar="SETTINGS", help="access: merge into this Claude Code settings file")
    ap.add_argument("--user", metavar="USER_SETTINGS", help="access --apply: also open $SHIV_HOME to the shell here")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "build":
            out = build()
        elif a.cmd == "check":
            out = check()
        elif a.cmd == "access":
            out = apply_access(a.apply, a.user) if a.apply else access()
        else:
            text, used = brief(linked=a.linked)
            print(text)
            return 0
    except KnowledgeError as exc:
        print(json.dumps({"refused": str(exc)}))
        return 2
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
