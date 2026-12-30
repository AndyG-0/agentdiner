"""How the runner calls `gh`: waiting for rate limits, repeating what is safe to repeat, and spacing out writes."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

BIN = Path(__file__).resolve().parents[1] / "bin"
spec = importlib.util.spec_from_file_location("runner_gh_test", BIN / "runner.py")
assert spec and spec.loader
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

HOURLY = "gh: API rate limit exceeded for user ID 1. (HTTP 403)"
SECONDARY = "gh: You have exceeded a secondary rate limit. Please wait a few minutes before you try again. (HTTP 403)"
VIEW = ("issue", "view", "1", "-R", "o/q")
CREATE = ("issue", "create", "-R", "o/q", "--title", "t")


class GhTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = 1_000_000.0
        self.answers: list[str] = []  # what the next calls fail with; "" and no more entries: they work
        self.calls: list[tuple] = []
        self.sleeps: list[float] = []
        self.reset: float | None = None  # when the hourly limit resets, if it is used up
        r = runner.Runner.__new__(runner.Runner)
        r.gh_env, r.readonly, r.owner = {}, False, "owner"
        self.r = r

        def run(cmd: list, *, check: bool = True, **kw: Any) -> subprocess.CompletedProcess:
            if cmd[1:] == ["api", "rate_limit"]:
                core = {"remaining": 0 if self.reset else 9, "reset": self.reset or self.clock + 3000}
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"resources": {"core": core}}), "")
            self.calls.append(tuple(cmd[1:]))
            error = self.answers.pop(0) if self.answers else ""
            return subprocess.CompletedProcess(cmd, 1 if error else 0, "" if error else "ok", error)

        def sleep(seconds: float) -> None:
            self.clock += seconds
            if seconds:
                self.sleeps.append(seconds)

        for target, name, new in (
            (runner, "run", run),
            (runner.time, "sleep", sleep),
            (runner.time, "time", lambda: self.clock),
            (runner.time, "monotonic", lambda: self.clock),
            (runner.random, "uniform", lambda a, b: a),
        ):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def test_hourly_limit_waits_for_the_reset(self) -> None:
        self.answers, self.reset = [HOURLY], self.clock + 1800
        self.assertEqual(self.r.gh(*VIEW), "ok")
        self.assertEqual(self.sleeps, [1805])

    def test_other_limits_wait_longer_each_time(self) -> None:
        self.answers = [SECONDARY] * 6
        self.assertEqual(self.r.gh(*CREATE), "ok")  # GitHub refused it each time, so repeating a write is safe
        self.assertEqual(self.sleeps, [60, 120, 240, 480, 900, 900])

    def test_a_wrong_clock_does_not_hammer_github(self) -> None:
        self.answers, self.reset = [HOURLY] * 3, self.clock - 100
        self.r.gh(*VIEW)
        self.assertEqual(self.sleeps, [5, 120, 240])

    def test_gives_up_once_and_not_for_every_call(self) -> None:
        self.answers = [SECONDARY] * 100
        with self.assertRaisesRegex(runner.RunnerError, "secondary rate limit"):
            self.r.gh(*VIEW)
        self.assertLessEqual(sum(self.sleeps), runner.GH_MAX_WAIT_S)
        waits = len(self.sleeps)
        self.assertIsNone(self.r.gh_json(*VIEW, check_ok=True))
        self.assertEqual(len(self.sleeps), waits)
        self.answers = []
        self.r.gh(*VIEW)
        self.answers = [SECONDARY]
        self.r.gh(*VIEW)  # it worked in between: waiting makes sense again
        self.assertEqual(len(self.sleeps), waits + 1)

    def test_server_errors(self) -> None:
        down = "HTTP 502: Bad Gateway (https://api.github.com/graphql)"
        self.answers = [down, "Post: dial tcp: lookup api.github.com: no such host"]
        self.assertEqual(self.r.gh(*VIEW), "ok")
        self.assertEqual(self.sleeps, [2, 8])
        self.answers, self.calls = [down] * 9, []
        with self.assertRaisesRegex(runner.RunnerError, "502"):
            self.r.gh(*VIEW)
        self.assertEqual(len(self.calls), 4)
        self.answers, self.calls = [down], []
        with self.assertRaises(runner.RunnerError):
            self.r.gh(*CREATE)  # it may have been filed
        self.assertEqual(len(self.calls), 1)

    def test_other_errors_fail_at_once(self) -> None:
        self.answers = ["GraphQL: Could not resolve to an Issue"]
        with self.assertRaisesRegex(runner.RunnerError, r"command failed \(1\): gh issue view"):
            self.r.gh(*VIEW)
        self.answers = ["HTTP 404: Not Found"]
        self.assertEqual(self.r.gh(*VIEW, check=False), "")
        self.assertEqual((len(self.calls), self.sleeps), (2, []))

    def test_what_can_run_twice(self) -> None:
        for args, want in (
            (("api", "repos/o/q/issues/1/events?per_page=100"), True),
            (("api", "-X", "PATCH", "repos/o/q/issues/comments/1", "-F", "body=@-"), True),
            (("api", "-X", "POST", "repos/o/q/issues/1/comments", "-F", "body=@-"), False),
            (("api", "repos/o/q/issues/1/comments", "-f", "body=x"), False),
            (("api", "graphql", "-f", "query=query($o:String!){x}"), True),
            (("api", "graphql", "-f", "query=mutation($o:String!){x}"), False),
            (("issue", "close", "1"), True),
            (("issue", "comment", "1"), False),
            (("pr", "create"), False),
            (("pr", "merge", "1"), False),
        ):
            with self.subTest(args=args):
                self.assertEqual(runner.gh_repeatable(args), want)

    def test_writes_are_a_second_apart(self) -> None:
        self.r.gh_write("one", *CREATE)
        self.r.gh_write("two", *CREATE)
        self.assertEqual(self.sleeps, [runner.GH_WRITE_GAP_S])
        self.r.gh(*VIEW)
        self.assertEqual(len(self.sleeps), 1)

    def test_gh_version(self) -> None:
        for said, ok in (("2.50.0", True), ("2.108.0", True), ("3.0.1", True), ("2.46.0", False), ("", False)):
            with self.subTest(version=said):
                self.r.gh = lambda *a, said=said: f"gh version {said} (2026-01-01)\n" if said else "?"
                self.assertEqual(self.r.gh_problem() is None, ok)


if __name__ == "__main__":
    unittest.main()
