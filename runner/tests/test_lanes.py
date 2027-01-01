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
import runner as R  # noqa: E402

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
        r.forget_continues = lambda: None
        r.note_sweep = lambda task: None
        return r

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

    @contextlib.contextmanager
    def running(self, r):
        with open(self.home / "lock", "w") as shared, open(r.lane_lock(), "w") as own:
            fcntl.flock(shared, fcntl.LOCK_SH)
            fcntl.flock(own, fcntl.LOCK_EX)
            yield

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
