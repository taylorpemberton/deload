"""Add-on: the localhost ports each worktree serves. Click one to open it.

Copy it to ~/.config/deload/addons/ports.py."""

PORTS = {}


def load(app):
    pid = None
    out = app.sh("lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpn").stdout
    for line in out.splitlines():
        if line[0] == "p":
            pid = int(line[1:])
        elif line[0] == "n":
            PORTS.setdefault(pid, set()).add(int(line.rsplit(":", 1)[1]))


def worktree(app, tree):
    if not PORTS:
        load(app)
    ports = set()
    for proc in app.procs.values():
        if proc.tree == tree:
            ports |= PORTS.get(proc.pid, set())
    for port in sorted(p for p in ports if p < 49152):  # macOS hands out the higher ones to helpers.
        yield app.row(f"Open localhost:{port}", href=f"http://localhost:{port}")
