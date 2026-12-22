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
  close-sim <udid>
  init                       write a starter settings file

Settings: ~/.config/deload/config.json    Add-ons: ~/.config/deload/addons/*.py

It never signals a coding agent or an agent's own helpers. Pause and stop also skip a
`git push`, whose hooks would fail. Only `cancel` ends a push, and it asks first."""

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

HOME = os.path.expanduser("~")
CONFIG_DIR = os.environ.get("DELOAD_CONFIG") or f"{HOME}/.config/deload"
CACHE = f"{HOME}/.cache/deload-sessions.json"
CLAUDE_SESSIONS = f"{HOME}/Library/Application Support/Claude/claude-code-sessions"
SIMULATORS = f"{HOME}/Library/Developer/CoreSimulator/Devices"
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + f"{HOME}/.local/bin"
CORES = os.cpu_count() or 8

DEFAULTS = {
    # Repositories to watch. Globs work. Every worktree of each one is found on its own.
    "repos": ["~/projects/*", "~/code/*", "~/src/*", "~/dev/*", "~/Developer/*"],
    "name_width": 26,
    "live_minutes": 15,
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
    # Sections to leave out: apps, jobs, idle.
    "hide": [],
}

AGENT = re.compile(
    r"claude\.app/Contents/MacOS/claude|^(?:\S*/)?(?:claude|codex|cursor-agent|gemini|opencode|aider|amp)(?:\s|$)"
    r"|^\S*(?:node|bun)\S* \S*/(?:claude|codex|gemini|opencode|amp)(?:\s|$)"
)
OFF_LIMITS = re.compile(
    r"mcp-server|[Cc]laude\.app|Claude Helper|ChatGPT\.app|Codex\.app|Cursor|Visual Studio Code|Windsurf|Zed\.app"
    r"|SwiftBar|xbar|deload|shell-snapshots"
)
MACOS = re.compile(r"^(/System/|/usr/libexec/|/usr/sbin/|/sbin/|/Applications/(?!Xcode[^/]*\.app/Contents/Developer/))|OrbStack|com\.docker")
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
            problem = f"Unknown setting: {', '.join(unknown)}"
        kinds = {**DEFAULTS["kinds"], **user.pop("kinds", {})}
        config.update({k: v for k, v in user.items() if k in DEFAULTS})
        config["kinds"] = {k: v for k, v in kinds.items() if v}
        if not all(isinstance(c.get("label"), str) and c.get("run") for c in config["commands"]):
            raise ValueError("each command needs a label and a run list")
        for pattern in [*config["kinds"].values(), *config["protected"]]:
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
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, cwd=cwd, env={**os.environ, "PATH": PATH})
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args, 1, "", str(error))


# --- what is running ---------------------------------------------------------------------


class Proc:
    def __init__(self, line):
        pid, ppid, self.stat, cpu, rss, self.age, self.args = line.split(None, 6)
        self.pid, self.ppid, self.cpu, self.mb = int(pid), int(ppid), float(cpu), int(rss) / 1024
        self.tree = None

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


def worktrees():
    """Path to {branch, main}. Reads Git's own files, because one `git` call per repo adds up."""
    found = {}

    def branch(folder):
        head = read(f"{folder}/HEAD")
        return head[16:] if head.startswith("ref: refs/heads/") else ""

    for pattern in CONFIG["repos"]:
        for repo in sorted(glob.glob(os.path.expanduser(pattern))):
            repo = os.path.realpath(repo)
            if not os.path.isdir(f"{repo}/.git"):
                continue
            found[repo] = {"branch": branch(f"{repo}/.git"), "main": repo}
            for folder in glob.glob(f"{glob.escape(repo)}/.git/worktrees/*"):
                gitfile = read(f"{folder}/gitdir")
                tree = os.path.realpath(os.path.dirname(os.path.join(folder, gitfile))) if gitfile else ""
                if tree and os.path.isdir(tree):
                    found[tree] = {"branch": branch(folder), "main": repo}
    return found


def assign(procs, trees):
    """Give each process the worktree it runs in. A path in the arguments counts only for one
    that runs from /, since a command can name a worktree it has nothing to do with."""
    by_length = sorted(trees, key=len, reverse=True)

    def tree_of(path):
        return next((t for t in by_length if path == t or path.startswith(t + "/")), None)

    folder, pid = {}, None
    for line in sh("lsof", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fpn").stdout.splitlines():
        if line[0] == "p":
            pid = int(line[1:])
        elif line[0] == "n":
            folder[pid] = line[1:]
    for p in procs.values():
        where = folder.get(p.pid)
        if where == "/":
            paths = re.findall(re.escape(HOME) + r"/[^\s:'\"]+", p.args)
            p.tree = next((t for t in map(tree_of, paths) if t), None)
        elif where:
            p.tree = tree_of(where)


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
        or any(re.search(pattern, p.args) for pattern in CONFIG["protected"]) or belongs_to_agent(p, procs)
    )


def push_pids(procs):
    """Every process of a command that is pushing: the script around it and the pipe after it too."""
    tops = []
    for push in [p for p in procs.values() if PUSH.search(p.args)]:
        top = push
        for a in ancestors(push, procs):
            is_app = OFF_LIMITS.search(a.args) and "shell-snapshots" not in a.args
            if a.pid == 1 or TERMINAL.match(a.args) or AGENT.search(a.args) or MACOS.search(a.args) or is_app:
                break
            top = a
        tops.append(top)
    return set(with_children(tops, procs))


def pushing_trees(procs):
    return {p.tree for p in procs.values() if p.tree and PUSH.search(p.args)}


def controllable(tree, procs):
    """The processes that pause and stop act on."""
    pushing = push_pids(procs)
    return [
        p for p in procs.values()
        if p.tree == tree and p.pid not in pushing and not re.match(r"^\S*docker", p.args) and not off_limits(p, procs)
    ]


def stacks(procs):
    """Compose projects by name. A docker call can start a stopped engine, so look first."""
    if not any(DOCKER_ENGINE.search(p.args) for p in procs.values()):
        return {}
    keys = ("project", "project.working_dir", "oneoff")
    form = "\t".join('{{.Label "com.docker.compose.%s"}}' % key for key in keys) + "\t{{.State}}"
    found = {}
    for line in sh("docker", "ps", "--format", form).stdout.splitlines():
        project, folder, oneoff, state = (line.split("\t") + [""] * 4)[:4]
        if not project or project in CONFIG["protected_stacks"]:
            continue
        stack = found.setdefault(project, {"dirs": set(), "oneoff": False, "paused": False})
        stack["dirs"].add(os.path.realpath(folder) if folder else "")
        stack["oneoff"] |= oneoff == "True"
        stack["paused"] |= state == "paused"
    return found


def stacks_of(tree, found):
    """A stack with folders from two worktrees belongs to the one that named it."""
    name = re.sub(r"[^a-z0-9_-]", "", os.path.basename(tree).lower())
    return {k: v for k, v in found.items() if v["dirs"] == {tree} or (k == name and tree in v["dirs"])}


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
                    "tree": os.path.realpath(data.get("worktreePath") or data.get("cwd") or "/"),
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
    item(text, size="12", color="gray")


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


def app_name(args):
    if "OrbStack" in args or "com.docker" in args:
        return "Docker"
    match = re.search(r"/([^/]+)\.app/", args)
    return match.group(1) if match else os.path.basename(args.split()[0]).lstrip("-")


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
    for _, answer in ask_addons(loaded, "sessions", app):
        sessions.update({os.path.realpath(k): v for k, v in dict(answer).items()})
    found, sims, pushing = stacks(procs), simulators(procs), pushing_trees(procs)
    now, rows = time.time(), []
    for tree, info in trees.items():
        mine, session, name = controllable(tree, procs), sessions.get(tree), os.path.basename(tree)
        is_main = tree == info["main"]
        row = {
            "tree": tree, "branch": info["branch"], "is_main": is_main, "mine": mine, "session": session,
            "name": session["title"] if session and session.get("title") and not is_main else name,
            "live": bool(session and now - session["at"] < CONFIG["live_minutes"] * 60),
            "stacks": stacks_of(tree, found), "sims": [s for s in sims if name in s["name"]],
            "pushing": tree in pushing, "mb": sum(p.mb for p in mine),
        }
        row["cpu"] = sum(p.cpu for p in mine) + sum(s["cpu"] for s in row["sims"])
        row["paused"] = any(p.paused for p in mine) or any(s["paused"] for s in row["stacks"].values())
        row["busy"] = bool(mine or row["live"] or row["stacks"] or row["sims"] or row["pushing"])
        rows.append(row)
    return app, loaded, rows, sims


def menu():
    app, loaded, rows, sims = gather()
    procs, width, hide, now = app.procs, CONFIG["name_width"], CONFIG["hide"], time.time()
    busy = sorted((r for r in rows if r["busy"]), key=lambda r: -r["cpu"])
    idle = sorted((r for r in rows if not r["busy"] and not r["is_main"]), key=lambda r: r["session"]["at"] if r["session"] else 0)
    names = {r["tree"]: r["name"] for r in rows}
    used, load, pressure, level = health(procs)

    print(f"{('🟢', '🟡', '🔴')[level]} {used:.0f}%\n---")
    if CONFIG_PROBLEM:
        item(f"⚠️ {clean(CONFIG_PROBLEM, 50)}", color="red")
    item(f"CPU {used:.0f}% · load {load:.0f}")
    if pressure > 1:
        item("Memory is tight" if pressure == 2 else "Memory is full", color="red")
    if "apps" not in hide:
        apps_section(procs)
    if "jobs" not in hide:
        jobs_section(procs, names, rows, sims, width)
    for name, answer in ask_addons(loaded, "menu", app):
        print("---")
        print_rows(name, answer, 0)

    print("---")
    header(f"In use ({len(busy)})")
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
            item(f"⚠️ {name}.py: {clean(module, 50)}", color="red")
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
        if re.match(r"^\S*git\b", p.args) and PUSH.search(p.args):
            jobs.append(("Push", p))
        elif p.kind in CONFIG["jobs"] and not SHELL.match(p.args) and not off_limits(p, procs):
            parent = procs.get(p.ppid)
            if not parent or parent.kind != p.kind or SHELL.match(parent.args):  # Not each test worker.
                jobs.append((p.kind[0].upper() + p.kind[1:], p))
    if jobs or sims:
        print("---")
        header(f"Jobs ({len(jobs)})")
    for name, p in jobs:
        item(f"{name} · {clean(names.get(p.tree, 'no worktree'), width)} · {short_age(p.age)}")
        item("Cancel this push…" if name == "Push" else "Cancel this job", 1, ("cancel", str(p.pid), p.check))
    if CONFIG["simulator_limit"] and len(sims) > CONFIG["simulator_limit"]:
        item(f"⚠️ {len(sims)} simulators open, limit {CONFIG['simulator_limit']}", color="red")
    for sim in sims:
        owner = next((r["name"] for r in rows if sim in r["sims"]), sim["name"])
        item(f"Simulator · {clean(owner, width)}")
        item("Close this simulator", 1, ("close-sim", sim["udid"]))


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
    item(f"Folder: {os.path.basename(tree)}", depth)
    item(f"Branch: {clean(row['branch'] or 'none (detached)', 70)}", depth)
    if mine:
        item(f"{len(mine)} processes · {row['mb'] / 1024:.1f} GB memory", depth)
        for p in sorted(mine, key=lambda p: (-p.cpu, -p.mb))[:12]:
            process_item(p, depth + 1)
    for name, answer in ask_addons(loaded, "worktree", app, tree):
        print_rows(name, answer, depth)
    item("Open in Finder", depth, bash="/usr/bin/open", param1=tree, terminal="false")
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


def cancel(pid, check):
    """End one process and what it started."""
    procs, _ = snapshot()
    p = procs.get(int(pid))
    if not p or p.check != check:
        return notify("That job already finished.")
    if off_limits(p, procs):
        return notify("Kept it. It belongs to a coding agent or to macOS.")
    where = os.path.basename(p.tree) if p.tree else "no worktree"
    is_push = p.pid in push_pids(procs)
    if is_push and not DRY and not confirm(
        f"Cancel the push from {where}?\n\nNothing reaches the server. Your commits stay on this Mac.", "Cancel push"
    ):
        return None
    count = end([q for q in with_children([p], procs).values() if not off_limits(q, procs)])
    if is_push and p.tree and not DRY:
        # A hook's tests can run in a one-off container that outlives the push.
        for project in stacks_of(p.tree, stacks(procs)):
            label = "label=com.docker.compose."
            left = sh("docker", "ps", "-q", "--filter", f"{label}project={project}", "--filter", f"{label}oneoff=True").stdout.split()
            if left:
                sh("docker", "stop", *left, timeout=60)
    notify(f"Canceled in {where}: {count} processes.")


def signal_tree(tree, verb):
    procs, trees = snapshot()
    if tree not in trees:
        return notify("That worktree is gone.")
    mine, name = controllable(tree, procs), os.path.basename(tree)
    if verb == "stop":
        count = end(mine)
    else:
        count = send(mine, signal.SIGSTOP if verb == "pause" else signal.SIGCONT)
    for project, stack in stacks_of(tree, stacks(procs)).items():
        # A one-off container is a test run or a push in progress.
        if stack["oneoff"] or (verb == "resume" and not stack["paused"]):
            continue
        command = ["docker", "compose", "-p", project, {"pause": "pause", "resume": "unpause", "stop": "stop"}[verb]]
        print("would run " + " ".join(command)) if DRY else sh(*command, timeout=90)
    done = {"pause": "Paused", "resume": "Resumed", "stop": "Stopped"}[verb]
    kept = " The push in progress was left alone." if tree in pushing_trees(procs) else ""
    notify(f"{done} {name}: {count} processes.{kept}")


def open_pr(tree, branch):
    """Why pull requests keep this worktree, or None."""
    if not CONFIG["check_open_prs"] or "github" not in sh("git", "-C", tree, "remote", "-v").stdout:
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
    if any(p.tree == tree and AGENT.search(p.args) for p in procs.values()):
        return "A coding agent is open in it. Close that session first."
    if tree in pushing_trees(procs):
        return "A push is in progress."
    if controllable(tree, procs) or stacks_of(tree, stacks(procs)):
        return "It still has something running. Stop it first."
    status = sh("git", "-C", tree, "status", "--porcelain", timeout=60)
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
    result = sh("git", "-C", trees[tree]["main"], "worktree", "remove", tree, timeout=600)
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
    "cancel": (cancel, 2), "close-sim": (close_sim, 1), "init": (init, 0),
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
