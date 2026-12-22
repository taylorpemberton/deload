"""Add-on template. Keep the functions you need and delete the rest.

Each one gets `app`:
  app.procs       pid to process, with .args .cpu .mb .age .paused .kind .tree
  app.trees       worktree path to {"branch", "main"}
  app.config      the settings
  app.sh(...)     run a command, and read .stdout and .returncode
  app.row(...)    make a menu item
  app.notify(text), app.confirm(text, button), app.controllable(tree)

The menu runs every 20 seconds, so keep these fast."""


def menu(app):
    """Rows for the main menu."""
    paused = [p for p in app.procs.values() if p.paused]
    yield app.row(f"{len(paused)} paused processes", children=[app.row(p.args[:60]) for p in paused])


def worktree(app, tree):
    """Rows for each worktree's side menu."""
    yield app.row("Say hello", call=("hello", tree))


def hello(app, tree):
    """Runs on click, because the row above names it."""
    app.notify(f"Hello from {tree}")


def sessions(app):
    """Teach Deload about another coding agent: worktree path to its title and last activity."""
    return {}
