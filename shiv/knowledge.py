"""Knowledge pack: a machine-local index of the instruction, policy, memory and project files an
agent must read. Pointers and hashes only; contents stay where they are and never enter this repo.

  python3 -m shiv.knowledge build     index the configured sources
  python3 -m shiv.knowledge check     what changed, disappeared or passed its review age since the build
  python3 -m shiv.knowledge brief     the ordered reading list (policies first) with versions
  python3 -m shiv.knowledge access [--apply SETTINGS]
                                      the folders OpenShiv sessions may read and the paths they may
                                      never read, as Claude Code permissions; --apply merges them
                                      into a settings file (an OpenShiv session's settings.local.json)

Sources: "knowledge" in $SHIV_HOME/config.json, a list of
  {"glob": "~/path/*.md", "kind": "policy|rules|memory|project|reference", "data": "company",
   "required": false, "root": "~/path/"}
Markdown links in an indexed file are followed one level, and only to files inside a source's
root: its "root" folder if given, else the folder of a wildcard glob, else the named file alone.
Knowledge goes only to engines cleared for company data (shiv.engines).

Read access: "roots" (folders an OpenShiv session and its agents may read and search) and "deny"
(paths never read: credentials, session transcripts, caches) in the same config. Both stay on this
machine. A root inside another root is dropped. Deny rules use Claude Code's path syntax (~/ for the
home folder, ** for any depth). The file tools honour them; a shell command is not covered by them.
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


ALWAYS_DENY = ["Read(**/.env)", "Read(**/.env.*)", "Read(**/*.pem)", "Read(**/*.key)", "Read(**/id_rsa*)",
               "Read(**/id_ed25519*)", "Read(**/.git-credentials)", "Read(**/.netrc)", "Read(**/credentials*.json)"]


def access():
    """{"additionalDirectories": [...], "deny": [...]} from the config's "roots" and "deny"."""
    try:
        cfg = json.loads((SHIV_HOME / "config.json").read_text())
    except (OSError, ValueError):
        cfg = {}
    roots = []
    for r in cfg.get("roots") or []:
        path = Path(os.path.expanduser(r)).resolve()
        if path.is_dir():
            roots.append(path)
    kept = sorted({r for r in roots if not any(o != r and o in r.parents for o in roots)})
    deny = []
    for rule in ALWAYS_DENY + ["Read(%s)" % d if not d.startswith("Read(") else d for d in cfg.get("deny") or []]:
        if rule not in deny:
            deny.append(rule)
    return {"additionalDirectories": [str(r) for r in kept], "deny": deny}


APPLIED = SHIV_HOME / "knowledge" / "applied.json"


def apply_access(settings):
    """Merge access() into a Claude Code settings file, replacing only what an earlier apply added
    (recorded in $SHIV_HOME/knowledge/applied.json) and keeping everything else."""
    settings = Path(settings).expanduser()
    data = json.loads(settings.read_text()) if settings.exists() else {}
    try:
        before = json.loads(APPLIED.read_text()).get(str(settings), {})
    except (OSError, ValueError):
        before = {}
    want = access()
    perms = data.setdefault("permissions", {})
    for key, new in (("additionalDirectories", want["additionalDirectories"]), ("deny", want["deny"])):
        ours = set(before.get(key, []))
        kept = [x for x in perms.get(key, []) if x not in ours]
        perms[key] = kept + [x for x in new if x not in kept]
    tmp = settings.with_name(settings.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, settings)
    record = {}
    try:
        record = json.loads(APPLIED.read_text())
    except (OSError, ValueError):
        pass
    record[str(settings)] = want
    APPLIED.parent.mkdir(parents=True, exist_ok=True)
    APPLIED.write_text(json.dumps(record, indent=1) + "\n")
    return {"settings": str(settings), "folders": len(want["additionalDirectories"]), "deny_rules": len(want["deny"])}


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
    a = ap.parse_args(argv)
    try:
        if a.cmd == "build":
            out = build()
        elif a.cmd == "check":
            out = check()
        elif a.cmd == "access":
            out = apply_access(a.apply) if a.apply else access()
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
