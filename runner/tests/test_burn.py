"""Tests for "Burn this session": the record, which tasks it lets run, and going on with the interrupted one."""

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import runner as R  # noqa: E402
import tasks  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LIMIT = {"is_error": True, "api_error_status": 429, "result": "You've hit your session limit", "num_turns": 9}


def iso(t: dt.datetime) -> str:
    return t.isoformat()


def limits(resets: dt.datetime, used: float = 0.5) -> dict:
    return {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": used, "resetsAt": resets.timestamp()}}}


class Burn(unittest.TestCase):
    """A runner on a local task store and a real git repo. Only the container is played, by `does`."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = home = Path(tmp.name)
        self.now = R.utcnow().replace(microsecond=0)
        self.reset = self.now + dt.timedelta(hours=2)
        r: Any = R.Runner.__new__(R.Runner)
        r.home, r.queue, r.readonly = home, home / "queue", False
        r.data = home / "queue-data"
        r.state, r.logs, r.work, r.secrets = (home / d for d in ("state", "logs", "work", "secrets"))
        for d in (r.queue, r.state, r.logs, r.work, r.secrets):
            d.mkdir()
        for name in ("prompts", "runner"):
            (r.queue / name).symlink_to(ROOT / name)
        r.owner, r.bot, r.queue_repo, r.repos, r.new_repos = "owner", "bot", "owner/queue", {"o/app": {}}, {}
        off = dict.fromkeys(("ignore_window", "once", "no_publish", "dry_run"), False)
        r.args = argparse.Namespace(**off, now=None, task=None, pr=None)
        r.now = lambda: self.now
        r.started = R.utcnow()
        r.cfg = {
            "tasks": {"store": "local"},
            "window": {"reset": "Friday 00:00 UTC", "hours": 24},
            "container": {"cpus": 4, "memory": "8g", "pids_limit": 100},
            "claude": {"image": "agent", "model": "some-model"},
            "limits": {"max_turns": 50, "task_timeout_min": 90, "max_open_prs_per_repo_issues": 9},
            "issues": {},
            "dream": {"enabled": False},
            "bundle": {"max_issues": 1},
        }
        r.items, r.standards, r._open_pr_cache, r._fixed_checked = [], [], {}, set()
        for quiet in ("load_config", "pull_queue", "sync_all", "sync_due", "code_changed", "window_reason", "run_log"):
            setattr(r, quiet, mock.Mock(return_value=None))
        r.gh_json = r.approved_pushes = r.scan_prs = lambda *a, **k: []
        r.bot_email = lambda: "bot@example.invalid"
        r.default_branch = lambda repo: "main"
        r.window_reason = lambda now: "outside burn window"
        r.local.stream_container = self.agent
        tasks.use_store(r.state, "local")
        db = r.state / tasks.DB_FILE
        r._tasks = self.bot = tasks.LocalTasks(db, owner="owner", bot="bot", actor="bot", create=True)
        self.owner = tasks.LocalTasks(db, owner="owner", bot="bot", actor="owner")
        self.r = r
        self.mirror = home / "mirror"
        self.git("init", "--quiet", "-b", "main", self.mirror)
        (self.mirror / "a.txt").write_text("a\n")
        self.git("-C", self.mirror, "add", ".")
        self.git("-C", self.mirror, "commit", "--quiet", "-m", "first")
        r.mirror = lambda repo: self.mirror
        self.calls: list[dict] = []
        self.does: Any = self.half_done

    @staticmethod
    def git(*args: Any) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        return subprocess.run(["git", *who, *map(str, args)], check=True, capture_output=True, text=True).stdout

    def agent(self, cmd: list, name: str, timeout: float, stdin: str, stream: Path) -> tuple[int, str, bool]:
        mounts = {m.split(":")[1]: Path(m.split(":")[0]) for m in cmd if isinstance(m, str) and m.count(":") >= 2}
        flag = next((f for f in ("--resume", "--session-id") if f in cmd), None)
        call = {"cmd": cmd, "prompt": stdin, "mounts": mounts, "flag": flag}
        call["session"] = cmd[cmd.index(flag) + 1] if flag else None
        self.calls.append(call)
        final = {"type": "result", "num_turns": 3, **self.does(mounts)}
        event = {"type": "rate_limit_event", "rate_limit_info": limits(self.reset, 0.99)}
        stream.write_text(json.dumps(event) + "\n" + json.dumps(final) + "\n")
        return (1 if final.get("is_error") else 0), "", False

    def half_done(self, mounts: dict) -> dict:
        """One commit, one uncommitted change, then the session limit."""
        work = mounts["/work"]
        (work / "b.txt").write_text("b\n")
        self.git("-C", work, "add", "b.txt")
        self.git("-C", work, "commit", "--quiet", "-m", "half")
        (work / "c.txt").write_text("not committed\n")
        (mounts["/out"] / "result.json").write_text('{"status": "done"}')  # must not count for the next run
        if "/claude" in mounts:
            kept = mounts["/claude"] / "projects/-work"
            (kept / f"{self.calls[-1]['session']}.jsonl").write_text("what was said\n")
            (mounts["/claude"] / "settings.json").write_text('{"hooks": "planted"}')
        return LIMIT

    @staticmethod
    def asks(mounts: dict) -> dict:
        (mounts["/out"] / "result.json").write_text(json.dumps({"status": "needs_input", "question": "Which one?"}))
        return {}

    def add(self, title: str = "A task", labels: str = "code,ready") -> int:
        number = self.owner.create(title, "repo: o/app\n\nDo the thing.", labels=labels)[0]
        assert number is not None
        return number

    def burn(self, **fields: Any) -> None:
        record = {"id": "b1", "asked_at": iso(self.now), "phase": "active", "resets_at": None, **fields}
        self.r.write_json(R.BURN_FILE, record)

    def record(self) -> dict | None:
        return self.r.read_json(R.BURN_FILE, None)

    def finishing(self) -> dict:
        """Run until the session limit cuts a task off, then go past the reset."""
        self.burn()
        self.r.run_loop()
        record = self.record()
        assert record is not None
        self.assertEqual(record["phase"], "finishing")
        self.now = self.reset + dt.timedelta(minutes=1)
        self.does = self.asks
        return record


class Record(Burn):
    def test_in_force(self) -> None:
        hour = dt.timedelta(hours=1)
        base = {"id": "b", "asked_at": iso(self.now), "phase": "active", "resets_at": None}
        for fields, after, on in (
            ({}, 4 * hour, True),
            ({}, 5 * hour, False),
            ({"resets_at": iso(self.reset)}, 1 * hour, True),
            ({"resets_at": iso(self.reset)}, 2 * hour, False),
            ({"resets_at": iso(self.reset), "phase": "finishing"}, 6 * hour, True),
            ({"resets_at": iso(self.reset), "phase": "finishing"}, 7 * hour, False),
            ({"phase": "x"}, hour, False),
            ({"asked_at": "x"}, hour, False),
        ):
            with self.subTest(fields=fields, after=after):
                self.assertEqual(R.burn_in_force({**base, **fields}, self.now + after) is not None, on)
        self.assertIsNone(R.burn_in_force(None, self.now))

    def test_the_reset_is_pinned_once_from_the_first_event(self) -> None:
        self.burn()
        stream = self.home / "s"
        first, later = self.reset, self.reset + dt.timedelta(hours=3)
        old = self.now - dt.timedelta(hours=1)
        events = [{"type": "rate_limit_event", "rate_limit_info": limits(t)} for t in (old, first, later)]
        stream.write_text("cut\n" + "\n".join(map(json.dumps, events)))
        self.r.pin_burn(stream)
        self.assertEqual((self.record() or {})["resets_at"], iso(first))
        stream.write_text(json.dumps(events[2]))
        self.r.pin_burn(stream)
        self.assertEqual((self.record() or {})["resets_at"], iso(first))

    def test_another_burn_is_left_alone(self) -> None:
        self.burn(id="b2")
        self.assertFalse(self.r.change_burn("b1"))
        self.assertFalse(self.r.change_burn("b1", phase="finishing"))
        self.assertEqual((self.record() or {})["phase"], "active")
        self.assertTrue(self.r.change_burn("b2"))
        self.assertIsNone(self.record())

    def test_a_session_cooldown_ends_at_the_reported_reset(self) -> None:
        hour = self.now + dt.timedelta(hours=1)
        for used, until in ((0.99, self.reset), (0.4, hour)):  # refused for another reason: not that reset
            self.r.write_json(R.UI_FILE, {"limits": limits(self.reset, used)})
            self.r.set_cooldown("session", self.now)
            self.assertEqual(self.r.read_json("cooldown.json", {})["until"], iso(until))
            (self.r.state / "cooldown.json").unlink()


class Loop(Burn):
    def ran(self, *titles: str) -> None:
        got = [next(t for t in ("One", "Two", "A task") if t in c["prompt"]) for c in self.calls]
        self.assertEqual(got, list(titles))

    def test_a_burn_overrides_both_pauses_and_the_window(self) -> None:
        self.does = self.asks
        self.add("One")
        for pause in (self.home / "PAUSE", self.r.queue / "PAUSE"):
            pause.write_text("")
        self.r.run_loop()
        self.ran()
        self.burn()
        self.r.run_loop()
        self.ran("One")
        self.assertEqual((self.record() or {})["phase"], "active")  # an empty queue doesn't end it
        self.assertIsNotNone(self.r.paused(self.now))

    def pause(self, path: Path | None = None, ago: int = 60, text: str = "") -> None:
        """Paused `ago` seconds ago; negative: after everything the test did so far."""
        path = path or self.home / "PAUSE"
        path.write_text(text)
        at = R.utcnow().timestamp() - ago
        os.utime(path, (at, at))

    @staticmethod
    def later() -> Any:
        """The store's times are whole seconds: what happens in here is newer than all before it."""
        return mock.patch.object(
            tasks, "stamp", return_value=f"{R.utcnow() + dt.timedelta(minutes=1):%Y-%m-%dT%H:%M:%SZ}"
        )

    def press(self, number: int) -> None:
        """What Run now on the dashboard does."""
        self.owner.label(number, remove="ready,run-now")
        self.owner.label(number, add="ready,run-now")

    def test_run_now_overrides_a_pause_for_that_task_only(self) -> None:
        self.does = self.asks
        for path in (self.home / "PAUSE", self.r.queue / "PAUSE"):
            with self.subTest(path=path):
                self.calls.clear()
                self.pause(path)
                self.add("One")
                two = self.add("Two")
                self.press(two)
                self.r.run_loop()
                self.ran("Two")
                self.assertIn("blocked", self.labels(two))
                self.r.run_loop()
                self.ran("Two")  # once
                path.unlink()

    def test_only_the_owners_press_since_the_pause_counts(self) -> None:
        self.does = self.asks
        number = self.add("One")
        self.press(number)
        self.pause(ago=-60)
        self.r.run_loop()
        self.ran()
        self.pause()
        self.pause(self.r.queue / "PAUSE", ago=-60)  # the newer of the two counts
        self.r.run_loop()
        self.ran()
        (self.r.queue / "PAUSE").unlink()
        self.bot.label(number, remove="run-now")
        self.bot.label(number, add="run-now")
        self.r.run_loop()
        self.ran()
        self.press(number)
        self.r.run_loop()
        self.ran("One")

    def picked(self) -> tuple | None:
        self.r.forget_continues()
        task = self.r.pick_despite_pause(self.now, self.r.cooling_down(self.now))
        return task and (task.kind, task.pr and task.pr["number"])

    def open_pr(self, **fields: Any) -> None:
        pr = {"number": 7, "url": "u", "headRefName": "agent/maint-deps", "headRefOid": "abc", "labels": []}
        self.r.scan_prs = lambda repo: [{**pr, "createdAt": iso(self.now), **fields}] if repo == "o/app" else []
        self.r.open_bot_prs = lambda repo: [pr]

    def test_a_pause_finishes_open_prs_and_a_stop_does_not(self) -> None:
        self.add("One")
        self.r.cfg["followup"] = {"max_auto_attempts": 2}
        self.r.cfg["review"] = {"enabled": True, "off_window_per_day": 1}  # an old key: ignored
        self.r.write_json(R.GATES_FILE, {"o/app#7": {"sha": "abc", "tests": "passed"}})
        conflict, review = {"mergeable": "CONFLICTING"}, {"mergeable": "MERGEABLE"}
        self.r.window_reason = lambda now: "outside burn window"  # holds only new work
        for fields, want in ((conflict, ("followup", 7)), (review, ("review", 7)), (review, ("review", 7))):
            with self.subTest(fields=fields):
                self.open_pr(**fields)
                self.pause(text="mode: stop")
                self.assertIsNone(self.picked())
                self.pause()
                self.assertEqual(self.picked(), want)
                task = self.r.pick(self.now, urgent_only=True)  # not paused, outside the window
                self.assertEqual((task.kind, task.pr["number"]), want)
                with mock.patch.object(self.r, "reserve_reason", lambda now=None: "reserve"):
                    self.assertIsNone(self.picked())
                    self.assertIsNone(self.r.pick(self.now, urgent_only=True))
        self.r.window_reason = lambda now: None
        self.open_pr(**conflict)
        self.pause(self.r.queue / "PAUSE", text="mode: stop")  # the stricter of the two
        self.assertIsNone(self.picked())
        self.assertIn("queue repo", self.r.stopped(self.now))
        (self.r.queue / "PAUSE").write_text("mode: stop\nuntil: 2020-01-01")
        self.assertEqual(self.picked(), ("followup", 7))
        self.r.set_cooldown("session", self.now)
        self.assertIsNone(self.picked())

    def test_an_old_review_with_findings_is_acted_on_while_paused_and_outside_the_window(self) -> None:
        self.r.cfg["followup"], self.r.cfg["review"] = {"max_auto_attempts": 2}, {"enabled": True}
        self.r.window_reason = lambda now: "outside burn window"
        self.r.write_json(R.GATES_FILE, {"o/app#7": {"sha": "abc", "tests": "passed"}})
        found = R.normalize_findings([{"severity": "medium", "title": "a permission is missing", "path": "x.yml"}])
        self.r.write_json(
            "followups.json", {"o/app#7": {"review": {"sha": "abc", "verdict": "medium", "high": 0, "findings": found}}}
        )
        self.open_pr(mergeable="MERGEABLE")
        self.pause()
        self.assertIsNone(self.picked())  # as it was before
        self.r.renew_reviews()
        self.assertEqual(self.picked(), ("followup", 7))
        self.assertEqual([f["id"] for f in self.r.review_findings("o/app#7")], ["F1"])
        self.pause(text="mode: stop")
        self.assertIsNone(self.picked())

    def test_used_up_fixes_are_announced_and_a_solved_problem_is_forgotten(self) -> None:
        self.r.cfg["followup"], self.r.cfg["review"] = {}, {"enabled": True}
        self.r.write_json(R.GATES_FILE, {"o/app#7": {"sha": "abc", "tests": "passed"}})
        self.r.write_json("followups.json", {"o/app#7": {"tries": {"conflict": 2}, "fixes_used": 2}})
        self.open_pr(mergeable="CONFLICTING")
        self.pause()
        task = self.r.pick_despite_pause(self.now, None)
        self.assertEqual((task.kind, task.blocks), ("followup-stop", True))
        self.assertIn("used up (2 each) for: merge conflicts. To go on, comment on this PR", task.note)
        held = {"9": {"repo": "o/app", "pr": {"number": 7}, "sha": "s"}}
        with mock.patch.object(self.r, "held_for_pr", lambda repo, n: (9, held["9"])):
            self.assertNotEqual(self.picked(), ("followup-stop", 7))  # its commit may solve it
        self.open_pr(mergeable="MERGEABLE")
        self.assertEqual(self.picked(), ("review", 7))
        self.assertEqual(self.r.read_json("followups.json", {})["o/app#7"], {"tries": {}, "fixes_used": 2})
        self.open_pr(mergeable="CONFLICTING")
        self.assertEqual(self.picked(), ("followup", 7))  # a new conflict

    def test_a_paused_run_works_on_the_pr_and_starts_no_task(self) -> None:
        self.does = self.asks
        self.add("One")
        self.pause()
        self.r.window_reason = lambda now: None
        self.open_pr(mergeable="CONFLICTING")
        done = []

        def execute(task: Any) -> str:
            done.append(task.kind)
            self.open_pr(mergeable="MERGEABLE")
            return "done"

        self.r.execute = execute
        self.r.run_loop()
        self.assertEqual(done, ["followup"])

    def test_a_pause_still_holds_pushes_and_discussions(self) -> None:
        self.pause()
        push = self.add("One")
        self.press(push)
        issue = self.bot.view(push, "number,title,labels")
        self.r.approved_pushes = lambda: [(issue, R.Task("workflow-push", "w", "o/app", issue=issue), "")]
        idea = self.bot.create("Two", "repo: o/app\n\nAn idea.", labels="proposed,code")[0]
        assert idea is not None
        self.r.cfg["chat"] = {"enabled": False}  # else the chat answers it
        with self.later():
            self.owner.comment(idea, "Why?")
        self.assertEqual([t.kind for t in self.r.followup_candidates(self.now, urgent_only=True)], ["proposal"])
        self.r.run_loop()
        self.ran()

    def test_run_now_continues_an_open_pr_during_a_pause(self) -> None:
        self.pause(text="mode: stop")
        number = self.add("One")
        self.press(number)
        self.bot.label(number, add="review", remove="ready")
        pr = {"number": 7, "url": "u", "headRefName": f"agent/{number}-one", "headRefOid": "abc", "labels": []}
        self.r.scan_prs = lambda repo: [{**pr, "mergeable": "CONFLICTING", "createdAt": iso(self.now)}]
        self.r.open_bot_prs = lambda repo: [pr]
        self.r.forget_continues()
        self.assertEqual([t.urgent for t in self.r.followup_candidates(self.now, urgent_only=True)], [True])
        self.assertIsNone(self.r.pick_despite_pause(self.now, None))  # the conflict alone waits
        with self.later():
            self.press(number)
        self.r.forget_continues()
        task = self.r.pick_despite_pause(self.now, None)
        self.assertEqual((task.kind, task.pr["number"], task.issue["number"]), ("followup", 7, number))

    def test_a_cooldown_holds_run_now_during_a_pause(self) -> None:
        self.pause()
        number = self.add("One")
        self.press(number)
        self.r.run_loop()  # the session limit cuts it off
        self.ran("One")
        self.assertIn("ready", self.labels(number))
        self.r.run_loop()
        self.ran("One")
        self.now = self.reset + dt.timedelta(minutes=1)
        self.does = self.asks
        self.r.run_loop()
        self.ran("One", "One")

    def test_the_window_alone(self) -> None:
        self.does = self.asks
        self.add()
        self.r.run_loop()
        self.assertEqual(self.calls, [])
        self.burn()
        self.r.run_loop()
        self.assertEqual(len(self.calls), 1)

    def test_nothing_starts_after_the_reset(self) -> None:
        def slow(mounts: dict) -> dict:
            self.now = self.reset + dt.timedelta(minutes=1)
            return self.asks(mounts)

        self.does = slow
        self.add("One")
        self.add("Two")
        self.burn(resets_at=iso(self.reset))
        self.r.run_loop()
        self.assertEqual(len(self.calls), 1)

    def test_stopped_during_a_task(self) -> None:
        def stop(mounts: dict) -> dict:
            R.change_burn(self.r.state, lambda old: None)
            return self.half_done(mounts)

        self.does = stop
        number = self.add()
        self.burn()
        self.r.run_loop()
        self.assertIsNone(self.record())
        self.assertIn("ready", self.labels(number))

    def test_the_reserve_and_a_cooldown_still_stop_it(self) -> None:
        self.add()
        self.burn()
        self.r.set_cooldown("session", self.now)
        self.r.run_loop()
        self.assertEqual(self.calls, [])
        self.assertIsNotNone(self.record())
        (self.r.state / "cooldown.json").unlink()
        self.r.cfg["window"]["reserve_pct"] = 80
        used = {"captured_at": self.now.timestamp(), "rate_limits": {"seven_day": {"used_percentage": 85}}}
        self.r.write_json("usage.json", used)
        self.r.run_loop()
        self.assertEqual((self.calls, self.record()), ([], None))

    def test_the_weekly_limit_ends_it(self) -> None:
        self.does = lambda mounts: {**self.half_done(mounts), "result": "You've hit your weekly limit"}
        number = self.add()
        self.burn()
        self.r.run_loop()
        self.assertIsNone(self.record())
        self.assertIn("ready", self.labels(number))

    def test_a_normal_run_keeps_no_session(self) -> None:
        self.r.window_reason = lambda now: None
        self.add()
        self.r.run_loop()
        self.assertIsNone(self.calls[0]["flag"])
        self.assertNotIn("/claude", self.calls[0]["mounts"])
        self.assertIsNone(self.record())

    def labels(self, number: int) -> set[str]:
        issue = self.bot.view(number, "labels")
        assert issue is not None
        return {x["name"] for x in issue["labels"]}


class Finish(Burn):
    def setUp(self) -> None:
        super().setUp()
        (self.home / "PAUSE").write_text("")
        self.number = self.add()

    def test_it_goes_on_where_it_stopped_and_then_ends(self) -> None:
        seen: dict = {}

        def look(mounts: dict) -> dict:
            work, home = mounts["/work"], mounts["/claude"]
            seen["files"] = sorted(p.name for p in work.iterdir() if p.name != ".git")
            seen["log"] = self.git("-C", work, "log", "--format=%s").split()
            seen["home"] = [str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()]
            seen["out"] = list(mounts["/out"].iterdir())
            return self.asks(mounts)

        record = self.finishing()
        self.assertEqual(record["resets_at"], iso(self.reset))
        self.add("Two")
        self.does = look
        self.r.run_loop()
        first, second = self.calls  # not "Two": the queue is paused again
        self.assertEqual((first["flag"], second["flag"]), ("--session-id", "--resume"))
        self.assertEqual(first["session"], second["session"])
        self.assertIn("Carry on", second["prompt"])
        self.assertNotIn("{{", second["prompt"])
        self.assertEqual(seen["files"], ["a.txt", "b.txt", "c.txt"])
        self.assertEqual(seen["log"], ["half", "first"])
        self.assertEqual(seen["home"], [f"projects/-work/{first['session']}.jsonl"])  # no planted settings
        self.assertEqual(seen["out"], [])
        self.assertIsNone(self.record())

    def test_it_keeps_the_model_it_started_with(self) -> None:
        for kept, want in ((True, "some-model"), (False, "sonnet")):  # False: a record from before it had a model
            with self.subTest(kept=kept):
                self.calls.clear()
                self.does = self.half_done
                self.r.cfg["claude"].pop("models", None)
                record = self.finishing()
                self.assertEqual(record["resume"]["model"], "some-model")
                if not kept:
                    del record["resume"]["model"]
                    self.r.write_json(R.BURN_FILE, record)
                self.r.cfg["claude"]["models"] = {"code": "sonnet"}
                self.r.run_loop()
                last = self.calls[-1]
                self.assertEqual((last["flag"], last["cmd"][last["cmd"].index("--model") + 1]), ("--resume", want))
                self.number = self.add()
                self.now, self.reset = self.now + dt.timedelta(hours=1), self.now + dt.timedelta(hours=3)

    def test_nothing_runs_before_the_reset(self) -> None:
        self.finishing()
        self.now = self.reset - dt.timedelta(minutes=1)
        self.r.run_loop()
        self.assertEqual(len(self.calls), 1)
        self.assertIsNotNone(self.record())

    def test_a_second_limit_goes_to_the_normal_queue(self) -> None:
        self.finishing()
        self.does = lambda mounts: LIMIT
        self.r.run_loop()
        self.assertEqual(len(self.calls), 2)
        self.assertIsNone(self.record())

    def starts_over(self) -> None:
        self.r.run_loop()
        last = self.calls[-1]
        self.assertIsNone(last["flag"])
        self.assertIn("Do the thing", last["prompt"])
        self.assertIn("continuing earlier work", last["prompt"])  # on the commits, without the session
        self.assertEqual(self.git("-C", last["mounts"]["/work"], "log", "--format=%s").split(), ["half", "first"])
        self.assertIsNone(self.record())

    def test_a_new_comment_makes_it_start_over(self) -> None:
        self.finishing()
        self.owner.comment(self.number, "Do it in another way")
        self.starts_over()
        self.assertEqual(len(self.calls), 2)

    def test_a_lost_session_makes_it_start_over(self) -> None:
        self.finishing()
        gone = {"is_error": True, "subtype": "error_during_execution", "num_turns": 0}
        self.does = lambda mounts: gone if self.calls[-1]["flag"] == "--resume" else self.asks(mounts)
        self.starts_over()
        self.assertEqual([c["flag"] for c in self.calls], ["--session-id", "--resume", None])

    def test_a_failure_after_real_work_is_reported_not_repeated(self) -> None:
        self.finishing()
        self.does = lambda mounts: {"is_error": True, "num_turns": 4}
        self.r.run_loop()
        self.assertEqual(len(self.calls), 2)

    def test_a_closed_task_ends_it(self) -> None:
        self.finishing()
        self.owner.close(self.number)
        self.r.run_loop()
        self.assertEqual((len(self.calls), self.record()), (1, None))


class FollowUp(Burn):
    def test_goes_on_and_restores_its_mark_when_it_starts_over(self) -> None:
        self.git("-C", self.mirror, "branch", "agent/x")
        head = self.git("-C", self.mirror, "rev-parse", "agent/x").strip()
        pr = {"number": 7, "url": "u", "headRefName": "agent/x", "headRefOid": head, "baseRefName": "main"}
        self.r.followup_context = lambda task: {}
        self.r.followup_candidates = lambda now: [
            R.Task("followup", f"f-o-app-7-{now:%Y%m%d%H%M}", "o/app", reasons=["conflict"], pr=pr, conflicting=True)
        ]
        self.r.pick = lambda now, urgent_only=False: None if self.calls else self.r.followup_candidates(now)[0]
        self.r.reject_followup = mock.Mock(return_value=("blocked", ""))
        with mock.patch.object(R, "render", side_effect=lambda text, values: text):
            self.finishing()
            self.assertEqual(self.r.read_json("followups.json", {}), {})
            marks: list = []
            gone = {"is_error": True, "num_turns": 0}

            def lost(mounts: dict) -> dict:
                marks.append(self.r.read_json("followups.json", {}))
                return gone if self.calls[-1]["flag"] == "--resume" else self.asks(mounts)

            self.does = lost
            self.r.run_loop()
        self.assertEqual([c["flag"] for c in self.calls], ["--session-id", "--resume", None])
        self.assertEqual(marks[0], marks[1])
        self.assertIn("half", self.git("-C", self.calls[-1]["mounts"]["/work"], "log", "--format=%s"))
        self.r.reject_followup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
