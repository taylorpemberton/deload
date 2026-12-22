"""Runs every button against throwaway repos. Needs macOS. Run: /usr/bin/python3 tests/test_deload.py"""

import contextlib
import importlib.util
import io
import json
import os
import socket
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
        self.lb.notify = self.lb.tell = self.said.append
        self.lb.confirm = lambda text, button: (self.asked.append(text), self.answer)[1]
        self.lb.CLAUDE_LOGS = f"{self.base}/logs"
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
        self.assertIn("Pause My server", menu)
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
        for text in ("\nTop row", "\n--Inside", "--Mark", "My task · in use", "bad.py: ZeroDivisionError", "broken.py: SyntaxError"):
            self.assertIn(text, menu)
        self.lb.main(["call", "good", "mark", self.tree])
        self.assertTrue(os.path.exists(f"{self.tree}/marked"))

    def fake_docker(self, rows="", ps=0, compose=0):
        real, calls = self.lb.sh, []

        def fake(*args, **kwargs):
            if args[0] != "docker":
                return real(*args, **kwargs)
            calls.append(args)
            return subprocess.CompletedProcess(args, ps if args[1] == "ps" else compose, rows if args[1] == "ps" else "", "")

        self.lb.sh = fake
        self.lb.DOCKER_ENGINE = self.lb.re.compile("launchd")
        return calls

    def assert_kept(self, reason):
        self.answer = True
        self.lb.remove(self.tree)
        self.assertIn(reason, self.said[-1])
        self.assertEqual(self.asked, [])
        self.assertTrue(os.path.isdir(self.tree))

    def test_remove_sees_new_files_that_git_is_told_to_hide(self):
        git(self.repo, "config", "status.showUntrackedFiles", "no")
        with open(f"{self.tree}/new.txt", "w") as f:
            f.write("x")
        self.assert_kept("uncommitted")

    def test_remove_keeps_a_worktree_with_another_inside(self):
        with open(f"{self.repo}/.git/info/exclude", "a") as f:
            f.write("nested/\n")
        git(self.repo, "worktree", "add", "-q", "-b", "inner", f"{self.tree}/nested/inner")
        self.assert_kept("inside it")

    def test_remove_refuses_when_a_check_fails(self):
        real = self.lb.sh
        for program, reason in (("lsof", "macOS did not say"), ("docker", "Docker did not say")):
            self.lb.DOCKER_ENGINE = self.lb.re.compile("launchd")
            self.lb.sh = lambda *a, **k: real("false") if a[0] == program else real(*a, **k)
            self.assert_kept(reason)
        self.lb.sh = lambda *a, **k: real("false") if "remote" in a else real(*a, **k)
        self.lb.DOCKER_ENGINE = self.lb.re.compile("no engine")
        self.assert_kept("remotes")

    def test_remove_counts_protected_stacks_and_programs(self):
        self.load(protected_stacks=["shared"], protected=["sleep 61"])
        self.fake_docker(f"shared\t{self.tree}\tFalse\trunning\n")
        self.assert_kept("something running")
        self.start("/bin/sleep", "61")
        self.assert_kept("protected process")

    def test_accents_and_letter_case_still_match_their_processes(self):
        folder = f"{self.base}/Caf\u00e9"
        os.makedirs(folder)
        git(folder, "init", "-q")
        self.load(repos=[f"{self.base}/caf\u00e9"])
        os.environ.pop("LANG", None), os.environ.pop("LC_ALL", None)
        p = self.start("/bin/sleep", "60", cwd=folder)
        self.assertIsNotNone(self.proc(p.pid).tree)

    def test_a_comma_locale_and_odd_bytes_do_not_break_the_menu(self):
        os.environ["LC_ALL"] = "de_DE.UTF-8"
        self.addCleanup(os.environ.pop, "LC_ALL", None)
        self.start("/bin/sh", "-c", "sleep 60; :", b"\xff\xfe")
        self.assertIn("Load ", self.menu())

    def test_the_reftable_format_gives_the_real_branch(self):
        folder = f"{self.base}/ref"
        if subprocess.run(["git", "init", "-q", "-b", "main", "--ref-format=reftable", folder], capture_output=True).returncode:
            self.skipTest("this git has no reftable")
        git(folder, "commit", "-q", "--allow-empty", "-m", "start")
        git(folder, "worktree", "add", "-q", "--detach", f"{self.base}/loose")
        self.load(repos=[folder])
        trees = self.lb.worktrees()
        self.assertEqual((trees[folder]["branch"], trees[f"{self.base}/loose"]["branch"]), ("main", ""))

    def test_agents_and_interactive_programs_are_recognized(self):
        agents = [
            "/opt/venv/bin/python3 /opt/venv/bin/aider --model x", "python3 -m aider", "node --flag=1 /opt/homebrew/bin/gemini",
            "node /x/node_modules/@openai/codex/bin/codex.js", "/Users/x/.local/share/claude/versions/2.1.0 --resume",
        ]
        work = ["node /x/node_modules/.bin/vite", "python3 /x/manage.py runserver", "python3 -m pytest", "node /x/claude/server.js", "/bin/zsh -c ls /x/claude/versions/2.1.0"]
        self.assertEqual([a for a in agents + work if self.lb.AGENT.search(a)], agents)
        for args in ("tmux new -s a", "/usr/bin/vim a.py", "nvim", "ssh host"):
            p = self.lb.Proc(f"20 1 S 0.0 100 00:01 {args}")
            self.assertTrue(self.lb.off_limits(p, {20: p}), args)

    def test_a_push_from_a_folder_with_a_space(self):
        folder = f"{self.base}/my app"
        os.makedirs(folder)
        self.assertTrue(self.lb.is_push(f"git -C {folder} push origin main"))
        self.assertTrue(self.lb.is_push(f"git -C {folder} -c a=b push"))
        self.assertFalse(self.lb.is_push(f"git -C {self.base} log push"))

    def test_cancel_looks_again_after_the_dialog(self):
        push, sent = self.push(), []
        check = self.proc(push.pid).check
        self.lb.send = lambda mine, sig: sent.append(mine) or 0

        def confirm(text, button):
            push.kill(), push.wait()
            return True

        self.lb.confirm = confirm
        self.lb.cancel(str(push.pid), check)
        self.assertEqual((self.said[-1], sent), ("That job already finished.", []))

    def slow_push(self):
        """A real push to a local repo, held open by its hook."""
        git(self.base, "init", "-q", "--bare", f"{self.base}/far.git")
        git(self.repo, "remote", "add", "origin", f"{self.base}/far.git")
        hook = f"{self.repo}/.git/hooks/pre-push"
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as f:
            f.write("#!/bin/sh\nsleep 60\n")
        os.chmod(hook, 0o755)
        return self.start("git", "push", "origin", "HEAD:other")

    def far_branches(self):
        return subprocess.run(["git", "-C", f"{self.base}/far.git", "branch"], capture_output=True, text=True).stdout.split()

    def finished_setup(self, state="MERGED", head=None, code=0):
        """Two worktrees on GitHub. `feature` has a pull request in this state, and `other` has none."""
        git(self.repo, "remote", "add", "origin", "https://github.com/example/none.git")
        self.other = f"{self.base}/other"
        git(self.repo, "worktree", "add", "-q", "-b", "other", self.other)
        git(self.other, "commit", "-q", "--allow-empty", "-m", "mine")
        real = self.lb.sh
        head = head or real("git", "-C", self.tree, "rev-parse", "HEAD").stdout.strip()
        prs = [{"number": 7, "state": state, "headRefName": "feature", "headRefOid": head}]

        def fake(*a, **k):
            if a[0] != "gh":
                return real(*a, **k)
            return subprocess.CompletedProcess(a, code, json.dumps(prs) if "all" in a else "", "")

        self.lb.sh = fake
        self.offered, self.ticked = [], []
        self.lb.choose = lambda labels, ticked, *words: self.offered.extend(labels) or self.ticked.extend(ticked) or (labels if self.answer else [])

    def test_prune_offers_only_what_is_over(self):
        self.finished_setup()
        self.assertIn("Prune merged worktrees…", self.menu())
        self.lb.main(["prune"])
        self.assertEqual(self.offered, ["feature · merged PR 7"])
        self.assertEqual(self.ticked, self.offered)
        self.assertTrue(os.path.isdir(self.tree), "nothing goes without a yes")
        self.answer = True
        self.lb.main(["prune"])
        self.assertFalse(os.path.exists(self.tree))
        self.assertTrue(os.path.isdir(self.other))
        git(self.repo, "rev-parse", "--verify", "feature")

    def test_prune_keeps_open_unsaved_unpushed_and_running_work(self):
        self.answer = True
        self.finished_setup("OPEN")
        self.lb.prune()
        self.assertEqual(self.offered, [])
        self.finished_setup_again("CLOSED")
        open(f"{self.tree}/new.txt", "w").close()
        self.lb.prune()
        self.assertEqual(self.offered, [], "an unsaved file")
        os.remove(f"{self.tree}/new.txt")
        git(self.tree, "commit", "-q", "--allow-empty", "-m", "after the merge")
        self.lb.prune()
        self.assertEqual(self.offered, [], "a commit the pull request never had")
        git(self.tree, "reset", "-q", "--hard", "HEAD~1")
        server = self.server()
        self.lb.prune()
        self.assertEqual(self.offered, [], "a server")
        server.kill(), server.wait()
        self.lb.prune()
        self.assertEqual(self.offered, ["feature · closed PR 7"])
        self.assertEqual(self.ticked, [], "closed without merging, so it starts unticked")

    def finished_setup_again(self, state):
        git(self.repo, "remote", "remove", "origin")
        git(self.repo, "worktree", "remove", self.other)
        git(self.repo, "branch", "-q", "-D", "other")
        self.load()
        self.finished_setup(state)

    def test_prune_checks_each_one_again_and_says_what_it_kept(self):
        self.finished_setup()

        def choose(labels, ticked, *words):
            open(f"{self.tree}/new.txt", "w").close()  # Work began while the list was open.
            return labels

        self.lb.choose = choose
        self.lb.prune()
        self.assertTrue(os.path.isdir(self.tree))
        self.assertIn("uncommitted", self.said[-1])

    def test_prune_stops_when_github_cannot_answer(self):
        self.finished_setup(code=1)
        self.answer = True
        self.lb.prune()
        self.assertIn("could not list", self.said[-1])
        self.assertEqual(self.offered, [])

    def test_push_no_verify_asks_then_sends_the_same_push(self):
        push = self.slow_push()
        check = self.proc(push.pid).check
        self.assertIn("Push --no-verify…", self.menu())
        self.lb.push_unchecked(str(push.pid), check)
        self.assertIsNone(push.poll())
        self.assertIn("--no-verify origin HEAD:other", self.asked[-1])
        self.assertEqual(self.far_branches(), [])
        self.answer = True
        self.lb.push_unchecked(str(push.pid), check)
        self.assertIsNotNone(push.wait(5))
        self.assertEqual(self.far_branches(), ["other"])
        self.assertIn("with --no-verify", self.said[-1])

    def test_a_push_it_cannot_repeat_is_left_alone(self):
        push = self.push()
        self.answer = True
        self.lb.push_unchecked(str(push.pid), self.proc(push.pid).check)
        self.assertIsNone(push.poll())
        self.assertIn("Nothing changed", self.said[-1])

    def test_open_pull_request_finds_it_or_starts_one(self):
        self.assertNotIn("Open PR on GitHub", self.menu())
        git(self.repo, "remote", "add", "origin", "https://github.com/example/none.git")
        self.assertNotIn("Open PR on GitHub", self.menu(), "the branch is only on this Mac")
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "feature")
        self.assertIn("Open PR on GitHub", self.menu())
        git(self.repo, "pack-refs", "--all")
        self.lb.PACKED.clear()
        self.assertIn("Open PR on GitHub", self.menu())
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/feature")
        self.assertNotIn("Open PR on GitHub", self.menu(), "the default branch has none")
        real, opened, on_github = self.lb.sh, [], [True]

        def fake(*a, **k):
            done = lambda code, out="", err="": subprocess.CompletedProcess(a, code, out, err)
            if a[0] == "open":
                return opened.append(a[1]) or done(0)
            if a[:3] == ("gh", "pr", "view"):
                return done(0, "https://github.com/example/none/pull/7\n") if a[3] == "has-one" else done(1, "", 'no pull requests found for branch "x"')
            if a[:3] == ("gh", "repo", "view"):
                return done(0, "https://github.com/example/none\nmain\n")
            if a[:2] == ("gh", "api"):
                return done(0 if on_github[0] else 1)
            return real(*a, **k)

        self.lb.sh = fake
        self.lb.view_pr(self.tree, "has-one")
        self.lb.view_pr(self.tree, "me/feature")
        self.assertEqual(opened, ["https://github.com/example/none/pull/7", "https://github.com/example/none/compare/me/feature?expand=1"])
        self.lb.view_pr(self.tree, "main")
        self.assertIn("default branch", self.said[-1])
        on_github[0] = False
        self.lb.view_pr(self.tree, "feature")
        self.assertIn("not on GitHub yet", self.said[-1])
        self.assertEqual(len(opened), 2)

    def test_a_push_to_another_name_opens_that_branch(self):
        find = lambda args: (self.lb.PUSH_TO.search(args) or [None, None])[1]
        self.assertEqual(find("git push -u origin HEAD:me/feature"), "me/feature")
        self.assertEqual(find("git push origin +HEAD:refs/heads/x"), "x")
        self.assertIsNone(find("git push -u origin HEAD"))
        self.assertIsNone(find("git push git@github.com:me/app.git"))
        self.assertIsNone(find("git push https://github.com/me/app.git main"))

    def test_a_stack_in_a_subfolder_belongs_to_its_worktree_and_failures_show(self):
        os.makedirs(f"{self.tree}/docker")
        calls = self.fake_docker(f"x\t{self.tree}/docker\tFalse\trunning\n", compose=1)
        self.lb.signal_tree(self.tree, "stop")
        self.assertIn(("docker", "compose", "-p", "x", "stop"), calls)
        self.assertIn("could not stop x", self.said[-1])
        self.assert_kept("something running")

    def test_a_misspelled_setting_locks_the_buttons(self):
        self.load(protected_stack=["shared"])
        self.assertIn("unknown setting protected_stack", self.menu())
        self.lb.main(["stop", self.tree])
        self.assertIn("Fix config.json", self.said[-1])

    def test_a_malformed_addon_answer_stays_contained(self):
        self.load(addons={
            "a": f"def sessions(app):\n    return {{{self.tree!r}: {{'title': 'x'}}}}\n",
            "b": "def menu(app):\n    return [{'run': ['x']}]\n",
            "c": "def worktree(app, tree):\n    return [5]\n",
        })
        menu = self.menu()
        for text in ("a.py: sessions: KeyError", "b.py: KeyError", "c.py: "):
            self.assertIn(text, menu)

    def quiet(self, mins, old=True, **config):
        """The worktree's session was last active this many minutes ago, and its processes are old."""
        at = time.time() - mins * 60
        self.load(addons={"s": f"def sessions(app):\n    return {{{self.tree!r}: {{'title': 'Task', 'at': {at}}}}}\n"}, **config)
        if old:
            self.lb.minutes = lambda etime: 999

    def picks(self):
        app, _, rows, _ = self.lb.gather()
        return [(p["verb"], p["key"]) for p in self.lb.quick_picks(app, rows) if p["key"] == self.tree]

    def test_quick_ranks_by_how_long_a_worktree_was_quiet(self):
        self.server()
        for mins, want in ((2, []), (30, [("pause", self.tree)]), (90, [("stop", self.tree)])):
            self.quiet(mins)
            self.assertEqual(self.picks(), want)
        self.assertIn("Stop Task · quiet 1h", self.menu())
        self.quiet(90, old=False)
        self.assertEqual(self.picks(), [], "work that just began is in use")

    def test_quick_skips_a_push_and_a_test_run_in_docker(self):
        self.quiet(90)
        self.fake_docker(f"feature\t{self.tree}\tTrue\trunning\n")
        self.server()
        self.assertEqual(self.picks(), [])
        self.quiet(90)
        self.push()
        self.assertEqual(self.picks(), [])

    def test_quick_click_pauses_resumes_and_checks_again(self):
        server = self.server()
        self.quiet(30)
        self.lb.main(["quick", "pause", self.tree])
        self.assertTrue(self.state(server).startswith("T"))
        self.assertEqual(self.picks(), [("resume", self.tree)])
        self.lb.main(["quick", "resume", self.tree])
        self.assertFalse(self.state(server).startswith("T"))
        self.quiet(1)
        self.lb.main(["quick", "stop", self.tree])
        self.assertIn("Left it alone", self.said[-1])
        self.assertIsNone(server.poll())

    def test_a_fresh_claude_log_beats_an_old_time_from_the_app(self):
        self.server()
        self.quiet(300)
        self.assertEqual(self.picks(), [("stop", self.tree)])
        folder = f"{self.base}/logs/{self.lb.re.sub('[^A-Za-z0-9]', '-', self.tree)}"
        os.makedirs(folder)
        open(f"{folder}/a.jsonl", "w").close()
        self.lb.ask_addons = lambda loaded, hook, *args: []
        self.lb.claude_sessions = lambda: {self.tree: {"title": "Task", "at": time.time() - 18000}}
        self.assertEqual(self.picks(), [])
        old = time.time() - 1800
        os.utime(f"{folder}/a.jsonl", (old, old))
        self.assertEqual(self.picks(), [("pause", self.tree)])

    def test_another_agent_in_the_worktree_keeps_it_off_the_list(self):
        self.server()
        self.quiet(300)
        app, _, rows, _ = self.lb.gather()
        agent = self.lb.Proc("999999 1 S 0.0 9 45:00 /usr/local/bin/codex")
        agent.tree = self.tree
        app.procs[agent.pid] = agent
        self.assertEqual([p for p in self.lb.quick_picks(app, rows) if p["key"] == self.tree], [])

    def test_stop_all_checks_each_one_again(self):
        done, rounds = [], []

        def picks(app, rows):
            rounds.append(1)
            left = ["a", "b"] if len(rounds) == 1 else ["a"]  # Work began in b during the first stop.
            return [{"verb": "stop", "key": k, "act": (done.append, k)} for k in left]

        self.lb.quick_picks = picks
        self.lb.quick("stop", "all")
        self.assertEqual(done, ["a"])

    def test_only_an_old_idle_job_is_hanging(self):
        self.load(waiting=["my-queue"])

        def found(*rows):
            procs = {p.pid: p for p in (self.lb.Proc(row) for row in rows)}
            return [p.pid for p, _ in self.lb.hanging(procs)]

        self.assertEqual(found("5 1 S 0.0 9 45:00 node /x/jest"), [5])
        self.assertEqual(found("5 1 S 0.0 9 01-00:00:00 node /x/jest"), [5])
        self.assertEqual(found("5 1 S 0.0 9 05:00 node /x/jest"), [])
        self.assertEqual(found("5 1 S 0.0 9 45:00 node /x/jest", "6 5 R 90.0 9 45:00 node worker.js"), [])
        self.assertEqual(found("5 1 S 0.0 9 45:00 node /x/jest --watch"), [])
        self.assertEqual(found("5 1 T 0.0 9 45:00 node /x/jest"), [])
        self.assertEqual(found("5 1 S 0.0 9 45:00 docker compose run app manage.py test"), [])
        self.assertEqual(found("5 1 S 0.0 9 45:00 python3 my-queue jest"), [])
        self.assertEqual(found("4 1 S 0.0 9 45:00 git push", "5 4 S 0.0 9 45:00 node /x/jest"), [])

    def test_the_menu_bar_names_the_cause_when_cpu_is_not_it(self):
        for args, want in (
            ((95, 9, 1, 2), ""), ((40, 9, 4, 2), " memory"), ((40, 900, 1, 2), " load"),
            ((70, 9, 2, 1), ""), ((20, 9, 2, 1), " memory"), ((70, 9, 4, 2), " memory"), ((20, 90, 1, 1), " load"), ((20, 1, 1, 0), ""),
        ):
            self.assertEqual(self.lb.why(*args), want, args)

    def test_no_repos_says_what_to_do(self):
        self.load(repos=[f"{self.base}/nowhere/*"])
        self.assertIn("No Git repos found", self.menu())

    def test_a_row_shows_only_while_it_applies(self):
        self.only_this_worktree()
        self.load_health(0)
        menu = self.menu()
        self.assertIn("Delete worktree…", menu)
        for text in ("Pause", "Stop", "Resume", "Working now", "Worth", "See what uses", "simulator"):
            self.assertNotIn(text, menu)
        self.server()
        menu = self.menu()
        self.assertIn("Pause what it runs", menu)
        self.assertNotIn("Delete worktree…", menu, "it would refuse")
        self.load_health(1)
        self.assertIn("See what uses the CPU", self.menu())

    def only_this_worktree(self):
        """Leaves out whatever else this Mac is running."""
        find = self.lb.find_jobs
        self.lb.find_jobs = lambda procs: [job for job in find(procs) if job[1].tree == self.tree]
        self.lb.simulators = lambda procs: []

    def load_health(self, level, pressure=1):
        self.lb.health = lambda procs: (10, 3, pressure, level)

    def test_every_row_with_nothing_to_click_is_gray(self):
        self.server()
        self.load_health(1, pressure=2)
        for line in self.menu().splitlines()[2:]:
            if line.strip("-") and "bash=" not in line and "href=" not in line:
                has_side_menu = 'refresh="true"' in line or "Memory is" in line
                self.assertTrue("color=" in line or has_side_menu, line)

    def test_a_busy_mac_offers_the_heaviest_worktree_even_in_use(self):
        self.server()
        self.quiet(1)
        self.lb.hanging = lambda procs: []  # The clock above ages this Mac's real jobs too.
        app, _, rows, _ = self.lb.gather()
        row = next(row for row in rows if row["tree"] == self.tree)
        row["mine"][0].cpu = 40 * self.lb.CORES
        row["cpu"] = 40 * self.lb.CORES
        for level, want in ((0, []), (1, [("pause", "in use · 40%")])):
            self.load_health(level)
            self.assertEqual([(p["verb"], p["why"]) for p in self.lb.quick_picks(app, rows)], want)

    def test_worth_pausing_says_when_pushes_are_the_load(self):
        self.slow_push()
        self.only_this_worktree()
        self.load_health(1)
        self.assertIn("Nothing. A push is using the Mac", self.menu())

    def test_the_load_bar_has_one_width_and_names_normal(self):
        for times in (0, 0.5, 1, 2.4, 4, 11):
            self.assertEqual(self.lb.gauge(times).count(" "), 36, times)
        self.assertEqual([part.count(" ") for part in self.lb.gauge(2.4).split("\033[")], [0, 9, 13, 14, 0])
        cores = self.lb.CORES
        for load, want in ((cores * 0.5, "· normal ("), (cores * 7, "7.0× normal"), (cores * 12, "12× normal")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.lb.load_bar(load)
            self.assertIn(want, out.getvalue())

    def test_a_command_can_wait_for_a_busy_mac(self):
        self.load(commands=[{"label": "Tidy", "run": ["true"], "on": "menu", "busy": True}])
        for level in (0, 1):
            self.load_health(level)
            self.assertEqual("Tidy" in self.menu(), bool(level))

    def test_the_examples_load(self):
        examples = {}
        for name in ("ports", "template"):
            with open(f"{ROOT}/examples/{name}.py") as f:
                examples[name] = f.read()
        with open(f"{ROOT}/examples/config.json") as f:
            settings = json.load(f)
        self.load(addons=examples, **{**settings, "repos": [self.repo]})
        with socket.socket() as free:
            free.bind(("", 0))
            port = 20000 + free.getsockname()[1] % 20000  # A helper's port would be left out.
        self.start("/usr/bin/python3", "-m", "http.server", str(port))
        menu = self.menu()
        self.assertNotIn("⚠️", menu)
        self.assertRegex(menu, r"Open localhost:\d+ \| href=\"http://localhost:\d+\"")


if __name__ == "__main__":
    unittest.main()
