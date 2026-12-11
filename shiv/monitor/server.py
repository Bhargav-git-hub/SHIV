"""OpenShiv monitor: a local web page over the telemetry database and the run record.

Binds 127.0.0.1 only, accepts only a loopback Host header (blocks DNS rebinding) and requires the
access token printed at start (also saved to $SHIV_HOME/monitor.token, mode 600). A background
thread re-collects transcripts every few seconds. The page is a React app built into static/
(source in ui/); it reads the JSON API and listens on /api/stream, which says when the data changed.
Standard library only at run time. The monitor itself sends nothing off the Mac.

Control (Control tab): sign in with the code printed once at start; see shiv/monitor/control.py for
what it can do and its limit. --read-only turns control off.

Usage:  python3 -m shiv.monitor.server [--port 8765] [--interval 5] [--read-only]
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from shiv.telemetry.collect import DEFAULT_DB, DEFAULT_PROJECTS, SHIV_HOME, collect

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
ASSET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
ASSET_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
               ".svg": "image/svg+xml", ".woff2": "font/woff2", ".png": "image/png"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
       "img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
# Live streams open at once. Kept below a browser's 6 connections per host, so page requests
# still get through; a tab refused a stream polls instead.
STREAMS = threading.BoundedSemaphore(4)
STREAM_SECONDS = 1800                    # a stream ends after this; the browser reconnects
STATE = {"last_collect": None, "last_ok": None, "last_error": None, "scanned": 0, "updated": 0}
COLUMNS = ("id", "project", "session", "parent", "link", "kind", "role", "description", "depth",
           "model", "started", "ended", "duration_s", "input_tokens", "output_tokens",
           "cache_read_tokens", "cache_creation_tokens", "thinking_tokens", "responses",
           "tool_calls", "files_read", "files_written", "finished")


def _rows(db, where="", params=()):
    con = sqlite3.connect(db)
    try:
        cur = con.execute("SELECT %s FROM agents %s" % (",".join(COLUMNS), where), params)
        out = []
        for values in cur.fetchall():
            row = dict(zip(COLUMNS, values))
            for key in ("tool_calls", "files_read", "files_written"):
                row[key] = json.loads(row[key] or ("{}" if key == "tool_calls" else "[]"))
            out.append(row)
        return out
    finally:
        con.close()


def summary(db):
    """OpenShiv's own agents only (shiv.monitor.roster); other Claude Code sessions are not shown."""
    from shiv.monitor.roster import shiv_agents
    data = shiv_agents(db)
    data["state"] = dict(STATE)
    return data


def runs_view(db):
    try:
        from shiv.runner.store import Store
        from shiv.runner.flow import budget_status
    except ImportError:
        return []
    store = Store(db)
    out = []
    for run in store.runs():
        out.append({"run": run, "tasks": store.tasks(run["id"]), "gates": store.gates(run["id"]),
                    "events": store.events(run["id"])[-200:],
                    "budget": budget_status(store, run["id"])})
    return out


def collector_loop(projects, db, interval):
    while True:
        try:
            STATE["scanned"], STATE["updated"] = collect(projects, db)
            STATE["last_ok"] = time.strftime("%Y-%m-%d %H:%M:%S")
            STATE["last_error"] = None
        except Exception as exc:  # keep serving the last good data, and say so
            STATE["last_error"] = type(exc).__name__
        STATE["last_collect"] = time.strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(interval)


def make_handler(db, token, port, control=None):
    allowed_hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}

    class Handler(BaseHTTPRequestHandler):
        def _cookie(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "shiv_ctl":
                    return v
            return None

        def do_POST(self):
            """Control actions: loopback Host and Origin, read token, JSON body, session cookie and
            the session's anti-forgery value (sign-in needs only the code)."""
            host = self.headers.get("Host", "")
            if host not in allowed_hosts or self.headers.get("Origin") != "http://" + host:
                return self._send(403, json.dumps({"error": "wrong host or origin"}), "application/json")
            if not hmac.compare_digest((self.headers.get("X-Shiv-Token") or "").encode(), token.encode()):
                return self._send(403, json.dumps({"error": "token required"}), "application/json")
            if control is None:
                return self._send(404, json.dumps({"error": "control is off"}), "application/json")
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._send(415, json.dumps({"error": "JSON only"}), "application/json")
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, json.dumps({"error": "bad length"}), "application/json")
            if n < 0:
                return self._send(400, json.dumps({"error": "bad length"}), "application/json")
            if n > 65536:
                return self._send(413, json.dumps({"error": "too large"}), "application/json")
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, json.dumps({"error": "bad JSON"}), "application/json")
            if not isinstance(body, dict):
                return self._send(400, json.dumps({"error": "a JSON object is required"}), "application/json")
            path = urlparse(self.path).path
            from shiv.monitor.control import ControlError
            try:
                if path == "/api/control/signin":
                    sid, csrf = control.signin(body.get("code", ""))
                    return self._send(200, json.dumps({"csrf": csrf}), "application/json", cookie=
                                      "shiv_ctl=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800" % sid)
                if path == "/api/control/signout":
                    control.signout(self._cookie(), self.headers.get("X-Shiv-CSRF"))
                    return self._send(200, "{}", "application/json", cookie="shiv_ctl=; Path=/; Max-Age=0")
                if path == "/api/control/state":
                    control.session(self._cookie(), self.headers.get("X-Shiv-CSRF"))
                    return self._send(200, json.dumps(control.state()), "application/json")
                if path.startswith("/api/control/act/"):
                    out = control.act(self._cookie(), self.headers.get("X-Shiv-CSRF"),
                                      path.rsplit("/", 1)[1], body)
                    return self._send(200, json.dumps(out, default=str), "application/json")
                return self._send(404, json.dumps({"error": "not found"}), "application/json")
            except ControlError as exc:
                return self._send(400, json.dumps({"error": str(exc)}), "application/json")
            except Exception as exc:
                return self._send(500, json.dumps({"error": type(exc).__name__}), "application/json")

        def _send(self, code, body, ctype, cookie=None, cache="no-store"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(data)

        def _asset(self, name):
            """A file of the built page. No token: these are the public build files and carry no data."""
            path = STATIC / "assets" / name
            ctype = ASSET_TYPES.get(path.suffix)
            if not ASSET_NAME.match(name) or ctype is None or not path.is_file() \
                    or path.resolve().parent != (STATIC / "assets").resolve():
                return self._send(404, "not found", "text/plain")
            # Build file names carry a content hash, so a cached copy never goes stale.
            return self._send(200, path.read_bytes(), ctype, cache="public, max-age=31536000, immutable")

        def _stream(self):
            """Server-Sent Events: "change" when anything the views read has changed, a comment every
            15 s to keep the connection open. The page fetches data only after a change."""
            if not STREAMS.acquire(blocking=False):
                return self._send(503, "too many live streams", "text/plain")
            from shiv.monitor.org import revision
            try:
                self.send_response(200)
                for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"),
                             ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", CSP)):
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b"retry: 3000\n\n")
                last, quiet, end = None, 0.0, time.time() + STREAM_SECONDS
                while time.time() < end:
                    rev = "%s.%s" % (revision(db), STATE.get("last_ok"))
                    if rev != last:
                        self.wfile.write(("event: change\ndata: %s\n\n" % rev).encode())
                        last, quiet = rev, 0.0
                    elif quiet >= 15:
                        self.wfile.write(b": keep-alive\n\n")
                        quiet = 0.0
                    self.wfile.flush()
                    time.sleep(1)
                    quiet += 1
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                STREAMS.release()

        def do_GET(self):
            if self.headers.get("Host", "") not in allowed_hosts:
                return self._send(421, "wrong host", "text/plain")
            url = urlparse(self.path)
            if url.path.startswith("/assets/"):
                return self._asset(url.path[len("/assets/"):])
            query = parse_qs(url.query)
            given = self.headers.get("X-Shiv-Token") or (query.get("t") or [""])[0]
            if not hmac.compare_digest(given.encode(), token.encode()):
                return self._send(403, "token required: open the URL printed at start", "text/plain")
            try:
                if url.path in ("/", "/index.html"):
                    page = STATIC / "index.html"
                    if not page.is_file():
                        return self._send(500, "page not built: run `npm ci && npm run build` in "
                                          "shiv/monitor/ui", "text/plain")
                    return self._send(200, page.read_bytes(), "text/html; charset=utf-8")
                if url.path == "/api/stream":
                    return self._stream()
                if url.path == "/api/org":
                    from shiv.monitor.org import org_view
                    scope = (query.get("scope") or ["active"])[0][:64]
                    return self._send(200, json.dumps(org_view(db, scope=scope)), "application/json")
                if url.path == "/api/summary":
                    return self._send(200, json.dumps(summary(db)), "application/json")
                if url.path == "/api/agents":  # one Shiv-launched agent's full record; nothing else
                    from shiv.monitor.roster import shiv_agent_ids
                    aid = (query.get("id") or [""])[0]
                    rows = _rows(db, "WHERE id=?", (aid,)) if aid in shiv_agent_ids(db) else []
                    return self._send(200, json.dumps(rows), "application/json")
                if url.path == "/api/evals":
                    from shiv import evals
                    from shiv.runner.store import Store
                    trials = evals.report(Store(db))
                    for t in trials:
                        t["metrics"] = json.loads(t["metrics"])
                        t["provenance"] = json.loads(t.get("provenance") or "null")
                    return self._send(200, json.dumps({"roles": evals.role_scores(Store(db)), "trials": trials}),
                                      "application/json")
                if url.path == "/api/runs":
                    return self._send(200, json.dumps(runs_view(db)), "application/json")
                return self._send(404, "not found", "text/plain")
            except Exception as exc:
                return self._send(500, json.dumps({"error": type(exc).__name__}), "application/json")

        def log_message(self, *args):  # quiet
            pass
    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--projects", default=str(DEFAULT_PROJECTS))
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--read-only", action="store_true", help="no control actions")
    args = parser.parse_args(argv)
    collect(args.projects, args.db)
    token = secrets.token_urlsafe(18)
    token_file = SHIV_HOME / "monitor.token"
    token_file.write_text(token, encoding="utf-8")
    os.chmod(token_file, 0o600)
    threading.Thread(target=collector_loop, args=(args.projects, args.db, args.interval),
                     daemon=True).start()
    control = None
    if not args.read_only:
        from shiv.monitor.control import Control
        control = Control(db=args.db)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.db, token, args.port, control))
    server.daemon_threads = True  # open live streams never block shutdown
    print("OpenShiv monitor: http://127.0.0.1:%d/?t=%s" % (args.port, token), flush=True)
    if control:  # printed once, kept only in memory: never in a URL or a file
        print("Control sign-in code (Control tab): %s" % control.code, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
