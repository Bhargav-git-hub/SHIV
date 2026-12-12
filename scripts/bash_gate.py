#!/usr/bin/env python3
"""PreToolUse gate for shell commands (OpenShiv): ask before anything that reaches outside.

Asks the owner when a command can send data off the Mac, change remote state, touch bench
hardware, log in, or install or publish code. Local work runs as before. Only real command words
count: quoted text and heredoc bodies (e.g. `grep "git push" f`) do not trigger it, while
`bash -c '...'`, `eval` and `$( ... )` are looked into. A command that cannot be parsed, or any
error in this script, asks (fail closed). Every ask is appended to $SHIV_HOME/gate.log.

Limit: code inside an interpreter (a Python heredoc doing an HTTP POST) is not inspected.
Standard library only, no imports from the shiv package.
"""
import json
import os
import pwd
import re
import shlex
import stat
import sys
import time
from pathlib import Path

# Installed as a wall (/Library/Application Support/OpenShiv, root-owned) the gate ignores the
# environment: config only from its own folder, the log in the real user's home. Elsewhere
# (development, tests) both come from $SHIV_HOME.
_HERE = Path(__file__).resolve().parent
WALL = _HERE.parts[:4] == ("/", "Library", "Application Support", "OpenShiv")
if WALL:
    CONF_HOME = _HERE
    LOG_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".shiv"
else:
    LOG_HOME = Path(os.environ.get("SHIV_HOME", Path.home() / ".shiv"))
    CONF_HOME = LOG_HOME
WHERE = "wall" if WALL else "user"

SHELLS = {"bash", "sh", "zsh", "dash"}
REMOTE = {"ssh", "scp", "sftp", "nc", "ncat", "netcat", "telnet", "ftp", "ssh-copy-id"}
MESSAGING = {"mail", "mailx", "sendmail", "osascript"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")", "\n"}
WRITE_VERBS = {"create", "merge", "note", "comment", "approve", "unapprove", "update", "close",
               "reopen", "edit", "delete", "revoke", "set", "upload", "run", "retry", "cancel",
               "transfer", "archive", "fork", "review", "rebase", "lock", "unlock"}
HTTP_WRITE = {"POST", "PUT", "PATCH", "DELETE"}
# A nested Claude session can carry its own settings, tools or MCP servers: ask before starting one.
NESTED_CLAUDE = {"-p", "--print", "--settings", "--dangerously-skip-permissions",
                 "--allow-dangerously-skip-permissions", "--permission-mode", "--allowedTools",
                 "--allowed-tools", "--mcp-config", "--plugin-dir", "--agents", "--add-dir", "-c",
                 "--continue", "-r", "--resume"}
CURL_VALUE_FLAGS = set("oHAeuwxKbcEmrUyYzCDQ")
INTERPRETERS = ("python", "node", "deno", "bun", "ruby", "perl", "php")
# Network use inside interpreter code (heuristic; disguised code is not caught).
NET_API = re.compile(r"\b(import|from)\s+(urllib\.request|urllib3|requests|httpx|aiohttp|http\.client|socket|"
                     r"smtplib|ftplib|telnetlib|paramiko|xmlrpc\.client|websockets?)\b|urllib\.request|"
                     r"requests\.(get|post|put|patch|delete|request)|http\.client|socket\.socket|\bfetch\s*\(|"
                     r"require\(\s*['\"](node:)?(https?|net|axios)['\"]|Net::HTTP|LWP::|IO::Socket|"
                     r"['\"](curl|wget|ssh|scp)['\"]\s*,")
# Files that define the gates: touching them from the shell needs the owner's yes.
PROTECTED = ("auto_tools.json", "tool_policy.json", "ask_rules.json", ".claude/settings", ".mcp.json", "mcp_gate.py",
             "bash_gate.py", "install_walls.sh", "gate.log", "managed-settings", "OpenShiv",
             "AgentShiv",  # the walls' former folder, until the installer has moved them
             ".shiv/evals",  # eval cases and answer keys: an agent under test must not read them
             ".shiv/shiv.db")  # run records and gates: only the runner writes them
HEREDOC = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n.*?\n[ \t]*\3[ \t]*(?=\n|$)", re.S)


def segments(cmd):
    """Token lists of each simple command, quotes resolved, heredoc bodies removed."""
    lex = shlex.shlex(HEREDOC.sub(r"\1", cmd), posix=True, punctuation_chars=";&|()\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    seg, out = [], []
    for tok in lex:
        if tok in SEPARATORS or set(tok) <= set(";&|()\n"):
            if seg:
                out.append(seg)
            seg = []
        else:
            seg.append(tok[1:] if tok.startswith("$") and tok != "$" else tok)
    if seg:
        out.append(seg)
    return [[t for t in s if t not in ("$", "")] for s in out]


def _policy_lists(key, required):
    """Command names and their gated words live in the local policy, not in this repo:
    $SHIV_HOME/tool_policy.json  "hardware_commands" (bench and lab tools, required) and
    "remote_commands" (tools whose listed words change remote state, optional), each
    {"<command>": ["<word>", ... or "*"]}. None (fail closed) when present but malformed."""
    try:
        policy = json.loads((CONF_HOME / "tool_policy.json").read_text(encoding="utf-8"))
        if not required and isinstance(policy, dict) and key not in policy:
            return {}  # optional and absent; present but null or malformed fails closed below
        cmds = policy.get(key)
        if not isinstance(cmds, dict) or (required and not cmds) or not all(
                isinstance(k, str) and k and isinstance(vs, list) and vs and
                all(isinstance(v, str) and v for v in vs) for k, vs in cmds.items()):
            return None
        return {k: [v.lower() for v in vs] for k, vs in cmds.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return None  # fail closed: check() asks for every command until the policy loads


HARDWARE = _policy_lists("hardware_commands", True)
REMOTE_CLI = _policy_lists("remote_commands", False)
KNOWN = ({"curl", "wget", "git", "glab", "gh", "rsync", "agent-reach",
          "pip", "pip3", "uv", "npm", "pnpm", "yarn", "brew", "gem", "cargo", "twine", "poetry",
          "claude", "codex", "docker", "eval"} | SHELLS | REMOTE | MESSAGING | set(HARDWARE or {})
         | set(REMOTE_CLI or {}))


def reason(tokens, depth=0):
    """Why this simple command needs the owner's yes, or None. Every position holding a known
    command name is checked, so wrappers (sudo -u x, timeout 5, xargs, env A=b) cannot hide one."""
    tokens = [t for t in tokens if not re.match(r"^\d*[<>]", t)]  # drop redirections (2>, >, <)
    for k, tok in enumerate(tokens):
        if re.match(r"^\w+=", tok) or (k > 0 and tokens[k - 1] in ("which", "type", "whereis", "-v", "man")):
            continue  # an assignment, or a name being looked up rather than run
        name = os.path.basename(tok)
        if k > 0 and "/" in tok:
            path = os.path.expanduser(tok)
            if not (os.path.isfile(path) and os.access(path, os.X_OK)):
                continue  # a path argument that only ends in a command's name (e.g. a folder named codex)
        if name in KNOWN or name.startswith("python"):
            why = rule(name, tokens[k + 1:], depth)
            if why:
                return why
    return None


def rule(name, args, depth):
    low = [a.lower() for a in args]
    if name in SHELLS and "-c" in args and depth < 3:
        inner = args[args.index("-c") + 1] if args.index("-c") + 1 < len(args) else ""
        return check(inner, depth + 1)
    if name == "eval" and depth < 3:
        return check(" ".join(args), depth + 1)
    if name == "curl":
        for j, a in enumerate(args):
            if a in ("--json", "--upload-file") or a.startswith(("--data", "--form")):
                return "curl sends data"
            if a == "--request" or a.startswith("--request="):
                verb = a.split("=", 1)[1] if "=" in a else (args[j + 1] if j + 1 < len(args) else "")
                if verb.upper() in HTTP_WRITE:
                    return "curl %s" % verb.upper()
            elif a.startswith("-") and not a.startswith("--"):
                for k, ch in enumerate(a[1:]):
                    if ch in "dFT":
                        return "curl sends data"
                    if ch == "X":
                        verb = a[k + 2:] or (args[j + 1] if j + 1 < len(args) else "")
                        if verb.upper() in HTTP_WRITE:
                            return "curl %s" % verb.upper()
                        break
                    if ch in CURL_VALUE_FLAGS:
                        break  # the rest of this token is that flag's value
    if name == "wget" and any(a.startswith(("--post", "--method", "--body")) for a in args):
        return "wget sends data"
    if name == "git":
        sub = next((a for k, a in enumerate(args) if not a.startswith("-")
                    and (k == 0 or args[k - 1] not in ("-C", "-c"))), "")
        if sub in ("push", "send-email"):
            return "git %s" % sub
    if name in ("glab", "gh") and args:
        if args[0] == "api":
            if any(a in ("-f", "-F", "--field", "--raw-field", "--input") for a in args):
                return "%s api with a body" % name
            for j, a in enumerate(args):
                if a in ("-X", "--method") and j + 1 < len(args) and args[j + 1].upper() in HTTP_WRITE:
                    return "%s api %s" % (name, args[j + 1].upper())
        elif len(args) > 1 and args[1] in WRITE_VERBS:
            return "%s %s %s" % (name, args[0], args[1])
    if name in REMOTE:
        return "%s reaches another host" % name
    if name == "rsync" and any(re.match(r"^[\w.@-]+:", a) for a in args):
        return "rsync to a remote host"
    # every argument word counts, wherever it sits, also inside --option=value and a,b lists
    words = {p for a in low for p in [a] + re.split(r"[=,]", a) if p}
    subs = (HARDWARE or {}).get(name)
    if subs is not None and ("*" in subs or words & set(subs)):
        return "bench/hardware command (%s)" % name
    verbs = (REMOTE_CLI or {}).get(name)
    hit = sorted(words & (set(verbs or []) - {"*"}))  # "*" is the every-invocation entry, never a word
    if verbs is not None and hit:
        return "%s may change remote state (word %r)" % (name, hit[0])
    if verbs is not None and "*" in verbs:
        return "%s: the remote-command policy covers every invocation" % name
    if name == "agent-reach" and args and args[0] in ("login", "add"):
        return "agent-reach %s" % args[0]
    if name in ("pip", "pip3", "uv", "npm", "pnpm", "yarn", "brew", "gem", "cargo", "twine", "poetry") \
            and set(low) & {"install", "add", "publish", "upload"}:
        return "%s install/publish" % name
    if name.startswith("python") and "shiv.evals" in args and "trial-run" in args:
        return "OpenShiv: starts an agent session (engine trial)"
    if name.startswith("python") and "shiv.runner" in args:
        # Owner-only OpenShiv decisions: binding a project adapter, accepting replay changes,
        # integrating a candidate.
        sub = args[args.index("shiv.runner") + 1] if args.index("shiv.runner") + 1 < len(args) else ""
        if sub == "replay-accept" or (sub == "run-new" and any(t.startswith("--adapter") for t in args)) or (
                sub == "advance" and any(t == "integrate" or t.endswith("=integrate") for t in args)):
            return "OpenShiv owner decision: shiv.runner %s" % sub
    if name.startswith("python") and "pip" in low and "install" in low:
        return "pip install"
    if name in ("claude", "codex") and "plugin" in low and set(low) & {"install", "add", "marketplace"}:
        return "%s plugin install" % name
    if name == "claude":
        if "mcp" in low and set(low) & {"add", "add-json", "add-from-claude-desktop", "remove"}:
            return "claude mcp configuration change"
        if not args or set(args) & NESTED_CLAUDE or any(a.startswith(("--settings=", "--mcp-config=")) for a in args):
            return "nested claude session"
    if name == "codex":
        sub = next((a for a in args if not a.startswith("-")), "")
        if sub in ("exec", "e"):
            readonly = any(a in ("--sandbox", "-s") and j + 1 < len(args) and args[j + 1] == "read-only"
                           for j, a in enumerate(args))
            override = any(a in ("--full-auto", "--dangerously-bypass-approvals-and-sandbox") or
                           (a == "-c" and j + 1 < len(args) and "sandbox" in args[j + 1])
                           for j, a in enumerate(args))
            if not readonly or override:
                return "codex exec outside the read-only review sandbox"
        elif sub in ("apply", "a", "cloud"):
            return "codex %s changes files or runs remotely" % sub
    if name == "docker" and "push" in low:
        return "docker push"
    if name in MESSAGING:
        return "%s can send messages" % name
    return None


REPO = Path(__file__).resolve().parents[1]
GIT_REWRITE = {"restore", "checkout", "switch", "reset", "stash", "clean", "pull", "merge", "rebase",
               "revert", "cherry-pick", "am", "apply", "rm", "mv", "worktree"}


def _in_checkout(cmd, cwd):
    home = str(Path.home())
    names = {str(REPO), str(REPO).replace(home, "~", 1), str(REPO).replace(home, "$HOME", 1)}
    return any(n in cmd for n in names) or (cwd and Path(cwd).resolve().is_relative_to(REPO))


def check(cmd, depth=0, cwd=None):
    if HARDWARE is None:
        return "local hardware policy missing or invalid (hardware_commands)"
    if REMOTE_CLI is None:
        return "local tool policy invalid (remote_commands)"
    if any(p in cmd for p in PROTECTED):
        return "touches gate configuration"
    if "/api/control" in cmd:
        return "calls the OpenShiv monitor's owner controls"
    try:
        segs = segments(cmd)
    except ValueError:
        return "command could not be parsed"
    if any(os.path.basename(t).startswith(INTERPRETERS) for seg in segs for t in seg) and NET_API.search(cmd):
        return "interpreter code with network calls"
    for seg in segs:
        if seg and os.path.basename(seg[0]) == "git":
            sub = next((a for k, a in enumerate(seg[1:]) if not a.startswith("-")
                        and (k == 0 or seg[k] not in ("-C", "-c"))), "")
            if sub in GIT_REWRITE and _in_checkout(cmd, cwd):
                return "git %s in the gate's own checkout" % sub
    try:
        for seg in segs:
            why = reason(seg, depth)
            if why:
                return why
    except ValueError:
        return "command could not be parsed"
    return None


def main():
    try:
        data = json.load(sys.stdin)
        why = check(data.get("tool_input", {}).get("command", ""), cwd=data.get("cwd"))
    except Exception as exc:  # anything unexpected asks instead of blocking the shell
        why = "gate error (%s)" % type(exc).__name__
    if why:
        try:  # never through a link, only into a regular file; no command text (it may hold secrets)
            home_st = os.lstat(LOG_HOME)
            if stat.S_ISLNK(home_st.st_mode) or not stat.S_ISDIR(home_st.st_mode) or home_st.st_uid != os.getuid():
                raise OSError("log folder is not a real directory of this user")
            fd = os.open(LOG_HOME / "gate.log",
                         os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as log:
                if stat.S_ISREG(os.fstat(log.fileno()).st_mode):
                    os.fchmod(log.fileno(), 0o600)
                    log.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": "Bash",
                                          "reason": why, "gate": WHERE, "decision": "ask"}) + "\n")
        except OSError:
            pass
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "ask",
            "permissionDecisionReason": "OpenShiv gate: %s" % why}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
