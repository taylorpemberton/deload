"""Runs every button against throwaway repos. Needs macOS. Run: /usr/bin/python3 tests/test_deload.py"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deload.20s.py")
sys.dont_write_bytecode = True


def git(folder, *args):
    who = ["-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", folder, *who, *args], check=True, capture_output=True)


class DeloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="lb-", dir=os.environ.get("TMPDIR"))
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        self.repo, self.tree = f"{self.base}/app", f"{self.base}/feature"
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "start")
        git(self.repo, "worktree", "add", "-q", "-b", "feature", self.tree)
        self.load()

    def load(self, addons=None, **config):
        """The script with its own settings, and with dialogs and notifications recorded."""
        folder = f"{self.base}/config"
        os.makedirs(f"{folder}/addons", exist_ok=True)
        with open(f"{folder}/config.json", "w") as f:
            f.write(config.pop("raw", None) or json.dumps({"repos": [self.repo], **config}))
        for name, text in (addons or {}).items():
            with open(f"{folder}/addons/{name}.py", "w") as f:
                f.write(text)
        os.environ["DELOAD_CONFIG"] = folder
        spec = importlib.util.spec_from_file_location("deload_under_test", SCRIPT)
        self.lb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.lb)
        self.said, self.asked, self.answer = [], [], False
        self.lb.notify = self.said.append
        self.lb.confirm = lambda text, button: (self.asked.append(text), self.answer)[1]
        self.lb.CLAUDE_SESSIONS, self.lb.CACHE = f"{self.base}/none", f"{self.base}/cache/s.json"

    def start(self, *command, cwd=None):
        p = subprocess.Popen(command, cwd=cwd or self.tree, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        time.sleep(0.7)
        return p

    def server(self):
        return self.start("/usr/bin/python3", "-m", "http.server", "0")

    def push(self):
        hook = f"{self.base}/pre-push"
        with open(hook, "w") as f:
            f.write("sleep 60 &\nwait\n")
        return self.start("/bin/sh", hook)

    def state(self, p):
        return subprocess.run(["ps", "-o", "stat=", "-p", str(p.pid)], capture_output=True, text=True).stdout.strip()

    def menu(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.lb.menu()
        return out.getvalue()

    def proc(self, pid):
        return self.lb.snapshot()[0][pid]

    def test_pause_resume_and_stop_touch_only_their_worktree(self):
        mine, other = self.server(), self.start("/bin/sleep", "60", cwd=self.base)
        self.lb.signal_tree(self.tree, "pause")
        self.assertTrue(self.state(mine).startswith("T"))
        self.assertFalse(self.state(other).startswith("T"))
        self.assertIn("Resume", self.menu())
        self.lb.signal_tree(self.tree, "resume")
        self.assertFalse(self.state(mine).startswith("T"))
        self.lb.signal_tree(self.tree, "pause")
        self.lb.signal_tree(self.tree, "stop")
        self.assertIsNotNone(mine.poll())
        self.assertIsNone(other.poll())

    def test_cancel_ends_one_process_and_ignores_an_old_menu(self):
        mine, neighbor = self.server(), self.server()
        self.lb.cancel(str(mine.pid), "0")
        self.assertIsNone(mine.poll())
        self.lb.cancel(str(mine.pid), self.proc(mine.pid).check)
        self.assertIsNotNone(mine.poll())
        self.assertIsNone(neighbor.poll())

    def test_only_a_confirmed_cancel_ends_a_push(self):
        push = self.push()
        self.lb.signal_tree(self.tree, "stop")
        self.assertIsNone(push.poll())
        self.lb.cancel(str(push.pid), self.proc(push.pid).check)
        self.assertIsNone(push.poll())
        self.assertEqual(len(self.asked), 1)
        self.answer = True
        self.lb.cancel(str(push.pid), self.proc(push.pid).check)
        self.assertIsNotNone(push.wait(5))

    def test_an_agent_and_its_helpers_are_off_limits_but_its_shell_work_is_not(self):
        def proc(pid, ppid, args):
            return self.lb.Proc(f"{pid} {ppid} S 0.0 100 00:01 {args}")

        rows = [
            proc(10, 1, "/opt/homebrew/bin/claude --resume"), proc(11, 10, "node /x/some-server/index.js"),
            proc(12, 11, "node child.js"), proc(13, 10, "/bin/zsh -c npm run dev"), proc(14, 13, "node vite"),
            proc(20, 1, "-zsh"), proc(21, 20, "node vite"), proc(30, 1, "/usr/local/bin/codex"),
        ]
        procs = {p.pid: p for p in rows}
        self.assertEqual([p.pid for p in rows if not self.lb.off_limits(p, procs)], [14, 21])

    def test_words_that_mention_a_push_are_not_one(self):
        yes = ["git push", "/usr/bin/git -C /x push origin main", "git -c a=b push -f"]
        no = ["git commit -m push", "vim push.md", "git log push", "grep git push", "git stash push"]
        self.assertEqual([t for t in yes + no if self.lb.PUSH.search(t)], yes)

    def test_remove_refuses_anything_that_could_lose_work(self):
        self.lb.remove(self.repo)
        self.assertIn("main checkout", self.said[-1])
        server = self.server()
        self.lb.remove(self.tree)
        self.assertIn("running", self.said[-1])
        server.kill(), server.wait()
        with open(f"{self.tree}/new.txt", "w") as f:
            f.write("x")
        self.lb.remove(self.tree)
        self.assertIn("uncommitted", self.said[-1])
        os.remove(f"{self.tree}/new.txt")
        git(self.tree, "checkout", "-q", "--detach")
        git(self.tree, "commit", "-q", "--allow-empty", "-m", "loose")
        self.lb.remove(self.tree)
        self.assertIn("no branch", self.said[-1])
        self.assertEqual(self.asked, [])
        self.assertTrue(os.path.isdir(self.tree))

    def test_remove_refuses_when_github_cannot_answer(self):
        git(self.repo, "remote", "add", "origin", "https://github.com/example/none.git")
        real = self.lb.sh
        self.lb.sh = lambda *a, **k: real("false") if a[0] == "gh" else real(*a, **k)
        self.lb.remove(self.tree)
        self.assertIn("check_open_prs", self.said[-1])
        self.assertTrue(os.path.isdir(self.tree))

    def test_remove_asks_then_keeps_the_branch(self):
        self.lb.remove(self.tree)
        self.assertTrue(os.path.isdir(self.tree))
        self.answer = True
        self.lb.remove(self.tree)
        self.assertFalse(os.path.exists(self.tree))
        git(self.repo, "rev-parse", "--verify", "feature")

    def test_docker_follows_the_buttons_and_leaves_protected_stacks_alone(self):
        self.load(protected_stacks=["shared"])
        calls, real = [], self.lb.sh
        rows = "".join(f"{p}\t{self.tree}\t{o}\trunning\n" for p, o in (("feature", "False"), ("shared", "False"), ("run", "True")))

        def fake(*args, **kwargs):
            if args[0] != "docker":
                return real(*args, **kwargs)
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, rows if args[1] == "ps" else "", "")

        self.lb.sh = fake
        self.lb.DOCKER_ENGINE = self.lb.re.compile("launchd")
        self.lb.signal_tree(self.tree, "pause")
        self.assertEqual([c for c in calls if c[1] == "compose"], [("docker", "compose", "-p", "feature", "pause")])

    def test_settings_change_kinds_protection_and_commands(self):
        out = f"{self.base}/out.txt"
        command = {"label": "Note it", "run": ["/usr/bin/touch", out + "-{branch}"]}
        self.load(kinds={"My server": "http.server"}, protected=["sleep 61"], commands=[command])
        self.server(), self.start("/bin/sleep", "61")
        menu = self.menu()
        self.assertIn("Running: My server", menu)
        self.assertIn("--Note it", menu)
        self.assertEqual(len(self.lb.controllable(self.tree, self.lb.snapshot()[0])), 1)
        self.lb.run_command("0", self.tree)
        self.assertTrue(os.path.exists(out + "-feature"))

    def test_a_broken_settings_file_shows_and_locks_the_buttons(self):
        self.load(raw="{nope")
        self.assertIn("config.json", self.menu())
        self.lb.main(["stop", self.tree])
        self.assertIn("Fix config.json", self.said[-1])

    def test_addons_add_rows_and_actions_and_one_failure_stays_contained(self):
        good = (
            "def menu(app):\n    yield app.row('Top row', children=['Inside'])\n"
            "def worktree(app, tree):\n    yield app.row('Mark', call=('mark', tree))\n"
            "def mark(app, tree):\n    open(tree + '/marked', 'w').close()\n"
            f"def sessions(app):\n    return {{{self.tree!r}: {{'title': 'My task', 'at': {time.time()}}}}}\n"
        )
        self.load(addons={"good": good, "bad": "def menu(app):\n    return 1 / 0\n", "broken": "def ("})
        menu = self.menu()
        for text in ("\nTop row", "\n--Inside", "--Mark", "● My task", "bad.py: ZeroDivisionError", "broken.py: SyntaxError"):
            self.assertIn(text, menu)
        self.lb.main(["call", "good", "mark", self.tree])
        self.assertTrue(os.path.exists(f"{self.tree}/marked"))

    def test_the_examples_load(self):
        examples = {}
        for name in ("ports", "template"):
            with open(f"{ROOT}/examples/{name}.py") as f:
                examples[name] = f.read()
        with open(f"{ROOT}/examples/config.json") as f:
            settings = json.load(f)
        self.load(addons=examples, **{**settings, "repos": [self.repo]})
        self.server()
        menu = self.menu()
        self.assertNotIn("⚠️", menu)
        self.assertRegex(menu, r"Open localhost:\d+ \| href=\"http://localhost:\d+\"")


if __name__ == "__main__":
    unittest.main()
