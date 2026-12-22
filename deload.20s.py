#!/usr/bin/python3
# <xbar.title>Deload</xbar.title>
# <xbar.version>v0.1.0</xbar.version>
# <xbar.author>Taylor Pemberton</xbar.author>
# <xbar.desc>See what every git worktree is doing to your Mac. Pause it, stop it, or remove it.</xbar.desc>
# <xbar.dependencies>python3</xbar.dependencies>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
"""A SwiftBar menu of git worktrees, the processes each one runs, and background jobs.

With no arguments it prints the menu. SwiftBar runs it every 20 seconds, so it must stay
cheap: one ps, one lsof, at most one docker ps. With arguments it does what a menu item asked:

  pause|resume|stop|remove <worktree>
  cancel <pid> <check>
  push-unchecked <pid> <check>              cancel a push, then repeat it with --no-verify
  pr <worktree> <branch>                    open its pull request in the browser
  close-sim <udid>
  quick stop|pause|resume <key or all>      act on the ranked list at the top
  init                       write a starter settings file

Settings: ~/.config/deload/config.json    Add-ons: ~/.config/deload/addons/*.py

It never signals a coding agent or an agent's own helpers. Pause and stop also skip a
`git push`, whose hooks would fail. Only `cancel` and `push-unchecked` end a push, and both ask first."""

import fcntl
import glob
import importlib.util
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
import zlib
from urllib.parse import quote

HOME = os.path.expanduser("~")
CONFIG_DIR = os.environ.get("DELOAD_CONFIG") or f"{HOME}/.config/deload"
CACHE = f"{HOME}/.cache/deload-sessions.json"
CLAUDE_SESSIONS = f"{HOME}/Library/Application Support/Claude/claude-code-sessions"
CLAUDE_LOGS = f"{HOME}/.claude/projects"
SIMULATORS = f"{HOME}/Library/Developer/CoreSimulator/Devices"
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + f"{HOME}/.local/bin"
CORES = os.cpu_count() or 8
# For a light menu, then a dark one. Each passes 4.5:1 contrast there.
GRAY, RED = "#5c5c5c,#adadad", "#b3261e,#ff8a80"

DEFAULTS = {
    # Repositories to watch. Globs work. Every worktree of each one is found on its own.
    "repos": ["~/projects/*", "~/code/*", "~/src/*", "~/dev/*", "~/Developer/*"],
    "name_width": 26,
    "live_minutes": 15,
    # A worktree this long without a session moves from "Pause for now" to "Stop first".
    "stale_minutes": 60,
    # A test, build, type check or lint this old that uses no CPU counts as hanging.
    "hang_minutes": 20,
    # Patterns for commands that wait their turn, so an idle one is not called hanging.
    "waiting": [],
    "check_open_prs": True,
    # Warn above this many open iOS simulators. 0 never warns.
    "simulator_limit": 0,
    # Docker Compose projects no button may touch, such as a database every worktree shares.
    "protected_stacks": [],
    # Extra patterns for processes no button may touch.
    "protected": [],
    # Name to pattern. Add your own, or set one to null to drop it.
    "kinds": {
        "Metro": r"expo start|\bmetro\b|react-native start",
        "Storybook": r"storybook",
        "Xcode build": r"xcodebuild",
        "tests": r"\bjest|vitest|manage\.py test|pytest|playwright|go test|cargo test",
        "type check": r"\btsc\b|pyright|\bmypy\b",
        "lint": r"oxlint|eslint|\bruff\b",
        "web server": r"\bvite\b|webpack|next dev|wrangler|runserver|rails s",
    },
    # The kinds that also show under Jobs.
    "jobs": ["Xcode build", "tests"],
    # Your own menu items. See the README.
    "commands": [],
    # Sections to leave out: quick, apps, jobs, idle.
    "hide": [],
}

AGENT = re.compile(
    r"claude\.app/Contents/MacOS/claude|^(?:\S*/)?(?:claude|codex|cursor-agent|gemini|opencode|aider|amp)(?:\s|$)"
    r"|^\S*/claude/versions/[\d.]+(?:\s|$)"
    # Started by an interpreter, with or without options before the script.
    r"|^\S*(?:node|bun|[Pp]ython)\S*(?: -\S+)* \S*/(?:claude|codex|cursor-agent|gemini|opencode|aider|amp)(?:\s|$)"
    r"|^\S*(?:node|bun)\S*(?: -\S+)* \S*/(?:@openai/codex|@google/gemini-cli|@anthropic-ai/claude-code)/"
    r"|^\S*[Pp]ython\S*(?: -\S+)* -m aider(?:\s|$)"
)
# Someone is typing in these, or other terminals live inside them.
INTERACTIVE = re.compile(
    r"^(?:\S*/)?(?:vi|vim|nvim|emacs|nano|pico|hx|helix|micro|less|man|top|htop|btop|lazygit|tmux|screen|zellij|ssh|mosh|mosh-client)(?:\s|$)"
)
OFF_LIMITS = re.compile(
    r"mcp-server|[Cc]laude\.app|Claude Helper|ChatGPT\.app|Codex\.app|Cursor|Visual Studio Code|Windsurf|Zed\.app"
    r"|SwiftBar|xbar|deload|shell-snapshots"
)
MACOS = re.compile(r"^(/System/|/usr/libexec/|/usr/sbin/|/sbin/|/Applications/(?!Xcode[^/]*\.app/Contents/Developer/))|OrbStack|com\.docker")
PUSH_IN_FOLDER = re.compile(r"^(?:\S*/)?git(?: -c \S+| --\S+)* -C (/.+?)(?: -[cC] \S+| --?\S+)* push\b")
PUSH_TO = re.compile(r"\bpush\b.*\s\+?[^\s:@]+:(?!/)(?:refs/heads/)?([^\s:]+)")
PUSH_WORDS = re.compile(r"^(?:\S*/)?git(?: -[cC] \S+| --?\S+)* push\b(.*)$")
PUSH = re.compile(r"^(?:\S*/)?git(?: -[cC] \S+| --?\S+)* push\b|^\S*sh \S*pre-push(?:\s|$)")
SHELL = re.compile(r"^-?(?:\S*/)?(?:zsh|bash|sh|fish)(?:\s|$)")
# A shell with nothing to run is a terminal tab.
TERMINAL = re.compile(r"^-?(?:\S*/)?(?:zsh|bash|sh|fish)(?: -\w+)*$|^login ")
DOCKER_ENGINE = re.compile(r"OrbStack Helper.*vmgr|com\.docker\.(?:backend|virtualization)|limactl|colima")


def load_config():
    """The defaults with the user's settings on top. A broken file is reported in the menu."""
    config, problem = dict(DEFAULTS), None
    try:
        with open(f"{CONFIG_DIR}/config.json") as f:
            user = json.load(f)
        unknown = sorted(set(user) - set(DEFAULTS))
        if unknown:
            problem = f"config.json: unknown setting {', '.join(unknown)}"
            config["broken"] = True  # It may be a misspelled protection.
        kinds = {**DEFAULTS["kinds"], **user.pop("kinds", {})}
        config.update({k: v for k, v in user.items() if k in DEFAULTS})
        config["kinds"] = {k: v for k, v in kinds.items() if v}
        if not all(isinstance(c.get("label"), str) and c.get("run") for c in config["commands"]):
            raise ValueError("each command needs a label and a run list")
        for pattern in [*config["kinds"].values(), *config["protected"], *config["waiting"]]:
            re.compile(pattern)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, AttributeError, re.error) as error:
        # Protection comes from this file, so a broken one must not fall back to less of it.
        config, problem = dict(DEFAULTS), f"config.json: {error}"
        config["broken"] = True
    return config, problem


CONFIG, CONFIG_PROBLEM = load_config()
DRY = "--dry-run" in sys.argv


def sh(*args, timeout=15, cwd=None):
    """Run a command. A missing program or a timeout reads as a failed one."""
    # SwiftBar sets no locale. Without UTF-8, lsof escapes accents. Some locales make ps print 1,7.
    env = {**os.environ, "PATH": PATH, "LC_ALL": "en_US.UTF-8"}
    try:
        return subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=cwd, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args, 1, "", str(error))


# --- what is running ---------------------------------------------------------------------


class Proc:
    def __init__(self, line):
        pid, ppid, self.stat, cpu, rss, self.age, self.args = line.split(None, 6)
        self.pid, self.ppid, self.cpu, self.mb = int(pid), int(ppid), float(cpu), int(rss) / 1024
        self.tree = self.folder = None

    @property
    def check(self):
        """Goes with the pid, so an old menu never stops a newer process that got the same one."""
        return str(zlib.crc32(self.args.encode()))

    @property
    def paused(self):
        return self.stat.startswith("T")

    @property
    def kind(self):
        return next((name for name, pattern in CONFIG["kinds"].items() if re.search(pattern, self.args)), None)


def processes():
    lines = sh("ps", "-Ao", "pid=,ppid=,stat=,%cpu=,rss=,etime=,args=").stdout.splitlines()
    return {p.pid: p for p in (Proc(line) for line in lines if len(line.split(None, 6)) == 7)}


def ancestors(proc, procs):
    seen = set()
    while proc and proc.pid not in seen:
        seen.add(proc.pid)
        yield proc
        proc = procs.get(proc.ppid)


def with_children(tops, procs):
    children, found, todo = {}, {}, list(tops)
    for p in procs.values():
        children.setdefault(p.ppid, []).append(p)
    while todo:
        p = todo.pop()
        if p.pid not in found:
            found[p.pid] = p
            todo += children.get(p.pid, [])
    return found


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def real(path):
    """The path as the disk spells it, which is how lsof reports it. macOS ignores letter case."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            return os.fsdecode(fcntl.fcntl(fd, 50, bytes(1024)).rstrip(b"\0"))  # 50 is F_GETPATH.
        finally:
            os.close(fd)
    except OSError:
        return os.path.realpath(path)


def owner(path, trees):
    """The innermost worktree that holds this path."""
    return max((t for t in trees if path == t or path.startswith(t + "/")), key=len, default=None)


def is_push(args):
    """ps drops the quotes, so a folder with a space counts only when it exists."""
    match = PUSH_IN_FOLDER.match(args)
    return bool(PUSH.search(args) or (match and os.path.isdir(match.group(1))))


def worktrees():
    """Path to {branch, main}. Reads Git's own files, because one `git` call per repo adds up."""
    found = {}

    def branch(folder, tree):
        head = read(f"{folder}/HEAD")
        if head == "ref: refs/heads/.invalid":  # The reftable format keeps the real one elsewhere.
            return sh("git", "-C", tree, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
        return head[16:] if head.startswith("ref: refs/heads/") else ""

    for pattern in CONFIG["repos"]:
        for repo in sorted(glob.glob(os.path.expanduser(pattern))):
            repo = real(repo)
            if not os.path.isdir(f"{repo}/.git"):
                continue
            found[repo] = {"branch": branch(f"{repo}/.git", repo), "main": repo}
            for folder in glob.glob(f"{glob.escape(repo)}/.git/worktrees/*"):
                gitfile = read(f"{folder}/gitdir")
                tree = real(os.path.dirname(os.path.join(folder, gitfile))) if gitfile else ""
                if tree and os.path.isdir(tree):
                    found[tree] = {"branch": branch(folder, tree), "main": repo}
    return found


def assign(procs, trees):
    """Give each process the worktree it runs in. A path in the arguments counts only for one
    that runs from /, since a command can name a worktree it has nothing to do with."""
    folder, pid = {}, None
    for line in sh("lsof", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fpn").stdout.splitlines():
        if line[0] == "p":
            pid = int(line[1:])
        elif line[0] == "n":
            folder[pid] = line[1:]
    for p in procs.values():
        where = p.folder = folder.get(p.pid)
        if where == "/":
            paths = re.findall(re.escape(HOME) + r"/[^\s:'\"]+", p.args)
            p.tree = next((t for t in (owner(path, trees) for path in paths) if t), None)
        elif where:
            p.tree = owner(where, trees)


# --- what a button may touch -------------------------------------------------------------


def belongs_to_agent(p, procs):
    """True for an agent, and for what it starts itself, such as an MCP server. What an agent
    runs through a shell is work, so that stays fair game. The shell itself does not."""
    if AGENT.search(p.args):
        return True
    chain = list(ancestors(p, procs))
    for child, parent in zip(chain, chain[1:]):
        if AGENT.search(parent.args):
            return child is p or not SHELL.match(child.args)
    return False


def off_limits(p, procs):
    return bool(
        p.pid in (1, os.getpid()) or OFF_LIMITS.search(p.args) or MACOS.search(p.args) or TERMINAL.match(p.args)
        or INTERACTIVE.match(p.args)
        or any(re.search(pattern, p.args) for pattern in CONFIG["protected"]) or belongs_to_agent(p, procs)
    )


def push_pids(procs):
    """Every process of a command that is pushing: the script around it and the pipe after it too."""
    tops = []
    for push in [p for p in procs.values() if is_push(p.args)]:
        top = push
        for a in ancestors(push, procs):
            is_app = OFF_LIMITS.search(a.args) and "shell-snapshots" not in a.args
            if a.pid == 1 or TERMINAL.match(a.args) or AGENT.search(a.args) or MACOS.search(a.args) or is_app:
                break
            top = a
        tops.append(top)
    return set(with_children(tops, procs))


def pushing_trees(procs):
    return {p.tree for p in procs.values() if p.tree and is_push(p.args)}


def controllable(tree, procs):
    """The processes that pause and stop act on."""
    pushing = push_pids(procs)
    return [
        p for p in procs.values()
        if p.tree == tree and p.pid not in pushing and not re.match(r"^\S*docker", p.args) and not off_limits(p, procs)
    ]


def stacks(procs, trees, protected=False):
    """Compose projects by name, or None when Docker gives no answer. `protected` adds the ones no
    button may touch. A docker call can start a stopped engine, so look first."""
    if not any(DOCKER_ENGINE.search(p.args) for p in procs.values()):
        return {}
    keys = ("project", "project.working_dir", "oneoff")
    form = "\t".join('{{.Label "com.docker.compose.%s"}}' % key for key in keys) + "\t{{.State}}"
    answer, found = sh("docker", "ps", "--format", form), {}
    if answer.returncode:
        return None
    for line in answer.stdout.splitlines():
        project, folder, oneoff, state = (line.split("\t") + [""] * 4)[:4]
        if not project or (project in CONFIG["protected_stacks"] and not protected):
            continue
        stack = found.setdefault(project, {"dirs": set(), "oneoff": False, "paused": False})
        # A folder that is gone belongs to no one, even when it was inside the main checkout.
        stack["dirs"].add(owner(real(folder), trees) if os.path.isdir(folder) else None)
        stack["oneoff"] |= oneoff == "True"
        stack["paused"] |= state == "paused"
    return found


def stacks_of(tree, found):
    """A stack with folders from two worktrees belongs to the one that named it."""
    name = re.sub(r"[^a-z0-9_-]", "", os.path.basename(tree).lower())
    return {k: v for k, v in (found or {}).items() if v["dirs"] == {tree} or (k == name and tree in v["dirs"])}


def simulators(procs):
    found = []
    for p in list(procs.values()):
        match = re.match(r"^launchd_sim .*/Devices/([0-9A-F-]{36})/", p.args)
        if match:
            try:
                with open(f"{SIMULATORS}/{match.group(1)}/device.plist", "rb") as f:
                    name = plistlib.load(f)["name"]
            except (OSError, KeyError, ValueError):
                name = match.group(1)[:8]
            cpu = sum(q.cpu for q in with_children([p], procs).values())
            found.append({"udid": match.group(1), "name": name, "cpu": cpu})
    return found


def claude_sessions():
    """Newest open Claude Desktop session per folder. The files are large, so each is read once per change."""
    try:
        with open(CACHE) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    fresh, newest = {}, {}
    for path in glob.glob(f"{glob.escape(CLAUDE_SESSIONS)}/**/local_*.json", recursive=True):
        try:
            changed = os.stat(path).st_mtime
            if time.time() - changed > 14 * 86400:
                continue
            row = cache.get(path)
            if not row or row["changed"] != changed:
                with open(path) as f:
                    data = json.load(f)
                row = {
                    "changed": changed, "title": data.get("title") or "",
                    "tree": real(data.get("worktreePath") or data.get("cwd") or "/"),
                    "at": (data.get("lastActivityAt") or 0) / 1000, "archived": bool(data.get("isArchived")),
                }
        except (OSError, ValueError, KeyError, TypeError):
            continue
        fresh[path] = row
        if not row["archived"] and row["at"] >= newest.get(row["tree"], {"at": 0})["at"]:
            newest[row["tree"]] = row
    if fresh != cache:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        temp = f"{CACHE}.{os.getpid()}"
        with open(temp, "w") as f:
            json.dump(fresh, f)
        os.replace(temp, CACHE)
    return newest


def add_claude_logs(sessions, trees):
    """Claude Code writes to a log as it works, in the terminal too. The desktop app's own time can
    be hours behind it."""
    for tree in trees:
        try:
            with os.scandir(f"{CLAUDE_LOGS}/{re.sub('[^A-Za-z0-9]', '-', tree)}") as files:
                wrote = max((f.stat().st_mtime for f in files if f.name.endswith(".jsonl")), default=0)
        except OSError:
            continue
        session = sessions.get(tree) or {"title": "", "at": 0}
        sessions[tree] = {**session, "at": max(session["at"], wrote)}


# --- add-ons -----------------------------------------------------------------------------


class App:
    """What an add-on gets. `procs` is pid to Proc, `trees` is path to {branch, main}."""

    def __init__(self, procs, trees):
        self.procs, self.trees, self.config = procs, trees, CONFIG
        self.sh, self.notify, self.confirm = sh, notify, confirm

    def row(self, text, run=None, call=None, children=(), **params):
        """A menu item. `run` is a command to run on click. `call` is (function, *arguments) in the
        same add-on. `children` are rows of its side menu. The rest are SwiftBar parameters."""
        return {"text": text, "run": run, "call": call, "children": children, "params": params}

    def controllable(self, tree):
        return controllable(tree, self.procs)


def addons():
    """Name to module. One that fails to load becomes its error text."""
    found = {}
    for path in sorted(glob.glob(f"{glob.escape(CONFIG_DIR)}/addons/*.py")):
        name = os.path.basename(path)[:-3]
        try:
            spec = importlib.util.spec_from_file_location(f"deload_{name}", path)
            found[name] = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(found[name])
        except Exception as error:
            found[name] = f"{type(error).__name__}: {error}"
    return found


def ask_addons(loaded, hook, *args):
    """Yield (add-on, answer) for each one with this hook. A failing one never breaks the menu."""
    for name, module in loaded.items():
        if isinstance(module, str) or not hasattr(module, hook):
            continue
        try:
            answer = getattr(module, hook)(*args)
            yield name, answer if isinstance(answer, dict) else list(answer or [])
        except Exception as error:
            loaded[name] = f"{type(error).__name__}: {error}"


def addon_rows(loaded, hook, depth, *args):
    for name, rows in ask_addons(loaded, hook, *args):
        try:
            if hook == "menu":
                print("---")
            print_rows(name, rows, depth)
        except Exception as error:
            loaded[name] = f"{type(error).__name__}: {error}"


def print_rows(name, rows, depth):
    for row in rows:
        if isinstance(row, str):
            row = {"text": row}
        params = dict(row.get("params") or {})
        if row.get("run"):
            words = [str(w) for w in row["run"]]
            params = {"bash": shutil.which(words[0], path=PATH) or words[0], "terminal": "false", **params}
            params.update({f"param{i}": w for i, w in enumerate(words[1:], 1)})
        action = ("call", name, *map(str, row["call"])) if row.get("call") else None
        item(row["text"], depth, action, **params)
        print_rows(name, row.get("children") or (), depth + 1)


# --- the menu ----------------------------------------------------------------------------


def clean(text, limit=60):
    text = re.sub(r"[|\r\n]+", " ", str(text)).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def item(text, depth=0, action=None, in_terminal=False, **params):
    if action:
        params.update({"bash": os.path.realpath(__file__), "terminal": str(in_terminal).lower(), "refresh": "true"})
        params.update({f"param{i}": a for i, a in enumerate(action, 1)})
    elif "color" not in params and "bash" not in params and "href" not in params:
        params.setdefault("refresh", "true")  # macOS grays out a row that does nothing.
    tail = " ".join('%s="%s"' % (k, str(v).replace('"', "'")) for k, v in params.items())
    print("--" * depth + clean(text, 100) + (f" | {tail}" if tail else ""))


def header(text):
    item(text, size="12", color=GRAY)


def ago(seconds):
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{int(seconds // size)}{unit} ago"
    return "now"


def short_age(etime):
    """ps prints [[days-]hours:]minutes:seconds."""
    days, _, clock = etime.rpartition("-")
    parts = [int(x) for x in clock.split(":")]
    hours = int(days or 0) * 24 + (parts[0] if len(parts) == 3 else 0)
    return f"{hours}h" if hours else f"{parts[-2]}m"


def minutes(etime):
    days, _, clock = etime.rpartition("-")
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part)
    return int(days or 0) * 1440 + total / 60


def span(mins):
    return f"{int(mins // 1440)}d" if mins >= 1440 else f"{int(mins // 60)}h" if mins >= 60 else f"{int(mins)}m"


def app_name(args):
    if "OrbStack" in args or "com.docker" in args:
        return "Docker"
    match = re.search(r"/([^/]+)\.app/", args)
    return match.group(1) if match else os.path.basename(args.split()[0]).lstrip("-")


def why(used, load, pressure, level):
    """The word beside the dot when the CPU number does not explain its color."""
    if (used >= 90) if level == 2 else (level == 0 or used >= 65):
        return ""
    return " memory" if pressure >= (4 if level == 2 else 2) else " load"


def health(procs):
    """CPU share, load, memory pressure (1 fine, 2 tight, 4 full), and 0 to 2 for the dot."""
    used, load = min(100, sum(p.cpu for p in procs.values()) / CORES), os.getloadavg()[0]
    pressure = int(sh("sysctl", "-n", "kern.memorystatus_vm_pressure_level").stdout.strip() or 1)
    if pressure >= 4 or used >= 90 or load >= CORES * 8:
        return used, load, pressure, 2
    return used, load, pressure, 1 if pressure >= 2 or used >= 65 or load >= CORES * 2 else 0


def command_items(where, tree, depth):
    for index, command in enumerate(CONFIG["commands"]):
        if command.get("on", "worktree") == where:
            # Always through this script, so a branch name never reaches a shell.
            item(command["label"], depth, ("command", str(index), tree), command.get("terminal", False))


def gather():
    procs, trees = snapshot()
    loaded = addons()
    app = App(procs, trees)
    sessions = claude_sessions()
    add_claude_logs(sessions, trees)
    for name, answer in ask_addons(loaded, "sessions", app):
        try:
            sessions.update({real(k): {"title": str(v.get("title") or ""), "at": float(v["at"])} for k, v in dict(answer).items()})
        except Exception as error:
            loaded[name] = f"sessions: {type(error).__name__}: {error}"
    found, sims, pushing = stacks(procs, trees), simulators(procs), pushing_trees(procs)
    now, rows = time.time(), []
    for tree, info in trees.items():
        mine, session, name = controllable(tree, procs), sessions.get(tree), os.path.basename(tree)
        is_main = tree == info["main"]
        row = {
            "tree": tree, "branch": info["branch"], "is_main": is_main, "mine": mine, "session": session,
            "name": session["title"] if session and session.get("title") and not is_main else name,
            "live": bool(session and now - session["at"] < CONFIG["live_minutes"] * 60),
            "stacks": stacks_of(tree, found), "sims": [s for s in sims if name in s["name"]],
            "github": "github" in read(f"{info['main']}/.git/config"), "pushing": tree in pushing, "mb": sum(p.mb for p in mine),
        }
        row["cpu"] = sum(p.cpu for p in mine) + sum(s["cpu"] for s in row["sims"])
        row["paused"] = any(p.paused for p in mine) or any(s["paused"] for s in row["stacks"].values())
        row["busy"] = bool(mine or row["live"] or row["stacks"] or row["sims"] or row["pushing"])
        rows.append(row)
    return app, loaded, rows, sims


def top_of_kind(p, procs):
    """False for a test worker and the like, whose parent is the same kind of job."""
    parent = procs.get(p.ppid)
    return not parent or parent.kind != p.kind or bool(SHELL.match(parent.args))


def hanging(procs):
    """(process, minutes) for each job that is old and does nothing."""
    pushing, found = push_pids(procs), []
    kinds = {*CONFIG["jobs"], "tests", "type check", "lint"}
    for p in procs.values():
        if p.kind not in kinds or p.pid in pushing or SHELL.match(p.args) or minutes(p.age) < CONFIG["hang_minutes"]:
            continue
        if off_limits(p, procs) or not top_of_kind(p, procs):
            continue
        family = with_children([p], procs).values()
        parents = {q.ppid for q in family}
        if (
            sum(q.cpu for q in family) < 1 and not any(q.paused for q in family)
            # A job in a container uses its CPU there. A watcher is idle by design.
            and not any(re.search(r"\bdocker\b|--watch|\s-w\b", q.args) for q in family)
            and not any(q.pid not in parents and any(re.search(w, q.args) for w in CONFIG["waiting"]) for q in family)
        ):
            found.append((p, minutes(p.age)))
    return found


def quick_picks(app, rows):
    """What to stop, pause or resume, most useful first. Work in progress never shows up here."""
    now, picks, names = time.time(), [], {r["tree"]: r["name"] for r in rows}

    def add(verb, key, name, why, act, cpu=0.0, mb=0.0, first=False):
        picks.append({"verb": verb, "key": key, "name": name, "why": why, "act": act, "rank": (not first, -round(cpu / CORES), -mb)})

    for p, mins in hanging(app.procs):
        name = f"{p.kind[0].upper() + p.kind[1:]}, {names.get(p.tree, 'no worktree')}"
        add("stop", f"{p.pid}:{p.check}", name, f"hanging {span(mins)}", (cancel, str(p.pid), p.check), first=True)
    for row in rows:
        tree, mine = row["tree"], row["mine"]
        if row["paused"]:
            add("resume", tree, row["name"], "paused", (signal_tree, tree, "resume"))
            continue
        if row["live"] or row["pushing"] or any(s["oneoff"] for s in row["stacks"].values()):
            continue
        session, pids = row["session"], {p.pid for p in mine}
        # Work that began a moment ago is in use, whoever began it. Its helpers can restart, so skip those.
        youngest = min((minutes(p.age) for p in mine if p.ppid not in pids), default=float("inf"))
        if youngest < CONFIG["live_minutes"]:
            continue
        agents = [p for p in app.procs.values() if p.tree == tree and AGENT.search(p.args)]
        if any("claude" not in p.args.lower() for p in agents):
            continue  # Codex and the rest leave no time here, so they may be mid-task.
        if session and session["at"]:
            quiet = min((now - session["at"]) / 60, youngest)
            verb, why = "stop" if quiet >= CONFIG["stale_minutes"] else "pause", f"quiet {span(quiet)}"
        elif mine and not agents:
            # Nothing says when someone last used it, so never suggest more than a pause.
            verb, why = "pause", f"up {span(youngest)}"
            if youngest < CONFIG["stale_minutes"]:
                continue
        else:
            continue
        if mine or row["stacks"]:
            cpu = sum(p.cpu for p in mine)
            size = f" · {row['mb'] / 1024:.1f} GB" if row["mb"] >= 512 else ""
            add(verb, tree, row["name"], f"{why} · {cpu / CORES:.0f}%{size}", (signal_tree, tree, verb), cpu, row["mb"])
        if verb == "stop":
            for sim in row["sims"]:
                add("stop", sim["udid"], f"Simulator, {row['name']}", why, (close_sim, sim["udid"]), sim["cpu"])
    return sorted(picks, key=lambda pick: pick["rank"])


def quick_section(app, rows, width):
    picks = quick_picks(app, rows)
    print("---")
    if not picks:
        return item("Nothing to stop or pause", color=GRAY)
    for verb, title, mark, every in (
        ("stop", "Stop first", "✕", "Stop all"), ("pause", "Pause for now", "⏸", "Pause all"), ("resume", "Paused", "▶", "Resume all"),
    ):
        mine = [pick for pick in picks if pick["verb"] == verb]
        if mine:
            header(f"{title} ({len(mine)}), click to {verb}")
        for pick in mine[:5]:
            item(f"{mark} {clean(pick['name'], width)} · {pick['why']}", 0, ("quick", verb, pick["key"]))
        if len(mine) > 1:
            item(f"{every} {len(mine)}", 0, ("quick", verb, "all"))


def quick(verb, key):
    """Ranks again first, so a row from an old menu never touches work that has started since."""
    def current():
        app, _, rows, _ = gather()
        return {pick["key"]: pick for pick in quick_picks(app, rows) if pick["verb"] == verb}

    picks = current()
    keys = [k for k in picks if key in ("all", k)]
    if not keys:
        return notify("Left it alone. It is in use again, or already gone.")
    for number, k in enumerate(keys):
        # Each stop takes seconds, and work can start in the next worktree meanwhile.
        pick = (current() if number else picks).get(k)
        if pick:
            action, *args = pick["act"]
            action(*args)


def menu():
    app, loaded, rows, sims = gather()
    procs, width, hide, now = app.procs, CONFIG["name_width"], CONFIG["hide"], time.time()
    busy = sorted((r for r in rows if r["busy"]), key=lambda r: -r["cpu"])
    idle = sorted((r for r in rows if not r["busy"] and not r["is_main"]), key=lambda r: r["session"]["at"] if r["session"] else 0)
    names = {r["tree"]: r["name"] for r in rows}
    used, load, pressure, level = health(procs)

    print(f"{('🟢', '🟡', '🔴')[level]} {used:.0f}%{why(used, load, pressure, level)}\n---")
    if CONFIG_PROBLEM:
        item(f"⚠️ {clean(CONFIG_PROBLEM, 50)}", color=RED)
    item(f"CPU {used:.0f}% · load {load:.0f}")
    if pressure > 1:
        item("Memory is tight" if pressure == 2 else "Memory is full", color=RED)
    if "quick" not in hide:
        quick_section(app, rows, width)
        print("---")
    if "apps" not in hide:
        apps_section(procs)
    if "jobs" not in hide:
        jobs_section(procs, names, rows, sims, width)
    addon_rows(loaded, "menu", 0, app)

    print("---")
    header(f"In use ({len(busy)})")
    if not app.trees:
        item("No Git repos found. Run deload.20s.py init, then set repos in config.json.")
    for row in busy:
        mark = "⏸" if row["paused"] else "●" if row["live"] else "○"
        item(f"{mark} {clean(row['name'], width)} · {row['cpu'] / CORES:.0f}%")
        details(row, 1, app, loaded, width)
    if idle and "idle" not in hide:
        print("---")
        item(f"Idle ({len(idle)})")
        for row in idle:
            when = ago(now - row["session"]["at"]) if row["session"] else "no recent session"
            item(f"{clean(row['name'], 44)} · {when}", 1)
            details(row, 2, app, loaded, 44)
    print("---")
    command_items("menu", "", 0)
    for name, module in loaded.items():
        if isinstance(module, str):
            item(f"⚠️ {name}.py: {clean(module, 50)}", color=RED)
    item("Refresh")


def apps_section(procs):
    apps = {}
    for p in procs.values():
        apps[app_name(p.args)] = apps.get(app_name(p.args), 0) + p.cpu
    item("Top apps")
    for name, cpu in sorted(apps.items(), key=lambda kv: -kv[1])[:8]:
        item(f"{cpu / CORES:.0f}%  {name}", 1)
        mine = [p for p in procs.values() if p.cpu >= 1 and (p.tree or p.kind) and app_name(p.args) == name and not off_limits(p, procs)]
        for p in sorted(mine, key=lambda p: -p.cpu)[:6]:
            process_item(p, 2, f" · {clean(os.path.basename(p.tree) if p.tree else 'no worktree', 30)}")


def jobs_section(procs, names, rows, sims, width):
    jobs = []
    for p in procs.values():
        if re.match(r"^\S*git\b", p.args) and is_push(p.args):
            jobs.append(("Push", p))
        elif p.kind in CONFIG["jobs"] and not SHELL.match(p.args) and not off_limits(p, procs):
            if top_of_kind(p, procs):
                jobs.append((p.kind[0].upper() + p.kind[1:], p))
    if jobs or sims:
        print("---")
        header(f"Jobs ({len(jobs)})")
    for name, p in jobs:
        item(f"{name} · {clean(names.get(p.tree, 'no worktree'), width)} · {short_age(p.age)}")
        row = next((r for r in rows if r["tree"] == p.tree), None)
        if name == "Push" and row:
            # `git push origin HEAD:other` goes to a branch with another name.
            to = PUSH_TO.search(p.args)
            pr_item(row, 1, to.group(1) if to else row["branch"])
            if PUSH_WORDS.match(p.args) and "--no-verify" not in p.args:
                item("Push --no-verify…", 1, ("push-unchecked", str(p.pid), p.check))
        item("Cancel this push…" if name == "Push" else "Cancel this job", 1, ("cancel", str(p.pid), p.check))
    if CONFIG["simulator_limit"] and len(sims) > CONFIG["simulator_limit"]:
        item(f"⚠️ {len(sims)} simulators open, limit {CONFIG['simulator_limit']}", color=RED)
    for sim in sims:
        owner = next((r["name"] for r in rows if sim in r["sims"]), sim["name"])
        item(f"Simulator · {clean(owner, width)}")
        item("Close this simulator", 1, ("close-sim", sim["udid"]))


def pr_item(row, depth, branch):
    if branch and row["github"]:
        item("Open pull request", depth, ("pr", row["tree"], branch))


def process_item(p, depth, where=""):
    words = [os.path.basename(w) for w in p.args.split()[:3] if not w.startswith("-")] or ["?"]
    label = f"{p.kind} ({words[0]})" if p.kind else " ".join(words)
    item(f"{clean(label, 40)} · {p.cpu / CORES:.0f}% · {short_age(p.age)}{where}", depth)
    item("Stop this process", depth + 1, ("cancel", str(p.pid), p.check))


def details(row, depth, app, loaded, width):
    tree, mine = row["tree"], row["mine"]
    running = (["push"] if row["pushing"] else []) + sorted({p.kind for p in mine if p.kind})
    running += (["simulator"] if row["sims"] else []) + (["Docker"] if row["stacks"] else [])
    if len(row["name"]) > width:
        item(clean(row["name"], 70), depth)
    if running:
        item("Running: " + ", ".join(running), depth)
    if row["busy"]:
        item("Status: " + ("paused" if row["paused"] else "session active" if row["live"] else "running, no recent session"), depth)
    item(f"Folder: {os.path.basename(tree)}", depth)
    item(f"Branch: {clean(row['branch'] or 'none (detached)', 70)}", depth)
    if mine:
        item(f"{len(mine)} processes · {row['mb'] / 1024:.1f} GB memory", depth)
        for p in sorted(mine, key=lambda p: (-p.cpu, -p.mb))[:12]:
            process_item(p, depth + 1)
    addon_rows(loaded, "worktree", depth, app, tree)
    item("Open in Finder", depth, bash="/usr/bin/open", param1=tree, terminal="false")
    pr_item(row, depth, row["branch"])
    command_items("worktree", tree, depth)
    if mine or row["stacks"]:
        item("Resume", depth, ("resume", tree)) if row["paused"] else item("Pause", depth, ("pause", tree))
        item("Stop servers and tests", depth, ("stop", tree))
    if not row["is_main"]:
        item("Remove worktree…", depth, ("remove", tree))


# --- actions -----------------------------------------------------------------------------


def quoted(text):
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def notify(text):
    print(text)
    if not DRY:
        sh("osascript", "-e", f'display notification {quoted(text)} with title "Deload"')


def tell(text):
    """For a click that should have opened something. macOS can hide a notification, so this is a dialog."""
    print(text)
    if not DRY:
        sh("osascript", "-e", f'display dialog {quoted(text)} with title "Deload" buttons {{"OK"}} default button "OK"', timeout=600)


def confirm(text, button):
    buttons = f'buttons {{"Keep it", {quoted(button)}}} default button "Keep it" cancel button "Keep it"'
    script = f'display dialog {quoted(text)} with title "Deload" {buttons} with icon caution'
    return sh("osascript", "-e", script, timeout=600).returncode == 0


def snapshot():
    procs, trees = processes(), worktrees()
    assign(procs, trees)
    return procs, trees


def send(mine, sig):
    count = 0
    for p in mine:
        if DRY:
            print(f"would send {sig.name} to {p.pid} {p.args[:90]}")
        else:
            try:
                os.kill(p.pid, sig)
            except OSError:
                continue
        count += 1
    return count


def end(mine):
    count = send(mine, signal.SIGTERM)
    send(mine, signal.SIGCONT)  # A paused process only sees the stop once it resumes.
    if count and not DRY:
        time.sleep(5)
        left = processes()
        send([left[p.pid] for p in mine if p.pid in left and left[p.pid].args == p.args], signal.SIGKILL)
    return count


def push_unchecked(pid, check):
    """Cancel a push, then send the same one without its pre-push hook."""
    return cancel(pid, check, unchecked=True)


def cancel(pid, check, unchecked=False):
    """End one process and what it started."""
    procs, trees = snapshot()
    p = procs.get(int(pid))
    if not p or p.check != check:
        return notify("That job already finished.")
    if off_limits(p, procs):
        return notify("Kept it. It belongs to a coding agent or to macOS.")
    where = os.path.basename(p.tree) if p.tree else "no worktree"
    pushing = p.pid in push_pids(procs)
    text, button = f"Cancel the push from {where}?\n\nNothing reaches the server. Your commits stay on this Mac.", "Cancel push"
    if unchecked:
        words = PUSH_WORDS.match(p.args)
        if not words or not p.tree:
            return notify("Deload can't repeat that push. Nothing changed.")
        again = ["git", "-C", p.tree, "push", "--no-verify", *words.group(1).split()]
        text = (
            f"Push {where} with --no-verify?\n\nThis cancels the push and runs it again, so the tests and lint "
            f"in its pre-push hook are skipped:\n\ngit push {' '.join(again[4:])}"
        )
        button = "Push --no-verify"
    if pushing and not DRY and not confirm(text, button):
        return None
    if pushing and not DRY:
        # Looked up again: the dialog can sit open while the push ends and its pids go to others.
        procs, trees = snapshot()
        p = procs.get(int(pid))
        if not p or p.check != check:
            return notify("That job already finished.")
    # The ssh under a push is the push's own connection.
    count = end([
        q for q in with_children([p], procs).values()
        if not off_limits(q, procs) or (pushing and re.match(r"^(?:\S*/)?ssh\s", q.args))
    ])
    if pushing and p.tree and not DRY:
        # A hook's tests can run in a one-off container that outlives the push.
        for project in stacks_of(p.tree, stacks(procs, trees)):
            label = "label=com.docker.compose."
            left = sh("docker", "ps", "-q", "--filter", f"{label}project={project}", "--filter", f"{label}oneoff=True").stdout.split()
            if left:
                sh("docker", "stop", *left, timeout=60)
    if not unchecked:
        return notify(f"Canceled in {where}: {count} processes.")
    if DRY:
        return print("would run " + " ".join(again))
    result = sh(*again, timeout=600)
    # Git prints a line of advice after the reason, so look for the reason.
    lines = [line for line in result.stderr.splitlines() if re.search(r"rejected|fatal|error", line)] or [result.stderr.strip()]
    if result.returncode:
        return tell(f"The push from {where} failed: {lines[0].strip()[:200]}")
    notify(f"Pushed {where} with --no-verify.")


def signal_tree(tree, verb):
    procs, trees = snapshot()
    if tree not in trees:
        return notify("That worktree is gone.")
    mine, name = controllable(tree, procs), os.path.basename(tree)
    if verb == "stop":
        count = end(mine)
    else:
        count = send(mine, signal.SIGSTOP if verb == "pause" else signal.SIGCONT)
    found, failed = stacks(procs, trees), []
    for project, stack in stacks_of(tree, found).items():
        # A one-off container is a test run or a push in progress.
        if stack["oneoff"] or (verb == "resume" and not stack["paused"]):
            continue
        command = ["docker", "compose", "-p", project, {"pause": "pause", "resume": "unpause", "stop": "stop"}[verb]]
        if DRY:
            print("would run " + " ".join(command))
        elif sh(*command, timeout=90).returncode:
            failed.append(project)
    done = {"pause": "Paused", "resume": "Resumed", "stop": "Stopped"}[verb]
    kept = " The push in progress was left alone." if tree in pushing_trees(procs) else ""
    if found is None:
        kept += " Docker did not answer, so its containers did not change."
    elif failed:
        kept += f" Docker could not {verb} {', '.join(failed)}."
    notify(f"{done} {name}: {count} processes.{kept}")


def view_pr(tree, branch):
    """Open the branch's pull request in the browser, or GitHub's page to start one. Creates nothing itself."""
    def gh(*args):
        return sh("gh", *args, timeout=60, cwd=tree)

    if tree not in worktrees():
        return tell("That worktree is gone.")
    found = gh("pr", "view", branch, "--json", "url", "--jq", ".url")
    url = found.stdout.strip()
    if found.returncode:
        if "no pull requests found" not in found.stderr:
            return tell("The gh tool could not look up the pull request. Check that it is installed and signed in.")
        repo = gh("repo", "view", "--json", "url,defaultBranchRef", "--jq", ".url, .defaultBranchRef.name").stdout.split()
        if len(repo) != 2:
            return tell("GitHub did not answer. Try again.")
        if branch == repo[1]:
            return tell(f"{branch} is the default branch, so it has no pull request.")
        name = quote(branch)
        if gh("api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{name}").returncode:
            return tell(f"{branch} is not on GitHub yet. If a push is running, wait for it to end, then try again.")
        url = f"{repo[0]}/compare/{name}?expand=1"
    if DRY:
        return print(f"would open {url}")
    sh("open", url)


def open_pr(tree, branch):
    """Why pull requests keep this worktree, or None."""
    if not CONFIG["check_open_prs"]:
        return None
    remotes = sh("git", "-C", tree, "remote", "-v")
    if remotes.returncode:
        return "Git could not read its remotes."
    if "github" not in remotes.stdout:
        return None
    prs = sh("gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number", "--jq", ".[].number", timeout=60, cwd=tree)
    if prs.returncode:
        return "The gh tool could not check for open pull requests. To skip that, set check_open_prs to false."
    return f"PR {prs.stdout.split()[0]} is still open." if prs.stdout.strip() else None


def refuse_removal(tree, trees, procs):
    """Why this worktree must stay, or None. Anything it cannot check counts as a reason."""
    branch = trees[tree]["branch"]
    if tree == trees[tree]["main"]:
        return "It is the main checkout."
    if any(t.startswith(tree + "/") for t in trees):
        return "Another worktree is inside it. Remove that one first."
    me = procs.get(os.getpid())
    if not me or not me.folder:
        return "macOS did not say what is running in it. Try again."
    if any(p.tree == tree and AGENT.search(p.args) for p in procs.values()):
        return "A coding agent is open in it. Close that session first."
    if tree in pushing_trees(procs):
        return "A push is in progress."
    kept = [*CONFIG["protected"], INTERACTIVE.pattern]
    if any(p.tree == tree and any(re.search(pattern, p.args) for pattern in kept) for p in procs.values()):
        return "An editor, a terminal program or a protected process is open in it."
    found = stacks(procs, trees, protected=True)
    if found is None:
        return "Docker did not say what is running in it. Try again."
    if controllable(tree, procs) or any(tree in stack["dirs"] for stack in found.values()):
        return "It still has something running. Stop it first."
    status = sh("git", "-C", tree, "status", "--porcelain", "--untracked-files=normal", timeout=60)
    if status.returncode:
        return "Git could not read it."
    if status.stdout.strip():
        return f"It has {len(status.stdout.strip().splitlines())} uncommitted files."
    if branch:
        return open_pr(tree, branch)
    # With no branch, removing the folder can lose the commits.
    kept = sh("git", "-C", tree, "branch", "-a", "--contains", "HEAD", "--format=%(refname)").stdout.splitlines()
    return None if any(r.startswith("refs/") for r in kept) else "Its commits are on no branch, so they would be lost."


def remove(tree):
    procs, trees = snapshot()
    if tree not in trees:
        return notify("That worktree is gone.")
    name, branch = os.path.basename(tree), trees[tree]["branch"]
    reason = refuse_removal(tree, trees, procs)
    if reason:
        return notify(f"Kept {name}. {reason}")
    if DRY:
        return print(f"would ask, then remove {tree}")
    if not confirm(
        f"Remove {name}?\n\nThis deletes the folder and everything Git ignores in it, such as .env and node_modules. "
        f"It cannot be undone.\n\nThe branch and its commits stay: {branch or 'already on another branch'}.", "Remove"
    ):
        return None
    # Asked again: the dialog can sit open while a session starts.
    procs, trees = snapshot()
    reason = refuse_removal(tree, trees, procs) if tree in trees else "It is already gone."
    if reason:
        return notify(f"Kept {name}. {reason}")
    # No --force, so Git refuses too when something changed.
    result = sh("git", "-C", trees[tree]["main"], "-c", "status.showUntrackedFiles=normal", "worktree", "remove", tree, timeout=600)
    notify(f"Could not remove {name}: {result.stderr.strip()[:120]}" if result.returncode else f"Removed {name}. Its branch stays.")


def close_sim(udid):
    if DRY:
        return print(f"would shut down {udid}")
    result = sh("xcrun", "simctl", "shutdown", udid, timeout=60)
    notify("Could not close the simulator." if result.returncode else "Simulator closed.")


def fill(command, tree):
    values = {"{path}": tree, "{name}": os.path.basename(tree), "{branch}": worktrees().get(tree, {}).get("branch", "")}
    words = []
    for word in command["run"]:
        for key, value in values.items():
            word = word.replace(key, value)
        words.append(os.path.expanduser(word))
    return words


def run_command(index, tree=""):
    command = CONFIG["commands"][int(index)]
    if command.get("confirm") and not confirm(command["confirm"], command["label"]):
        return
    words = fill(command, tree)
    if DRY:
        return print("would run " + " ".join(words))
    if command.get("terminal"):
        return subprocess.call(words, cwd=tree or HOME, env={**os.environ, "PATH": PATH})
    result = sh(*words, timeout=600, cwd=tree or HOME)
    if result.returncode:
        notify(f"{command['label']} failed: {(result.stderr or result.stdout).strip()[:120]}")


def call_addon(name, function, *args):
    module = addons().get(name)
    if module is None or isinstance(module, str):
        return notify(f"Could not load {name}.py.")
    procs, trees = snapshot()
    getattr(module, function)(App(procs, trees), *args)


def init():
    path = f"{CONFIG_DIR}/config.json"
    if os.path.exists(path):
        return print(f"Already there: {path}")
    os.makedirs(f"{CONFIG_DIR}/addons", exist_ok=True)
    starter = {"repos": DEFAULTS["repos"], "protected_stacks": [], "kinds": {}, "commands": []}
    with open(path, "w") as f:
        json.dump(starter, f, indent=2)
    print(f"Wrote {path}")


ACTIONS = {
    "pause": (signal_tree, 1), "resume": (signal_tree, 1), "stop": (signal_tree, 1), "remove": (remove, 1),
    "cancel": (cancel, 2), "pr": (view_pr, 2), "push-unchecked": (push_unchecked, 2), "close-sim": (close_sim, 1), "quick": (quick, 2), "init": (init, 0),
}


def main(words):
    if not words:
        return menu()
    verb, args = words[0], words[1:]
    if CONFIG.get("broken") and verb != "init":
        return notify("Fix config.json first. Until then, Deload can't tell what to protect.")
    if verb == "command" and args:
        return run_command(*args)
    if verb == "call" and len(args) >= 2:
        return call_addon(*args)
    action, count = ACTIONS.get(verb, (None, 0))
    if not action or len(args) != count:
        sys.exit(__doc__)
    return action(*args, verb) if action is signal_tree else action(*args)


if __name__ == "__main__":
    main([w for w in sys.argv[1:] if w != "--dry-run"])
