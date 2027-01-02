"""Tests for runner/bin/dashboard_metrics.py: what the Metrics page makes of the stored numbers."""

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import dashboard_metrics as DM
import metrics as M

NOW = dt.datetime(2026, 12, 20, 18, tzinfo=dt.UTC)  # a Sunday
HOUR = dt.timedelta(hours=1)


class Reports(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.store = M.Metrics(self.state)

    def report(self, days: int = 7) -> dict:
        return DM.Report(self.state, NOW, days, "America/Hermosillo", 48, lambda n: f"#/task/{n}").data()

    def call(
        self, ago: float, cost: float | None = 1.0, session: str = "", log: str = "d/t", **more: Any
    ) -> dt.datetime:
        """A run of an hour that began `ago` hours before NOW."""
        used = {
            n: {"outputTokens": round((c or 0) * 100), "costUSD": c}
            for n, c in more.pop("models", {"opus": cost}).items()
        }
        out = {} if cost is None else {"total_cost_usd": cost, "session_id": session, "modelUsage": used}
        out |= more.pop("final", {})
        start = NOW - ago * HOUR
        about = {"kind": "code", "repo": "o/app", "model": "asked", "outcome": "done", **more}
        self.store.add_call(log, started=start, ended=start + HOUR, out=json.dumps(out), **about)
        return start

    def task(self, ago: float, outcome: str = "review", cause: str = "", **more: Any) -> None:
        info = {"log": f"d/{ago}", "task_kind": "code", "repo": "o/app", "outcome": outcome, **more}
        self.store.add_task(info, NOW - ago * HOUR, 60, cause)

    def limit(self, window: str, reset: dt.datetime, *seen: tuple[float, float]) -> None:
        with self.store.change() as db:
            rows = [(window, M.stamp(reset), M.stamp(NOW - ago * HOUR), used) for ago, used in seen]
            db.executemany("INSERT INTO limits VALUES (?, ?, ?, ?)", rows)

    def test_a_resumed_session_counts_once(self) -> None:
        self.call(400, 1, "s")  # before both periods
        self.call(9, 3, "s", resumed=True)
        self.call(8, None, "s", resumed=True)  # timed out: its share is in the next one's numbers
        self.call(7, 4.5, "s", resumed=True)
        got = self.report()
        self.assertEqual((got["totals"]["cost"], got["totals"]["runs"], got["totals"]["minutes"]), (3.5, 3, 180))
        opus = [m for m in got["models"] if m["model"] == "opus"]
        self.assertEqual([(m["runs"], m["output"], m["cost"]) for m in opus], [(2, 350, 3.5)])

    def test_a_resumed_session_that_starts_from_zero(self) -> None:
        self.call(9, 3, "s")
        self.call(8, 1, "s", resumed=True)
        self.assertEqual(self.report()["totals"]["cost"], 4)

    def test_the_period_before(self) -> None:
        self.call(24 * 8)
        self.assertIsNone(self.report()["before"])  # that period isn't known from its start
        self.call(24 * 20)
        self.call(3, None)
        got = self.report()
        self.assertEqual((got["before"]["runs"], got["before"]["cost"]), (1, 1))
        self.assertEqual((got["totals"]["runs"], got["totals"]["cost"]), (1, None))

    def test_days_are_local(self) -> None:
        self.call(12)  # 06:00 UTC on Sunday is Saturday evening in Hermosillo
        got = self.report()
        self.assertEqual([m["day"] for m in got["models"]], ["2026-12-19"])
        self.assertEqual(got["start"], "2026-12-14T07:00:00Z")

    def test_outcomes(self) -> None:
        ends = (
            "review",
            "review (workflow token)",
            "reviewed",
            "no-op",
            "blocked (setup)",
            "usage_limit",
            "timeout",
            "runner-lost",
        )
        for i, outcome in enumerate(ends):
            self.task(i + 1, outcome, effort="bug")
        self.task(20, "review", task_kind="followup", effort="bug")
        got = self.report()
        bug = {"kind": "bug", "pr": 2, "done": 2, "blocked": 1, "limit": 2, "failed": 1}
        self.assertEqual(got["kinds"], [bug, {**dict.fromkeys(bug, 0), "kind": "followup", "pr": 1}])
        self.assertEqual((got["totals"]["tasks"], got["totals"]["prs"]), (7, 2))

    def test_sessions_and_a_burn(self) -> None:
        reset = NOW - 2 * HOUR
        self.limit("five_hour", reset, (6.5, 0.2), (5, 0.6), (4.9, 0.55), (2.5, 0.95))
        self.call(6.5, log="d/1", session_reset=reset)
        self.call(4, log="d/2", session_reset=reset + dt.timedelta(minutes=1), burn="b")
        self.task(6.5)
        self.task(4)
        self.task(2.5)  # finished after the reset
        asked = {"id": "b", "asked_at": (NOW - 5 * HOUR).isoformat(), "resets_at": reset.isoformat()}
        self.store.note_burn(None, asked, NOW)
        got = self.report()
        (session,) = got["sessions"]
        want = {"reset": M.stamp(reset), "tasks": 2, "runs": 2, "used": 0.95, "burn": True, "minutes": 120}
        self.assertEqual({k: session[k] for k in want}, want)
        (burn,) = got["burns"]
        self.assertEqual((burn["end"], burn["tasks"]), (M.stamp(reset), 1))
        self.assertEqual((burn["cli"], burn["used_from"], burn["used_to"]), ("Claude", 0.6, 0.95))
        self.store.note_burn(None, {**asked, "id": "o"}, NOW, "opencode")
        other = next(b for b in self.report()["burns"] if b["cli"] == "OpenCode")
        self.assertEqual((other["used_from"], other["used_to"]), (None, None))  # what is kept is about Claude's limits

    def test_weeks(self) -> None:
        reset = NOW + 24 * HOUR
        self.limit("seven_day", reset, (30, 0.3), (20, 0.29), (10, 0.5))
        self.call(30, week_reset=reset + 3 * HOUR)  # from config.toml, a little off
        self.call(24 * 7, week_reset=reset - DM.WEEK)
        last, this = self.report()["weeks"]
        self.assertEqual((last["used"], last["runs"], last["points"]), (None, 1, []))
        self.assertEqual((this["used"], this["runs"], [p["used"] for p in this["points"]]), (0.5, 1, [0.3, 0.5]))

    def test_repos(self) -> None:
        self.call(5)
        self.call(4, repo=None, kind="chat")
        self.call(3)
        self.task(5)
        got = [(r["repo"], r["tasks"], r["runs"], r["minutes"]) for r in self.report()["repos"]]
        self.assertEqual(got, [("o/app", 1, 2, 120), ("", 0, 1, 60)])

    def test_runners(self) -> None:
        self.task(5)  # from before there were several
        self.task(4, runner="big-pc")
        self.task(3, "blocked", runner="big-pc")
        got = [(r["runner"], r["tasks"], r["stopped"], r["minutes"]) for r in self.report()["runners"]]
        self.assertEqual(got, [("big-pc", 2, 1, 120), ("local", 1, 0, 60)])

    def pr(self, branch: str, state: str = "MERGED", ago: float = 20, took: float = 2, number: int = 0) -> dict:
        opened = NOW - ago * HOUR
        ended = None if state == "OPEN" else M.stamp(opened + took * HOUR)
        return {
            "url": f"{branch}/{ago}",
            "number": number,
            "headRefName": branch if "/" in branch else f"agent/{branch}",
            "state": state,
        } | {
            "createdAt": M.stamp(opened),
            "closedAt": ended,
        }

    def proposal(self, number: int, ago: float = 30, **more: Any) -> dict:
        about = {"number": number, "repo": "o/app", "filed_at": M.stamp(NOW - ago * HOUR), "closed_at": ""}
        return {**about, "needs_user": 0, "bundle": None, **more}

    def test_prs_by_source(self) -> None:
        self.assertIsNone(self.report()["prs"])
        self.assertIsNone(self.report()["proposals"])
        self.store.add_proposals([self.proposal(5)], NOW)
        prs = [
            self.pr("5-a", took=1),
            self.pr("claude/6-b", took=3),
            self.pr("6-b", "CLOSED", ago=19),
            self.pr("claude/maint-deps-20261219", "OPEN"),
            self.pr("memory-1"),
            self.pr("claude/memory-2"),
            self.pr("something"),
            self.pr("7-old", ago=24 * 20),
        ]
        self.store.add_prs("o/app", prs, NOW)
        self.store.note_sync(NOW)
        got = self.report()["prs"]
        want = [
            ("task", 1, 1, 0),
            ("proposal", 1, 0, 0),
            ("maintenance", 0, 0, 1),
            ("memory", 2, 0, 0),
            ("other", 1, 0, 0),
        ]
        self.assertEqual([(s["source"], s["merged"], s["closed"], s["open"]) for s in got["sources"]], want)
        self.assertEqual(got["to_merge"], 120)

    def test_the_path_of_proposals(self) -> None:
        shut = M.stamp(NOW)
        self.store.add_proposals(
            [
                self.proposal(1),  # two PRs, the second one merged
                self.proposal(2, bundle=1),
                self.proposal(3),  # waits
                self.proposal(4, closed_at=shut),  # never run
                self.proposal(5),  # run, no PR
                self.proposal(6),  # its PR was closed; the run isn't known
                self.proposal(7, needs_user=1),
                self.proposal(8, ago=24 * 20),
            ],
            NOW,
        )
        prs = [self.pr("1-a", "CLOSED", ago=20), self.pr("1-a", ago=10, took=4), self.pr("6-b", "CLOSED")]
        self.store.add_prs("o/app", prs, NOW)
        self.store.note_sync(NOW)
        self.task(22, id="i1-202612192000")
        self.task(12, id="i1-202612200600")
        self.task(25, "no-op", id="i5-202612191700")
        got = self.report()["proposals"]
        ends = {"waiting": 1, "dropped": 1, "no_pr": 1, "open": 0, "closed": 1, "merged": 2, "needs_user": 1}
        self.assertEqual({k: got[k] for k in ends}, ends)
        self.assertEqual((got["to_run"], got["to_pr"], got["to_merge"]), (480, 120, 840))

    def test_run_times(self) -> None:
        for i in range(10):
            self.call(i + 2, log=f"d/{i + 2}")
            self.task(i + 2, effort="bug")
        self.call(20, kind="chat")
        got = self.report()["run_times"]
        self.assertEqual(
            [(r["kind"], r["runs"], r["median"], r["total"]) for r in got], [("bug", 10, 60, 600), ("chat", 1, 60, 60)]
        )

    def stopped(self, ago: float, outcome: str, said: str = "", how: str = "", **more: Any) -> None:
        if said:
            self.call(ago, 2, log=f"d/{ago}", outcome=said, final={"subtype": how, "num_turns": 9})
        self.task(ago, outcome, **more)

    def test_problems(self) -> None:
        self.call(24 * 20)
        self.stopped(24 * 8, "blocked", cause="tests")
        self.stopped(30, "blocked", "done", cause="tests", id="i12-202612191200", label="#12 Fix it")
        self.stopped(29, "blocked", "done", cause="tests", link="https://x/pull/3")
        self.stopped(28, "blocked", "needs_input")
        self.stopped(27, "blocked", "failed", "error_max_turns")
        self.stopped(26, "failed", "failed", "success")
        self.stopped(25, "blocked", "timeout")
        self.stopped(24, "rejected", "done")
        self.stopped(23, "blocked (setup)")
        self.stopped(22, "gave up")
        self.stopped(21, "usage_limit", "usage_limit")
        self.stopped(20, "review", "done")
        self.stopped(19, "blocked", task_kind="release")
        self.stopped(18, "blocked")
        got = self.report()["problems"]
        self.assertEqual((got["tasks"], got["stopped"], got["minutes"], got["cost"]), (12, 11, 420, 14))
        self.assertEqual(got["before"], {"tasks": 1, "stopped": 1})
        first, *others = got["causes"]
        want = {"cause": "tests", "tasks": 2, "before": 1, "minutes": 120, "cost": 4}
        self.assertEqual({k: first[k] for k in want}, want)
        self.assertEqual(first["last"]["url"], "https://x/pull/3")
        names = ["check", "failed", "fixes", "question", "release", "setup", "timeout", "turns", "unknown"]
        self.assertEqual([(c["cause"], c["tasks"], c["before"]) for c in others], [(n, 1, 0) for n in names])

    def test_the_link_to_a_task(self) -> None:
        self.stopped(3, "blocked", cause="clone", id="i12-202612201500", label="#12 Fix it")
        (cause,) = self.report()["problems"]["causes"]
        self.assertEqual(
            (cause["before"], cause["last"]["url"], cause["last"]["label"]), (None, "#/task/12", "#12 Fix it")
        )

    def test_the_causes_are_in_the_schema(self) -> None:
        spec = json.loads((Path(DM.__file__).with_name("openapi.json")).read_text())
        known = spec["components"]["schemas"]["MetricsCause"]["properties"]["cause"]["enum"]
        recorded = {"tests", "workflows", "environment", "dependency", "history", "clone"}
        self.assertEqual({*DM.ENDED.values(), *recorded, "release", "check", "turns", "failed", "unknown"}, set(known))

    def test_results_and_models(self) -> None:
        self.call(30, 5, log="d/30")
        self.call(5, 1, log="d/5", models={"sonnet": 1.0, "haiku": 0.1})
        self.task(30, "blocked")
        self.task(5)
        self.task(4, "usage_limit")
        got = self.report()
        blank = dict.fromkeys(DM.OUTCOMES, 0)
        days = [{"day": "2026-12-19", **blank, "blocked": 1}, {"day": "2026-12-20", **blank, "pr": 1, "limit": 1}]
        self.assertEqual(got["results"], days)
        rows = [(r["model"], r["tasks"], r["stopped"], r["cost"]) for r in got["by_model"]]
        self.assertEqual(rows, [("opus", 1, 1, 5), ("sonnet", 1, 0, 1)])
        self.assertEqual([(r["tasks"], r["stopped"]) for r in got["repos"]], [(2, 1)])

    def test_follow_ups_and_reviews(self) -> None:
        def followup(ago: float, number: int, why: str, outcome: str = "review") -> None:
            self.task(ago, outcome, task_kind="followup", label=f"o/app#{number} follow-up ({why})")

        self.assertIsNone(self.report()["fixes"]["merged"])
        prs = [self.pr("1-a", number=1), self.pr("2-b", number=2), self.pr("3-c", "OPEN", number=3)]
        self.store.add_prs("o/app", prs, NOW)
        self.store.note_sync(NOW)
        followup(9, 1, "ci, review")
        followup(8, 1, "ci")
        followup(7, 3, "ci")
        followup(6, 2, "conflict", "usage_limit")
        for i, verdict in enumerate(("clean", "clean", "high")):
            self.task(5 - i, f"reviewed ({verdict})", task_kind="review")
        got = self.report()
        reasons = [{"reason": "ci", "times": 3, "prs": 2}, {"reason": "review", "times": 1, "prs": 1}]
        self.assertEqual(got["fixes"], {"reasons": reasons, "merged": 2, "at_once": 1})
        self.assertEqual(got["reviews"], {"clean": 2, "low": 0, "medium": 0, "high": 1})

    def test_turns(self) -> None:
        self.call(5, final={"num_turns": 10})
        self.call(4, final={"num_turns": 20})
        self.call(3, resumed=True, final={"num_turns": 900})
        self.assertEqual(self.report()["run_times"][0]["turns"], 15)

    def test_tools(self) -> None:
        lint, psql = ("refused", "uvx actionlint"), ("missing", "psql")
        self.call(24 * 9, log="d/0", tools={psql: 50})  # before the period
        self.call(9, log="d/9", tools={lint: 1, psql: 5})
        self.call(5, log="d/5", repo="o/web", tools={lint: 2})
        self.call(1, log="d/going", tools={("refused", ""): 1})
        self.task(9, id="i3-1", label="#3 Old")
        self.task(5, id="i4-1", label="#4 New")
        got = self.report()["tools"]
        last = {"at": M.stamp(NOW - 5 * HOUR), "label": "#4 New", "url": "#/task/4"}
        repos = ["o/app", "o/web"]
        want = {"tool": "uvx actionlint", "problem": "refused", "runs": 2, "times": 3, "repos": repos, "last": last}
        self.assertEqual(got[0], want)
        self.assertEqual([(t["tool"], t["runs"], t["times"]) for t in got[1:]], [("psql", 1, 5), ("", 1, 1)])
        self.assertEqual(got[2]["last"], {"at": M.stamp(NOW - HOUR), "label": "", "url": ""})

    def hosts(self, ago: float, *hosts: tuple, repo: str = "o/app", record: str = "egress.json") -> None:
        keys = ("host", "port", "listed", "lan", "times", "failed")
        seen = {"hosts": [dict(zip(keys, h, strict=True)) for h in hosts]}
        self.store.add_hosts(f"d/{ago}", record, repo, seen, NOW - ago * HOUR)

    def test_addresses(self) -> None:
        self.call(9)
        self.hosts(24 * 9, ("old.example.com", 443, False, False, 1, 0))  # before the period
        self.hosts(9, ("cdn.example.com", 443, False, False, 2, 1), ("x.example.com", 8443, False, False, 1, 0))
        self.hosts(9, ("cdn.example.com", 443, False, False, 1, 0), record="unit-egress.json")
        self.hosts(5, ("cdn.example.com", 443, False, False, 1, 0), ("nas", 80, False, True, 9, 0), repo="o/web")
        self.hosts(3, ("x.example.com", 8443, True, False, 1, 0), repo="")  # its rule was added meanwhile
        self.task(5, id="i4-1", label="#4 New")
        got = self.report()["addresses"]
        last = {"at": M.stamp(NOW - 5 * HOUR), "label": "#4 New", "url": "#/task/4"}
        want = {"host": "cdn.example.com", "port": 443, "listed": False, "private": False, "rule": "cdn.example.com"}
        want |= {"runs": 2, "times": 4, "failed": 1, "repos": ["o/app", "o/web"], "last": last}
        self.assertEqual(got[0], want)
        self.assertEqual([(a["host"], a["listed"], a["rule"]) for a in got[1:]],
                         [("nas", False, ""), ("x.example.com", True, "")])  # fmt: skip
        self.assertEqual(got[2]["last"], {"at": M.stamp(NOW - 3 * HOUR), "label": "", "url": ""})

    def test_a_file_of_version_3(self) -> None:
        self.call(3)
        self.assertEqual(self.report()["addresses"], [])
        with self.store.change() as db:
            db.execute("DROP TABLE run_hosts")
            db.execute("PRAGMA user_version = 3")
        self.assertIsNone(self.report()["addresses"])

    def test_a_file_of_version_2(self) -> None:
        self.call(3)
        self.assertEqual(self.report()["tools"], [])
        with self.store.change() as db:
            db.execute("DROP TABLE call_tools")
            db.execute("PRAGMA user_version = 2")
        self.assertIsNone(self.report()["tools"])

    def test_a_file_of_version_1(self) -> None:
        self.call(3)
        self.task(4, "blocked")
        with self.store.change() as db:
            for table in ("prs", "proposals", "causes", "call_ends", "call_tools", "run_hosts"):
                db.execute(f"DROP TABLE {table}")
            db.execute("PRAGMA user_version = 1")
        got = self.report()
        self.assertEqual([c["cause"] for c in got["problems"]["causes"]], ["unknown"])
        self.assertEqual((got["fixes"]["merged"], got["run_times"][0]["turns"]), (None, None))
        self.assertEqual((got["prs"], got["proposals"], got["totals"]["runs"]), (None, None, 1))


if __name__ == "__main__":
    unittest.main()
