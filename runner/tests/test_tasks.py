"""Tests for the task store (runner/bin/tasks.py). Run: python3 -m unittest discover -s runner/tests"""

import argparse
import base64
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

BIN = Path(__file__).parents[1] / "bin"


def load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


tasks = load("tasks_under_test", BIN / "tasks.py")
runner = load("runner_for_tasks", BIN / "runner.py")
REPO = ["-R", "o/queue"]


class FakeRunner:
    queue_repo = "o/queue"

    def __init__(self) -> None:
        self.reads: list[tuple] = []
        self.writes: list[tuple] = []
        self.answer: Any = None
        self.out = ""

    def gh_json(self, *args: str, **kwargs: Any) -> Any:
        self.reads.append((list(args), kwargs))
        return self.answer

    def gh_write(self, desc: str, *args: str, **kwargs: Any) -> str:
        self.writes.append((desc, list(args), kwargs))
        return self.out


class GitHubTasksTests(unittest.TestCase):
    """The exact `gh` calls: GitHub mode must not change when the store does."""

    def setUp(self) -> None:
        self.r = FakeRunner()
        self.t = tasks.GitHubTasks(self.r)

    def test_find(self) -> None:
        self.r.answer = [{"number": 1}]
        self.assertEqual(self.t.find("number", label="ready"), [{"number": 1}])
        self.t.find("number", state="all", updated_since="2026-12-01", limit=50, best_effort=True)
        self.t.find("number", label="digest", author="bot", limit=1)
        start = ["issue", "list", *REPO, "--state"]
        self.assertEqual(
            self.r.reads,
            [
                ([*start, "open", "--label", "ready", "--json", "number", "--limit", "1000"], {}),
                (
                    [*start, "all", "--search", "updated:>=2026-12-01", "--json", "number", "--limit", "50"],
                    {"check_ok": True},
                ),
                ([*start, "open", "--label", "digest", "--author", "bot", "--json", "number", "--limit", "1"], {}),
            ],
        )

    def test_failed_reads(self) -> None:
        self.assertEqual(self.t.find("number", best_effort=True), [])
        self.assertIsNone(self.t.view(1, "body", best_effort=True))
        self.assertEqual(self.t.events(1, best_effort=True), [])
        self.assertEqual(self.t.last_edit(1), {})
        self.assertTrue(all(kwargs == {"check_ok": True} for _, kwargs in self.r.reads))
        self.r.gh_json = mock.Mock(side_effect=RuntimeError("down"))  # type: ignore[method-assign]
        with self.assertRaises(RuntimeError):  # without best_effort the caller must hear about it
            self.t.events(1)

    def test_view_and_events(self) -> None:
        self.t.view("7", "body")
        self.t.events(7)
        self.assertEqual(
            [a for a, _ in self.r.reads],
            [["issue", "view", "7", *REPO, "--json", "body"], ["api", "repos/o/queue/issues/7/events?per_page=100"]],
        )

    def test_create(self) -> None:
        self.r.out = "https://github.com/o/queue/issues/42\n"
        got = self.t.create("T", "B", labels="proposed,code", desc="file it")
        self.assertEqual(got, (42, "https://github.com/o/queue/issues/42"))
        args = ["issue", "create", *REPO, "--title", "T", "--label", "proposed,code", "--body-file", "-"]
        self.assertEqual(self.r.writes, [("file it", args, {"input": "B"})])
        self.r.out = ""  # --no-publish
        self.assertEqual(self.t.create("T", "B"), (None, ""))

    def test_label_and_close(self) -> None:
        self.t.label(3, add="review", remove="ready,in-progress", desc="label #3 -> review")
        self.t.label(3, remove="approve-workflows", check=False)
        self.t.close(3, "not planned", check=False)
        self.t.close(3)
        edit, close = ["issue", "edit", "3", *REPO], ["issue", "close", "3", *REPO]
        self.assertEqual(
            self.r.writes,
            [
                ("label #3 -> review", [*edit, "--add-label", "review", "--remove-label", "ready,in-progress"], {}),
                ("label #3 -approve-workflows", [*edit, "--remove-label", "approve-workflows"], {"check": False}),
                ("close #3", [*close, "--reason", "not planned"], {"check": False}),
                ("close #3", close, {}),
            ],
        )

    def test_comments(self) -> None:
        self.r.out = '{"id": 99}'
        self.t.comment(3, "hi")
        self.assertEqual(self.t.add_status(3, "s"), 99)
        self.t.edit_comment(3, 99, "s2")
        self.assertEqual(
            [(a, k) for _, a, k in self.r.writes],
            [
                (["issue", "comment", "3", *REPO, "--body-file", "-"], {"input": "hi"}),
                (["api", "-X", "POST", "repos/o/queue/issues/3/comments", "-F", "body=@-"], {"input": "s"}),
                (["api", "-X", "PATCH", "repos/o/queue/issues/comments/99", "-F", "body=@-"], {"input": "s2"}),
            ],
        )

    def test_names(self) -> None:
        self.assertEqual(self.t.url(3), "https://github.com/o/queue/issues/3")
        self.assertEqual(self.t.ref(3), "o/queue#3")


class RunnerUsesTheStoreTests(unittest.TestCase):
    def test_no_direct_queue_issue_calls(self) -> None:
        """A `gh issue` call on the queue repo outside tasks.py would skip the store."""
        src = (BIN / "runner.py").read_text()
        for pattern in (
            r'"issue",\s*"(?:list|view|create|comment|close|reopen|pin)"',
            r"repos/\{self\.queue_repo\}/issues",
            r"github\.com/\{self\.queue_repo\}/issues",
            r'"(?:issue|label)",[^\n]*\n?[^\n]*self\.queue_repo',
            r"\{self\.queue_repo\}#",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(re.findall(pattern, src), [])

    def test_a_pull_that_changes_the_store_ends_the_run(self) -> None:
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        f = d / "tasks.py"
        f.write_text("old")
        r = runner.Runner.__new__(runner.Runner)
        with (
            mock.patch.object(runner, "TASKS_FILE", f),
            mock.patch.object(runner, "LOADED_TASKS_SHA", runner.file_sha(f)),
        ):
            self.assertFalse(r.code_changed())
            f.write_text("new")
            self.assertTrue(r.code_changed())


class FakeGitHub:
    """Enough of `gh` for the queue repo's issues, in memory. Everything it is asked to write, the bot writes."""

    queue_repo = "o/queue"

    def __init__(self) -> None:
        self.issues: dict[int, dict] = {}
        self.log: dict[int, list[dict]] = {}
        self.clock = 0
        self.fail_on: str | None = None

    def at(self) -> str:
        self.clock += 1
        return f"2026-12-01T00:{self.clock // 60:02}:{self.clock % 60:02}Z"

    def add(self, n: int, author: str = "owner", labels: tuple[tuple[str, str], ...] = (), **kw: Any) -> dict:
        now = self.at()
        self.issues[n] = {
            **{"number": n, "title": f"t{n}", "body": "### Repo\n\no/app", "author": {"login": author}, "comments": []},
            **{"labels": [], "state": "OPEN", "stateReason": "", "createdAt": now, "updatedAt": now, "closedAt": None},
            **{"url": f"https://github.com/o/queue/issues/{n}", **kw},
        }
        self.log[n] = []
        for name, actor in labels:
            self.label(n, name, actor)
        return self.issues[n]

    def label(self, n: int, name: str, actor: str = "bot") -> None:
        self.issues[n]["labels"].append({"name": name})
        self.event(n, "labeled", actor, name)

    def event(self, n: int, kind: str, actor: str = "bot", label: str = "") -> None:
        extra = {"label": {"name": label}} if label else {}
        self.log[n].append({"event": kind, "actor": {"login": actor}, "created_at": self.at(), **extra})
        self.issues[n]["updatedAt"] = self.at()

    def comment(self, n: int, author: str, body: str) -> None:
        cid = 500 + self.clock
        c = {"author": {"login": author}, "body": body, "createdAt": self.at()}
        self.issues[n]["comments"].append({**c, "url": f"https://github.com/o/queue/issues/{n}#issuecomment-{cid}"})
        self.issues[n]["updatedAt"] = self.at()

    def labels(self, n: int) -> set[str]:
        return {lb["name"] for lb in self.issues[n]["labels"]}

    def gh_json(self, *args: str, **kwargs: Any) -> Any:
        if args[0] == "api":
            m = re.fullmatch(r"repos/o/queue/issues/(\d+)/events\?per_page=100(?:&page=(\d+))?", args[1])
            assert m, args
            page = int(m.group(2) or 1)
            return self.log[int(m.group(1))][(page - 1) * 100 : page * 100]
        if args[:2] == ("issue", "view"):
            return json.loads(json.dumps(self.issues[int(args[2])]))
        assert args[:2] == ("issue", "list"), args
        state = args[args.index("--state") + 1].upper()
        return [json.loads(json.dumps(i)) for i in self.issues.values() if state in ("ALL", i["state"])]

    def gh_write(self, desc: str, *args: str, input: str | None = None, check: bool = True) -> str:
        kind = args[1]
        if kind == self.fail_on:
            raise RuntimeError("GitHub is down")
        opt = {a: args[i + 1] for i, a in enumerate(args[:-1]) if a.startswith("--")}
        if kind == "create":
            n = max(self.issues, default=0) + 1
            self.add(n, "bot", title=opt["--title"], body=input)
            for name in opt["--label"].split(","):
                self.label(n, name)
            return f"https://github.com/o/queue/issues/{n}\n"
        n = int(args[2])
        if kind == "comment":
            self.comment(n, "bot", input or "")
        elif kind == "close":
            reason = opt.get("--reason", "completed").upper().replace(" ", "_")
            self.issues[n].update(state="CLOSED", stateReason=reason, closedAt=self.at())
            self.event(n, "closed")
        elif kind == "reopen":
            self.issues[n].update(state="OPEN", stateReason="REOPENED", closedAt=None)
            self.event(n, "reopened")
        elif kind == "edit":
            if input is not None:
                self.issues[n].update(title=opt.get("--title", self.issues[n]["title"]), body=input)
            for name in filter(None, opt.get("--add-label", "").split(",")):
                self.label(n, name)
            gone = opt.get("--remove-label", "").split(",")
            self.issues[n]["labels"] = [lb for lb in self.issues[n]["labels"] if lb["name"] not in gone]
            self.issues[n]["updatedAt"] = self.at()
        else:
            raise AssertionError(args)
        return ""


class LocalCase(unittest.TestCase):
    def setUp(self) -> None:
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state, True)
        self.path = self.state / tasks.DB_FILE
        self.bot = self.store("bot", create=True)
        self.owner = self.store("owner")

    def store(self, actor: str, **kw: Any) -> Any:
        return tasks.LocalTasks(self.path, owner="owner", bot="bot", actor=actor, **kw)


class RuleRequests(LocalCase):
    """ "Add to config" on the Metrics page, and `runner.py --pr-actions` opening the PR."""

    def setUp(self) -> None:
        super().setUp()
        self.files = {
            "config.toml": '[egress]\nmode = "log"\nallow = []\n',
            "repos.toml": '[repo."o/app"]\npriority = 1\n',
        }
        self.prs: list[dict] = []
        self.writes: list[tuple] = []
        self.read_at: list[str] = []
        r: Any = runner.Runner.__new__(runner.Runner)
        r.owner, r.bot, r.readonly, r.queue_repo, r.state = "owner", "bot", False, "owner/queue", self.state
        r.cfg = {"tasks": {"store": "local"}}
        r.repos, r.new_repos = {"o/app": {}, "o/off": {"enabled": False}, "o/new": {}}, {}
        r._tasks = self.bot
        tasks.use_store(self.state, "local")

        def gh_json(*args: str, check_ok: bool = False) -> Any:
            if args[0] == "pr":
                return self.prs
            path, _, ref = args[1].removeprefix("repos/owner/queue/contents/").partition("?ref=")
            self.read_at.append(ref)
            return {"content": base64.b64encode(self.files[path].encode()).decode(), "sha": f"blob-{path}"}

        def gh_write(desc: str, *args: str, input: str | None = None, check: bool = True) -> str:
            self.writes.append((args, input))
            return "https://github.com/owner/queue/pull/3\n" if args[:2] == ("pr", "create") else ""

        r.gh_json, r.gh_write, r.gh = gh_json, gh_write, lambda *a, **kw: "main-sha\n"
        r.default_branch = lambda repo: "main"
        r.request_review = r.pr_comment = mock.Mock()
        self.r = r

    def ask(self, rule: str, repo: str = "", by: Any = None) -> dict:
        (by or self.owner).request_rule(repo, rule)
        self.assertEqual(self.r.pr_actions(), 0)
        return self.owner.rule_requests()[0]

    def put(self) -> dict[str, str]:
        """The fields of the last commit."""
        args = next(a for a, _ in reversed(self.writes) if "PUT" in a)
        got = dict(a.split("=", 1) for a in args if "=" in a)
        return {**got, "path": args[3], "text": base64.b64decode(got["content"]).decode()}

    def test_opens_a_pr(self) -> None:
        got = self.ask("cdn.example.com")
        self.assertEqual((got["status"], got["url"]), ("done", "https://github.com/owner/queue/pull/3"))
        put = self.put()
        self.assertEqual(put["text"], '[egress]\nmode = "log"\nallow = ["cdn.example.com"]\n')
        self.assertEqual((put["path"], put["sha"]), ("repos/owner/queue/contents/config.toml", "blob-config.toml"))
        self.assertTrue(put["branch"].startswith("agent/egress-"))
        self.assertIn(f"ref=refs/heads/{put['branch']}", self.writes[0][0])
        self.assertEqual(self.read_at, ["main-sha"])
        args, body = self.writes[-1]
        self.assertEqual((args[:2], args[args.index("--head") + 1]), (("pr", "create"), put["branch"]))
        self.assertTrue(body.startswith(runner.MARKER))
        self.assertIsNone(runner.auto_merge_category(put["branch"], None, "bot"))  # the owner merges it

    def test_adds_to_the_open_pr(self) -> None:
        self.prs = [{"number": 2, "url": "u2", "headRefName": "agent/12-fix"}]
        self.prs.append({"number": 3, "url": "u3", "headRefName": "agent/egress-20261231-000000"})
        got = self.ask("cdn.example.com", "o/app")
        self.assertEqual((got["status"], got["url"]), ("done", "u3"))
        self.assertEqual(self.put()["text"], '[repo."o/app"]\npriority = 1\negress = ["cdn.example.com"]\n')
        self.assertEqual((len(self.writes), self.read_at), (1, ["agent/egress-20261231-000000"]))
        self.r.pr_comment.assert_called_once()

    def test_has_it_already(self) -> None:
        self.files["config.toml"] = '[egress]\nallow = ["cdn.example.com"]\n'
        self.assertEqual(self.ask("cdn.example.com")["message"], "config.toml has it already.")
        self.assertEqual(self.writes, [])

    def test_refused(self) -> None:
        for rule, repo, say in (
            ("192.0.2.7", "", "host name"),
            ("cdn.example.com", "o/off", "enabled"),
            ("cdn.example.com", "o/unknown", "enabled"),
            ("cdn.example.com", "o/new", "can't be changed"),  # not in the file on GitHub
        ):
            got = self.ask(rule, repo)
            self.assertEqual(got["status"], "failed")
            self.assertIn(say, got["message"])
        self.assertIn("Only the owner", self.ask("cdn.example.com", by=self.bot)["message"])
        with mock.patch.object(tasks, "stamp", return_value="2020-01-01T00:00:00Z"):
            self.owner.request_rule("", "cdn.example.com")
        self.r.pr_actions()
        self.assertIn("too long", self.owner.rule_requests()[0]["message"])
        self.assertEqual(self.writes, [])

    def test_github_says_no_and_interrupted(self) -> None:
        self.r.gh_write = mock.Mock(side_effect=RuntimeError("HTTP 422"))
        self.assertIn("HTTP 422", self.ask("cdn.example.com")["message"])
        self.owner.request_rule("", "cdn.example.com")
        with self.assertRaises(tasks.Conflict):
            self.owner.request_rule("", "cdn.example.com")
        self.assertIsNotNone(self.bot.next_rule_request())  # its process dies here
        self.assertEqual(self.r.pr_actions(), 0)
        self.assertIn("Interrupted", self.owner.rule_requests()[0]["message"])


class PRRequests(LocalCase):
    """What the dashboard asks for on a project PR, and `runner.py --pr-actions` doing it."""

    def setUp(self) -> None:
        super().setUp()
        self.pr: dict[str, Any] = {
            "number": 7,
            "state": "OPEN",
            "isDraft": False,
            "isCrossRepository": False,
            "author": {"login": "bot"},
            "headRefName": "agent/12-fix",
            "headRefOid": "h1",
            "mergeable": "MERGEABLE",
            "statusCheckRollup": [],
            "changedFiles": 1,
        }
        self.files: list[dict] = [{"filename": "docs/a.md"}]
        self.writes: list[tuple] = []
        r = runner.Runner.__new__(runner.Runner)
        r.owner, r.bot, r.readonly, r.queue_repo, r.state = "owner", "bot", False, "owner/queue", self.state
        r.cfg = {"tasks": {"store": "local"}}
        r.repos = {"o/app": {}, "owner/queue": {}, "o/off": {"enabled": False}}
        r.new_repos = {}
        r._tasks = self.bot
        tasks.use_store(self.state, "local")

        def gh_json(*args: str, check_ok: bool = False) -> Any:
            return self.files if args[0] == "api" else dict(self.pr)

        def gh_write(desc: str, *args: str, input: str | None = None, check: bool = True) -> str:
            self.writes.append((args, input))
            if args[:2] == ("pr", "merge"):
                self.pr["state"] = "MERGED"
            return ""

        r.gh_json, r.gh_write = gh_json, gh_write
        self.r = r
        self.seen()

    def seen(self, repo: str = "o/app", **fields: Any) -> None:
        pr = {"key": f"{repo}#7", "head": "h1", "state": runner.PR_REVIEW, **fields}
        (self.state / runner.PRS_FILE).write_text(json.dumps({"at": "", "prs": [pr]}))

    def ask(self, kind: str, repo: str = "o/app", **kw: Any) -> tuple[str, str]:
        n = self.owner.request_pr_action(repo, 7, kind, **kw)
        self.assertEqual(self.r.pr_actions(), 0)
        got = next(a for a in self.owner.pr_actions() if a["id"] == n)
        return got["status"], got["message"]

    def merged(self) -> list[tuple]:
        return [a for a, _ in self.writes if a[:2] == ("pr", "merge")]

    def test_merge(self) -> None:
        self.assertEqual(self.ask("merge", sha="h1"), ("done", "Merged."))
        args = self.merged()[0]
        self.assertEqual(args[args.index("--match-head-commit") + 1], "h1")
        self.assertIn("owner merged this from the dashboard", self.writes[-1][1])
        for kind in ("merge", "hold"):  # the dashboard knows it by this text
            self.assertEqual(self.ask(kind, sha="h1"), ("failed", runner.ALREADY_MERGED))

    def test_merge_is_refused(self) -> None:
        for change, say in (
            ({"headRefOid": "h2"}, "newer commit"),
            ({"author": {"login": "someone"}}, "bot's own"),
            ({"isCrossRepository": True}, "bot's own"),
            ({"headRefName": "main"}, "bot's own"),
            ({"isDraft": True}, "draft"),
            ({"mergeable": "CONFLICTING"}, "conflicts"),
            ({"state": "CLOSED"}, "already closed"),
        ):
            before = dict(self.pr)
            self.pr.update(change)
            status, message = self.ask("merge", sha="h1", force=True)  # `force` is only about checks
            self.assertEqual(status, "failed", change)
            self.assertIn(say, message)
            self.pr = before
        for repo in ("o/unknown", "o/off"):
            self.assertIn("repos.toml", self.ask("merge", repo, sha="h1", force=True)[1])
        self.assertIn("newer commit", self.ask("merge", force=True)[1])  # no commit named
        self.assertEqual(self.writes, [])

    def test_the_runners_own_files_are_merged_on_github(self) -> None:
        self.seen("owner/queue")
        for files, count, say in (
            ([{"filename": "runner/bin/runner.py"}], 1, "decides what the runner does"),
            ([{"filename": "docs/x.md", "previous_filename": "prompts/system.md"}], 1, "decides what the runner does"),
            ([{"filename": "docs/x.md"}], 2, "isn't complete"),
            ([], 0, "isn't complete"),
        ):
            self.files, self.pr["changedFiles"] = files, count
            for repo in ("owner/queue", "Owner/Queue"):
                self.r.repos.setdefault(repo, {})
                status, message = self.ask("merge", repo, sha="h1", force=True)
                self.assertEqual(status, "failed")
                self.assertIn(say, message)
        self.assertEqual(self.writes, [])
        self.files, self.pr["changedFiles"] = [{"filename": "docs/x.md"}], 1
        self.assertEqual(self.ask("merge", "owner/queue", sha="h1")[0], "done")

    def test_not_green_needs_force(self) -> None:
        failed = [{"name": "tests", "conclusion": "FAILURE", "status": "COMPLETED"}]
        pending = {"4": {"repo": "o/app", "pr": {"number": 7}}}
        for rollup, seen, held in (
            (failed, {}, {}),
            ([{"name": "tests", "status": "IN_PROGRESS"}], {}, {}),
            ([], {"state": runner.PR_TESTING}, {}),
            ([], {"head": "h0"}, {}),
            ([], {}, pending),
        ):
            self.pr["statusCheckRollup"] = rollup
            self.seen(**seen)
            (self.state / runner.PENDING_FILE).write_text(json.dumps(held))
            status, message = self.ask("merge", sha="h1")
            self.assertEqual(status, "unsure", message)
        self.assertEqual(self.merged(), [])
        self.pr["statusCheckRollup"] = failed
        self.assertEqual(self.ask("merge", sha="h1", force=True)[0], "done")
        self.assertIn("Not green at the time: failed checks: tests", self.writes[-1][1])

    def test_only_reports_merged_when_it_is(self) -> None:
        self.r.gh_write = lambda *a, **kw: ""  # a merge queue: gh succeeds, the PR stays open
        self.assertEqual(self.ask("merge", sha="h1")[0], "failed")
        self.r.gh_write = mock.Mock(side_effect=RuntimeError("HTTP 405"))
        self.assertIn("HTTP 405", self.ask("merge", sha="h1")[1])

    def test_hold_and_comment(self) -> None:
        self.assertEqual(self.ask("hold")[0], "done")
        self.assertEqual(self.writes[-1][0][-2:], ("--add-label", runner.HOLD_LABEL))
        self.assertEqual(self.ask("unhold")[0], "done")
        self.assertEqual(self.writes[-1][0][-2:], ("--remove-label", runner.HOLD_LABEL))
        self.assertEqual(self.ask("comment", body="one\n\ntwo")[0], "done")
        self.assertIn("owner wrote on the dashboard:\n\n> one\n>\n> two", self.writes[-1][1])

    def test_old_interrupted_and_foreign_requests(self) -> None:
        with mock.patch.object(tasks, "stamp", return_value="2020-01-01T00:00:00Z"):
            self.owner.request_pr_action("o/app", 7, "merge", sha="h1")
            self.owner.request_pr_action("o/app", 7, "comment", body="still wanted")
        self.assertEqual(self.r.pr_actions(), 0)
        self.assertEqual([a["status"] for a in self.owner.pr_actions()], ["done", "failed"])
        self.owner.request_pr_action("o/app", 7, "merge", sha="h1")
        self.assertIsNotNone(self.bot.next_pr_action())  # its process dies here
        self.assertEqual(self.r.pr_actions(), 0)
        self.assertIn("Interrupted", self.owner.pr_actions()[0]["message"])
        self.bot.request_pr_action("o/app", 7, "merge", sha="h1")
        self.assertEqual(self.r.pr_actions(), 0)
        self.assertIn("Only the owner", self.owner.pr_actions()[0]["message"])
        self.assertEqual(self.merged(), [])

    def test_one_request_at_a_time(self) -> None:
        self.owner.request_pr_action("o/app", 7, "merge", sha="h1")
        with self.assertRaises(tasks.Conflict):
            self.owner.request_pr_action("o/app", 7, "hold")
        self.owner.request_pr_action("o/app", 7, "comment", body="x")
        self.owner.request_pr_action("o/app", 8, "hold")

    def test_nothing_is_done_while_a_move_is_due(self) -> None:
        self.owner.request_pr_action("o/app", 7, "merge", sha="h1")
        self.r.cfg["tasks"]["store"] = "github"
        self.assertEqual(self.r.pr_actions(), 0)
        self.assertEqual((self.writes, self.owner.pr_actions()[0]["status"]), ([], "pending"))

    def test_a_dashboard_comment_counts_as_the_owners(self) -> None:
        self.owner.request_pr_action("o/app", 7, "comment", body="rename it")
        listed = {
            **self.pr,
            "comments": [{"author": {"login": "x"}, "body": "hi", "createdAt": "2020-01-01T00:00:00Z"}],
        }
        self.r.gh_json = lambda *a, check_ok=False: [listed]
        pr = self.r.scan_prs("o/app")[0]
        self.assertEqual(len(runner.owner_feedback(pr, "owner", runner.parse_time("2020-01-02T00:00:00Z"))), 1)
        detail = self.r.pr_detail("o/app", pr, [], {})
        self.assertEqual([c["text"] for c in detail["comments"]], ["hi"])  # the page adds its own from the database

    def test_a_dry_run_reads_a_database_from_before(self) -> None:
        with sqlite3.connect(self.path) as db:
            db.executescript(
                "DROP TABLE pr_comments; DROP TABLE pr_actions; DROP TABLE rule_requests; UPDATE meta SET value = 1 WHERE key = 'schema'"
            )
        self.assertEqual(self.store("bot", readonly=True).pr_comments("o/app", best_effort=True), {})
        self.assertEqual(self.store("bot").rule_requests(), [])
        self.assertEqual(self.store("bot").pr_actions(), [])  # opened for writing: the tables are added

    def test_a_database_from_before_the_chat(self) -> None:
        n = self.owner.create("t", "")[0]
        with sqlite3.connect(self.path) as db:
            db.executescript(
                "DROP TABLE chat_messages; DROP TABLE chat_runs; UPDATE meta SET value = 2 WHERE key = 'schema'"
            )
        self.assertEqual(self.store("bot", readonly=True).chat_messages(best_effort=True), set())
        self.store("bot").ask(n, "Why?")
        self.assertEqual(self.store("bot").next_chat()["number"], n)

    def test_a_database_from_before_the_refused_addresses(self) -> None:
        with sqlite3.connect(self.path) as db:
            db.executescript(
                "DROP TABLE egress_asks; DROP TABLE egress_urls; UPDATE meta SET value = 6 WHERE key = 'schema'"
            )
        self.assertEqual(self.store("bot").egress_asks(1), [])

    def test_a_database_from_before_the_full_addresses(self) -> None:
        n = self.owner.create("t", "")[0]
        self.store("bot").note_refused(n, [("a.example.com", False, ())])
        with sqlite3.connect(self.path) as db:
            db.executescript("DROP TABLE egress_urls; UPDATE meta SET value = 7 WHERE key = 'schema'")
        (ask,) = self.store("bot", readonly=True).egress_asks(n)
        self.assertEqual((ask["address"], ask["urls"]), ("a.example.com", []))
        self.store("bot").note_refused(n, [("a.example.com", False, [("GET", "https://a.example.com/x", False)])])
        self.assertEqual(len(self.store("bot").egress_asks(n)[0]["urls"]), 1)

    def test_only_a_page_of_a_refused_address(self) -> None:
        n, bot = self.owner.create("t", "")[0], self.store("bot")
        urls = [("GET", f"https://a.example.com/{i}", False) for i in range(9)]
        bot.note_refused(n, [("a.example.com", False, urls)])
        bot.note_refused(n, [("a.example.com", False, urls[-3:-2])])  # again: it is the newest now
        (ask,) = bot.egress_asks(n)
        self.assertEqual([u["url"][-1] for u in ask["urls"]], ["6", "8", "7", "5", "4"])
        self.owner.allow_page(n + 1, ask["id"], "read:a.example.com/6")  # an id of another task
        self.assertEqual(bot.allowed_addresses(n), [])
        self.owner.allow_page(n, ask["id"], "read:a.example.com/6")
        self.assertEqual([(a["address"], a["urls"]) for a in bot.egress_asks(n)], [("read:a.example.com/6", [])])
        self.assertEqual(bot.allowed_addresses(n), ["read:a.example.com/6"])
        bot.note_refused(n, [("a.example.com", False, urls[:1])])  # the rest of it is asked about anew
        self.assertEqual([a["status"] for a in bot.egress_asks(n)], ["allowed", "open"])
        self.assertEqual(len(bot.egress_asks(n)[1]["urls"]), 1)

    def test_refused_addresses(self) -> None:
        n, other = self.owner.create("t", "")[0], self.owner.create("u", "")[0]
        bot = self.store("bot")
        bot.note_refused(n, [("a.example.com", False, ()), ("nas.example.lan", True, ())])
        bot.note_refused(other, [("a.example.com", False, ())])
        first, home = bot.egress_asks(n)
        self.assertEqual((first["status"], first["private"], home["private"]), ("open", 0, 1))
        bot.decide_address(n, first["id"], "allowed")
        self.assertEqual(bot.allowed_addresses(n), [])  # only the owner can
        for ask in (first, home):
            self.owner.decide_address(n, ask["id"], "allowed")
        self.assertEqual(bot.allowed_addresses(n), ["a.example.com"])  # nothing at home
        self.assertEqual(bot.allowed_addresses(other), [])
        bot.note_refused(n, [("a.example.com", False, ())])  # again: the decision stays
        self.assertEqual(bot.allowed_addresses(n), ["a.example.com"])
        bot.note_refused(n, [("a.example.com", True, ())])  # the name points home now
        bot.note_refused(n, [("a.example.com", False, ())])  # the next run doesn't look it up
        self.assertEqual(bot.allowed_addresses(n), [])
        self.assertEqual((bot.egress_asks(n)[0]["status"], bot.egress_asks(n)[0]["private"]), ("open", 1))
        self.owner.decide_address(other, first["id"], "ignored")  # an id of another task
        self.assertEqual(bot.egress_asks(n)[0]["status"], "open")
        bot.note_refused(n, [(f"h{i}.example.com", False, ()) for i in range(99)])
        self.assertEqual(len(bot.egress_asks(n)), tasks.EGRESS_ASKS_MAX)
        with self.assertRaises(ValueError):
            self.owner.decide_address(n, first["id"], "all")

    def test_a_database_from_before_the_opened_prs(self) -> None:
        n = self.owner.create("t", "")[0]
        with sqlite3.connect(self.path) as db:
            db.executescript("DROP TABLE pr_seen; UPDATE meta SET value = 4 WHERE key = 'schema'")
        store = self.store("bot")
        self.assertEqual(store.prs_seen(), {})
        store.mark_pr_seen("o/app", 7, "h1")
        store.mark_pr_seen("o/app", 7, "h2")
        store.mark_pr_seen("o/site", 7, "h1")
        self.assertEqual(store.prs_seen(), {("o/app", 7): "h2", ("o/site", 7): "h1"})
        self.assertEqual(store.view(n, "title")["title"], "t")


class LocalTasksTests(LocalCase):
    def test_a_task_from_start_to_finish(self) -> None:
        n, url = self.owner.create("Fix it", "### Repo\n\no/app", labels="code,ready")
        self.assertEqual((n, url), (10_001, "#/task/10001"))
        self.bot.label(n, add="in-progress", remove="ready")
        self.bot.comment(n, "done")
        self.bot.close(n, "completed")
        got = self.owner.view(n, "number,author,labels,state,stateReason,comments,closedAt")
        self.assertEqual(got["author"], {"login": "owner"})
        self.assertEqual([lb["name"] for lb in got["labels"]], ["code", "in-progress"])
        self.assertEqual((got["state"], got["stateReason"]), ("CLOSED", "COMPLETED"))
        self.assertTrue(got["closedAt"])
        c = got["comments"][0]
        self.assertEqual((c["author"]["login"], c["body"]), ("bot", "done"))
        self.assertRegex(c["url"], r"#issuecomment-\d+$")
        events = [(e["event"], e["label"]["name"], e["actor"]["login"]) for e in self.bot.events(n)]
        self.assertEqual(
            events,
            [
                ("labeled", "code", "owner"),
                ("labeled", "ready", "owner"),
                ("unlabeled", "ready", "bot"),
                ("labeled", "in-progress", "bot"),
                ("closed", "", "bot"),
            ],
        )
        self.bot.reopen(n)
        self.assertEqual(self.bot.view(n, "state,stateReason,closedAt")["stateReason"], "REOPENED")

    def test_find(self) -> None:
        a, _ = self.owner.create("a", "", labels="ready")
        b, _ = self.bot.create("b", "", labels="proposed")
        self.bot.close(a)
        self.assertEqual([t["number"] for t in self.bot.find("number")], [b])
        self.assertEqual([t["number"] for t in self.bot.find("number", state="all")], [b, a])
        self.assertEqual(self.bot.find("number", label="ready"), [])
        self.assertEqual([t["number"] for t in self.bot.find("number", label="ready", state="all")], [a])
        self.assertEqual([t["number"] for t in self.bot.find("number", author="BOT")], [b])
        self.assertEqual(self.bot.find("number", updated_since="2999-01-01", state="all"), [])
        self.assertEqual(len(self.bot.find("number", state="all", limit=1)), 1)
        with self.assertRaises(KeyError):  # a field it doesn't have is a bug in the caller
            self.bot.find("milestone")

    def test_a_label_that_is_there_makes_no_event(self) -> None:
        n, _ = self.owner.create("a", "", labels="ready")
        self.bot.label(n, add="ready", remove="review")
        self.assertEqual(len(self.bot.events(n)), 1)

    def test_events_cannot_be_rewritten(self) -> None:
        self.owner.create("a", "", labels="ready")
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        for sql in ("UPDATE events SET actor = 'owner'", "DELETE FROM events"):
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(sql)

    def test_edit_conflict(self) -> None:
        n, _ = self.owner.create("a", "one")
        v = self.owner.view(n, "version")["version"]
        self.owner.edit(n, title="b", body="two", version=v)
        with self.assertRaises(tasks.Conflict):
            self.owner.edit(n, body="three", version=v)
        self.assertEqual(self.owner.view(n, "title,body"), {"title": "b", "body": "two"})

    def test_status_comment(self) -> None:
        n, _ = self.bot.create("a", "")
        db = sqlite3.connect(self.path)
        with db:
            db.execute("UPDATE tasks SET updated_at = '2026-01-01T00:00:00Z'")
        db.close()
        cid = self.bot.add_status(n, "s1")
        self.bot.edit_comment(n, cid, "s2")
        got = self.bot.view(n, "comments,updatedAt")
        self.assertEqual([c["body"] for c in got["comments"]], ["s2"])
        self.assertEqual(got["updatedAt"], "2026-01-01T00:00:00Z")  # or a stale proposal would never expire
        with self.assertRaises(KeyError):
            self.owner.edit_comment(n, cid, "not mine")

    def test_missing_task(self) -> None:
        self.assertIsNone(self.bot.view(5, "body", best_effort=True))
        for call in (
            lambda: self.bot.view(5, "body"),
            lambda: self.bot.comment(5, "x"),
            lambda: self.bot.label(5, add="ready"),
            lambda: self.bot.close(5),
        ):
            with self.assertRaises(KeyError):
                call()

    def test_no_publish_writes_nothing(self) -> None:
        n, _ = self.owner.create("a", "b", labels="ready")
        before = self.bot.export_lines()
        ro = self.store("bot", readonly=True)
        self.assertEqual(ro.create("x", "y"), (None, ""))
        ro.edit(n, body="z")
        ro.label(n, add="review", remove="ready")
        ro.comment(n, "c")
        self.assertEqual(ro.add_status(n, "s"), 0)
        ro.close(n)
        ro.reopen(n)
        self.assertEqual(self.bot.export_lines(), before)

    def test_file_is_private_and_never_silently_replaced(self) -> None:
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        for f in self.state.glob("tasks.db*"):
            f.unlink()
        with self.assertRaisesRegex(RuntimeError, "is missing"):
            self.store("bot")

    def test_newer_database_is_refused(self) -> None:
        db = sqlite3.connect(self.path)
        with db:
            db.execute("UPDATE meta SET value = '99'")
        db.close()
        with self.assertRaisesRegex(RuntimeError, "newer version"):
            self.store("bot")

    def test_backup(self) -> None:
        n, _ = self.owner.create("keep me", "b")
        folder = self.state / "backups"
        for day in range(1, 18):
            self.assertTrue(self.bot.backup(folder, f"2026-12-{day:02}"))
        self.assertIsNone(self.bot.backup(folder, "2026-12-17"))
        kept = sorted(folder.iterdir())
        self.assertEqual((len(kept), kept[0].name), (14, "tasks-2026-12-04.db"))
        self.assertEqual(kept[-1].stat().st_mode & 0o777, 0o600)
        copy = tasks.LocalTasks(kept[-1], owner="owner", bot="bot", actor="bot")
        self.assertEqual(copy.view(n, "title"), {"title": "keep me"})
        self.assertEqual(json.loads(self.bot.export_lines())["title"], "keep me")


class ActiveStoreTests(unittest.TestCase):
    def test_active_store(self) -> None:
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, True)
        self.assertEqual(tasks.active_store(state), "github")
        self.assertIsNone(tasks.store_problem({}, state))
        self.assertIn("migrate-to-local.sh", tasks.store_problem({"tasks": {"store": "local"}}, state))
        tasks.use_store(state, "local")
        self.assertIsNone(tasks.store_problem({"tasks": {"store": "local"}}, state))
        self.assertIn("migrate-to-github.sh", tasks.store_problem({}, state))
        (state / tasks.ACTIVE_FILE).write_text("{")
        with self.assertRaises(RuntimeError):  # never fall back to the other store by accident
            tasks.active_store(state)


class MoveTests(LocalCase):
    def setUp(self) -> None:
        super().setUp()
        self.gh = FakeGitHub()
        self.github = tasks.GitHubTasks(self.gh)

    def pull(self) -> int:
        return tasks.import_all(self.github, self.bot, "digest")

    def push(self) -> list[int]:
        return tasks.export_all(self.github, self.bot, runner.STATE_LABELS)

    def test_import(self) -> None:
        self.gh.add(1, labels=(("ready", "owner"),))
        self.gh.comment(1, "owner", "please")
        self.gh.add(2, "bot", labels=(("proposed", "bot"),))
        self.gh.add(3, "bot", labels=(("digest", "bot"),))
        for _ in range(120):  # more than one page
            self.gh.event(2, "mentioned")
        self.gh.event(2, "labeled", "owner", "ready")
        self.assertEqual(self.pull(), 2)
        self.assertEqual([t["number"] for t in self.bot.find("number")], [2, 1])
        self.assertTrue(runner.approved_by(self.bot.events(2), "owner", "bot"))
        got = self.bot.view(1, "comments,labels,updatedAt")
        self.assertEqual([(c["author"]["login"], c["body"]) for c in got["comments"]], [("owner", "please")])
        self.assertEqual(got["updatedAt"], self.gh.issues[1]["updatedAt"])
        self.assertEqual(self.owner.create("new", "")[0], 10_001)

    def test_import_again(self) -> None:
        self.gh.add(1, labels=(("ready", "owner"),))
        self.gh.comment(1, "owner", "one")
        self.pull()
        before = self.bot.export_lines()
        self.assertEqual(self.pull(), 0)
        self.assertEqual(self.bot.export_lines(), before)
        self.gh.comment(1, "owner", "two")
        self.assertEqual(self.pull(), 1)
        self.assertEqual([c["body"] for c in self.bot.view(1, "comments")["comments"]], ["one", "two"])
        self.assertEqual(len(self.bot.events(1)), 1)

    def test_round_trip(self) -> None:
        self.gh.add(1, "bot", labels=(("proposed", "bot"),))
        self.gh.add(2)
        self.gh.add(3)
        self.gh.add(4, "bot", labels=(("digest", "bot"),))
        self.pull()
        self.gh.add(5)  # filed on GitHub after the move: not ours to close
        self.assertEqual(tasks.close_moved(self.github, self.bot, "digest"), 4)
        self.assertEqual([n for n, i in self.gh.issues.items() if i["state"] == "OPEN"], [5])
        self.assertEqual(tasks.close_moved(self.github, self.bot, "digest"), 0)

        self.owner.label(1, add="ready", remove="proposed")
        self.owner.edit(1, title="better", body="new text")
        self.owner.comment(1, "do it")
        self.bot.add_status(1, runner.ISSUE_STATUS_MARKER + "\n- [x] queued")
        self.bot.close(2, "completed")
        new, _ = self.owner.create("filed here", "body", labels="code,ready")
        self.owner.comment(new, "a detail")
        done, _ = self.owner.create("over", "body")
        self.bot.close(done)

        again = self.push()
        self.assertEqual(sorted(again), [1, 6])
        one = self.gh.issues[1]
        self.assertEqual((one["state"], one["title"], one["body"]), ("OPEN", "better", "new text"))
        self.assertIn("**owner**", one["comments"][-1]["body"])
        self.assertIn("do it", one["comments"][-1]["body"])
        self.assertNotIn("queued", one["comments"][-1]["body"])  # or the bot would take the copy for its checklist
        self.assertEqual((self.gh.issues[2]["state"], self.gh.issues[2]["stateReason"]), ("CLOSED", "COMPLETED"))
        self.assertEqual(self.gh.issues[3]["state"], "OPEN")  # untouched here, so it has to be opened again
        self.assertEqual(self.gh.labels(6), {"code", "proposed"})
        self.assertIn("a detail", self.gh.issues[6]["body"])
        self.assertNotIn("over", {i["title"] for i in self.gh.issues.values()})
        for log in self.gh.log.values():  # the bot can't approve
            for e in log:
                self.assertNotIn((e.get("label") or {}).get("name"), tasks.APPROVAL_LABELS)
        self.assertEqual(self.push(), [])
        self.assertEqual(len(self.gh.issues), 6)

        self.pull()  # and back: every comment once, under its own author
        self.assertEqual(
            [c["body"] for c in self.bot.view(1, "comments")["comments"] if c["author"]["login"] == "owner"], ["do it"]
        )
        self.assertEqual(self.bot.view(new, "state")["state"], "CLOSED")
        self.assertEqual(self.bot.view(6, "title")["title"], "filed here")

    def test_interrupted_export_continues(self) -> None:
        self.gh.add(1)
        self.pull()
        self.owner.create("a", "x" * 150_000)
        self.owner.comment(1, "hi")
        self.gh.fail_on = "create"
        with self.assertRaises(RuntimeError):
            self.push()
        self.gh.fail_on = None
        self.push()
        self.assertEqual(len(self.gh.issues[1]["comments"]), 1)
        two = self.gh.issues[2]
        parts = [two["body"], *(c["body"] for c in two["comments"])]
        self.assertTrue(all(len(p) < 65_536 for p in parts))
        self.assertEqual(sum(p.count("x") for p in parts), 150_000)


class RunnerCase(unittest.TestCase):
    def runner_on(self, kind: str) -> tuple[Any, Any, Any]:
        """(runner, add an issue as `who`, do something as the owner)"""
        r = runner.Runner.__new__(runner.Runner)
        r.args = argparse.Namespace(task=None)
        r.state = r.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, r.state, True)
        r.owner, r.bot, r.queue_repo, r.readonly = "owner", "bot", "o/queue", False
        r.cfg, r.repos = {"issues": {"status_comment": False}, "tasks": {"store": kind}}, {"o/app": {}}
        r.pr_states = {}
        if kind == "local":
            r._tasks = r.local_tasks(create=True)
            tasks.use_store(r.state, "local")
            owner = tasks.LocalTasks(r.state / tasks.DB_FILE, owner="owner", bot="bot", actor="owner")
            who = {"owner": owner, "bot": r._tasks}
            return (
                r,
                lambda a, labels: who[a].create("t", "### Repo\n\no/app", labels=labels)[0],
                lambda n, name: owner.label(n, add=name),
            )
        gh = FakeGitHub()
        r.gh_json, r.gh_write = gh.gh_json, gh.gh_write
        r._tasks = tasks.GitHubTasks(r)

        def add(author: str, labels: str) -> int:
            n = len(gh.issues) + 1
            gh.add(n, author, tuple((x, author) for x in labels.split(",")))
            return n

        return r, add, lambda n, name: gh.label(n, name, "owner")

    def issue(self, r: Any, n: int) -> dict:
        return r.tasks.view(n, "number,title,body,author,labels,comments,createdAt,state,stateReason,url")


class BothStoresTests(RunnerCase):
    """The runner's rules read the same from either store."""

    def each(self) -> Any:
        for kind in tasks.STORES:
            with self.subTest(store=kind):
                yield self.runner_on(kind)

    def test_only_the_owner_approves(self) -> None:
        for r, add, owner_adds in self.each():
            self.assertEqual(r.trusted(self.issue(r, add("owner", "ready"))), "author")
            n = add("bot", "proposed")
            r.tasks.label(n, add="ready")  # the bot's own label approves nothing
            self.assertIsNone(r.trusted(self.issue(r, n)))
            self.assertIsNone(r.labelled_by_owner(self.issue(r, n), "ready"))
            r.tasks.label(n, remove="ready")
            owner_adds(n, "ready")
            self.assertEqual(r.trusted(self.issue(r, n)), "relabelled")
            self.assertTrue(r.labelled_by_owner(self.issue(r, n), "ready"))

    def test_ready_after_review_continues(self) -> None:
        for r, add, owner_adds in self.each():
            n = add("owner", "ready")
            with mock.patch.object(tasks, "stamp", return_value="2998-12-01T10:00:00Z"), self.local_clock("10"):
                r.tasks.label(n, add="review")
            r.forget_continues()
            self.assertIsNone(r.continue_requested(self.issue(r, n)))
            r.tasks.label(n, remove="ready")
            with mock.patch.object(tasks, "stamp", return_value="2998-12-01T11:00:00Z"), self.local_clock("11"):
                owner_adds(n, "ready")
            r.forget_continues()
            self.assertTrue(r.continue_requested(self.issue(r, n)))

    def local_clock(self, hour: str) -> Any:
        """The runner loads its own copy of tasks.py."""
        return mock.patch.object(runner.load_tasks(), "stamp", return_value=f"2998-12-01T{hour}:00:00Z")

    def test_merged_pr_closes_the_task(self) -> None:
        for r, add, _ in self.each():
            n = add("owner", "review")
            pr = {"state": "MERGED", "mergedAt": "2999-01-01T00:00:00Z", "url": "https://github.com/o/app/pull/4"}
            r.waiting_issues = lambda r=r, n=n: {n: self.issue(r, n)}
            r.issue_prs = lambda issue, pr=pr: [pr]
            r.sync_issues()
            got = self.issue(r, n)
            self.assertEqual((got["state"], got["stateReason"]), ("CLOSED", "COMPLETED"))
            self.assertEqual({lb["name"] for lb in got["labels"]}, {"done"})
            self.assertIn("pull/4", got["comments"][-1]["body"])


class LocalRunnerTests(RunnerCase):
    """What the runner does differently with local tasks."""

    def setUp(self) -> None:
        self.r, self.add, self.owner_adds = self.runner_on("local")

    def test_store_from_state(self) -> None:
        del self.r._tasks
        self.assertEqual(self.r.tasks.kind, "local")
        self.assertIsNone(self.r.store_problem())

    def test_public_text_names_no_address(self) -> None:
        self.assertEqual(self.r.tasks.source(10_001), "queue task 10001")
        text = runner.neutralize_closing_refs("Closes #10001", 10_001, "o/queue", self.r.tasks.ref)
        self.assertEqual(text, "Queue issue: queue task 10001")
        self.r.repos = {"o/app": {}}
        task = argparse.Namespace(repo="o/app", pr={"number": 3}, origin=None)
        self.assertEqual(self.r.post_private_findings(task, [], "abcdef0"), "queue task 10001")

    def test_no_digest_but_blocked_tasks_are_listed(self) -> None:
        n = self.add("owner", "blocked")
        self.r.now = lambda: dt.datetime(2026, 12, 27, tzinfo=dt.UTC)
        self.r.sync_digest = mock.Mock()
        self.r.ui = mock.Mock()
        self.r.safe_sync_digest()
        self.r.ui_sync()
        self.r.sync_digest.assert_not_called()
        self.assertEqual([b["number"] for b in self.r.ui.call_args.kwargs["blocked"]], [n])

    def test_long_comment_stays_whole(self) -> None:
        n = self.add("owner", "research")
        self.r.post_long_comment(self.issue(self.r, n), "x" * 70_000)
        self.assertEqual(self.issue(self.r, n)["comments"][0]["body"].count("x"), 70_000)

    def test_daily_backup(self) -> None:
        self.add("owner", "ready")
        self.r.now = lambda: dt.datetime(2026, 12, 27, tzinfo=dt.UTC)
        self.r.data_commit = mock.Mock()
        self.r.backup_tasks()
        self.r.backup_tasks()
        self.r.data_commit.assert_called_once()
        self.assertTrue((self.r.state / "backups" / "tasks-2026-12-27.db").exists())

    def test_wrong_store_starts_nothing(self) -> None:
        self.r.cfg["tasks"]["store"] = "github"
        self.r.sync_all = mock.Mock()
        self.r.ui = mock.Mock()
        self.assertEqual(self.r.run_loop(), 0)
        self.r.sync_all.assert_not_called()
        self.assertIn("migrate-to-github.sh", self.r.ui.call_args.kwargs["store_problem"])

    def test_switch_needs_the_setting(self) -> None:
        with self.assertRaisesRegex(runner.RunnerError, "Change it"):
            self.r.switch_store("github")

    def test_switch_back_is_refused_while_work_is_open(self) -> None:
        self.r.cfg["tasks"]["store"] = "github"
        n = self.add("owner", "in-progress")
        self.r.write_json(runner.PENDING_FILE, {"10002": {}, "7": {}})
        self.r.write_json(runner.BUNDLES_FILE, {"10003": 5})
        prs = [{"headRefName": f"agent/{b}", "url": f"u/{b}"} for b in ("10001-a", "5-b", "maint-x-20261201")]
        self.r.open_bot_prs = lambda repo: prs
        self.r.gh_problem = lambda: None
        with self.assertRaises(runner.RunnerError) as e:
            self.r.switch_store("github")
        text = str(e.exception)
        for want in (f"task {n} is in progress", "task 10002 has a workflow", "10001 has an open", "10003 has an open"):
            self.assertIn(want, text)
        self.assertNotIn("task 5 ", text)
        self.assertNotIn("task 7 ", text)
        self.assertEqual(tasks.active_store(self.r.state), "local")

    def preview(self, want: str, close_moved: bool = False) -> tuple[int, str]:
        self.r.args = argparse.Namespace(close_moved=close_moved, dry_run=True, switch_store=want)
        with mock.patch("builtins.print") as said:
            code = self.r.main()
        return code, "\n".join(c.args[0] for c in said.call_args_list)

    def test_preview_to_local(self) -> None:
        r, gh = self.r, FakeGitHub()
        shutil.rmtree(r.state)
        r.state.mkdir()
        r.gh_json, r.gh_write, r.readonly = gh.gh_json, mock.Mock(), True
        r.gh_problem = lambda: "gh is too old"
        gh.add(1)
        gh.add(2)
        r.cfg["tasks"]["store"] = "github"
        code, text = self.preview("local")
        self.assertEqual(code, 1)
        self.assertIn("2 issues to copy", text)
        self.assertIn("change it to 'local'", text)
        self.assertIn("gh is too old", text)
        r.gh_problem = lambda: None
        r.cfg["tasks"]["store"] = "local"
        code, text = self.preview("local", close_moved=True)
        self.assertEqual(code, 0)
        self.assertIn("get closed on GitHub", text)
        r.gh_write.assert_not_called()
        self.assertEqual(list(r.state.iterdir()), [])
        self.assertEqual(self.preview("github")[0], 1)  # already there

    def test_preview_to_github_before_the_setting_changes(self) -> None:
        r = self.r
        bot = r.tasks
        owner = tasks.LocalTasks(bot.path, owner=r.owner, bot=r.bot, actor=r.owner)
        self.add("owner", "ready")
        r.repos = {"o/app": {}}
        r.gh_problem = lambda: None
        r.open_bot_prs = lambda repo: [{"number": n, "headRefName": "agent/5-a", "url": f"u/{n}"} for n in (7, 8)]
        with mock.patch.object(tasks, "stamp", return_value="2026-12-20T00:00:00Z"):
            for n in (7, 8):
                owner.request_pr_action("o/app", n, "comment", body="x")
        r.write_json("followups.json", {"o/app#8": {"feedback_at": "2026-12-21T00:00:00Z"}})
        code, text = self.preview("github")
        self.assertEqual(code, 1)
        for want in ("1 open tasks to file", "comment on u/7 yet", "asked for on o/app#7", "change it to 'github'"):
            self.assertIn(want, text)
        self.assertNotIn("u/8", text)
        for _ in range(2):
            bot.finish_pr_action(bot.next_pr_action()["id"], "done", "")
        r.cfg["tasks"]["store"] = "github"
        self.assertEqual(self.preview("github")[0], 0)
        self.assertEqual(tasks.active_store(r.state), "local")

    def test_migration_scripts(self) -> None:
        """They show the preview, ask, and only then move."""
        stub = '#!/usr/bin/env bash\necho "ran $*"\n[ -z "${BLOCKED:-}" ]\n'
        for want, extra in (("local", ["--close-moved"]), ("github", [])):
            with tempfile.TemporaryDirectory() as tmp:
                script = Path(shutil.copy(BIN / f"migrate-to-{want}.sh", tmp))
                (Path(tmp) / "run-queue.sh").write_text(stub)
                (Path(tmp) / "run-queue.sh").chmod(0o755)

                def ran(answer: str, script: Path = script, extra: list[str] = extra, **env: str) -> list[str]:
                    p = subprocess.run(
                        [script, *extra], input=answer, capture_output=True, text=True, env={**os.environ, **env}
                    )
                    return [line for line in p.stdout.splitlines() if line.startswith("ran")]

                show = " ".join(["ran --switch-store", want, "--dry-run", *extra])
                move = " ".join(["ran --switch-store", want, *extra])
                self.assertEqual(ran("y\n"), [show, move])
                self.assertEqual(ran("n\n"), [show])
                self.assertEqual(ran(""), [show])
                self.assertEqual(ran("y\n", BLOCKED="1"), [show])

    def test_switch_there_and_back(self) -> None:
        r = self.r
        shutil.rmtree(r.state)
        r.state.mkdir()
        gh = FakeGitHub()
        r.gh_json, r.gh_write, r.open_bot_prs = gh.gh_json, gh.gh_write, lambda repo: []
        r.args = argparse.Namespace(close_moved=True, now=None)
        r.gh_problem = lambda: "gh is too old"
        with self.assertRaisesRegex(runner.RunnerError, "too old"):
            r.switch_store("local")
        self.assertEqual(list(r.state.iterdir()), [])  # nothing was started
        r.gh_problem = lambda: None
        gh.add(1, labels=(("ready", "owner"),))
        self.assertEqual(tasks.STATUS_MARK, runner.ISSUE_STATUS_MARKER)
        r.write_json("issue-status.json", {"1": {"comment_id": 7}, "2": {"comment_id": tasks.LOCAL_COMMENT_START}})
        with mock.patch("builtins.print"):
            self.assertEqual(r.switch_store("local"), 0)
            self.assertEqual((tasks.active_store(r.state), gh.issues[1]["state"]), ("local", "CLOSED"))
            self.assertEqual(r.switch_store("local"), 0)  # again: nothing is read back from the closed issue
            self.assertEqual(r.local_tasks().view(1, "state"), {"state": "OPEN"})
            r.cfg["tasks"]["store"] = "github"
            self.assertEqual(r.switch_store("github"), 0)
        self.assertEqual((tasks.active_store(r.state), gh.issues[1]["state"]), ("github", "OPEN"))
        self.assertEqual(len(list((r.state / "backups").glob("*before-github*"))), 1)
        self.assertEqual(r.read_json("issue-status.json", {}), {"1": {"comment_id": 7}})


if __name__ == "__main__":
    unittest.main()
