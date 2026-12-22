<img src="brand/icon.png" width="128" alt="The Deload logo, a weight plate half in the dark">

# Deload

**Take the load off your Mac.**

A Mac menu bar app for git worktrees. See which worktree or coding agent session is using your CPU, then pause, stop, or remove it.

It's for people who run several Claude Code, Codex, or Cursor sessions at once and wonder why the Mac is slow.

<img src="brand/menu.png" width="625" alt="The Deload menu with made-up names. A bar shows the load against the number of cores. Below it are what is worth stopping, what is worth pausing, and what is working now. The side menu of a push offers Open PR on GitHub, Push --no-verify, and Cancel push.">

**Black rows do something when you click them. Gray rows only tell you something.** A row shows only while it applies, and each action explains itself when you hold the pointer over it.

- **The bar** is how much work wants your CPU. Green is normal: one task for each core. Gray after it is work waiting in line.
- **Worth stopping** lists hanging jobs, then worktrees with no session activity for an hour, by CPU and memory. A job hangs when it is over 20 minutes old and uses no CPU.
- **Worth pausing** lists worktrees that went quiet 15 to 60 minutes ago. On a busy Mac it also offers the heaviest ones you are using.
- **Working now** lists pushes, tests, simulators, and any worktree using the CPU.
- **Quiet worktrees** holds the rest. Delete the ones you are done with here.

When the dot is about memory or load instead of CPU, the menu bar says so: `🔴 40% memory`.

Deload never suggests stopping a push, a test run in Docker, or a worktree with a recent session. Each click checks again before it acts.

## Pushes and pull requests

- **Open PR on GitHub** shows once the branch is on GitHub. It opens the pull request in your browser, or GitHub's page to start one. Needs the `gh` tool.
- **Push --no-verify** cancels a running push and sends it again without its pre-push hook. It asks first and shows the exact command. The tests and lint in that hook do not run.
- **Cancel push** ends it. Your commits stay on your Mac.

## Install

```bash
brew install --cask swiftbar
git clone https://github.com/taylorpemberton/deload ~/deload
```

Open SwiftBar and pick a plugin folder when it asks. Then link the script into that folder:

```bash
ln -s ~/deload/deload.20s.py "$(defaults read com.ameba.SwiftBar PluginDirectory)/"
```

SwiftBar's own settings are hidden to keep the menu short. Hold Option and click the menu bar item to see them.

It's one Python file with no packages to install, and it uses the Python that comes with Apple's Command Line Tools. The `20s` in the file name is how often it runs.

## What it will not touch

- **Coding agents and their helpers**, such as MCP servers. What an agent starts through a shell, such as a dev server, can still be stopped.
- **Terminal tabs, editors, tmux, ssh, and macOS itself.**
- **A `git push`.** Pause and stop skip it. Only its own side menu can end it, after asking.
- **Docker stacks you protect** in the settings.

**Delete worktree** asks first. It refuses when an agent is open, a pull request is open, files are uncommitted, something is running, or another worktree is inside it. It also refuses when it can't check one of these. The branch and its commits stay. Files that Git ignores, such as `.env`, are deleted with the folder.

A paused test can time out, and a paused server still uses memory.

## Settings

```bash
~/deload/deload.20s.py init
```

This writes `~/.config/deload/config.json`. Every setting is optional. A misspelled one locks the buttons until you fix it. See [examples/config.json](examples/config.json).

| Setting | What it does |
| --- | --- |
| `repos` | Folders to watch. Globs work. Default: every repo in `~/projects`, `~/code`, `~/src`, `~/dev`, and `~/Developer`. |
| `kinds` | Name a kind of process by a pattern. Set one to `null` to drop it. |
| `jobs` | Which kinds count as a job, with a Cancel of their own. |
| `commands` | Your own menu items. |
| `protected` | Patterns for processes no button may touch. |
| `protected_stacks` | Docker Compose projects no button may touch. |
| `simulator_limit` | Warn above this many open iOS simulators. |
| `check_open_prs` | Ask GitHub before a remove. Needs the `gh` tool. |
| `stale_minutes`, `hang_minutes` | When a quiet worktree or an idle job moves to Worth stopping. |
| `waiting` | Patterns for commands that wait in a queue, so they don't count as hanging. |
| `live_minutes`, `name_width`, `hide` | How it looks. `hide` takes `load`, `apps`, `quick`, and `idle`. |
| `details` | Also show each worktree's folder, branch, and processes, and Open in Finder. |

A command is a label and the words to run. `{path}`, `{branch}`, and `{name}` are filled in:

```json
{ "label": "Open in VS Code", "run": ["code", "{path}"] }
```

Add `"terminal": true` to see it run, `"confirm": "Sure?"` to be asked first, or `"on": "menu"` to put it in the main menu. With `"busy": true` too, it shows only while the dot is yellow or red.

If your team has a script that prunes merged worktrees, this puts it in the menu:

```json
{ "label": "Prune merged worktrees…", "run": ["bash", "-c", "cd ~/code/my-app && ./prune.sh"], "on": "menu", "terminal": true }
```

## Add-ons

For more than a command, put a Python file in `~/.config/deload/addons/`:

```python
def worktree(app, tree):
    size = app.sh("git", "-C", tree, "rev-list", "--count", "HEAD").stdout.strip()
    yield app.row(f"{size} commits")
```

| Function | What it adds |
| --- | --- |
| `menu(app)` | Rows in the main menu |
| `worktree(app, tree)` | Rows in each worktree's side menu |
| `sessions(app)` | Titles and last activity for another coding agent |

Start from [examples/template.py](examples/template.py). [examples/ports.py](examples/ports.py) shows each worktree's localhost links. An add-on that fails shows its error in the menu, and the rest keeps working. An add-on is code that runs on your Mac, so read one before you install it.

## Agents

Deload protects Claude Code, Codex, Cursor, Gemini, OpenCode, Aider, and Amp. Session titles come from the Claude desktop app, and the last activity from Claude Code's own logs. For other agents, the row shows the folder name until someone writes a `sessions` add-on.

## Contribute

Add-ons and fixes are welcome. Run the tests before you open a pull request:

```bash
/usr/bin/python3 tests/test_deload.py
```

They make their own temporary repos and never touch yours.

MIT licensed.
