"""Lanes: several runs at once, which never work on the same repo or task."""

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import egress  # noqa: E402
import remote  # noqa: E402
import runner as R  # noqa: E402
import wire as W  # noqa: E402

NOW = dt.datetime(2026, 12, 25, 1, 20, tzinfo=dt.UTC)
PICK = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import runner as R
r = object.__new__(R.Runner)
r.state, r.readonly, r.lane = Path(sys.argv[2]), False, sys.argv[3]
r.logs = r.state / "logs"
r.forget_continues = r.apply_starts = lambda: None
r.note_sweep = lambda task: None
r.away = lambda name: ""
r.let_better_pick = lambda: None
r.take_back = lambda: None  # no lane holds its lock here
def choose():
    for repo in ("o/a", "o/b"):
        if not r.busy("code", repo):
            time.sleep(0.002)  # long enough for another lane to choose the same, if it could
            return R.Task("code", f"{r.lane}-{repo[-1]}", repo)
r.choose_task = choose
for _ in range(40):
    if task := r.next_task(set()):
        mine = r.state / f"working-{task.repo[-1]}"
        mine.mkdir()  # fails if another lane is at work on it
        time.sleep(0.002)
        mine.rmdir()
        r.release()
"""


def issue(number, repo="o/app", *labels):
    return {
        "number": number,
        "title": f"Issue {number}",
        "body": f"repo: {repo}",
        "labels": [{"name": n} for n in labels],
    }


class Lanes(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.local, self.big = self.make("local"), self.make("big-pc")

    def make(self, lane):
        r = object.__new__(R.Runner)
        r.args = argparse.Namespace(dry_run=False, pr=None, task=None, lane=lane, switch_store=None)
        r.lane, r.home, r.state, r.readonly = lane, self.home, self.home, False
        r.logs, r.work, r.data = self.home / "logs", self.home / "work", self.home / "queue-data"
        r.started, r.owner, r.bot = R.utcnow(), "octo-owner", "octo-bot"
        r.cfg = {"limits": {}, "claude": {"image": "img"}, "container": {"cpus": 1, "memory": "1g", "pids_limit": 9}}
        r.now = lambda: NOW
        r.forget_continues = r.let_better_pick = lambda: None
        r.note_sweep = lambda task: None
        r.repo_cfg = lambda repo: {}
        r.ntfy = mock.Mock()
        if lane != "local":  # it has joined, and is there
            self.join(r.hub, lane)
        return r

    def join(self, hub, name, **more):
        W.write_json(hub.folder / "runners.json", {n: {} for n in {*hub.names(), name}})
        hub.saw(name, {"protocol": W.PROTOCOL, "boot": "one", **more})

    @contextlib.contextmanager
    def running(self, r):
        with open(self.home / "lock", "w") as shared, open(r.lane_lock(), "w") as own:
            fcntl.flock(shared, fcntl.LOCK_SH)
            fcntl.flock(own, fcntl.LOCK_EX)
            yield

    def task(self, repo="o/app", number=1, kind="code"):
        return R.Task(kind, f"i{number}", repo, issue=issue(number, repo or ""))

    def claims(self):
        return json.loads((self.home / R.CLAIMS_FILE).read_text())


class Claims(Lanes):
    def test_processes_never_work_on_the_same_repo(self):
        bin_dir = str(Path(R.__file__).parent)
        procs = [subprocess.Popen([sys.executable, "-c", PICK, bin_dir, str(self.home), n]) for n in "xyz"]
        self.assertEqual([p.wait(60) for p in procs], [0, 0, 0])

    def test_what_another_lane_works_on_is_busy(self):
        self.big.claim(self.task("o/App", 7))
        self.assertEqual(self.local.busy("code", "o/app"), "")  # a pick goes by what it saw when it began
        self.assertTrue(self.local.see_claims())
        self.assertEqual(self.local.busy("code", "o/app"), "runner big-pc works on o/app")
        self.assertEqual(self.local.busy("research", None, [7]), "runner big-pc works on it")
        self.assertEqual(self.local.busy("code", "o/other", [8]), "")
        self.big.see_claims()
        self.assertEqual(self.big.busy("code", "o/app", [7]), "")  # its own

    def test_work_without_a_repo_keeps_no_other_waiting(self):
        self.big.claim(R.Task("dream", "dream-1", None))
        self.local.see_claims()
        self.assertEqual(self.local.busy("research", None, [3]), "")
        self.assertTrue(self.local.busy("dream", None))

    def test_a_claimed_repo_is_not_routed(self):
        self.big.claim(self.task())
        self.local.see_claims()
        push = R.Task("workflow-push", "i2", "o/app", issue=issue(2))  # needs no CLI
        self.assertFalse(self.local.routed(push, NOW))
        self.big.release()
        self.local.see_claims()
        self.assertTrue(self.local.routed(push, NOW))

    def test_what_was_read_before_another_lane_finished_is_read_again(self):
        r = self.local
        self.assertFalse(r.see_claims())
        for change in (lambda: self.big.claim(self.task()), self.big.release):
            r._pr_scan, r._open_pr_cache, r._open_issue_cache = {"o/app": []}, {"o/app": []}, []
            change()
            self.assertTrue(r.see_claims())
            self.assertEqual((r._pr_scan, r._open_pr_cache, r._open_issue_cache), ({}, {}, None))
            self.assertFalse(r.see_claims())

    def test_a_bundle_claims_all_its_issues(self):
        task = self.task()
        task.bundle = [issue(5), issue(6)]
        self.local.claim(task)
        self.assertEqual(self.claims()["local"]["numbers"], [1, 5, 6])

    def test_a_read_only_run_claims_nothing(self):
        self.local.readonly = True
        self.local.claim(self.task())
        self.assertFalse((self.home / R.CLAIMS_FILE).exists())


class Picking(Lanes):
    def test_others_may_pick_while_a_default_branch_is_tested(self):
        """And the pick starts over if they did."""
        r, seen = self.local, []

        def choose():
            seen.append(r.busy("code", "o/other"))
            if len(seen) == 1:
                with r.not_picking(self.task("o/app", 1)):
                    self.big.choose_task = lambda: self.task("o/other", 2)
                    self.big.next_task(set())  # would hang if the lock were still held
                    self.assertTrue(self.big.repo_claimed("o/app"))
            return self.task("o/third", 3)

        r.choose_task = choose
        with self.running(self.big):
            self.assertEqual(r.next_task(set()).repo, "o/third")
        self.assertEqual(seen, ["", "runner big-pc works on o/other"])
        self.assertEqual(self.claims()["local"]["repo"], "o/third")

    def test_nothing_to_do_or_a_crash_leaves_no_claim(self):
        r = self.local

        def choose(fail):
            with r.not_picking(self.task()):
                pass
            if fail:
                raise RuntimeError
            return None

        r.choose_task = lambda: choose(False)
        self.assertIsNone(r.next_task(set()))
        self.assertNotIn("task", self.claims()["local"])
        r.choose_task = lambda: choose(True)
        with self.assertRaises(RuntimeError):
            r.next_task(set())
        self.assertNotIn("task", self.claims()["local"])

    def test_ids_differ_from_another_lanes(self):
        folder = self.local.logs / f"{R.utcnow():%Y-%m-%d}" / "i1"
        folder.mkdir(parents=True)
        self.local.choose_task = self.task
        self.assertEqual(self.local.next_task(set()).id, "i1")  # the folder can be from the default branch's tests
        (folder / "prompt.md").touch()
        self.assertEqual(self.local.next_task(set()).id, "i1-2")

    def test_recovery_leaves_another_lanes_task_alone(self):
        for r, number in ((self.local, 1), (self.big, 2)):
            r.claim(self.task(f"o/{number}", number))
        r = self.local
        r._tasks = mock.Mock()
        r._tasks.find.return_value = [issue(1), issue(2), issue(3)]
        r.comment, r.set_state = mock.Mock(), mock.Mock()
        r.see_claims()
        r.recover_stale()
        self.assertEqual([c.args[0]["number"] for c in r.set_state.call_args_list], [1, 3])


class OtherRunners(Lanes):
    def setUp(self):
        super().setUp()
        for r in (self.local, self.big):
            r._tasks = mock.Mock()
            r.comment, r.set_state, r.labelled_by_owner = mock.Mock(), mock.Mock(), mock.Mock()
            r.labelled_by_owner.return_value = {"event": "labeled"}

    def chosen(self, *names):
        task = self.task()
        task.issue = issue(1, "o/app", *(f"runner:{n}" for n in names))
        return task

    def test_where_the_work_runs(self):
        self.big.secrets = self.local.secrets = self.home
        self.assertIs(self.local.executor, self.local.local)
        self.assertIsInstance(self.big.executor, remote.RemoteExecutor)
        self.assertEqual(self.big.executor.name, "big-pc")

    def test_away(self):
        r, hub = self.local, self.big.hub
        self.assertEqual((r.away("local"), r.away("big-pc"), r.away("other")), ("", "", "not set up"))
        self.join(hub, "old", protocol=W.PROTOCOL + 1)
        self.assertEqual(r.away("old"), "on another version")
        with mock.patch.object(W, "ONLINE_S", -1):
            self.assertEqual(r.away("big-pc"), "offline")
            self.assertIsNone(self.big.next_task(set()))

    def test_a_runner_that_needs_a_login(self):
        task = self.task()
        self.big.unfit(task, "claude", "Claude Code needs a new login there")
        self.big.unfit(task, "claude", "Claude Code needs a new login there")
        self.big.ntfy.assert_called_once()
        self.assertIn("big-pc can't work: Claude Code needs a new login", task.lost)
        self.assertEqual(self.local.away("big-pc"), "Claude Code needs a new login there")
        self.big.limit_reached(task, "login")  # the login here is another one
        self.assertFalse((self.home / "cooldown.json").exists())
        self.big.hub.saw("big-pc", {"boot": "two"})
        self.assertEqual(self.local.away("big-pc"), "")
        self.big.hub.saw("big-pc", {"boot": "one"})
        with mock.patch.object(R, "UNFIT_FOR", dt.timedelta(0)):
            self.assertEqual(self.local.away("big-pc"), "")
        self.big.fit("claude")
        self.assertEqual(self.local.away("big-pc"), "")

    def test_a_new_login_counts_at_once(self):
        now = R.utcnow().timestamp()
        self.big.unfit(self.task(), "claude", "Claude Code needs a new login there")
        login = {"hint": "Run this there:", "command": "log in"}
        for changed, works in ((now - 100, False), (now + 100, True)):
            self.big.hub.saw(
                "big-pc", {"health": {"problems": [], "logins": {"claude": {"changed": changed, **login}}}}
            )
            self.assertEqual(self.local.away("big-pc") == "", works)
            found = [(p["id"], p["cli"], p["command"]) for p in self.local.problems("big-pc")]
            self.assertEqual(found, [] if works else [("login", "claude", "log in")])

    def test_a_new_login_on_the_server_counts_at_once(self):
        self.two_clis()
        now = R.utcnow()
        held = {"until": (now + dt.timedelta(hours=1)).isoformat(), "reason": R.load_clis().routing.LOGIN_ENDED}
        for at, works in ((now + dt.timedelta(minutes=1), False), (now - dt.timedelta(minutes=1), True)):
            self.local.write_json("cooldown.json", {**held, "at": at.isoformat()})
            self.assertEqual(self.local.cooldown("claude", now) is None, works)
            self.assertEqual(self.local.problems("local") == [], works)

    def test_a_runner_that_is_off_says_how_to_start_it(self):
        self.big.hub.saw("big-pc", {"health": {"restart": "start it", "log": "read it", "problems": [{"id": "disk"}]}})
        with mock.patch.object(W, "ONLINE_S", -1):
            self.assertEqual(
                [(p["id"], p["command"]) for p in self.local.problems("big-pc")], [("offline", "start it\nread it")]
            )

    def test_each_new_problem_is_told_once(self):
        disk = {"id": "disk", "cli": "", "text": "full", "hint": "", "command": ""}
        with mock.patch("admin.keep_health"):
            for problems, told in (
                ([], 0),
                ([disk], 1),
                ([disk], 1),
                ([disk, {**disk, "id": "git"}], 2),
                ([], 2),
                ([disk], 3),
            ):
                self.big.hub.saw("big-pc", {"health": {"problems": problems}})
                self.local.look_at_health()
                self.assertEqual(self.local.ntfy.call_count, told)

    def try_out(self, r, run, cli="claude"):
        """What a test of a CLI comes to. `run`: what the container does with its stream."""
        r.write_json(R.CLI_TESTS_FILE, {cli: {r.lane: {"asked_at": R.utcnow().isoformat()}}})
        r._executor = r._local = mock.Mock()
        r._local.run_agent.side_effect = run
        r.secrets, r.app, r.note_call = self.home / "secrets", Path(R.__file__).resolve().parents[2], mock.Mock()
        r.test_clis()
        self.assertEqual(r.tests_due(), [])
        self.assertEqual(list(r.work.iterdir()) if r.work.exists() else [], [])
        return R.cli_test(r.read_json(R.CLI_TESTS_FILE, {})[cli][r.lane], R.utcnow())

    def test_trying_a_cli(self):
        self.two_clis()
        X = R.load_executor()

        def answers(job, folders, stream):
            self.assertTrue(job.read_only)
            stream.write_text('{"type": "assistant", "message": {"content": []}}\n{"type": "result", "result": "OK"}\n')
            return X.AgentRun(0, "", False, None)

        for r in (self.local, self.big):
            self.assertEqual(self.try_out(r, answers)["state"], "works")
        self.big.note_unfit("claude", "x")
        self.try_out(self.big, answers)
        self.assertEqual(self.big.unfit_clis("big-pc"), {})
        got = self.try_out(self.big, R.load_clis().LoginError("no login"))
        self.assertEqual((got["state"], got["text"]), ("failed", "no login"))
        self.assertTrue(got["command"])
        got = self.try_out(self.big, lambda *a: X.AgentRun(3, "boom\x1b", False, None))
        self.assertEqual((got["state"], got["text"]), ("failed", "boom"))
        got = self.try_out(self.local, AssertionError("not reached"), "codex")  # it has no login here
        self.assertEqual(got["state"], "failed")
        self.local._local.run_agent.assert_not_called()

    def test_a_test_waits_for_its_runner(self):
        asked = {"asked_at": R.utcnow().isoformat()}
        self.big.write_json(R.CLI_TESTS_FILE, {"claude": {"big-pc": asked}, "nope": {"big-pc": asked}})
        self.big.test_cli = mock.Mock()
        with mock.patch.object(W, "ONLINE_S", -1):
            self.big.test_clis()
        self.big.test_cli.assert_not_called()
        self.assertEqual((self.big.tests_due(), self.local.tests_due()), (["claude"], []))
        self.assertEqual(R.cli_test(asked, R.utcnow() + R.CLI_TEST_WAITS * 2)["state"], "failed")

    def two_clis(self):
        """Claude and Codex are on, and only Claude has a login on the server."""
        secrets = self.home / "secrets"
        secrets.mkdir(exist_ok=True)
        (secrets / "claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n")
        on = {name: {"enabled": True, "version": "1.2.3", "model": "m"} for name in ("claude", "codex")}
        for r in (self.local, self.big):
            r.home, r.secrets = self.home, secrets
            r.cfg = {**r.cfg, "cli": {"order": ["codex", "claude"], **on}}

    def own_server(self, answers=True, **more):
        """OpenCode with the owner's own model server, next to Claude."""
        self.two_clis()
        own = {"url": "http://192.0.2.10:11434/v1", "context": 65536}
        section = {"enabled": True, "auth": "none", "version": "1.2.3", "model": "ollama/m", "server": own, **more}
        for r in (self.local, self.big):
            r.cfg["cli"] = {"order": ["opencode", "claude"], "claude": r.cfg["cli"]["claude"], "opencode": section}
        server = R.load_clis().server
        server._known.clear()
        self.addCleanup(server._known.clear)
        patch = mock.patch.object(
            server.socket, "create_connection", side_effect=None if answers else OSError("no route")
        )
        patch.start()
        self.addCleanup(patch.stop)

    def test_one_task_at_a_time_on_a_model_server(self):
        self.own_server()
        task = self.task("o/app", 1)
        task.cli = "opencode"
        self.big.claim(task)
        self.assertEqual(self.local.may_use(["opencode", "claude"], 3, NOW), "opencode")  # not seen yet
        self.local.see_claims()
        self.assertEqual(self.local.may_use(["opencode", "claude"], 3, NOW), "claude")
        self.assertEqual(self.local.may_use(["opencode"], 3, NOW), "")
        for r in (self.local, self.big):
            r.cfg["cli"].pop("claude")
        self.assertEqual(self.local.may_use(["opencode"], 3, NOW), "")  # also if it is the only one
        self.big.release()
        self.local.see_claims()
        self.assertEqual(self.local.may_use(["opencode"], 3, NOW), "opencode")

    def test_a_model_server_that_is_away(self):
        self.own_server(answers=False)
        self.assertEqual(self.local.usable(NOW), ["claude"])
        self.assertIn("model server", self.local.blocked("opencode", R.utcnow()))
        self.assertEqual(self.big.usable(NOW), ["opencode", "claude"])  # it may reach it
        down = {"id": "server", "cli": "opencode", "text": "away", "hint": "", "command": ""}
        self.join(self.big.hub, "big-pc", health={"problems": [down], "logins": {}})
        self.assertEqual(self.big.usable(NOW), ["claude"])
        self.assertEqual([p["id"] for p in self.local.problems("big-pc")], ["server"])
        self.join(self.big.hub, "big-pc", health={"problems": [], "logins": {}})
        self.assertEqual(self.big.usable(NOW), ["opencode", "claude"])
        self.big.unfit(self.task(), "opencode", "OpenCode's model server doesn't answer there")
        self.assertEqual(self.big.usable(NOW), ["claude"])
        with mock.patch.object(R, "utcnow", return_value=R.utcnow() + R.SERVER_AGAIN):
            self.assertEqual(self.big.usable(NOW), ["opencode", "claude"])

    def test_a_model_server_that_went_away_is_no_failure_of_the_task(self):
        self.own_server()
        X, cli = R.load_executor(), R.load_clis().get("opencode")
        done = X.AgentRun(1, 'level=ERROR error="Cannot connect to API: ECONNREFUSED"', False, None)
        self.assertEqual(self.local.ended(cli, done, "", None), ("usage_limit", "server"))
        self.local.set_cooldown("server", R.utcnow(), "opencode")
        self.assertEqual(self.local.cooldown("opencode", R.utcnow())["reason"], R.load_clis().routing.SERVER_DOWN)
        self.assertEqual([p["id"] for p in self.local.problems("local")], ["server"])
        self.local.ntfy.assert_called_once_with({"kind": "needs_you"})
        self.local.cfg["cli"]["opencode"].update(auth="subscription")
        self.assertIsNone(self.local.cooldown("opencode", R.utcnow()))  # that was about the server

    def test_trying_a_cli_with_a_model_server(self):
        self.own_server()
        X = R.load_executor()

        def answers(job, folders, stream):
            self.assertTrue(job.server)
            self.assertEqual(job.timeout_s, R.SERVER_TEST_TIMEOUT_S)
            self.assertIn("192.0.2.10:11434", job.egress.lan)
            self.assertEqual(R.load_clis().server.read(folders.cfg)["model"], "ollama/m")
            return X.AgentRun(1, "level=ERROR Cannot connect to API", False, None)

        for r in (self.local, self.big):
            r.cfg["egress"] = {"mode": "block"}
            got = self.try_out(r, answers, "opencode")
            self.assertEqual((got["state"], got["text"]), ("failed", "OpenCode's model server doesn't answer."))
            self.assertIn("Is that computer on", got["hint"])

    def test_the_longest_time_a_task_may_take(self):
        self.own_server(task_timeout_min=360)
        self.assertEqual(self.local.longest_min(), 360)

    def test_each_runner_has_its_own_logins(self):
        self.two_clis()
        self.assertEqual(self.local.usable(NOW), ["claude"])
        self.assertEqual(self.big.usable(NOW), ["codex", "claude"])  # what the server lacks says nothing about it
        self.big.unfit(self.task(), "codex", "Codex needs a new login there")
        self.assertEqual(self.big.usable(NOW), ["claude"])
        self.assertEqual(self.local.away("big-pc"), "")  # it still works, with the other one
        self.big.unfit(self.task(), "claude", "Claude Code needs a new login there")
        self.assertEqual(
            self.local.away("big-pc"), "Codex needs a new login there; Claude Code needs a new login there"
        )
        self.big.fit("codex")
        self.assertEqual((self.local.away("big-pc"), self.big.usable(NOW)), ("", ["codex"]))

    def test_the_lane_goes_on_with_another_cli(self):
        self.two_clis()
        big, did = self.big, []
        for name in ("renew_reviews", "import_metrics", "prune_work", "sync_all", "take_back", "see_claims"):
            setattr(big, name, mock.Mock())
        for name in ("recover_stale", "release", "pull_queue", "load_config"):
            setattr(big, name, mock.Mock())
        for name in ("wrong_store", "stop_asked", "code_changed", "sync_due"):
            setattr(big, name, mock.Mock(return_value=False))
        big.args.once = big.args.no_publish = False

        def next_task(ran):
            task = self.task()
            task.cli = big.usable(NOW)[0]
            return task if len(did) < 5 else None

        def execute(task):
            did.append(task.cli)
            big.unfit(task, task.cli, f"{task.cli} needs a new login there")
            return R.LOST

        big.next_task, big.execute = next_task, execute
        big.run_loop()
        self.assertEqual(did, ["codex", "claude"])  # and then it stops, as nothing is left

    def test_a_label_for_a_cli_without_a_login(self):
        """The task waits for it, and doesn't go to another one."""
        self.two_clis()
        task = self.task()
        task.issue = issue(1, "o/app", "cli:codex")
        self.assertEqual(self.local.cli_label(task), "codex")
        self.local.repo_is_public = lambda repo: True
        self.assertFalse(self.local.routed(task, NOW))

    def test_a_login_that_ended_here_holds_only_this_machine(self):
        self.two_clis()
        held = {"until": (R.utcnow() + dt.timedelta(hours=1)).isoformat()}
        for reason, there in ((R.load_clis().routing.LOGIN_ENDED, False), ("session usage limit", True)):
            self.local.write_json("cooldown.json", {**held, "reason": reason})
            with self.subTest(reason):
                self.assertTrue(self.local.cooldown("claude", R.utcnow()))
                self.assertEqual(bool(self.big.cooldown("claude", R.utcnow())), there)
        self.local.write_json("cooldown.json", {**held, "reason": R.load_clis().routing.LOGIN_ENDED})
        self.assertFalse(self.big.works_here("claude", R.utcnow()))  # memory files are done on the server

    def test_a_note_from_before_there_was_one_for_each_cli(self):
        old = {"big-pc": {"why": "x", "boot": "one", "at": R.utcnow().isoformat()}}
        self.local.write_json(R.UNFIT_FILE, old)
        self.assertEqual(self.local.away("big-pc"), "")
        self.big.unfit(self.task(), "claude", "y")
        self.assertEqual(list(self.local.read_json(R.UNFIT_FILE, {})["big-pc"]), ["claude"])

    def test_a_task_for_one_runner(self):
        self.assertEqual(self.local.elsewhere(self.task()), "")
        task = self.chosen("big-pc")
        self.assertEqual(self.big.elsewhere(task), "")
        self.assertEqual(self.local.elsewhere(task), "goes to runner big-pc")
        self.assertFalse(self.local.routed(task, NOW))
        with mock.patch.object(W, "ONLINE_S", -1):
            self.assertEqual(self.local.elsewhere(task), "waits for runner big-pc (offline)")
        self.assertEqual(self.local.elsewhere(self.chosen("nas")), "waits for runner nas (not set up)")
        self.assertEqual(self.big.elsewhere(self.chosen("local")), "goes to runner local")
        push = R.Task("workflow-push", "i1", "o/app", issue=task.issue)
        self.assertEqual(self.local.elsewhere(push), "")

    def test_a_long_wait_is_told_once(self):
        r, start = self.local, R.utcnow()
        r.emit = mock.Mock()

        def note(hours, waits, unsure=()):
            with mock.patch.object(R, "utcnow", return_value=start + dt.timedelta(hours=hours)):
                r.note_waits(set(waits), set(unsure))
            return [c.kwargs["number"] for c in r.emit.call_args_list]

        self.assertEqual(note(0, {1, 2}), [])
        self.assertEqual(note(20, {2}, {1}), [])  # 1 waits for its repo just now
        self.assertEqual(note(25, {1}), [1])  # 2 doesn't wait any more
        self.assertEqual(note(50, {1, 2}), [1])
        self.assertEqual(note(75, {1, 2}), [1, 2])
        note(76, ())
        self.assertEqual(json.loads((self.home / R.WAITS_FILE).read_text()), {})

    def test_the_order_set_in_the_dashboard_comes_first(self):
        self.local.cfg["runners"] = {"order": ["big-pc", "local"]}
        self.assertEqual(self.local.runners(), ["big-pc", "local"])
        W.write_json(self.home / R.ORDER_FILE, {"order": ["local", "gone"]})
        self.assertEqual(self.local.runners(), ["local", "big-pc"])

    def test_only_the_owners_label_counts(self):
        self.local.labelled_by_owner.return_value = None
        self.assertEqual(self.local.elsewhere(self.chosen("big-pc")), "")

    def test_a_repo_for_some_runners(self):
        for names, here in (("big-pc", False), (["big-pc", "local"], True), ([], True)):
            self.local.repo_cfg = lambda repo, names=names: {"runner": names}
            self.assertEqual(not self.local.elsewhere(self.task()), here)
        self.local.repo_cfg = lambda repo: {"runner": "big-pc"}
        self.assertEqual(self.local.elsewhere(self.chosen("local")), "")  # the label comes first

    def test_a_kind_of_task_for_one_runner(self):
        self.local.cfg["runners"] = {"kinds": {"code": "big-pc"}}
        self.assertEqual(self.local.elsewhere(self.task()), "goes to runner big-pc")
        self.assertEqual(self.local.elsewhere(self.chosen("local")), "")
        self.local.repo_cfg = lambda repo: {"runner": "local"}
        self.assertEqual(self.local.elsewhere(self.task()), "")

    def test_paused(self):
        task = self.task()
        (self.home / "pause-runner-local").touch()
        self.assertEqual(self.local.elsewhere(task), "left to another runner: local is paused")
        self.assertEqual(self.local.elsewhere(self.chosen("local")), "waits for runner local (paused)")
        self.assertEqual(self.big.elsewhere(task), "")
        self.assertEqual(self.local.elsewhere(R.Task("workflow-push", "i1", "o/app")), "")
        self.assertEqual(self.big.elsewhere(R.Task("memory", "m1", "")), "runner local is paused")
        (self.home / "pause-runner-big-pc").touch()
        self.assertEqual(self.big.away("big-pc"), "paused")
        self.assertIsNone(self.big.next_task(set()))

    def test_the_larger_one_picks_first(self):
        self.assertEqual(self.local.runners(), ["big-pc", "local"])  # equals: the server comes last
        for settings, first in (
            ({"order": ["local"]}, "local"),
            ({"local": {"cpus": "8"}}, "local"),
            ({"big-pc": {"memory": "8g"}}, "big-pc"),
        ):
            self.local.cfg["runners"] = settings
            self.assertEqual(self.local.runners()[0], first, settings)
        del self.local.cfg["runners"]
        with mock.patch.object(R.time, "sleep") as sleep:
            sleep.side_effect = lambda s: self.local.write_json(R.CLAIMS_FILE, {"big-pc": {"task": "i1"}})
            R.Runner.let_better_pick(self.local)  # its lane starts in a moment, and then has a task
            sleep.assert_called_once()
            R.Runner.let_better_pick(self.big)
            sleep.assert_called_once()
            self.local.write_json(R.CLAIMS_FILE, {})
            self.local.started -= dt.timedelta(minutes=5)
            R.Runner.let_better_pick(self.local)  # its lane found nothing and ended
            sleep.assert_called_once()
            with open(self.home / "lane-big-pc.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with mock.patch.object(R, "BETTER_FIRST_S", 0):  # never longer than this
                    R.Runner.let_better_pick(self.local)
                sleep.assert_called_once()
                R.Runner.let_better_pick(self.local)
                self.assertEqual(sleep.call_count, 2)

    def test_what_a_task_may_use_there(self):
        self.local.cfg["runners"] = {"big-pc": {"cpus": "8", "memory": "16g", "task_timeout_min": 120}}
        here, there = self.local.limits(), self.local.limits(runner="big-pc")
        self.assertNotEqual(here, there)
        self.assertIn("8", str(there))
        self.assertIn("16g", str(there))

    def test_two_losses(self):
        task = self.task()
        for times in (1, 2):
            self.assertEqual(self.big.elsewhere(task), "")
            self.assertEqual(self.big.note_lost(self.big.lost_key(task), "big-pc"), times)
        self.assertIn("went away 2 times", self.big.elsewhere(task))
        self.assertEqual(self.local.elsewhere(task), "")
        self.assertEqual(self.big.elsewhere(self.chosen("big-pc")), "")
        self.local.forget_lost(task)
        self.assertEqual(self.big.elsewhere(task), "")

    def test_what_a_stopped_lane_worked_on_goes_back(self):
        self.big.claim(self.task("o/app", 2))
        self.local.claim(self.task("o/other", 1))
        W.write_json(self.home / R.UI_FILE, {"runs": {"big-pc": {"run": {"pid": 1}, "task": {"id": "i2"}}}})
        find = self.local._tasks.find
        find.return_value = [issue(1), issue(2), issue(3)]
        with self.running(self.big):
            self.local.take_back()
        find.assert_not_called()
        self.local.take_back()
        self.assertEqual(
            [(c.args[0]["number"], c.args[1]) for c in self.local.set_state.call_args_list], [(2, "ready")]
        )
        self.assertNotIn("task", self.claims()["big-pc"])
        self.assertEqual(self.claims()["local"]["numbers"], [1])
        self.assertIsNone(self.local.read_json(R.UI_FILE, {})["runs"]["big-pc"]["task"])
        self.assertEqual(self.local.read_json(R.LOST_FILE, {}), {"#2": {"big-pc": 1}})
        self.local.take_back()
        find.assert_called_once()

    def test_a_lane_takes_back_its_own_at_its_start(self):
        self.big._tasks.find.return_value = [issue(2)]
        for state in ("ready", "ready", "blocked"):  # the third time only because the owner chose the runner
            self.big.claim(self.task("o/app", 2))
            with self.running(self.big):
                self.big.take_back()
                self.assertIn("task", self.claims()["big-pc"])
                self.big.take_back(own=True)
            self.assertEqual(self.big.set_state.call_args.args[1], state)

    def test_the_end_of_a_task_whose_runner_went_away(self):
        r = self.big
        r.task_started = r.bundle_start = mock.Mock()
        r.run_log, r.bundle_finish, r.record_rotation = mock.Mock(), mock.Mock(), mock.Mock()
        r.open_pr_now = lambda issue: None
        r.burn_interrupted = mock.Mock()
        r._execute = mock.Mock(side_effect=R.RunnerGone("Runner big-pc stopped answering."))
        task = self.task()
        task.burn = "b1"
        with mock.patch.object(r, "cooldown", return_value=None, create=True):
            self.assertEqual(r.execute(task), R.LOST)
        self.assertEqual([c.args[1] for c in r.set_state.call_args_list], ["in-progress", "ready"])
        self.assertIn("stopped answering. Back in the queue", r.comment.call_args.args[1])
        self.assertEqual(r.run_log.call_args.args[1], R.LOST)
        r.burn_interrupted.assert_not_called()
        r.record_rotation.assert_not_called()
        events = [json.loads(line) for line in (self.home / R.EVENTS_FILE).read_text().splitlines()]
        self.assertEqual([e["runner"] for e in events if e["kind"] == "runner_lost"], ["big-pc"])
        self.assertEqual([r.task_info(t)["runner"] for t in (task, R.Task("memory", "m1", ""))], ["big-pc", "local"])


class Sync(Lanes):
    def setUp(self):
        super().setUp()
        for r in (self.local, self.big):
            r.safe_pr_actions, r.safe_chat, r.sync_now = mock.Mock(), mock.Mock(), mock.Mock()

    def test_one_lane_at_a_time(self):
        with self.big.state_lock("sync"):
            self.assertFalse(self.local.sync_all())
        self.local.sync_now.assert_not_called()
        self.local.safe_chat.assert_called_once()  # the owner's messages don't wait
        self.assertTrue(self.local.sync_all())
        self.local.sync_now.assert_called_once()

    def merge(self, branch="agent/12-x", memory=False):
        r, head = self.local, "a" * 40
        r.gh_write, r.pr_comment = mock.Mock(), mock.Mock()
        r.repo_cfg = lambda repo: {"auto_merge": "low"}
        r.automerge_cfg = lambda: {}
        r.owner_only = lambda repo, path: False
        r.is_memory_pr = lambda repo, b: memory
        r.is_memory = lambda repo, path: memory
        r.held_for_pr = lambda *a: None
        r.continue_prs = lambda: {}
        r.stopped = lambda now: None
        pr = {
            "number": 4,
            "headRefOid": head,
            "headRefName": branch,
            "files": [{"path": "memory/LESSONS.md"}],
            "createdAt": "2026-12-01T00:00:00Z",
        }
        records = {"o/app#4": {"head": head, "since": "2026-12-20T00:00:00+00:00"}}
        with mock.patch.object(R, "auto_merge_block", return_value=""):
            got = r.auto_merge_step("o/app", pr, "low", "code", "success", {}, {}, [], records)
        self.assertEqual(bool(records), got[0] != "merged")  # a wait keeps the quiet time
        return got[0]

    def test_nothing_merges_in_a_claimed_repo(self):
        self.big.claim(self.task())
        self.assertEqual(self.merge(), "")
        self.local.gh_write.assert_not_called()
        self.big.release()
        self.assertEqual(self.merge(), "merged")

    def test_lessons_are_not_merged_while_more_are_added(self):
        with self.big.state_lock("lessons"):
            self.assertEqual(self.merge("agent/memory-1", memory=True), "")
        self.assertEqual(self.merge("agent/memory-1", memory=True), "merged")


class Locks(Lanes):
    def run_main(self, r):
        r.ui = r.run_started = lambda *a, **k: None
        r.run_loop = mock.Mock(return_value=0)
        with contextlib.suppress(AttributeError):
            r.main()
        return r.run_loop.called

    def test_a_lane_runs_once_but_next_to_others(self):
        with self.running(self.big):
            self.assertTrue(self.run_main(self.local))
            self.assertFalse(self.run_main(self.make("big-pc")))

    def test_moving_the_tasks_needs_every_lane_idle(self):
        self.local.args.switch_store = "local"
        self.local.switch_store = mock.Mock(return_value=0)
        with self.running(self.big), self.assertRaisesRegex(R.RunnerError, "in progress"):
            self.local.main()
        self.local.main()
        self.local.switch_store.assert_called_once()

    def test_no_lane_starts_during_an_update(self):
        with open(self.home / "lock", "a") as lock:  # admin.py idle()
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse(self.run_main(self.local))

    def test_a_stop_reaches_the_lanes_that_ran_when_it_was_asked(self):
        stop = self.home / R.STOP_FILE
        self.assertFalse(self.local.stop_asked())
        stop.touch()
        asked = self.local.started.timestamp() + 5
        os.utime(stop, (asked, asked))
        self.assertTrue(self.local.stop_asked())
        self.big.started = self.local.started + dt.timedelta(seconds=10)
        self.assertFalse(self.big.stop_asked())
        self.assertFalse(self.local.other_lanes_run())
        with self.running(self.big):
            self.assertTrue(self.local.other_lanes_run())
            self.assertFalse(self.big.other_lanes_run())


class Shared(Lanes):
    def test_a_longer_cooldown_stays(self):
        later, sooner = NOW + dt.timedelta(days=2), NOW + dt.timedelta(hours=1)
        for r, until in ((self.big, later), (self.local, sooner)):
            r.reset_at = lambda now, cli="", until=until: (until, "")
            r.set_cooldown("weekly", NOW)
        self.assertEqual(self.local.read_json("cooldown.json", {})["until"], later.isoformat())

    def test_the_dashboard_gets_each_lanes_run(self):
        for r in (self.local, self.big):
            r.gate = r.window_reason = lambda now: None
            r.usable = lambda now: []
            r.reset_at = lambda now, cli="": (NOW, "")
            r.setup = lambda cli: argparse.Namespace(window={})
            r.emit = mock.Mock()
            r.ui(run={"pid": r.lane}, task={"id": r.lane})
        snap = self.local.read_json(R.UI_FILE, {})
        self.assertEqual({k: v["task"]["id"] for k, v in snap["runs"].items()}, {"local": "local", "big-pc": "big-pc"})
        self.assertEqual((snap["run"]["pid"], snap["task"]["id"]), ("local", "local"))

    def test_containers_carry_the_lane(self):
        self.big.secrets = self.big.work
        self.assertIn("agentdiner.lane=big-pc", self.big.local.podman_base("cq-1", self.big.limits(1, "1g")))
        unit = (R.APP_DIR / "runner/systemd/agentdiner.service").read_text()
        self.assertIn(f"label={self.local.lane_label()} ", unit)

    def test_the_gate_carries_the_lane(self):
        with (
            mock.patch.object(egress, "_podman") as podman,
            egress.gate("cq-1", "img", [], self.home / "gate", "--user=1", "a.test", {}, label="agentdiner.lane=x"),
        ):
            pass
        runs = [c.args for c in podman.call_args_list if c.args[1] == "run"]
        self.assertEqual(len(runs), 2)  # the gate and the check
        for run in runs:
            self.assertEqual(run[run.index("--label") + 1], "agentdiner.lane=x")

    def test_names(self):
        for bad in ("", "Big", "a/b", "-x", "a" * 33):
            self.assertIsNone(R.LANE_NAME.fullmatch(bad))
        self.assertEqual(R.parse_args([]).lane, R.LOCAL_LANE)


if __name__ == "__main__":
    unittest.main()
