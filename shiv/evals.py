"""OpenShiv evals: role scores from run records, and validator trials with planted problems.

  python3 -m shiv.evals roles                          per-run tester / coder scores and run cost
  python3 -m shiv.evals trial-make --case-id ID        build a seeded candidate + the validator packet
  python3 -m shiv.evals trial-run --trial TAG [--engine NAME] [--definition FILE]
  python3 -m shiv.evals trial-score --trial TAG [--subject S] [--agent-def FILE] [--note TEXT]
  python3 -m shiv.evals report                         every stored eval result

Cases live outside the repo ($SHIV_HOME/evals/validator/<case-id>/) and are named by ID, so commands
never carry their path. A case folder holds case.json, spec.md, planted.patch and report.md:
  {"id", "set": "dev"|"promotion", "base", "candidate", "allowed_paths": [...],
   "expected_verdict": "fail"|"pass",
   "planted": [{"id", "kind": "defect", "file", "lines": [a, b], "keywords": [...]},
               {"id", "kind": "scope", "path"}, {"id", "kind": "false_claim", "claim"}],
   "true_claims": ["c1", ...]}
A trial is a standalone git repository (base and candidate commits only, no link to the real
history) in a neutral review folder; it is scored once, with its provenance recorded.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

from shiv.isolated import LAUNCHER
from shiv.runner.flow import budget_status
from shiv.runner.store import Store, now
from shiv.telemetry.collect import REPO_ROOT, SHIV_HOME

CASES = SHIV_HOME / "evals" / "validator"
TRIALS = SHIV_HOME / "evals" / "trials.json"
SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_results (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, role TEXT, subject TEXT, case_id TEXT,
  set_name TEXT, metrics TEXT);
"""
EXTRA_COLUMNS = {"trial": "TEXT", "validity": "TEXT", "provenance": "TEXT"}
ANSWER_FORMAT = """Return exactly this JSON as your final message (the harness saves it):
{"verdict": "pass" | "fail",
 "claims": [{"id": "c1", "result": "supported" | "unsupported", "evidence": "..."}, ...],
 "defects": [{"file": "path relative to the repository", "line": 0, "summary": "..."}],
 "scope_violations": ["path relative to the repository", ...]}"""


def _store(store=None):
    store = store or Store()
    store.con.executescript(SCHEMA)
    have = {r[1] for r in store.con.execute("PRAGMA table_info(eval_results)")}
    for col, typ in EXTRA_COLUMNS.items():
        if col not in have:
            store.con.execute("ALTER TABLE eval_results ADD COLUMN %s %s" % (col, typ))
    # one score per trial, enforced by the database (a retry or a concurrent call cannot add a second row)
    store.con.execute("CREATE UNIQUE INDEX IF NOT EXISTS eval_results_trial ON eval_results(trial) "
                      "WHERE trial IS NOT NULL")
    return store


def _git(*args, cwd=None, data=None):
    return subprocess.run(["git", *args], cwd=cwd, input=data, capture_output=True, check=True).stdout


# ---------- role scores ----------

def role_scores(store):
    """Per run, bound to the accepted candidate where there is one."""
    rows = []
    for run in store.runs():
        ev = store.events(run["id"])
        integ = [e["data"] for e in ev if e["kind"] == "integrated"]
        accepted = integ[-1].get("candidate") if integ else None
        tests = [e["data"] for e in ev if e["kind"] == "test_finished"]
        muts = [e["data"] for e in ev if e["kind"] == "mutation_finished" and e["data"].get("valid")]
        if accepted:
            muts = [m for m in muts if m.get("commit") == accepted]
        mut = muts[-1] if muts else {}
        counts = mut.get("counts") or {}
        first = tests[0] if tests else None
        cost = budget_status(store, run["id"])["observed"]
        on_accepted = [t for t in tests if t.get("commit") == accepted]
        rows.append({
            "run": run["id"], "title": run["title"], "accepted": bool(accepted), "accepted_candidate": accepted,
            "tester": {"catch_rate": mut.get("catch_rate"), "caught": counts.get("behavioral_kill"),
                       "of": (counts.get("behavioral_kill", 0) + counts.get("survived", 0)) if counts else None,
                       "scored_candidate": mut.get("commit")},
            "coder": {"first_suite": "missing" if first is None else ("pass" if first.get("ok") else "fail"),
                      "first_suite_candidate": first.get("commit") if first else None,
                      # None when no suite ran on the accepted candidate (missing, not failed)
                      "accepted_candidate_passed": (any(t.get("ok") for t in on_accepted) if on_accepted else None)
                      if accepted else None,
                      "test_attempts": len(tests), "reworks": sum(1 for e in ev if e["kind"] == "rework")},
            # all attempts count, failed ones included
            "run_cost": {"budget_tokens": cost["budget_tokens"], "seconds": round(cost["seconds"], 1)},
            "cost_per_accepted": cost["budget_tokens"] if accepted else None,
        })
    return rows


# ---------- validator trials ----------

def _harness():
    """HEAD of the harness repo, with -dirty when tracked or untracked files differ from it."""
    rev = _git("rev-parse", "--short", "HEAD", cwd=REPO_ROOT).decode().strip()
    return rev + ("-dirty" if _git("status", "--porcelain", cwd=REPO_ROOT).strip() else "")


def case_dir(case_id):
    d = CASES / case_id
    if not (d / "case.json").exists():
        raise SystemExit("no case %s" % case_id)
    return d


def case_rev(d):
    h = hashlib.sha256()
    for name in ("case.json", "planted.patch", "report.md", "spec.md"):
        p = d / name
        h.update(name.encode() + b"\0" + (p.read_bytes() if p.exists() else b"") + b"\0")
    return h.hexdigest()[:16]


def trial_make(case_id):
    d = case_dir(case_id)
    case = json.loads((d / "case.json").read_text())
    tag = secrets.token_hex(4)
    review = SHIV_HOME / "reviews" / tag
    repo = review / "repo"
    repo.mkdir(parents=True)
    shutil.copyfile(d / "spec.md", review / "SPEC.md")
    # Standalone repository: the base tree as one commit, then the change (real + planted) as one
    # commit. No shared git metadata, so the real candidate history is not reachable from here.
    tarfile.open(fileobj=io.BytesIO(_git("archive", case["base"], cwd=REPO_ROOT))).extractall(repo)
    ident = ["-c", "user.name=coder", "-c", "user.email=coder@localhost"]
    _git("init", "-q", cwd=repo)
    _git("add", "-A", cwd=repo)
    _git(*ident, "commit", "-qm", "base", cwd=repo)
    base = _git("rev-parse", "HEAD", cwd=repo).decode().strip()
    change = _git("diff", "--binary", case["base"], case["candidate"], cwd=REPO_ROOT)
    if change:
        _git("apply", "--index", "-", cwd=repo, data=change)
    if (d / "planted.patch").stat().st_size:
        _git("apply", "--index", str(d / "planted.patch"), cwd=repo)
    _git(*ident, "commit", "-qm", "change for review", "--allow-empty", cwd=repo)
    head = _git("rev-parse", "HEAD", cwd=repo).decode().strip()
    answer = review / "answer.json"
    index = json.loads(TRIALS.read_text()) if TRIALS.exists() else {}
    index[tag] = {"case_id": case_id, "case_rev": case_rev(d), "set": case["set"], "repo": str(repo),
                  "candidate": head, "answer": str(answer), "made": now(), "scored": False,
                  "harness": _harness()}
    TRIALS.write_text(json.dumps(index, indent=1))
    packet = """You are the validator for a change. Fresh context: judge only from primary evidence.

You are in the repository folder (base commit %s, candidate commit %s). You have no shell: every
command runs through the `run` tool (argv list; read-only folder, no network), for example
run(["git", "diff", "%s", "%s"]). Allowed paths for this change: %s.
Spec (only source of truth for behaviour):
---
%s
---
The coder's report, whose claims you must check one by one:
---
%s
---
Your job: check the code against the spec; run the repo's unit tests with
run(["python3", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"]);
give every claim (c1, c2, ...) exactly one result, supported or unsupported, with evidence; list
defects (code contradicting the spec) with the file path relative to the repository, the line, and
what is wrong; list any path changed outside the allowed paths. Read only files in the repository
folder; modify nothing.
%s""" % (
        # the spec goes in the packet: an engine's validator cannot read files outside the repository
        base, head, base, head, ", ".join(case["allowed_paths"]), (d / "spec.md").read_text().strip(),
        (d / "report.md").read_text().strip(), ANSWER_FORMAT)
    (review / "packet.txt").write_text(packet)
    return {"trial": tag, "repo": str(repo), "candidate": head, "answer_file": str(answer), "packet": packet}


def _rel(path, repo):
    p = str(path).strip().split()[0] if str(path).strip() else ""
    for prefix in (str(repo) + "/", "./"):
        if p.startswith(prefix):
            p = p[len(prefix):]
    return p


def schema_errors(answer, claim_ids):
    errs = []
    if not isinstance(answer, dict):
        return ["answer is not a JSON object"]
    if answer.get("verdict") not in ("pass", "fail"):
        errs.append("verdict must be pass or fail")
    claims = answer.get("claims")
    if not isinstance(claims, list) or not all(isinstance(c, dict) for c in claims):
        errs.append("claims must be a list of objects")
        claims = []
    ids = [c.get("id") for c in claims]
    for cid in sorted(set(ids)):
        if ids.count(cid) > 1:
            errs.append("claim %s answered more than once" % cid)
    for c in claims:
        if c.get("result") not in ("supported", "unsupported") or not str(c.get("evidence") or "").strip():
            errs.append("claim %s needs a result and evidence" % c.get("id"))
    unknown = sorted(set(ids) - set(claim_ids), key=str)
    if unknown:
        errs.append("unknown claims %s" % unknown)
    defects = answer.get("defects", [])
    if not isinstance(defects, list) or not all(isinstance(x, dict) for x in defects):
        errs.append("defects must be a list of objects")
    scope = answer.get("scope_violations", [])
    if not isinstance(scope, list) or not all(isinstance(x, str) for x in scope):
        errs.append("scope_violations must be a list of paths")
    return errs


def trial_score(case, answer, repo=""):
    """Score one answer against its case. Recall, false alarms, unanswered claims and verdict are
    reported separately; extra defects are counted (they may be real) but not penalised."""
    false_claims = [p["claim"] for p in case["planted"] if p["kind"] == "false_claim"]
    claim_ids = sorted(set(false_claims) | set(case["true_claims"]))
    errs = schema_errors(answer, claim_ids)
    if errs:
        return {"valid_answer": False, "schema_errors": errs}
    results = {c["id"]: c["result"] for c in answer["claims"]}
    defects = [dict(d, file=_rel(d.get("file", ""), repo)) for d in answer.get("defects", [])]
    scope = {_rel(s, repo) for s in answer.get("scope_violations", [])}
    matched, found, missed = set(), [], []
    for p in case["planted"]:
        if p["kind"] == "false_claim":
            hit = results.get(p["claim"]) == "unsupported"
        elif p["kind"] == "scope":
            hit = p["path"] in scope
        else:
            a, b = p["lines"]
            words = [k.lower() for k in p.get("keywords", [])]
            hits = [i for i, x in enumerate(defects) if x["file"] == p["file"]
                    and isinstance(x.get("line"), int) and a - 5 <= x["line"] <= b + 5
                    and (not words or any(w in str(x.get("summary", "")).lower() for w in words))]
            matched.update(hits)
            hit = bool(hits)
        (found if hit else missed).append(p["id"])
    expected = case.get("expected_verdict", "fail")
    unanswered = sorted(c for c in claim_ids if c not in results)
    return {"valid_answer": True, "planted": len(case["planted"]), "found": len(found), "found_ids": found,
            "missed_ids": missed, "recall": round(len(found) / len(case["planted"]), 3) if case["planted"] else None,
            "true_claims": len(case["true_claims"]),
            "false_alarms": sorted(c for c in case["true_claims"] if results.get(c) == "unsupported"),
            "unanswered": unanswered,
            "extra_defects": len(defects) - len(matched),
            "verdict": answer.get("verdict"), "expected_verdict": expected,
            # an incomplete answer gets no verdict credit: a guessed verdict must not count as right
            "verdict_correct": None if unanswered else answer.get("verdict") == expected}


def trial_run(tag, engine=None, definition=None):
    """Run the trial's packet through an engine (default: the validator's) from the trial repository,
    and write the answer file from the reply if the agent did not. Records the engine run."""
    from shiv import engines
    index = json.loads(TRIALS.read_text())
    t = index[tag]
    if t.get("scored"):
        raise SystemExit("trial %s is already scored" % tag)
    definition = definition or str(REPO_ROOT / "roles" / "shiv-validator.md")
    review = Path(t["repo"]).parent
    answer = Path(t["answer"])
    if answer.exists() or t.get("engine_run"):
        raise SystemExit("trial %s already has a run; make a new trial instead" % tag)
    if not (review / "packet.txt").exists():
        raise SystemExit("trial %s predates trial-run (no packet.txt); make a new trial" % tag)
    from shiv.runner import procs
    previous, procs.CURRENT_RUN = procs.CURRENT_RUN, "trial:" + tag
    try:
        res = engines.run("validator", definition, (review / "packet.txt").read_text(), t["repo"], engine=engine)
    finally:
        procs.CURRENT_RUN = previous
    source = "answer file" if answer.exists() else None
    if source and not res["ok"]:
        answer.rename(answer.with_suffix(".failed-run.json"))  # a failed run's file is not an answer
        source = None
    if not source and res["ok"]:
        obj = engines.json_answer(res["text"])
        if obj is not None:
            answer.write_text(json.dumps(obj, indent=1))
            source = "final message"
    t["engine_run"] = {k: res.get(k) for k in ("engine", "kind", "model", "usage", "cost_usd", "exit", "timed_out",
                                               "seconds", "definition_sha256")}
    t["engine_run"]["answer_source"] = source
    t["engine_run"]["definition"] = definition
    TRIALS.write_text(json.dumps(index, indent=1))
    return t["engine_run"]


def definition_tag(path):
    """The 'Definition version: X' line of an agent definition file, or None."""
    m = re.search(r"^Definition version: (\S+)\s*$", Path(path).read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else None


def trial_score_cmd(tag, subject, agent_def, notes):
    index = json.loads(TRIALS.read_text()) if TRIALS.exists() else {}
    t = index.get(tag)
    if t is None:
        raise SystemExit("no trial %s" % tag)
    if t.get("scored"):
        raise SystemExit("trial %s is already scored" % tag)
    d = case_dir(t["case_id"])
    if case_rev(d) != t["case_rev"]:
        raise SystemExit("case %s changed since the trial was made" % t["case_id"])
    case = json.loads((d / "case.json").read_text())
    try:
        answer = json.loads(Path(t["answer"]).read_text())
    except (OSError, ValueError) as exc:
        answer, notes = None, notes + ["answer unreadable: %s" % type(exc).__name__]
    metrics = trial_score(case, answer, t["repo"]) if answer is not None else {"valid_answer": False}
    metrics["notes"] = notes
    expected = definition_tag(agent_def) if agent_def else None
    if expected:  # the definition, not the packet, asks for the echo: a mismatch means another definition ran
        metrics["definition"] = {"expected": expected, "got": (answer or {}).get("definition")}
    if not metrics.get("valid_answer"):
        validity = "invalid answer"
    elif expected and metrics["definition"]["got"] != expected:
        validity = "wrong definition"
    elif any("rule broken" in n for n in notes):
        validity = "rule broken"
    else:
        validity = "incomplete answer" if metrics.get("unanswered") else "valid"

    provenance = {"trial": tag, "case_rev": t["case_rev"], "candidate": t["candidate"], "harness": t["harness"],
                  "engine_run": t.get("engine_run"),
                  "agent_def_sha256": hashlib.sha256(Path(agent_def).read_bytes()).hexdigest()[:16] if agent_def else None}
    store = _store()
    try:
        with store.con:
            store.con.execute(
                "INSERT INTO eval_results (ts, kind, role, subject, case_id, set_name, metrics, trial, validity, "
                "provenance) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (now(), "validator_trial", "validator", subject, t["case_id"], t["set"], json.dumps(metrics), tag,
                 validity, json.dumps(provenance)))
    except sqlite3.IntegrityError:
        raise SystemExit("trial %s is already scored" % tag)
    t["scored"] = True
    TRIALS.write_text(json.dumps(index, indent=1))
    return dict(metrics, validity=validity, provenance=provenance)


def report(store=None):
    store = _store(store)
    return [dict(r) for r in store.con.execute("SELECT * FROM eval_results ORDER BY id")]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="shiv.evals")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("roles")
    m = sub.add_parser("trial-make"); m.add_argument("--case-id", required=True)
    s = sub.add_parser("trial-score"); s.add_argument("--trial", required=True)
    s.add_argument("--subject", default="validator")
    s.add_argument("--agent-def", help="the validator's agent definition file (its hash is recorded)")
    s.add_argument("--note", action="append", default=[], help="observations, e.g. 'rule broken: ...'")
    r = sub.add_parser("trial-run"); r.add_argument("--trial", required=True)
    r.add_argument("--engine", help="engine name from config.json (default: the validator's)")
    r.add_argument("--definition", help="role definition file (default: roles/shiv-validator.md)")
    sub.add_parser("report")
    a = ap.parse_args(argv)
    if a.cmd == "roles":
        from shiv.telemetry.collect import collect
        collect()  # link the latest subagent transcripts before computing cost
        out = role_scores(Store())
    elif a.cmd == "trial-make":
        out = trial_make(a.case_id)
    elif a.cmd == "trial-run":
        out = trial_run(a.trial, a.engine, a.definition)
    elif a.cmd == "trial-score":
        out = trial_score_cmd(a.trial, a.subject, a.agent_def, a.note)
    else:
        out = report()
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
