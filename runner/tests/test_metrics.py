"""Tests for what is kept for the Metrics page: runs, tasks, limits and burns, and the import of older logs."""

import datetime as dt
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

import test_burn
import test_chat
from test_burn import R

metrics = R.load_metrics()
TOKENS = {"inputTokens": 1, "outputTokens": 2, "cacheReadInputTokens": 3, "cacheCreationInputTokens": 4}
USED = {"total_cost_usd": 0.5, "session_id": "s1", "modelUsage": {"claude-x": {**TOKENS, "costUSD": 0.5}}}


def rows(state: Path, table: str) -> list[dict]:
    with metrics.Metrics(state, readonly=True).db() as db:
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


class Runs(test_burn.Burn):
    def setUp(self) -> None:
        super().setUp()
        self.r.window_reason = lambda now: None
        del self.r.run_log  # the real one
        self.r.data_commit = lambda *a, **k: None
        self.does = lambda mounts: {**self.asks(mounts), **USED}

    def rows(self, table: str) -> list[dict]:
        return rows(self.r.state, table)

    def test_a_task(self) -> None:
        n = self.add("Fix it")
        self.r.run_loop()
        (call,), (task,) = self.rows("calls"), self.rows("tasks")
        want = {"kind": "code", "repo": "o/app", "model": "some-model", "outcome": "needs_input", "session": "s1"}
        self.assertEqual({k: call[k] for k in want}, want)
        self.assertEqual((call["cost_usd"], call["resumed"], call["burn"], call["imported"]), (0.5, 0, "", 0))
        self.assertEqual(call["session_reset"], metrics.reset_stamp(self.reset.timestamp()))
        self.assertEqual(call["week_reset"], metrics.stamp(self.r.reset_at(self.now)[0]))  # no weekly limit reported
        used = {"call": call["id"], "model": "claude-x", "input": 1, "output": 2, "cache_read": 3, "cache_write": 4}
        self.assertEqual(self.rows("call_models"), [{**used, "cost_usd": 0.5}])
        self.assertEqual((task["log"], task["kind"], task["repo"]), (call["log"], "code", "o/app"))
        self.assertEqual((task["label"], task["outcome"]), (f"#{n} Fix it", "blocked"))
        self.assertEqual(self.rows("call_ends"), [{"call": call["id"], "turns": 3, "how": ""}])
        self.assertEqual(self.rows("causes"), [])  # its last call says why
        self.assertEqual([(x["window"], x["used"]) for x in self.rows("limits")], [("five_hour", 0.99)])

    def test_the_tools_it_could_not_use(self) -> None:
        self.r.repos["o/app"]["allowed_tools"] = ["Bash(make *)"]
        call = {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "make x && docker compose up"}}
        text = "Permission to use Bash has been denied because Claude Code is running in don't ask mode."
        got = {"type": "tool_result", "tool_use_id": "t", "is_error": True, "content": text}
        lines = [{"type": "assistant", "message": {"content": [call]}}, {"type": "user", "message": {"content": [got]}}]
        real = self.r.local.stream_container

        def agent(cmd: list, name: str, timeout: float, stdin: str, stream: Path) -> tuple:
            ended = real(cmd, name, timeout, stdin, stream)
            stream.write_text("".join(json.dumps(x) + "\n" for x in lines) + stream.read_text())
            return ended

        self.r.local.stream_container = agent
        self.add()
        self.r.run_loop()
        want = {"call": 1, "problem": "refused", "tool": "docker compose", "times": 1}
        self.assertEqual(self.rows("call_tools"), [want])
        self.assertTrue(metrics.Metrics(self.r.state).tools_read())

    def test_why_the_runner_refused_a_task(self) -> None:
        self.r.dependency_check = lambda *a, **k: ["left-pad is new"]
        self.does = lambda mounts: {**self.half_done(mounts), **USED, "is_error": False, "api_error_status": None}
        self.add()
        self.r.run_loop()
        (task,), (cause,) = self.rows("tasks"), self.rows("causes")
        self.assertEqual(task["outcome"], "blocked")
        want = {"log": task["log"], "started_at": task["started_at"], "cause": "dependency"}
        self.assertEqual(cause, want)

    def test_a_burn_and_the_task_it_cut_off(self) -> None:
        self.does = lambda mounts: {**self.half_done(mounts), **USED}
        self.add()
        asked: dict = {"id": "b1", "asked_at": self.now.isoformat(), "phase": "active", "resets_at": None}
        R.change_burn(self.r.state, lambda old: asked)
        self.r.run_loop()
        self.now = self.reset + dt.timedelta(minutes=1)
        self.does = lambda mounts: {**self.asks(mounts), **USED}
        self.r.run_loop()
        self.assertEqual([(c["burn"], c["resumed"]) for c in self.rows("calls")], [("b1", 0), ("", 1)])
        (burn,) = self.rows("burns")
        self.assertEqual((burn["id"], burn["started_at"]), ("b1", asked["asked_at"].replace("+00:00", "Z")))
        self.assertTrue(burn["resets_at"])

    def test_a_burn_that_is_stopped(self) -> None:
        self.burn(resets_at=self.reset.isoformat())  # from before metrics were kept
        R.change_burn(self.r.state, lambda old: None)
        (burn,) = self.rows("burns")
        self.assertTrue(burn["started_at"] <= burn["ended_at"] < burn["resets_at"])

    def test_a_broken_file_stops_nothing(self) -> None:
        (self.r.state / metrics.DB_FILE).write_text("not a database, but long enough to be taken for one" * 50)
        self.add()
        with self.assertLogs(R.log, "WARNING") as logs:
            self.r.run_loop()
            R.change_burn(self.r.state, lambda old: {"id": "b"})
        self.assertEqual(len(self.calls), 1)
        for what in ("old runs not read", "run not recorded", "task not recorded", "burn not recorded"):
            self.assertIn(what, "\n".join(logs.output))

    def test_a_dry_run_keeps_nothing(self) -> None:
        self.r.readonly = True
        self.r.import_metrics()
        task = R.Task("code", "t", "o/app")
        self.r.note_call(self.r.logs / "d" / "t", "code", None, "m", self.now, "done", "{}")
        self.r.task_finished(task, "review", "", self.now, 1)
        self.assertFalse((self.r.state / metrics.DB_FILE).exists())


class Prs(test_burn.Burn):
    """What became of the bot's PRs and proposals."""

    def setUp(self) -> None:
        super().setUp()
        self.r.repos = {"o/app": {}, "o/off": {"enabled": False}}
        self.asked: list[tuple] = []
        self.prs: dict[str, list[dict] | None] = {}
        real = self.r.gh_json

        def gh_json(*args: Any, **kw: Any) -> Any:
            if args[:2] != ("pr", "list"):
                return real(*args, **kw)
            self.asked.append((args[3], args[args.index("--search") + 1] if "--search" in args else None))
            return self.prs.get(args[3], [])

        self.r.gh_json = gh_json

    def pr(self, number: int, state: str = "OPEN", ended: str | None = None) -> dict:
        url = f"https://github.com/o/app/pull/{number}"
        about = {"number": number, "url": url, "state": state, "headRefName": f"agent/{number}-x"}
        merged = ended if state == "MERGED" else None
        return {**about, "createdAt": "2026-01-01T00:00:00Z", "mergedAt": merged, "closedAt": ended}

    def later(self, **more: Any) -> None:
        self.now += dt.timedelta(**more)
        self.r.safe_sync_metrics()

    def test_prs(self) -> None:
        self.prs = {"o/app": [self.pr(1), self.pr(2)], self.r.queue_repo: None}  # one can't be read
        self.r.safe_sync_metrics()
        day = f"{self.now - dt.timedelta(days=1):%Y-%m-%d}"  # a day before this first look
        self.assertEqual(self.asked, [("o/app", None), (self.r.queue_repo, None)])
        self.later(minutes=59)
        self.assertEqual(len(self.asked), 2)
        end = "2026-01-02T00:00:00Z"
        self.prs = {"o/app": [self.pr(1, "MERGED", end)]}
        self.later(minutes=1)
        self.assertEqual(self.asked[2:], [("o/app", f"updated:>={day}"), (self.r.queue_repo, None)])
        got = [
            (p["number"], p["state"], p["ended_at"])
            for p in sorted(rows(self.r.state, "prs"), key=lambda p: p["number"])
        ]
        self.assertEqual(got, [(1, "MERGED", end), (2, "OPEN", "")])

    def test_proposals(self) -> None:
        store = self.r.tasks
        store.actor = self.r.bot
        body = f"{R.MARKER}{R.PROPOSED_BY}from the weekly dream.\n\nrepo: o/app\n\nDo it"
        n, _ = store.create("Idea", body, labels="proposed")
        yours, _ = store.create("Key", body, labels=f"proposed,{R.NEEDS_USER}")
        store.create("Not a proposal", "text")
        self.r.write_json(R.BUNDLES_FILE, {str(n): 7})
        self.r.safe_sync_metrics()
        first, second = rows(self.r.state, "proposals")
        self.assertEqual((first["number"], first["repo"], first["bundle"], first["closed_at"]), (n, "o/app", 7, ""))
        self.assertEqual((second["number"], second["needs_user"]), (yours, 1))
        store.label(n, remove="proposed")
        store.close(n)
        self.r.write_json(R.BUNDLES_FILE, {})
        self.later(hours=1)
        first, _ = rows(self.r.state, "proposals")
        self.assertEqual((first["bundle"], bool(first["closed_at"])), (7, True))

    def test_a_dry_run_and_an_error(self) -> None:
        self.r.readonly = True
        self.r.safe_sync_metrics()
        self.assertEqual(self.asked, [])
        self.r.readonly = False
        self.prs = {"o/app": [{}]}
        with self.assertLogs(R.log, "WARNING"):
            self.r.safe_sync_metrics()
        self.prs = {}
        self.later(minutes=1)  # not done, so not in an hour
        self.assertEqual(self.asked[-1], (self.r.queue_repo, None))


class Chat(test_chat.Lane):
    def test_a_reply_and_the_next(self) -> None:
        self.final = USED
        for text in ("Hello?", "And?"):
            self.owner.ask(self.n, text)
            self.run_chat()
        got = [(c["kind"], c["model"], c["outcome"]) for c in rows(self.r.state, "calls")]
        self.assertEqual(got, [("chat", "some-model", "done")] * 2)


class ChatStart(test_chat.Lane):
    def test_the_check_whether_to_start(self) -> None:
        self.does = lambda out: {"status": "done", "comment": "The run will do it.", "start": "now"}
        self.r.local.run_container = lambda *a: (0, json.dumps({"type": "result", "result": "now", **USED}), "", False)
        self.owner.ask(self.n, "Go ahead")
        self.run_chat()
        got = [(c["kind"], c["outcome"]) for c in rows(self.r.state, "calls")]
        self.assertEqual(got, [("chat", "done"), ("chat-start", "done")])


class Folder(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.at = dt.datetime(2026, 12, 20, 12, tzinfo=dt.UTC)


class Store(Folder):
    def stream(self, *messages: Any) -> Path:
        path = self.home / "stream.jsonl"
        path.write_text("".join(json.dumps(m) + "\n" for m in messages) + '{"type": "rate_limit_event", "cut')
        return path

    def test_readings(self) -> None:
        def event(**used: Any) -> dict:
            windows = {k: {"utilization": v, "resetsAt": self.at.timestamp() + 3601} for k, v in used.items()}
            return {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": windows}}

        def said(minute: int) -> dict:
            return {"type": "user", "timestamp": f"2026-12-20T12:{minute:02}:00.000Z"}

        odd = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"a": None, "b": {"resetsAt": "x"}}}}
        path = self.stream(
            event(five_hour=0.1, seven_day=0.4),
            said(5),
            event(five_hour=0.1, seven_day=0.41),
            {"type": "user", "timestamp": "1999-01-01T00:00:00Z"},
            odd,
            {"type": "rate_limit_event"},
            event(five_hour=None),
            said(9),
            event(five_hour=0.2),
        )
        got = metrics.readings(path, self.at, self.at + dt.timedelta(hours=1))
        self.assertEqual({r.resets_at for r in got}, {"2026-12-20T13:00:00Z"})
        want = [("five_hour", "00", 0.1), ("seven_day", "00", 0.4), ("seven_day", "05", 0.41), ("five_hour", "09", 0.2)]
        self.assertEqual([(r.window, r.at[14:16], r.used) for r in got], want)
        self.assertEqual(metrics.readings(self.home / "none", self.at, self.at), [])

    def test_a_transcript_that_grows(self) -> None:
        def event(used: float) -> str:
            windows = {"five_hour": {"utilization": used, "resetsAt": self.at.timestamp() + 3600}}
            return json.dumps({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": windows}}) + "\n"

        def said(minute: int) -> str:
            return json.dumps({"type": "user", "timestamp": f"2026-12-20T12:{minute:02}:00Z"}) + "\n"

        def look(path: Path | None) -> list[tuple]:
            return [(r.at[14:16], r.used) for r in live.look(path, self.at, self.at + dt.timedelta(hours=1))]

        live, path = metrics.LiveLimits(), self.home / "stream.jsonl"
        self.assertEqual(look(path), [])  # not there yet
        path.write_text('{"type": "sys')
        self.assertEqual(look(path), [])
        path.write_text(said(1) + event(0.1) + said(2) + event(0.2)[:40])
        self.assertEqual(look(path), [("01", 0.1)])
        with path.open("a") as f:
            f.write(event(0.2)[40:])
        self.assertEqual(look(path), [("02", 0.2)])
        with path.open("a") as f:
            f.write(said(3) + event(0.2))
        self.assertEqual(look(path), [("03", 0.2)])  # the same number, seen again
        self.assertEqual(look(None), [("03", 0.2)])  # the run is over
        path.write_text(said(4) + event(0.3) + said(5) * 20)  # longer than before, but another run
        self.assertEqual(look(path), [("04", 0.3)])

    def test_latest_limits(self) -> None:
        store = metrics.Metrics(self.home)
        self.assertEqual(store.latest_limits(), [])
        old, new, week = (
            metrics.Reading("five_hour", "2026-12-20T13:00:00Z", "2026-12-20T12:00:00Z", 0.9),
            metrics.Reading("five_hour", "2026-12-20T18:00:00Z", "2026-12-20T13:10:00Z", 0.1),
            metrics.Reading("seven_day", "2026-12-25T00:00:00Z", "2026-12-20T12:00:00Z", 0.5),
        )
        with store.change() as db:
            db.executemany("INSERT INTO limits VALUES (?, ?, ?, ?)", [new, old, week])
        self.assertEqual(sorted(store.latest_limits()), [new, week])

    def test_a_run_with_very_many_addresses(self) -> None:
        about = {"port": 443, "lan": False, "times": 1, "failed": 0}
        hosts = [{"host": f"h{i}.example.com", "listed": i != 999, **about} for i in range(1000)]
        store = metrics.Metrics(self.home)
        store.add_hosts("d/t", "egress.json", "", {"hosts": hosts, "more": 0}, self.at)
        got = rows(self.home, "run_hosts")
        self.assertEqual(
            (len(got), [r["host"] for r in got if not r["listed"]]), (metrics.HOSTS_MAX, ["h999.example.com"])
        )

    def test_odd_results(self) -> None:
        store = metrics.Metrics(self.home)
        for out in ("", "[]", '{"modelUsage": 5}', '{"total_cost_usd": "x", "modelUsage": {"m": null}}'):
            store.add_call(
                "d/t", kind="code", repo=None, model="m", started=self.at, ended=self.at, outcome="failed", out=out
            )
        self.assertEqual([c["cost_usd"] for c in rows(self.home, "calls")], [None] * 4)
        self.assertEqual(rows(self.home, "call_models"), [])

    def test_a_file_of_version_1(self) -> None:
        store = metrics.Metrics(self.home)
        store.add_task({"log": "d/1", "outcome": "done"}, dt.datetime.now(dt.UTC), 1)
        with store.change() as db:
            for table in ("prs", "proposals", "causes", "call_ends", "call_tools", "run_hosts", "ran_on"):
                db.execute(f"DROP TABLE {table}")
            db.execute("PRAGMA user_version = 1")
        metrics.Metrics(self.home).add_prs("o/app", [], dt.datetime.now(dt.UTC))
        self.assertEqual((len(rows(self.home, "tasks")), rows(self.home, "prs")), (1, []))

    def test_a_file_of_version_2(self) -> None:
        store = metrics.Metrics(self.home)
        with store.change() as db:
            db.execute("DROP TABLE call_tools")
            db.execute("PRAGMA user_version = 2")
        now, tools = dt.datetime.now(dt.UTC), {("missing", "psql"): 2}
        about: dict = {"kind": "code", "repo": "", "model": "m", "started": now, "ended": now, "outcome": "done"}
        metrics.Metrics(self.home).add_call("d/1", **about, out="{}", tools=tools)
        self.assertEqual(rows(self.home, "call_tools"), [{"call": 1, "problem": "missing", "tool": "psql", "times": 2}])

    def test_two_processes(self) -> None:
        code = (
            "import sys, datetime as dt; sys.path.insert(0, sys.argv[1]); import metrics\n"
            "now = dt.datetime.now(dt.UTC)\n"
            "for i in range(20): metrics.Metrics(sys.argv[2]).add_call(sys.argv[3], kind='code', repo=None, model='m',"
            " started=now, ended=now, outcome='done', out='{}')"
        )
        bin_dir = str(Path(R.__file__).parent)
        started = [subprocess.Popen([sys.executable, "-c", code, bin_dir, str(self.home), f"d/{i}"]) for i in range(3)]
        self.assertEqual([p.wait() for p in started], [0, 0, 0])
        self.assertEqual(len(rows(self.home, "calls")), 60)

    def test_the_file(self) -> None:
        with self.assertRaises(metrics.sqlite3.OperationalError):
            rows(self.home, "calls")  # reading doesn't create it
        self.assertFalse((self.home / metrics.DB_FILE).exists())
        store = metrics.Metrics(self.home)
        self.assertEqual(stat.S_IMODE(store.path.stat().st_mode), 0o600)
        with store.db() as db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(RuntimeError, "newer"):
            metrics.Metrics(self.home)


class Import(Folder):
    """The logs and the run log of a server that ran before metrics were kept."""

    def setUp(self) -> None:
        super().setUp()
        self.logs, self.data = self.home / "logs", self.home / "data"
        self.data.mkdir()
        self.git("init", "--quiet")
        self.log = self.data / "RUN_LOG.md"
        self.log.write_text("# Run log\n\n| started (UTC) | task | repo | outcome | link | minutes |\n|---|---|---|\n")
        self.commit("Start run log")
        self.ran("i7-202612201200", "#7 Fix it", "review", model="opus")
        self.ran("r-app-3-202612201300", "review o/app#3", "reviewed", resumed=True)
        self.row("#9 Setup", "blocked (setup)")
        self.commit("log: i9-202612201400 blocked (setup)")
        (self.logs / "dry-run" / "i1").mkdir(parents=True)
        (self.logs / "dry-run" / "i1" / "claude.json").write_text(json.dumps(USED))
        self.events = [
            {"kind": "task_finished", "log": "2026-12-20/i7-202612201200", "task_kind": "code", "effort": "bug"},
            {"kind": "paused"},
        ]

    def git(self, *args: str) -> None:
        test_burn.Burn.git("-C", self.data, *args)

    def commit(self, message: str) -> None:
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", message)

    def row(self, label: str, outcome: str) -> None:
        with open(self.log, "a") as f:
            f.write(f"| 2026-12-20 12:00 | {label} | o/app | {outcome} | - | 30 |\n")

    def ran(self, task: str, label: str, outcome: str, model: str = "sonnet", resumed: bool = False) -> None:
        folder = self.logs / "2026-12-20" / task
        folder.mkdir(parents=True)
        ended = self.at + dt.timedelta(minutes=30)
        info = test_burn.limits(self.at + dt.timedelta(hours=3), 0.3)
        info["unifiedWindows"]["seven_day"] = {"utilization": 0.6, "resetsAt": ended.timestamp() + 86400}
        (folder / "stream.jsonl").write_text(json.dumps({"type": "rate_limit_event", "rate_limit_info": info}) + "\n")
        flag = "--resume s1 " if resumed else ""
        (folder / "podman-cmd.txt").write_text(f"podman run -v /x:/work:Z agent claude -p {flag}--model {model} --x\n")
        (folder / "claude.json").write_text(json.dumps({**USED, "duration_ms": 30 * 60_000}))
        os.utime(folder / "claude.json", (ended.timestamp(),) * 2)
        self.row(label, outcome)
        self.commit(f"log: {task} {outcome}")

    def read(self) -> tuple[int, int]:
        store = metrics.Metrics(self.home)
        return store.import_old(self.logs, self.data, self.events, lambda t: t + dt.timedelta(days=5))

    def test_import(self) -> None:
        self.assertFalse(metrics.Metrics(self.home).imported())
        self.assertEqual(self.read(), (2, 3))
        self.assertTrue(metrics.Metrics(self.home).imported())
        first, second = rows(self.home, "calls")
        want = {"kind": "code", "repo": "o/app", "model": "opus", "started_at": "2026-12-20T12:00:00Z", "minutes": 30}
        self.assertEqual({k: first[k] for k in want}, want)
        self.assertEqual(
            (first["session_reset"], first["week_reset"]), ("2026-12-20T15:00:00Z", "2026-12-21T12:30:00Z")
        )
        self.assertEqual((second["kind"], second["resumed"], second["model"]), ("review", 1, "sonnet"))
        got = [(t["id"], t["kind"], t["effort"], t["outcome"]) for t in rows(self.home, "tasks")]
        want_tasks = [
            ("i7-202612201200", "code", "bug", "review"),
            ("r-app-3-202612201300", "review", "", "reviewed"),
            ("i9-202612201400", "", "", "blocked (setup)"),
        ]
        self.assertEqual(got, want_tasks)

    def test_twice_is_once(self) -> None:
        tables = ("calls", "call_models", "tasks", "limits")
        self.read()
        before = [rows(self.home, t) for t in tables]
        self.read()
        self.assertEqual([rows(self.home, t) for t in tables], before)

    def test_what_a_run_wrote_itself_counts(self) -> None:
        folder, store = "2026-12-20/i7-202612201200", metrics.Metrics(self.home)
        live: dict = {"kind": "code", "repo": "", "model": "live", "started": self.at, "ended": self.at}
        store.add_call(folder, **live, outcome="done", out="{}")
        self.read()
        self.assertEqual([c["model"] for c in rows(self.home, "calls") if c["log"] == folder], ["live"])
        store.add_call("2026-12-20/r-app-3-202612201300", **live, outcome="done", out="{}")
        self.assertEqual([c["model"] for c in rows(self.home, "calls")], ["live", "live"])
        self.assertEqual(rows(self.home, "call_models"), [])

    def test_how_the_old_calls_ended(self) -> None:
        self.read()
        folder = self.logs / "2026-12-20" / "i7-202612201200"
        end = {**USED, "subtype": "error_max_turns", "is_error": True, "num_turns": 80}
        (folder / "claude.json").write_text(json.dumps(end))
        (self.logs / "2026-12-20" / "r-app-3-202612201300" / "claude.json").unlink()
        store, asked = metrics.Metrics(self.home), []

        def outcome(out: str, err: str, said: dict | None) -> str:
            asked.append((json.loads(out)["num_turns"], err, said))
            return "failed"

        with store.change() as db:
            db.execute("DELETE FROM call_ends")
        self.assertFalse(store.ends_read())
        self.assertEqual(store.read_ends(self.logs, outcome), 1)
        self.assertTrue(store.ends_read())
        self.assertEqual(asked, [(80, "", None)])
        self.assertEqual([c["outcome"] for c in rows(self.home, "calls")], ["failed", ""])
        self.assertEqual([(e["turns"], e["how"]) for e in rows(self.home, "call_ends")], [(80, "error_max_turns")])

    def test_the_addresses_of_runs(self) -> None:
        def seen(*hosts: tuple) -> dict:
            keys = ("host", "port", "listed", "lan", "times", "failed")
            return {"hosts": [dict(zip(keys, h, strict=True)) for h in hosts], "more": 0}

        def stored() -> list[tuple]:
            got = rows(self.home, "run_hosts")
            return sorted((r["log"], r["record"], r["repo"], r["host"], r["times"], r["failed"]) for r in got)

        self.read()
        old, gone = self.logs / "2026-12-20" / "i7-202612201200", self.logs / "2026-12-20" / "x"
        gone.mkdir()
        (old / "egress.json").write_text(json.dumps(seen(("a.example.com", 443, True, False, 2, 0))))
        (old / "unit-egress.json").write_text(json.dumps(seen(("b.example.com", 443, False, False, 1, 1))))
        (gone / "egress.json").write_text("{")
        (gone / "odd-egress.json").write_text('{"hosts": [5]}')
        store, folder = metrics.Metrics(self.home), "2026-12-20/i7-202612201200"
        new = seen(("a.example.com", 443, False, False, 3, 1))
        store.add_hosts("d/new", "egress.json", "o/web", new, self.at)
        store.add_hosts("d/new", "egress.json", "o/web", new, self.at)  # a second start in the same folder
        self.assertFalse(store.hosts_read())
        for _ in range(2):  # again adds nothing
            with self.assertLogs("runner", "WARNING"):
                self.assertEqual(store.read_hosts(self.logs), 4)
        self.assertTrue(store.hosts_read())
        (repo,) = {c["repo"] for c in rows(self.home, "calls") if c["log"] == folder}
        self.assertEqual(stored(), [
            (folder, "egress.json", repo, "a.example.com", 2, 0),
            (folder, "unit-egress.json", repo, "b.example.com", 1, 1),
            ("d/new", "egress.json", "o/web", "a.example.com", 6, 2),
        ])  # fmt: skip

    def test_the_tools_that_old_calls_could_not_use(self) -> None:
        self.read()
        folder = "2026-12-20/i7-202612201200"
        call = {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "psql -l"}}
        got = {"type": "tool_result", "tool_use_id": "t", "is_error": True, "content": "bash: psql: command not found"}
        lines = [{"type": "assistant", "message": {"content": [call]}}, {"type": "user", "message": {"content": [got]}}]
        (self.logs / folder / "stream.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
        store = metrics.Metrics(self.home)
        self.assertFalse(store.tools_read())
        self.assertEqual(store.read_tools(self.logs, lambda repo: {}), 1)
        self.assertTrue(store.tools_read())
        (id_,) = [c["id"] for c in rows(self.home, "calls") if c["log"] == folder]
        self.assertEqual(
            rows(self.home, "call_tools"), [{"call": id_, "problem": "missing", "tool": "psql", "times": 1}]
        )
        self.assertEqual(store.read_tools(self.logs, lambda repo: {}), 1)  # again adds nothing
        self.assertEqual(len(rows(self.home, "call_tools")), 1)
        about: dict = {"kind": "code", "repo": "", "model": "m", "started": self.at, "ended": self.at}
        store.add_call(folder, **about, outcome="done", out="{}")  # takes the place of the imported one
        self.assertEqual(rows(self.home, "call_tools"), [])

    def test_no_logs(self) -> None:
        store = metrics.Metrics(self.home)
        self.assertEqual(store.import_old(self.home / "none", self.home / "none", [], lambda t: t), (0, 0))


if __name__ == "__main__":
    unittest.main()
