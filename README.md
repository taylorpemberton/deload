<img src="brand/icon.png" width="128" alt="The Deload logo, a weight plate half in the dark">

# Deload

**Take the load off your Mac.**

A Mac menu bar app for git worktrees. See which worktree or coding agent session is using your CPU, then pause, stop, or remove it.

It's for people who run several Claude Code, Codex, or Cursor sessions at once and wonder why the Mac is slow.

<img src="brand/menu.png" width="625" alt="The Deload menu with made-up names. It lists what to stop first, what to pause, running jobs, and each worktree with its share of the CPU. The side menu of a push offers Open pull request, Push --no-verify, and Cancel this push.">

`●` an agent was active in the last 15 minutes. `○` something is running, with no recent session. `⏸` paused. The side menu says the same in words.

When the dot is about memory or load instead of CPU, the menu bar says so: `🔴 40% memory`.

## Stop first, pause for now

The top of the menu ranks what to clear. Click a row to act on it.

- **Stop first** lists hanging jobs, then worktrees with no session activity for an hour, by CPU and memory. A job hangs when it is over 20 minutes old and uses no CPU.
- **Pause for now** lists worktrees that went quiet 15 to 60 minutes ago.
- **Paused** brings one back.

A push, a test run in Docker, and a worktree with a recent session or newly started work never show here. Each click checks again before it acts.

## Pushes and pull requests

- **Open pull request** opens the branch's pull request in your browser. If there is none, it opens GitHub's page to start one. Needs the `gh` tool.
- **Push --no-verify** cancels a running push and sends it again without its pre-push hook. It asks first and shows the exact command. The tests and lint in that hook do not run.
- **Cancel this push** ends it. Your commits stay on your Mac.

## Install

```bash
brew install --cask swiftbar
git clone https://github.com/taylorpemberton/deload ~/deload
```

Open SwiftBar and pick a plugin folder when it asks. Then link the script into that folder:

```bash
ln -s ~/deload/deload.20s.py "$(defaults read com.ameba.SwiftBar PluginDirectory)/"
```

It's one Python file with no packages to install, and it uses the Python that comes with Apple's Command Line Tools. The `20s` in the file name is how often it runs.

## What it will not touch

- **Coding agents and their helpers**, such as MCP servers. What an agent starts through a shell, such as a dev server, can still be stopped.
- **Terminal tabs, editors, tmux, ssh, and macOS itself.**
- **A `git push`.** Pause and stop skip it. Only its own side menu can end it, after asking.
- **Docker stacks you protect** in the settings.

**Remove** asks first. It refuses when an agent is open, a pull request is open, files are uncommitted, something is running, or another worktree is inside it. It also refuses when it can't check one of these. The branch and its commits stay. Files that Git ignores, such as `.env`, are deleted with the folder.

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
| `jobs` | Which kinds also show under Jobs. |
| `commands` | Your own menu items. |
| `protected` | Patterns for processes no button may touch. |
| `protected_stacks` | Docker Compose projects no button may touch. |
| `simulator_limit` | Warn above this many open iOS simulators. |
| `check_open_prs` | Ask GitHub before a remove. Needs the `gh` tool. |
| `stale_minutes`, `hang_minutes` | When a quiet worktree or an idle job moves to Stop first. |
| `waiting` | Patterns for commands that wait in a queue, so they don't count as hanging. |
| `live_minutes`, `name_width`, `hide` | How it looks. `hide` takes `quick`, `apps`, `jobs`, and `idle`. |

A command is a label and the words to run. `{path}`, `{branch}`, and `{name}` are filled in:

```json
{ "label": "Open in VS Code", "run": ["code", "{path}"] }
```

Add `"terminal": true` to see it run, `"confirm": "Sure?"` to be asked first, or `"on": "menu"` to put it in the main menu.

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
