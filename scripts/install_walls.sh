#!/bin/bash
# Make the OpenShiv gates walls instead of tripwires.
#
# Copies both gate scripts, the reviewed MCP allowlist, the local policy and this installer into a
# root-owned folder, and declares the gate hooks and ask rules in Claude Code's managed settings
# (root-owned). Agents run as the owner's user: they can read but not change any of it, and a
# user-level setting cannot remove or disable managed hooks. Needs merged managed sources (an org
# setting of managedSourcesBehavior "merge", or no higher managed source); check /status after.
#
# Every run reads its inputs once, shows exactly what would change (script diffs, allowlist,
# policy, ask rules, hooks) and installs only after the owner types "yes" at the terminal. After
# the first install, run the root-owned copy, so an agent cannot have changed the installer:
#   sudo "/Library/Application Support/OpenShiv/install_walls.sh"              install / update
#   sudo "/Library/Application Support/OpenShiv/install_walls.sh" --uninstall
#   scripts/install_walls.sh --dry-run        (no sudo; writes under $TMPDIR, no prompt)
# Inputs: the repo (SHIV_REPO) and the runtime folder (SHIV_HOME), ~/SHIV and ~/.shiv when unset.
# For a checkout outside ~/SHIV, pass SHIV_REPO="$PWD" on the sudo command line from the checkout
# root, if sudoers permits the assignment.
# Walls installed under the former name (/Library/Application Support/AgentShiv) are moved: the
# managed hooks and ask rules switch to the new folder, and the old folder's ownership record is
# retired. The installer never deletes a walls folder: a session started earlier, or a hook reaching
# it another way, may still use it. Remove one by hand only when no managed hook uses it.
# Limit: a program that edits managed settings without this installer's lock, in the instant
# between its last check and its write, loses that edit, and nothing can detect it afterwards. The
# installer reads the file back and warns only about a change made after its own write.
# The installer installs itself (the bytes being run), never the checkout's copy: upgrade it by
# copying a new version in with sudo install and checking its sha256 first. Every staged file's
# sha256 is shown before the "yes", to compare with reviewed values.
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin

[ $# -le 1 ] || { echo "usage: install_walls.sh [--dry-run | --uninstall]" >&2; exit 2; }
case "${1:-}" in
  "") MODE=install ;;
  --dry-run) MODE=dry ;;
  --uninstall) MODE=uninstall ;;
  *) echo "usage: install_walls.sh [--dry-run | --uninstall]" >&2; exit 2 ;;
esac
OWNER="${SUDO_USER:-$USER}"
OWNER_HOME="$(/usr/bin/dscl . -read "/Users/$OWNER" NFSHomeDirectory | /usr/bin/awk '{print $2}')"
REPO="${SHIV_REPO:-$OWNER_HOME/SHIV}"
SHIV="${SHIV_HOME:-$OWNER_HOME/.shiv}"
if [ "$MODE" = dry ]; then
  ROOT="${TMPDIR:-/tmp}/shiv-dryrun"; /bin/rm -rf "$ROOT"; /bin/mkdir -p "$ROOT"
else
  ROOT=""
  [ "$(/usr/bin/id -u)" = "0" ] || { echo "run with sudo (or --dry-run)" >&2; exit 1; }
fi

exec /usr/bin/python3 -I - "$MODE" "$REPO" "$SHIV" "$ROOT" "$0" "$OWNER_HOME" <<'PYEOF'
import difflib, fcntl, hashlib, json, os, secrets, stat, sys
mode, repo, shiv, root, self_path, owner_home = sys.argv[1:7]
repo = os.path.realpath(repo)   # the files read and the rules that protect them name the same path
dry = mode == "dry"
root = os.path.realpath(root) if root else ""   # a dry run's $TMPDIR may sit under a link (/var)
LIVE = "/Library/Application Support/OpenShiv"
OLD_LIVE = "/Library/Application Support/AgentShiv"   # the walls' folder before the rename
WALL = root + LIVE
OLD_WALL = root + OLD_LIVE
MANAGED_DIR = root + "/Library/Application Support/ClaudeCode"
MANAGED = MANAGED_DIR + "/managed-settings.json"
STATE = WALL + "/installed.json"


def die(msg):
    sys.exit("refusing: " + msg)


def check_chain(path):
    """Each existing component is a real directory (no link). Outside a dry run each is also
    root-owned, closed to group/other writes, and carries no ACL entries."""
    cur = "/"
    for part in [p for p in path.split("/") if p]:
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            die("%s is a link or not a directory" % cur)
        if not dry and (st.st_uid != 0 or st.st_mode & 0o022):
            die("%s is not root-owned and closed to group/other writes" % cur)
        if not dry:
            import subprocess
            acl = subprocess.run(["/bin/ls", "-led", cur], capture_output=True, text=True).stdout.splitlines()
            if len(acl) > 1:
                die("%s carries ACL entries" % cur)


def read_bytes(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        return f.read()


def read_json(path, default=None):
    try:
        return json.loads(read_bytes(path))
    except FileNotFoundError:
        if default is not None:
            return default
        die("missing " + path)
    except (ValueError, OSError) as exc:
        die("unreadable %s (%s)" % (path, exc))


def write_tmp(path, data, mode_bits=0o644):
    """Write data next to path under a temp name; return that name. Nothing live changes yet."""
    tmp = "%s.tmp-%s" % (path, secrets.token_hex(8))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        if not dry:
            os.fchown(f.fileno(), 0, 0)
        os.fchmod(f.fileno(), mode_bits)
    return tmp


def write_bytes(path, data, mode_bits=0o644):
    os.replace(write_tmp(path, data, mode_bits), path)


def make_dir(path):
    if dry:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.lexists(path):
        os.mkdir(path, 0o755)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        die("%s is a link or not a directory" % path)
    if not dry:
        os.chown(path, 0, 0, follow_symlinks=False)
    os.chmod(path, 0o755)


OUT = sys.stdout if dry else None


def show(text):
    """Preview on the same terminal that takes the answer, with control characters escaped so a
    staged file cannot redraw what the owner sees."""
    global OUT
    if OUT is None:
        try:
            OUT = open("/dev/tty", "w")
        except OSError:
            die("needs an interactive terminal to confirm")
    safe = "".join(c if c in "\n\t" or 32 <= ord(c) < 127 else "\\x%02x" % ord(c) if ord(c) < 256
                   else "\\u%04x" % ord(c) for c in text)  # also bidi and zero-width characters
    OUT.write(safe + "\n")
    OUT.flush()


def confirm(question):
    if dry:
        return
    try:
        show(question + " Type yes and press Return:")
        with open("/dev/tty", "r") as tty:   # stdin carries this script; a terminal cannot be opened "r+"
            answer = tty.readline().strip()
    except OSError:
        die("needs an interactive terminal to confirm")
    if answer != "yes":
        die("not confirmed")


def strings(x):
    return isinstance(x, list) and len(x) > 0 and all(isinstance(v, str) and v for v in x)


for d in (WALL, OLD_WALL, MANAGED_DIR):
    check_chain(d)
if dry:
    os.makedirs(root + "/Library/Application Support", exist_ok=True)
_lock = os.open(root + "/Library/Application Support", os.O_RDONLY)
try:
    fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)   # held until this process exits
except OSError:
    die("another run of the installer is in progress")

managed_before = read_bytes(MANAGED) if os.path.lexists(MANAGED) else None   # compared again before writing
try:
    current = json.loads(managed_before) if managed_before is not None else {}
except ValueError as exc:
    die("unreadable %s (%s)" % (MANAGED, exc))


def record(wall):
    """What an install in this folder says it added. Version 1 recorded only its ask rules; its hooks
    are not claimed, so they stay (and keep that folder) until removed by hand."""
    if os.path.lexists(wall + "/installed.json"):
        return read_json(wall + "/installed.json", default={})
    if os.path.lexists(wall + "/managed_ask.json"):
        return {"ask_added": read_json(wall + "/managed_ask.json", default=[])}
    return {}


def names(folder, data):
    """Whether the settings mention the folder's name anywhere, in any letter case (the file system
    ignores case). Deliberately broad: a path written with "..", "//" or other forms still counts,
    so a folder a working hook uses is never deleted; at worst cleanup waits for a hand edit."""
    return os.path.basename(folder).lower() in json.dumps(data).lower()


state, old_state = record(WALL), record(OLD_WALL)
moving = os.path.lexists(OLD_WALL)
old_named = names(OLD_LIVE, current)   # managed settings still point at the former folder
prev_ask = set(state.get("ask_added", [])) | set(old_state.get("ask_added", []))
prev_hooks = state.get("hooks", []) + [e for e in old_state.get("hooks", []) if e not in state.get("hooks", [])]
our_inner = [h for e in prev_hooks for h in e.get("hooks", [])]


def retire(wall):
    """Stop using a folder's ownership record once its settings are gone; the gate files stay."""
    for name in ("managed_ask.json", "installed.json"):   # the legacy fallback goes first
        if os.path.lexists(os.path.join(wall, name)):
            os.replace(os.path.join(wall, name), os.path.join(wall, name + ".retired"))


def ours(hook_):
    """A hook this installer added: exactly as an install record lists it."""
    return hook_ in our_inner


def without_ours(entries):
    """Managed hook entries minus our hooks; another tool's hooks in a shared entry stay."""
    out = []
    for e in entries:
        if e in prev_hooks:
            continue
        kept = [h for h in e.get("hooks", []) if not ours(h)]
        if kept == e.get("hooks", []):
            out.append(e)
        elif kept:
            out.append(dict(e, hooks=kept))
    return out


def unchanged():
    """Stop if someone changed managed settings while the owner was reading the preview."""
    now = read_bytes(MANAGED) if os.path.lexists(MANAGED) else None
    if now != managed_before:
        die("managed settings changed while waiting for your answer; nothing more written. Run again.")


def write_managed(data):
    unchanged()
    write_bytes(MANAGED, (json.dumps(data, indent=2) + "\n").encode())


cur_pre = current.get("hooks", {}).get("PreToolUse", [])
cur_ask = current.get("permissions", {}).get("ask", [])
other_hooks = without_ours(cur_pre)
other_ask = [r for r in cur_ask if r not in prev_ask]

if mode == "uninstall":
    show("Will remove the %d hooks / %d ask rules OpenShiv added to managed settings and retire its "
         "ownership records. The walls folders (%s, %s) stay; remove them by hand only after every Claude "
         "Code session has restarted and no managed hook uses them."
         % (len(cur_pre) - len(other_hooks), len(cur_ask) - len(other_ask), LIVE, OLD_LIVE))
    confirm("Uninstall?")
    unchanged()
    hooks = dict(current.get("hooks", {}))
    if other_hooks: hooks["PreToolUse"] = other_hooks
    else: hooks.pop("PreToolUse", None)
    perms = dict(current.get("permissions", {}))
    if other_ask: perms["ask"] = other_ask
    else: perms.pop("ask", None)
    current.update(hooks=hooks, permissions=perms)
    if not hooks: current.pop("hooks")
    if not perms: current.pop("permissions")
    unchanged()
    # Release the rule claims before removing the rules; keep the hook claims in one record so a
    # retry can still detach the hooks.
    keep = WALL if os.path.lexists(WALL) else OLD_WALL if os.path.lexists(OLD_WALL) else None
    if keep:
        write_bytes(keep + "/installed.json", (json.dumps({"ask_added": [], "hooks": prev_hooks}, indent=1) + "\n").encode())
        if os.path.lexists(keep + "/managed_ask.json"):
            os.replace(keep + "/managed_ask.json", keep + "/managed_ask.json.retired")
        retire(OLD_WALL if keep == WALL else WALL)
    if os.path.lexists(MANAGED):
        write_managed(current)
    if keep:
        retire(keep)
    print("detached")
    sys.exit(0)

# Stage every input once and validate it; everything below uses these bytes only.
src = {name: read_bytes(os.path.join(repo, "scripts", name)) for name in ("mcp_gate.py", "bash_gate.py")}
try:
    src["install_walls.sh"] = read_bytes(os.path.abspath(self_path))   # the verified bytes being run
except OSError:
    die("run the installer by its path (could not read %s)" % self_path)
allow = read_json(os.path.join(shiv, "auto_tools.json"))
policy = read_json(os.path.join(shiv, "tool_policy.json"))
asked = read_json(os.path.join(shiv, "ask_rules.json"))
if not strings(allow):
    die("MCP allowlist must be a JSON list of names")
hw = policy.get("hardware_commands") if isinstance(policy, dict) else None
if not (isinstance(hw, dict) and hw and all(isinstance(k, str) and k and strings(v) for k, v in hw.items())):
    die("tool policy needs hardware_commands: {command: [subcommands]}")
rc = policy.get("remote_commands", {}) if isinstance(policy, dict) else None
if not (isinstance(rc, dict) and all(isinstance(k, str) and k and strings(v) and v for k, v in rc.items())):
    die("tool policy remote_commands, when present, must be {command: [words]}")
policy = {"hardware_commands": hw}   # install only the validated fields the gate reads
if rc:
    policy["remote_commands"] = rc
if not strings(asked):
    die("ask rules must be a JSON list of rules")

def rule_path(path):
    """Claude Code permission paths: ~/ is the home folder, // the filesystem root (/ alone would be
    relative to the settings file)."""
    path = os.path.abspath(path)
    home = owner_home.rstrip("/")
    return "~" + path[len(home):] if home and (path + "/").startswith(home + "/") else "/" + path


protect = ["Edit(~/.claude/settings.json)", "Edit(~/.shiv/auto_tools.json)", "Edit(~/.shiv/tool_policy.json)",
           "Edit(~/.shiv/ask_rules.json)", "Edit(%s/scripts/mcp_gate.py)" % rule_path(repo),
           "Edit(%s/scripts/bash_gate.py)" % rule_path(repo), "Edit(%s/scripts/install_walls.sh)" % rule_path(repo),
           "Edit(**/.claude/settings.json)", "Edit(**/.claude/settings.local.json)", "Edit(**/.mcp.json)",
           "Edit(~/Library/CloudStorage/**)", "Edit(~/Library/Mobile Documents/**)", "WebFetch", "WebSearch",
           "Read(~/.shiv/evals/**)", "Edit(~/.shiv/evals/**)"]  # eval answer keys: visible prompt, not isolation
ours_ask = sorted(set(asked) | set(protect))
ask_added = sorted(set(ours_ask) - set(other_ask))   # record only what OpenShiv itself adds


def hook(matcher, script):   # exec form: no shell, so no shell start-up files or BASH_ENV
    return {"matcher": matcher, "hooks": [{
        "type": "command", "command": "/usr/bin/python3", "args": ["-I", "%s/%s" % (LIVE, script)],
        "timeout": 10, "onFailure": "block", "statusMessage": "OpenShiv gate"}]}


ours_hooks = [hook("mcp__.*", "mcp_gate.py"), hook("Bash", "bash_gate.py")]
hooks_added = [h for h in ours_hooks if h not in other_hooks]   # never claim an identical pre-existing entry
new_managed = dict(current)
new_managed["hooks"] = dict(current.get("hooks", {}), PreToolUse=other_hooks + hooks_added)
new_managed["permissions"] = dict(current.get("permissions", {}), ask=sorted(set(other_ask) | set(ours_ask)))


def installed(name, default=b""):
    p = os.path.join(WALL, name)
    if not os.path.lexists(p) and moving:
        p = os.path.join(OLD_WALL, name)   # first run of a move: compare with what runs today
    return read_bytes(p) if os.path.lexists(p) else default


changes = 0
if moving and old_named:
    changes += 1
    show("Moves the walls from %s to %s and retires the old folder's ownership record. The old folder is "
         "not deleted: OpenShiv's hooks stop using it, and sessions started earlier keep their gates. Remove "
         "it by hand only after every Claude Code session has restarted and no managed hook uses it."
         % (OLD_LIVE, LIVE))


def lines(data):
    """Every byte shown once and unambiguously: printable ASCII as itself, a backslash as \\\\, any
    other byte as \\xNN; only newlines split lines."""
    out = []
    for line in data.split(b"\n"):
        out.append("".join("\\\\" if b == 92 else chr(b) if 32 <= b < 127 else "\\x%02x" % b for b in line))
    return out


for name, data in src.items():
    show("sha256 %s %s" % (hashlib.sha256(data).hexdigest(), name))
    diff = list(difflib.unified_diff(lines(installed(name)), lines(data),
                                     "installed/" + name, "new/" + name, lineterm="", n=1))
    if diff:
        changes += 1
        show("\n".join(diff))
old_allow = set(json.loads(installed("auto_tools.json", b"[]")))
old_policy = json.loads(installed("tool_policy.json", b"{}"))
old_hw, old_rc = old_policy.get("hardware_commands", {}), old_policy.get("remote_commands", {})
new_ask = set(new_managed["permissions"]["ask"])
for label, added, removed in (("MCP tools that run without asking", set(allow) - old_allow, old_allow - set(allow)),
                              ("managed ask rules", new_ask - set(cur_ask), set(cur_ask) - new_ask)):
    if added or removed:
        changes += 1
        show("%s: +%d -%d" % (label, len(added), len(removed)))
        for x in sorted(added): show("  + " + x)
        for x in sorted(removed): show("  - " + x)
if hw != old_hw:
    changes += 1
    show("bench/hardware commands: installed %s\n                         new       %s" % (json.dumps(old_hw), json.dumps(hw)))
if rc != old_rc:
    changes += 1
    show("remote-state commands:   installed %s\n                         new       %s" % (json.dumps(old_rc), json.dumps(rc)))
if moving and names(OLD_LIVE, new_managed):
    show("Note: a managed hook OpenShiv did not add still names %s; keep that folder until it is changed." % OLD_LIVE)
removed_hooks = [e for e in cur_pre if e not in new_managed["hooks"]["PreToolUse"]]
new_hooks = [e for e in new_managed["hooks"]["PreToolUse"] if e not in cur_pre]
if removed_hooks or new_hooks:   # only the entries this run adds or removes, never other hooks
    changes += 1
    for e in removed_hooks: show("managed hook removed: " + json.dumps(e))
    for e in new_hooks: show("managed hook added:   " + json.dumps(e))
if not changes:
    show("nothing to change")
    sys.exit(0)
confirm("\nInstall the changes above as root-owned walls?")
unchanged()   # before any live file changes

make_dir(WALL)
make_dir(MANAGED_DIR)
# Managed settings never name a folder without a complete set of gates: a folder no hook can be
# using yet (no gate files in it) gets its files before the switch; a folder in use keeps its old
# files until right after it. Ownership changes before settings do: the interim record, published
# after the last check, claims the hooks of both generations and only those earlier ask rules that
# stay; the old folder's record is retired next; then managed settings switch. A rule this run
# removes is never claimed again, and a stop leaves at worst an unclaimed rule (it only adds a
# prompt). A change found at the last check leaves the installed walls as they were.
fresh = not all(os.path.lexists(os.path.join(WALL, g)) for g in ("bash_gate.py", "mcp_gate.py"))
staged = [(os.path.join(WALL, n), write_tmp(os.path.join(WALL, n), d, 0o755 if n.endswith(".sh") else 0o644))
          for n, d in src.items()]
staged += [(WALL + "/auto_tools.json", write_tmp(WALL + "/auto_tools.json", (json.dumps(allow, indent=1) + "\n").encode())),
           (WALL + "/tool_policy.json", write_tmp(WALL + "/tool_policy.json", (json.dumps(policy, indent=1) + "\n").encode()))]
if fresh:
    for final, tmp in staged:
        os.replace(tmp, final)
    staged = []
both = hooks_added + [e for e in prev_hooks if e not in hooks_added]
state_tmp = write_tmp(STATE, (json.dumps({"ask_added": sorted(prev_ask & set(ours_ask)), "hooks": both},
                                         indent=1) + "\n").encode())
managed_data = (json.dumps(new_managed, indent=2) + "\n").encode()
managed_tmp = write_tmp(MANAGED, managed_data)
try:
    unchanged()
except SystemExit:
    for tmp in [t for _, t in staged] + [state_tmp, managed_tmp]:
        os.unlink(tmp)
    raise
os.replace(state_tmp, STATE)
if moving:
    retire(OLD_WALL)   # its remaining claims now live in the interim record
os.replace(managed_tmp, MANAGED)
for final, tmp in staged:
    os.replace(tmp, final)
write_bytes(STATE, (json.dumps({"ask_added": ask_added, "hooks": hooks_added}, indent=1) + "\n").encode())
if read_bytes(MANAGED) != managed_data:
    show("Warning: another program changed managed settings right after this write; check them.")
if os.path.lexists(WALL + "/managed_ask.json"):
    os.unlink(WALL + "/managed_ask.json")
show("%s: %d MCP tools listed, %d bench commands, %d managed ask rules, 2 gate hooks."
     % ("dry run written under " + root if dry else "installed", len(allow), len(hw), len(new_managed["permissions"]["ask"])))
if not dry:
    show("Next: start a new Claude Code session and check /status ('Setting sources' lists the managed file).")
PYEOF
