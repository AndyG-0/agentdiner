"""Tests for the dashboard's task pages: runner/bin/dashboard_tasks.py. test_api.py has their endpoints."""

import datetime as dt
import itertools
import json
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from test_dashboard import GH_TOKEN, NOW, D, Home

T = D.T
tasks = D.R.load_tasks()

ROOT = Path(__file__).resolve().parents[2]
REPOS = '[repo."Owner/app"]\n[repo."Owner/site"]\n[repo."Owner/old"]\nenabled = false\n'


class Local(Home):
    """A server whose tasks are local. `self.bot` writes as the runner does; `self.desk` is the owner."""

    def setUp(self) -> None:
        super().setUp()
        ticks = (f"2026-12-20T{s // 3600:02}:{s // 60 % 60:02}:{s % 60:02}Z" for s in itertools.count())
        clock = mock.patch.object(tasks, "stamp", side_effect=lambda: next(ticks))  # no two writes in one second
        clock.start()
        self.addCleanup(clock.stop)
        with (self.home / "queue/config.toml").open("a") as f:
            f.write('[github]\nowner = "Owner"\nbot = "robot"\nqueue_repo = "Owner/queue"\n[tasks]\nstore = "local"\n')
        (self.home / "queue/repos.toml").write_text(REPOS)
        (self.home / "state" / tasks.ACTIVE_FILE).write_text('{"store": "local"}')
        path = self.home / "state" / tasks.DB_FILE
        self.bot = tasks.LocalTasks(path, owner="Owner", bot="robot", actor="robot", create=True)
        self.dash = D.Dashboard(self.home)
        desk = self.dash.desk()
        assert desk
        self.desk = desk

    def add(self, **fields: Any) -> int:
        given = {"repo": "Owner/app", "task": "Fix the header\nIt overlaps."} | fields
        return self.desk.create({"type": "code", "fields": given})

    def propose(self, note: str = "") -> int:
        body = f"repo: Owner/app\n\n{note}\n\nDo the thing."
        return self.bot.create("Idea", body, labels="proposed,dream,code")[0]

    def finish(self, n: int, state: str = "review", text: str = "Here it is.") -> None:
        self.bot.label(n, add="in-progress", remove="ready,run-now,review,blocked")
        self.bot.comment(n, text)
        self.bot.label(n, add=state, remove="in-progress")

    def status(self, n: int) -> str:
        return self.desk.view(n)["status"]

    def labels(self, n: int) -> set[str]:
        return T.label_names(self.bot.view(n, "labels"))

    def hold(self, n: int, sha: str) -> None:
        rec = {"sha": sha, "repo": "Owner/app", "branch": "agent/x", "files": [".github/workflows/ci.yml"]}
        (self.home / "state" / D.R.PENDING_FILE).write_text(json.dumps({str(n): rec}))
        self.bot.label(n, add=D.R.WORKFLOW_REVIEW)

    def refused(self, code: int, *args: Any) -> str:
        with self.assertRaises(T.Refused) as caught:
            self.desk.act(*args)
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)


class ApprovePlan(Local):
    """Approving a plan files one code task, with the text the owner saw."""

    PLAN = "# Plan\n\n### Repository\n\nOwner/other\n\n## Steps\n\n```sh\n# not a heading\n```\n\n1. Do it."

    def setUp(self) -> None:
        super().setUp()
        self.n = self.desk.create(
            {"type": "plan", "fields": {"repo": "Owner/app", "goal": "Passkeys\nNext to passwords."}}
        )
        self.plans = D.R.Plans(self.home / "state")

    def planned(self, text: str = PLAN) -> str:
        self.plans.save(self.n, text, D.R.utcnow())
        self.finish(self.n)
        plan = self.desk.view(self.n)["plan"]
        self.assertEqual(plan["text"], text)
        return plan["sha"]

    def approve(self, **data: Any) -> int:
        return self.desk.approve_plan(self.n, data)[0]

    def code_tasks(self) -> list[int]:
        return [t["number"] for t in self.bot.find("number", label="code", state="all")]

    def test_it_files_a_queued_code_task_and_closes_the_plan(self) -> None:
        new = self.approve(sha=self.planned(), effort="bug", model="opus", run_now=True)
        self.assertEqual(self.labels(new), {"code", "ready", "bug", "model:opus", "run-now"})
        task = self.desk.view(new)
        self.assertEqual((task["title"], task["repo"], task["status"]), ("Passkeys", "Owner/app", "queued"))
        self.assertIn("#### Plan", task["body"])
        self.assertIn("###### Repository\n\nOwner/other", task["body"])  # the plan can't name another repo
        self.assertIn("\n# not a heading\n", task["body"])
        self.assertIn(f"plan #{self.n}", task["body"])
        self.assertEqual(self.status(self.n), "closed")
        self.assertIn(f"Task #{new}", self.desk.view(self.n)["timeline"][-1]["text"])

    def test_only_the_plan_you_saw_is_approved(self) -> None:
        old = self.planned()
        self.planned("Another plan")
        for data in ({}, {"sha": old}, {"sha": None}):
            with self.assertRaises(T.Refused):
                self.approve(**data)
        with self.assertRaises(T.Refused):
            self.approve(sha=self.desk.view(self.n)["plan"]["sha"], effort="uplift")
        self.assertEqual((self.code_tasks(), self.status(self.n)), ([], "review"))

    def test_only_a_finished_plan_can_be_approved(self) -> None:
        self.assertNotIn("approve_plan", self.desk.view(self.n)["actions"])
        sha = self.planned()
        self.finish(self.n, "blocked", "Which one?")
        self.assertIsNone(self.desk.view(self.n)["plan"])
        with self.assertRaises(T.Refused):
            self.approve(sha=sha)
        other = self.add()
        self.plans.save(other, "Not a plan task", D.R.utcnow())
        self.finish(other)
        self.assertNotIn("approve_plan", self.desk.view(other)["actions"])

    def test_it_is_filed_once(self) -> None:
        sha = self.planned()
        with mock.patch.object(D.R, "close_plan", side_effect=OSError):  # cut off before the plan was closed
            with self.assertRaises(OSError):
                self.approve(sha=sha)
        new = self.approve(sha=sha)
        self.assertEqual(self.code_tasks(), [new])
        with self.assertRaises(T.Refused):
            self.approve(sha=sha)

    def test_a_crash_between_filing_and_recording_files_no_second_task(self) -> None:
        sha, write, crash = self.planned(), D.R.Plans._write, [False, True]

        def cut_off(plans: Any, number: int, rec: dict) -> None:
            if crash and crash.pop(0):
                raise OSError
            write(plans, number, rec)

        with mock.patch.object(D.R.Plans, "_write", cut_off), self.assertRaises(OSError):
            self.approve(sha=sha)
        self.assertEqual(self.code_tasks(), [self.approve(sha=sha)])


class Create(Local):
    def test_forms_match_the_issue_templates(self) -> None:
        try:
            import yaml
        except ImportError:
            self.skipTest("needs PyYAML")
        for kind, form in T.FORMS.items():
            template = yaml.safe_load((ROOT / f"examples/instance/.github/ISSUE_TEMPLATE/{kind}.yml").read_text())
            want = [
                (f["id"], f["attributes"]["label"], bool(f.get("validations", {}).get("required")))
                for f in template["body"]
                if f["type"] != "markdown"
            ]
            self.assertEqual([(f["id"], f["label"], f["required"]) for f in form["fields"]], want, kind)
            self.assertEqual(sorted(template["labels"]), sorted([kind, "ready"]))

    def test_the_runner_reads_a_new_task_like_an_issue(self) -> None:
        task = self.bot.view(self.add(), "title,body,labels,author")
        self.assertEqual(task["title"], "Fix the header")
        self.assertEqual(D.R.parse_issue_repo(task["body"]), "Owner/app")
        self.assertIn("### Acceptance criteria\n\n_No response_", task["body"])
        self.assertEqual((T.label_names(task), task["author"]["login"]), ({"code", "ready"}, "Owner"))

    def test_kind_of_work(self) -> None:
        efforts = {"feature": set(), "bug": {"bug"}, "security": {"security"}, "maintenance": {"chore"}}
        self.assertEqual(efforts.keys(), T.EFFORTS.keys())
        for effort, more in efforts.items():
            n = self.desk.create({"type": "code", "effort": effort, "fields": {"repo": "Owner/app", "task": "x"}})
            self.assertEqual((self.labels(n), self.desk.view(n)["effort"]), ({"code", "ready"} | more, effort))
        n = self.desk.create({"type": "research", "effort": "bug", "fields": {"question": "Why?"}})
        self.assertEqual((self.labels(n), self.desk.view(n)["effort"]), ({"research", "ready"}, "research"))
        for bad in ("uplift", None, ["bug"]):
            with self.assertRaises(T.Refused):
                self.desk.create({"type": "code", "effort": bad, "fields": {"repo": "Owner/app", "task": "x"}})

    def test_the_model(self) -> None:
        fields = {"repo": "Owner/app", "task": "x"}
        n = self.desk.create({"type": "code", "model": "sonnet", "fields": fields})
        self.assertEqual((self.labels(n), self.desk.view(n)["model"]), ({"code", "ready", "model:sonnet"}, "sonnet"))
        for model, labels in (("opus", {"model:opus"}), ("opus", {"model:opus"}), ("", set())):
            self.desk.act(n, "set_model", {"model": model})
            self.assertEqual((self.labels(n), self.desk.view(n)["model"]), ({"code", "ready"} | labels, model))
        for bad in ("haiku", None, ["opus"]):
            with self.assertRaises(T.Refused):
                self.desk.act(n, "set_model", {"model": bad})
            with self.assertRaises(T.Refused):
                self.desk.create({"type": "code", "model": bad, "fields": fields})
        release = {"repo": "Owner/app", "channel": "stable", "version": "1.4.0"}
        n = self.desk.create({"type": "release", "model": "opus", "fields": release})
        self.assertEqual(self.labels(n), {"release", "ready"})
        self.assertNotIn("set_model", self.desk.view(n)["actions"])

    def test_the_runner(self) -> None:
        fields = {"repo": "Owner/app", "task": "x"}
        n = self.desk.create({"type": "code", "fields": fields})
        self.assertNotIn("set_runner", self.desk.view(n)["actions"])  # there is only the server
        with self.assertRaises(T.Refused):
            self.desk.create({"type": "code", "runner": "big-pc", "fields": fields})
        self.desk.runners = lambda: ["big-pc", "local"]
        n = self.desk.create({"type": "code", "runner": "big-pc", "fields": fields})
        self.assertEqual((self.labels(n), self.desk.view(n)["runner"]), ({"code", "ready", "runner:big-pc"}, "big-pc"))
        for runner, labels in (("local", {"runner:local"}), ("local", {"runner:local"}), ("", set())):
            _, start = self.desk.act(n, "set_runner", {"runner": runner})
            self.assertTrue(start)
            self.assertEqual((self.labels(n), self.desk.view(n)["runner"]), ({"code", "ready"} | labels, runner))
        self.assertIn("chose the runner local", [i["text"] for i in self.desk.view(n)["timeline"]])
        for bad in ("nas", None, ["local"]):
            with self.assertRaises(T.Refused):
                self.desk.act(n, "set_runner", {"runner": bad})
        self.desk.act(n, "set_runner", {"runner": "big-pc"})
        self.desk.runners = lambda: ["local"]  # removed: the choice can still be undone
        self.desk.act(n, "set_runner", {"runner": ""})
        self.assertEqual(self.labels(n), {"code", "ready"})
        release = {"repo": "Owner/app", "channel": "stable", "version": "1.4.0"}
        self.desk.runners = lambda: ["big-pc", "local"]
        n = self.desk.create({"type": "release", "runner": "big-pc", "fields": release})
        self.assertEqual(self.labels(n), {"release", "ready"})

    def test_every_text_box_has_an_example(self) -> None:
        for kind, form in T.FORMS.items():
            for f in form["fields"]:
                self.assertEqual("example" in f, f["kind"] != "choice", (kind, f["id"]))

    def test_release(self) -> None:
        fields = {"repo": "Owner/app", "channel": "stable", "version": "1.4.0"}
        n = self.desk.create({"type": "release", "fields": fields, "run_now": True})
        task = self.bot.view(n, "title,body")
        self.assertEqual(task["title"], "Release Owner/app to stable")
        self.assertEqual(D.R.parse_release_request(task["body"]), ("stable", "1.4.0", ""))
        self.assertEqual(self.labels(n), {"release", "ready", "run-now"})

    def test_refuses_bad_input(self) -> None:
        good = {"repo": "Owner/app", "task": "x"}
        for kind, fields in (
            ("nope", good),
            (["code"], good),
            ("code", "x"),
            ("code", {"repo": "Owner/app"}),
            ("code", good | {"repo": "Owner/old"}),
            ("code", good | {"repo": "Else/where"}),
            ("code", good | {"repo": "no slash"}),
            ("code", good | {"task": "x" * 60_001}),
            ("release", {"repo": "Owner/app", "channel": "nightly"}),
        ):
            with self.assertRaises(T.Refused) as caught:
                self.desk.create({"type": kind, "fields": fields})
            self.assertEqual(caught.exception.code, 400)
        self.assertEqual(self.desk.rows(), [])
        self.add(repo="robot/scratch")  # the bot's own repos need no entry
        self.desk.create({"type": "new-repo", "fields": {"repo": "Owner/new", "description": "x"}})


class Status(Local):
    def test_from_queued_to_answered_and_back(self) -> None:
        n = self.add()
        self.assertEqual(self.status(n), "queued")
        self.bot.label(n, add="in-progress", remove="ready")
        self.assertEqual(self.status(n), "working")
        self.refused(409, n, "queue", {})
        self.finish(n)
        self.assertEqual(self.status(n), "review")
        self.desk.act(n, "queue", {})
        self.assertEqual(self.status(n), "queued")

    def test_continue_counts_for_the_runner(self) -> None:
        n = self.add()
        self.finish(n, "blocked", "Which one?")
        self.assertEqual(self.status(n), "blocked")
        self.assertIsNone(D.R.continued_at(self.bot.events(n), "Owner"))
        self.desk.act(n, "queue", {})
        self.assertIsNotNone(D.R.continued_at(self.bot.events(n), "Owner"))
        self.assertIsNone(D.R.continued_at(self.bot.events(n), "someone-else"))

    def test_proposal_and_risk(self) -> None:
        plain, risky = (
            self.propose(),
            self.propose("Not worked on until the owner relabels it. It was rated high risk: x."),
        )
        rows = {r["number"]: r for r in self.desk.rows()}
        self.assertEqual((rows[plain]["status"], rows[plain]["risk"]), ("proposal", ""))
        self.assertEqual(rows[risky]["risk"], "high")
        self.desk.act(plain, "run_now", {})
        self.assertEqual((self.status(plain), self.labels(plain) >= {"ready", "run-now"}), ("queued", True))

    def test_only_the_held_commit_you_saw_is_approved(self) -> None:
        n = self.add()
        self.finish(n)
        self.hold(n, "a" * 40)
        view = self.desk.view(n)
        self.assertEqual((view["status"], view["held"]["sha"]), ("approve", "a" * 40))
        for data in ({}, {"sha": "b" * 40}, {"sha": None}):
            self.refused(409, n, "approve_push", data)
        self.assertNotIn(D.R.APPROVE_WORKFLOWS, self.labels(n))
        self.assertTrue(self.desk.act(n, "approve_push", {"sha": "a" * 40})[1])
        self.assertEqual(self.status(n), "queued")
        event = D.R.last_label_event(self.bot.events(n), D.R.APPROVE_WORKFLOWS)
        self.assertEqual(event["actor"]["login"] if event else "", "Owner")

    def test_close_and_reopen_starts_nothing(self) -> None:
        n = self.add()
        self.finish(n, "done")
        self.bot.close(n, "completed")
        self.assertEqual(self.desk.view(n)["actions"], ["reopen"])
        self.desk.act(n, "reopen", {})
        self.assertEqual((self.status(n), self.labels(n)), ("idle", {"code"}))
        self.desk.act(n, "close", {})
        self.assertEqual(self.status(n), "closed")
        self.assertEqual([r["number"] for r in self.desk.listing("closed", "")["tasks"]], [n])

    def test_every_action_is_known(self) -> None:
        self.assertEqual(self.refused(404, 5, "queue", {}), "There is no such task.")
        n = self.add()
        self.refused(409, n, "delete", {})
        self.refused(409, n, "reopen", {})
        self.refused(400, n, "comment", {"text": "  "})
        self.refused(400, n, "comment", {"text": ["x"]})


class Edit(Local):
    def test_an_older_version_is_refused(self) -> None:
        n = self.add()
        version = self.desk.view(n)["version"]
        self.desk.act(n, "edit", {"title": "New", "body": "repo: Owner/app", "version": version})
        self.assertEqual(self.bot.view(n, "title")["title"], "New")
        self.refused(409, n, "edit", {"title": "Old", "body": "x", "version": version})
        self.refused(400, n, "edit", {"title": "Old", "body": "x"})
        self.assertEqual(self.bot.view(n, "title")["title"], "New")

    def test_editing_a_queued_proposal_approves_the_new_text(self) -> None:
        n = self.propose()
        self.bot.label(n, add="ready")  # queued by the runner itself: only good for the text it filed
        self.desk.act(n, "edit", {"title": "Mine", "body": "x", "version": self.desk.view(n)["version"]})
        event = D.R.last_label_event(self.bot.events(n), "ready")
        self.assertEqual(event["actor"]["login"] if event else "", "Owner")

    def test_a_hidden_token_is_never_saved_back(self) -> None:
        n = self.add(task=f"Use {GH_TOKEN}")
        view = self.dash.task(self.desk, n, NOW)
        self.assertNotIn(GH_TOKEN, json.dumps(view))
        self.assertTrue(view["masked"])
        self.assertNotIn("edit", view["actions"])


class Unread(Local):
    def test_answers_are_unread_until_opened(self) -> None:
        n = self.add()
        self.bot.add_status(n, f"{D.R.ISSUE_STATUS_MARKER}\nqueued")
        self.assertEqual(self.bot.unread(), set())
        self.bot.comment(n, "<!-- claude-queue:status -->\nqueued")  # from before the rename
        self.assertEqual(self.bot.unread(), set())
        kinds = [e["kind"] for e in self.desk.view(n)["timeline"] if e["id"].startswith("c")]
        self.assertEqual(kinds, ["status", "status"])
        self.finish(n)
        seen = self.desk.view(n)["seen"]
        self.assertEqual([r["number"] for r in self.desk.home([])["unread"]], [n])
        self.bot.comment(n, "One more thing.")  # after the page was loaded
        self.desk.act(n, "seen", seen)
        self.assertEqual(self.bot.unread(), {n})
        self.desk.act(n, "seen", self.desk.view(n)["seen"])
        self.assertEqual(self.bot.unread(), set())
        self.bot.close(n, "completed")
        self.assertEqual([r["status"] for r in self.desk.home([])["unread"]], ["closed"])
        self.refused(400, n, "seen", {"comment": "9", "event": 1})

    def test_own_comments_are_not_unread(self) -> None:
        n = self.add()
        self.desk.act(n, "comment", {"text": "hello"})
        self.assertEqual(self.bot.unread(), set())


class Overview(Local):
    def test_home(self) -> None:
        first, second, urgent, asks, idea = self.add(), self.add(), self.add(), self.add(), self.propose()
        self.desk.act(urgent, "run_now", {})
        self.assertIn("run_now", self.desk.view(urgent)["actions"])  # again, to override a pause that began since
        self.finish(asks, "blocked")
        seen = [{"number": second, "held": "waits for the PR cap"}, {"number": first, "held": ""}]
        home = self.desk.home(seen)
        self.assertEqual([q["number"] for q in home["queue"]], [urgent, first, second])
        self.assertEqual(home["queue"][2]["held"], "waits for the PR cap")
        self.assertEqual(([r["number"] for r in home["needs"]], home["unread"], home["proposals"]), ([asks], [], 1))
        self.assertNotIn(idea, [q["number"] for q in home["queue"]])

    def test_the_queue_is_in_the_order_the_runner_takes_it(self) -> None:
        with (self.home / "queue/repos.toml").open("a") as f:
            f.write('\n[repo."Owner/first"]\npriority = 1\n')
        feature, first, chore, bug, urgent = (
            self.add(),
            self.add(repo="Owner/first"),
            self.add(),
            self.add(),
            self.add(),
        )
        self.bot.label(chore, add="chore")
        self.bot.label(bug, add="bug")
        self.desk.act(urgent, "run_now", {})
        uplift = self.bot.create("Standards uplift", f"repo: Owner/app\n\n{D.R.UPLIFT_MARK}", labels="ready,code")[0]
        expected = [urgent, uplift, bug, first, feature, chore]
        # The runner's last look is older than most of these tasks, and in another order.
        seen = [{"number": chore, "held": ""}, {"number": feature, "held": ""}]
        self.assertEqual([q["number"] for q in self.desk.home(seen)["queue"]], expected)
        self.assertEqual([r["number"] for r in self.desk.listing("open", "")["tasks"]], expected)

    def test_search(self) -> None:
        n = self.add(task="Teach the parrot to sing")
        self.add()
        self.assertEqual([r["number"] for r in self.desk.listing("open", "PARROT sing")["tasks"]], [n])
        self.assertEqual([r["number"] for r in self.desk.listing("open", str(n))["tasks"]], [n])

    def test_only_waiting_proposals_are_triaged(self) -> None:
        a, b, mine = self.propose(), self.propose(), self.add()
        self.assertEqual(
            self.desk.triage({"action": "close", "numbers": [a, mine]}),
            "Closed 1. 1 had changed meanwhile and were left alone.",
        )
        self.assertEqual((self.status(a), self.status(mine)), ("closed", "queued"))
        self.assertEqual(self.desk.triage({"action": "queue", "numbers": [b]}), "Queued 1.")
        self.assertEqual(self.status(b), "queued")
        for bad in ({"action": "queue", "numbers": []}, {"action": "edit", "numbers": [b]}, {"action": "queue"}):
            with self.assertRaises(T.Refused):
                self.desk.triage(bad)

    def test_timeline_and_runs(self) -> None:
        n = self.add()
        self.finish(n, text="See https://github.com/Owner/app/pull/7")
        events = [
            {"kind": "task_finished", "id": f"i{n}-2026", "label": "mine", "outcome": "review"},
            {"kind": "task_finished", "id": f"i{n}9-2026", "label": "other", "outcome": "review"},
        ]
        (self.home / "state" / D.R.EVENTS_FILE).write_text("\n".join(map(json.dumps, events)))
        view = self.dash.task(self.desk, n, NOW)
        self.assertEqual([r["label"] for r in view["runs"]], ["mine"])
        told = [(i["who"], i["kind"]) for i in view["timeline"]]
        self.assertIn(("Bot", "comment"), told)
        self.assertEqual(told[0], ("You", "event"))
        self.assertTrue(all(u.startswith("https://github.com/Owner/app/pull/") for u in view["prs"]))

    def test_a_missing_database_is_a_message(self) -> None:
        (self.home / "state" / tasks.DB_FILE).unlink()
        snap = D.Dashboard(self.home).snapshot(NOW)
        self.assertIn("missing", snap["store_problem"])


class EgressRules(Local):
    def test_asks_the_runner(self) -> None:
        self.desk.add_rule({"repo": "", "rule": " .example.com "})
        with self.assertRaises(T.Refused) as caught:
            self.desk.add_rule({"repo": "", "rule": ".example.com"})
        self.assertEqual(caught.exception.code, 409)
        self.desk.add_rule({"repo": "Owner/app", "rule": ".example.com"})
        got = self.desk.rules()
        self.assertEqual(got["repos"], ["Owner/app", "Owner/site"])
        self.assertEqual(
            [(r["repo"], r["rule"]) for r in got["requests"]], [("Owner/app", ".example.com"), ("", ".example.com")]
        )
        self.assertEqual({r["actor"] for r in self.bot.rule_requests()}, {"Owner"})

    def test_refused(self) -> None:
        bad: list[tuple[Any, Any]] = [
            ("", ""), ("", 5), (None, "a.example.com"), ("", "192.0.2.7"), ("", "re:("), ("", "re:a`b"), ("", "re:a\nb"),
            ("", "re:" + "a" * 200), ("Owner/old", "a.example.com"), ("nope/x", "a.example.com"),
        ]  # fmt: skip
        for repo, rule in bad:
            with self.assertRaises(T.Refused, msg=(repo, rule)) as caught:
                self.desk.add_rule({"repo": repo, "rule": rule})
            self.assertEqual(caught.exception.code, 400)
        self.assertEqual(self.desk.rules()["requests"], [])


class RefusedAddresses(Local):
    def setUp(self) -> None:
        super().setUp()
        self.n = self.add()
        self.bot.note_refused(
            self.n, [("a.example.com", False, ()), ("nas.example.lan", True, ()), ("192.0.2.7", False, ())]
        )

    def shown(self) -> list[dict]:
        return self.desk.view(self.n)["addresses"]

    def decide(self, ask: int, choice: str) -> tuple[str, bool, bool]:
        return self.desk.decide(self.n, {"id": self.shown()[ask]["id"], "choice": choice})

    def test_choices(self) -> None:
        got = {a["address"]: a["choices"] for a in self.shown()}
        self.assertEqual(got["a.example.com"], ["task", "repo", "all", "ignore"])
        self.assertEqual(got["nas.example.lan"], ["ignore"])
        self.assertEqual(got["192.0.2.7"], ["ignore"])  # there is no rule for it
        self.desk.act(self.n, "close", {})
        self.assertEqual(self.shown(), [])

    def test_for_the_task(self) -> None:
        self.assertEqual(self.decide(0, "task"), ("Allowed for this task.", False, False))
        self.assertEqual(self.bot.allowed_addresses(self.n), ["a.example.com"])
        self.assertEqual(self.bot.rule_requests(), [])
        self.assertEqual(self.shown()[0]["choices"], ["undo"])
        self.decide(0, "undo")
        self.assertEqual(self.bot.allowed_addresses(self.n), [])

    def test_only_a_page(self) -> None:
        urls = [("GET", "https://a.example.com/x?q=1", False), ("GET", "https://a.example.com/long", True),
                ("GET", "https://a.example.com/", False)]  # fmt: skip
        self.bot.note_refused(self.n, [("a.example.com", False, urls), ("nas.example.lan", True, urls)])
        ask, home, _ = self.shown()
        self.assertEqual([u["rule"] for u in ask["urls"]], ["", "", "read:a.example.com/x"])
        self.assertEqual(ask["choices"], ["page", "task", "repo", "all", "ignore"])
        self.assertEqual((home["choices"], {u["rule"] for u in home["urls"]}), (["ignore"], {""}))
        for rule in (None, "", "read:a.example.com/y", "a.example.com"):
            with self.assertRaises(T.Refused):
                self.desk.decide(self.n, {"id": ask["id"], "choice": "page", "rule": rule})
        said = self.desk.decide(self.n, {"id": ask["id"], "choice": "page", "rule": "read:a.example.com/x"})
        self.assertEqual(said, ("Allowed for this task.", False, False))
        self.assertEqual(self.bot.allowed_addresses(self.n), ["read:a.example.com/x"])
        (mine,) = [a for a in self.shown() if a["status"] == "allowed"]
        self.assertEqual((mine["choices"], mine["urls"]), (["undo"], []))
        self.desk.decide(self.n, {"id": mine["id"], "choice": "undo"})
        self.assertEqual(self.bot.allowed_addresses(self.n), [])

    def test_always(self) -> None:
        self.assertTrue(self.decide(0, "repo")[1])
        self.decide(0, "undo")
        self.decide(0, "all")
        self.decide(0, "undo")
        self.decide(0, "all")  # asked already
        self.assertEqual([r["repo"] for r in self.bot.rule_requests()], ["", "Owner/app"])
        self.assertEqual(self.bot.allowed_addresses(self.n), ["a.example.com"])

    def test_a_blocked_task_goes_on(self) -> None:
        self.finish(self.n, "blocked")
        self.assertNotIn("queued", self.decide(1, "ignore")[0])
        self.assertEqual(self.status(self.n), "blocked")
        said, _, start = self.decide(0, "task")
        self.assertIn("queued again", said)
        self.assertFalse(start)  # it waits for the window
        self.assertIn("ready", self.labels(self.n))

    def allow(self) -> str:
        data = {"id": self.shown()[0]["id"], "choice": "task"}
        return self.dash.decide_address(self.n, data, NOW)["message"]

    def test_a_blocked_run_now_task_starts_again(self) -> None:
        self.desk.act(self.n, "run_now", {})
        self.bot.label(self.n, add="blocked", remove="ready")  # `run-now` stays
        with mock.patch.object(self.dash, "start_service") as start:
            self.assertIn("A run is starting.", self.allow())
        start.assert_called_once_with()

    def test_it_waits_for_the_end_of_a_pause(self) -> None:
        self.desk.act(self.n, "run_now", {})
        self.bot.label(self.n, add="blocked", remove="ready")  # `run-now` stays
        (self.home / "PAUSE").write_text("")
        with mock.patch.object(self.dash, "start_service") as start:
            self.assertIn("paused", self.allow())
            self.dash.retry_helpers(NOW)
            start.assert_not_called()
            (self.home / "PAUSE").unlink()
            self.dash.retry_helpers(NOW)
            start.assert_called_once_with(D.SERVICE)

    def test_refused(self) -> None:
        for data, code in (({}, 400), ({"id": True, "choice": "task"}, 400), ({"id": 1, "choice": 5}, 400),
                           ({"id": 999, "choice": "task"}, 409)):  # fmt: skip
            with self.assertRaises(T.Refused, msg=str(data)) as caught:
                self.desk.decide(self.n, data)
            self.assertEqual(caught.exception.code, code)
        for choice in ("task", "all", "undo"):
            with self.assertRaises(T.Refused):
                self.decide(1, choice)
        self.assertEqual(self.bot.allowed_addresses(self.n), [])


class PRs(Local):
    KEY = ("Owner/app", 7)

    def setUp(self) -> None:
        super().setUp()
        self.see()

    def see(self, at: str = "2026-12-20T00:00:00.5+00:00", **fields: Any) -> None:
        pr: dict[str, Any] = {
            "key": "Owner/app#7",
            "url": "https://github.com/Owner/app/pull/7",
            "title": "Fix login",
            "group": "ready",
        }
        pr |= {"state": "review", "head": "h1", "risk": "low", "risk_reasons": [], "summary": "✅", "draft": False}
        pr |= {"merge_at": "", "hold": False, "conflict": False, "own_files": [], "comments": [], "files": []} | fields
        (self.home / "state" / D.R.PRS_FILE).write_text(json.dumps({"at": at, "prs": [pr]}))

    def press(self, action: str, **data: Any) -> str:
        return self.desk.pr_act({"repo": "Owner/app", "number": 7, "action": action, **data})

    def no(self, code: int, action: str, **data: Any) -> str:
        with self.assertRaises(T.Refused) as caught:
            self.press(action, **data)
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)

    def finish_next(self, status: str = "done", message: str = "") -> dict:
        action = self.bot.next_pr_action()
        assert action
        self.bot.finish_pr_action(action["id"], status, message)
        return action

    def test_merge_names_the_commit_you_saw(self) -> None:
        self.no(409, "merge", sha="h0")
        self.no(409, "merge")
        self.press("merge", sha="h1")
        self.assertEqual(self.desk.pr(*self.KEY)["actions"], ["comment"])  # one at a time
        self.no(409, "hold")
        got = self.finish_next()
        self.assertEqual((got["kind"], got["sha"], got["force"], got["actor"]), ("merge", "h1", 0, "Owner"))
        self.assertEqual((self.desk.merged(), self.desk.pr_listing()), ({"Owner/app#7"}, []))
        self.assertEqual(self.desk.pr(*self.KEY)["actions"], [])

    def test_a_pr_merged_on_github_is_hidden_once_a_request_finds_out(self) -> None:
        for action, data in (("merge", {"sha": "h1"}), ("hold", {})):
            self.press(action, **data)
            self.finish_next("failed", "The PR conflicts with its base branch.")
            self.assertEqual(self.desk.merged(), set())
        self.press("hold")
        self.finish_next("failed", D.R.ALREADY_MERGED)
        self.assertEqual((self.desk.merged(), self.desk.pr_listing()), ({"Owner/app#7"}, []))
        got = self.desk.pr(*self.KEY)
        self.assertEqual((got["merged"], got["actions"]), (True, []))
        self.assertEqual(got["request"]["message"], D.R.ALREADY_MERGED)

    def test_a_pr_that_is_not_green_needs_a_confirmation(self) -> None:
        self.see(group="testing")
        self.assertIn("Confirm", self.no(409, "merge", sha="h1"))
        self.no(409, "merge", sha="h1", force="yes")
        self.press("merge", sha="h1", force=True)
        self.assertEqual(self.finish_next("unsure", "failed checks: x")["force"], 1)
        self.assertEqual(self.desk.pr(*self.KEY)["request"]["status"], "unsure")
        self.assertIn("merge", self.desk.pr(*self.KEY)["actions"])

    def test_no_merge_button_for_what_cannot_be_merged_here(self) -> None:
        for fields in ({"draft": True}, {"conflict": True}, {"own_files": ["runner/bin/runner.py"]}):
            self.see(**fields)
            self.no(409, "merge", sha="h1", force=True)

    def test_hold_shows_at_once_until_the_runner_looks_again(self) -> None:
        self.see(merge_at="at noon", merge_note="Merges at noon.")
        self.assertEqual(self.desk.pr(*self.KEY)["merge_note"], "Merges at noon.")
        self.press("hold")
        self.assertEqual(self.desk.pr_listing()[0]["busy"], "hold")
        self.finish_next()
        row = self.desk.pr_listing()[0]
        self.assertEqual((row["hold"], row["merge_at"], row["busy"]), (True, "", ""))
        self.assertEqual(self.desk.pr(*self.KEY)["merge_note"], "")
        self.see(at="2027-01-01T00:00:00+00:00")  # taken off on GitHub since; a file from before merge_note
        self.assertEqual(self.desk.pr(*self.KEY)["merge_note"], "")
        self.assertIn("hold", self.desk.pr(*self.KEY)["actions"])

    def test_a_pr_says_what_it_waits_for(self) -> None:
        def waits(work: str = "fix", merge: bool = False, urgent: bool = False, **fields: Any) -> str:
            self.see(todo={"work": work, "merge": merge, "urgent": urgent}, **fields)
            got = self.dash.pr(self.desk, *self.KEY)
            self.assertNotIn("todo", got)
            return got["waiting"]

        self.see()  # a file from before `todo`
        self.assertEqual(self.dash.pr(self.desk, *self.KEY)["waiting"], "")
        self.assertEqual(waits(""), "")
        self.see(todo={"work": "", "merge": False, "urgent": False, "help": "Comment to go on."})
        self.assertEqual(self.dash.pr(self.desk, *self.KEY)["waiting"], "Comment to go on.")
        self.assertIn("The automatic fix is queued. The runner looks", waits())
        self.running(task={"url": "https://github.com/Owner/app/pull/8"})
        self.assertIn("after the current task", waits())
        self.running(task={"url": "https://github.com/Owner/app/pull/7"})
        self.assertEqual(waits(), "")
        self.ui(window={"closed": "outside burn window (…)", "hours": 48, "reset": "2099-01-01T00:00:00+00:00"})
        self.assertIn("queued", waits())  # open PRs don't wait for it
        with mock.patch.object(self.dash.probe, "reserve_reason", return_value="weekly usage 90%"):
            self.assertIn("The automatic fix waits, because the usage reserve is reached: weekly usage 90%.", waits())
            self.assertIn("queued", waits(urgent=True))
        self.ui()
        pause = self.home / "PAUSE"
        pause.write_text("")
        self.assertIn("queued", waits())  # a pause finishes open PRs
        until = (D.dt.datetime.now(D.dt.UTC) + D.dt.timedelta(hours=1)).isoformat()
        cooldown = self.home / "state/cooldown.json"
        cooldown.write_text(json.dumps({"until": until, "reason": "session usage limit"}))
        self.assertIn("waits for a Claude usage limit", waits())
        pause.write_text("mode: stop")
        self.assertIn("The automatic fix waits until you press Resume.", waits())
        self.assertIn("The merge waits", waits("", merge=True))
        self.assertEqual(waits("", merge=True, hold=True), "")
        pause.unlink()
        (self.home / "queue/PAUSE").write_text("mode: stop")
        self.assertIn("remove the PAUSE file on GitHub", waits("review"))

    def test_comments(self) -> None:
        self.see(comments=[{"at": "2026-12-19T00:00:00Z", "who": "robot", "text": "hi"}])
        self.no(400, "comment", text=" ")
        self.press("comment", text="Please\nrename it")
        got = self.desk.pr(*self.KEY)["comments"]
        self.assertEqual([(c["who"], c.get("status")) for c in got], [("Bot", None), ("You", "pending")])
        self.assertEqual(self.finish_next("failed", "no")["body"], "Please\nrename it")
        self.assertEqual(self.desk.pr(*self.KEY)["comments"][1]["message"], "no")
        seen = self.bot.pr_comments("Owner/app")[7][0]
        self.assertEqual((seen["author"]["login"], seen["body"]), ("Owner", "Please\nrename it"))

    def test_the_bots_links_get_the_real_address(self) -> None:
        text = "[Open](http://preview-server:18100/x), docs/preview-server-setup.md, https://preview-server.example/"
        self.see(
            comments=[
                {"at": f"2026-12-19T00:00:0{i}Z", "who": w, "text": text} for i, w in enumerate(("robot", "Owner"))
            ]
        )
        self.assertEqual([c["text"] for c in self.desk.pr(*self.KEY)["comments"]], [text, text])  # no address set
        self.desk.preview_host = "192.0.2.1"
        got = [c["text"] for c in self.desk.pr(*self.KEY)["comments"]]
        self.assertEqual(got, [text.replace("preview-server:", "192.0.2.1:"), text])

    def test_only_prs_the_runner_has_seen(self) -> None:
        for other in ({"number": 8}, {"repo": "Else/where"}):
            self.no(404, "comment", text="x", **other)
        bad: list[dict[str, Any]] = [{"number": True}, {"number": "7"}, {"repo": None}]
        for wrong in bad:
            self.no(400, "comment", text="x", **wrong)
        self.no(409, "delete")
        (self.home / "state" / D.R.PRS_FILE).write_text("broken")
        self.assertEqual(self.desk.prs(), [])

    def test_the_dashboard_starts_the_service_and_tries_again(self) -> None:
        self.dash.retry_helpers(NOW)  # nothing waits: nothing starts
        with mock.patch.object(self.dash, "start_service", side_effect=RuntimeError("no unit")) as start:
            got = self.dash.act_on_pr({"repo": "Owner/app", "number": 7, "action": "hold"})
            self.assertIn("next sync", got["message"])
            self.dash.retry_helpers(NOW)
            self.assertEqual(start.call_args_list, [mock.call(D.ACTIONS_SERVICE)] * 2)
            self.finish_next()
            self.dash.retry_helpers(NOW)
            self.assertEqual(start.call_count, 2)

    def test_opened_prs(self) -> None:
        self.ui(prs=[{"key": "Owner/app#7"}, {"key": "Owner/app#8"}])

        def seen() -> str:
            home = {p["key"]: p["seen"] for p in self.dash.snapshot(NOW)["prs"]}
            self.assertEqual(home["Owner/app#8"], "seen")  # the runner's last look doesn't have it
            said = {home["Owner/app#7"], self.desk.pr(*self.KEY)["seen"], self.desk.pr_listing()[0]["seen"]}
            self.assertEqual(len(said), 1)
            return str(said.pop())

        self.assertEqual(seen(), "new")
        with mock.patch.object(self.dash, "start_service") as start:
            self.dash.act_on_pr({"repo": "Owner/app", "number": 7, "action": "seen", "sha": "h1"})
        start.assert_not_called()
        self.assertEqual(self.bot.pr_actions(), [])
        self.assertEqual(seen(), "seen")
        self.see(head="h2")
        self.assertEqual(seen(), "updated")
        self.press("seen", sha="h1")  # a page from before the new commit
        self.assertEqual(seen(), "updated")
        self.press("seen", sha="h2")
        self.assertEqual(seen(), "seen")
        for sha in (None, 1, "x" * 65):
            self.no(400, "seen", sha=sha)
        self.no(404, "seen", sha="h1", number=8)

    def test_a_merged_pr_leaves_the_start_page(self) -> None:
        self.ui(prs=[{"key": "Owner/app#7"}, {"key": "Owner/app#8"}])
        self.press("merge", sha="h1")
        self.assertEqual(len(self.dash.snapshot(NOW)["prs"]), 2)
        self.finish_next()
        self.assertEqual([p["key"] for p in self.dash.snapshot(NOW)["prs"]], ["Owner/app#8"])


class Order(Local):
    def test_the_task_list(self) -> None:
        idle, first, late, now, review, blocked = (self.add(task=f"Task {i}") for i in range(6))
        self.bot.label(idle, remove="ready")
        self.desk.act(now, "run_now", {})
        self.finish(review)
        self.finish(blocked, "blocked")
        idea = self.propose()
        self.ui(queue=[{"number": late}, {"number": first}])  # an old look: the order comes from the tasks
        got = [t["number"] for t in self.dash.tasks("open", "")["tasks"]]
        self.assertEqual(got, [blocked, now, first, late, review, idle, idea])
        self.assertEqual(set(T.ORDER), set(T.ACTIONS))


class RunNow(Local):
    """A press that the run going on no longer sees, because it is about to exit."""

    def setUp(self) -> None:
        super().setUp()
        self.n = self.add()
        started = mock.patch.object(self.dash, "start_service")
        self.start = started.start()
        self.addCleanup(started.stop)

    def press(self, busy: bool = True) -> None:
        with mock.patch.object(self.dash, "run_busy", return_value=busy):
            self.dash.act_on_task(self.n, "run_now", {}, NOW)
            self.start.reset_mock()
            if busy:
                self.dash.retry_helpers(NOW)
        self.start.assert_not_called()

    def ran(self, seconds: int) -> None:
        self.ui(run=None, last_run=(NOW + dt.timedelta(seconds=seconds)).isoformat())

    def test_it_starts_when_that_run_has_ended(self) -> None:
        self.ran(-60)
        self.press()
        self.dash.retry_helpers(NOW)
        self.start.assert_called_once_with(D.SERVICE)
        self.ran(5)  # one that has seen the press, also if it left the task waiting
        self.dash.retry_helpers(NOW)
        self.ran(-60)
        self.dash.retry_helpers(NOW)
        self.start.assert_called_once()

    def test_also_if_the_service_was_just_exiting(self) -> None:
        self.press(busy=False)
        self.dash.retry_helpers(NOW)
        self.start.assert_called_once_with(D.SERVICE)

    def test_not_if_that_run_did_the_task_or_it_left_the_queue(self) -> None:
        for change in (lambda: self.finish(self.n), lambda: self.desk.act(self.n, "unqueue", {})):
            self.press()
            change()
            self.dash.retry_helpers(NOW)
        self.start.assert_not_called()

    def test_it_gives_up(self) -> None:
        self.press()
        for _ in range(D.START_TRIES + 3):
            self.dash.retry_helpers(NOW)
        self.assertEqual(self.start.call_count, D.START_TRIES)

    def test_a_pause_does_not_hold_it(self) -> None:
        (self.home / "PAUSE").write_text("")
        self.press()
        self.dash.retry_helpers(NOW)
        self.start.assert_called_once_with(D.SERVICE)


class Chat(Local):
    """The page's side of the chat. test_chat.py has the runner's."""

    config = ""

    def setUp(self) -> None:
        super().setUp()
        with (self.home / "queue/config.toml").open("a") as f:
            f.write(f"[chat]\nenabled = true\n{self.config}")
        self.dash = D.Dashboard(self.home)
        started = mock.patch.object(self.dash, "start_service")
        self.start = started.start()
        self.addCleanup(started.stop)
        desk = self.dash.desk()
        assert desk
        self.desk = desk
        self.n = self.add()
        self.bot.label(self.n, remove="ready")

    def say(self, text: str = "Why?") -> dict:
        return self.dash.act_on_task(self.n, "comment", {"text": text}, NOW)

    def chat(self) -> dict:
        return self.dash.task(self.desk, self.n, NOW)["chat"]

    def reply(self, offer: str = "", log: str = "") -> None:
        waiting = self.bot.next_chat()
        run = self.bot.start_chat(self.n, waiting["upto"], log)
        self.bot.finish_chat(run, "done", body=f"{D.R.CHAT_MARKER}\nBecause.", offer=offer)

    def test_a_message_starts_the_service(self) -> None:
        self.assertEqual(self.say()["message"], "Sent.")
        self.start.assert_called_once_with(D.CHAT_SERVICE)
        self.assertEqual((self.chat()["state"], self.chat()["wait"]), ("waiting", ""))
        self.dash.retry_helpers(NOW)
        self.assertEqual(self.start.call_count, 2)
        self.reply()
        self.dash.retry_helpers(NOW)
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.chat()["state"], "idle")

    def test_paused(self) -> None:
        (self.home / "PAUSE").write_text("")
        self.say()
        self.dash.retry_helpers(NOW)
        self.start.assert_not_called()
        self.assertIn("paused", self.chat()["wait"])

    def test_the_log_of_a_reply(self) -> None:
        self.say()
        log = f"2026-12-25/c{self.n}-1"
        run = self.bot.start_chat(self.n, self.bot.next_chat()["upto"], log)
        self.assertEqual((self.chat()["state"], self.chat()["log"]), ("running", ""))  # nothing written yet
        (self.home / "logs" / log).mkdir(parents=True)
        (self.home / "logs" / log / "stream.jsonl").write_text("{}\n")
        self.assertEqual(self.chat()["log"], log)
        self.bot.finish_chat(run, "done", body="Because.")
        self.assertEqual(self.dash.task(self.desk, self.n, NOW)["timeline"][-1]["log"], log)

    def test_an_offer_goes_when_the_task_moves_on(self) -> None:
        self.say()
        self.reply("run_now")
        self.assertEqual(self.chat()["offer"], "run_now")
        self.say("Wait")
        self.assertEqual(self.chat()["offer"], "")
        self.reply("queue")
        self.assertEqual(self.chat()["offer"], "queue")
        self.desk.act(self.n, "queue", {})
        self.assertEqual(self.chat()["offer"], "")

    def ask_to_start(self, kind: str = "now") -> None:
        self.say("Go ahead")
        waiting = self.bot.next_chat()
        run = self.bot.start_chat(self.n, waiting["upto"], "")
        sha = D.R.issue_digest(self.bot.view(self.n, "title,body"))
        self.bot.finish_chat(run, "done", body="Ok", start=(kind, sha, waiting["upto"]))

    def test_undo(self) -> None:
        self.assertNotIn("undo_start", self.desk.view(self.n)["actions"])
        self.ask_to_start()
        self.assertEqual(self.chat()["start"], "Starting work.")
        self.dash.act_on_task(self.n, "undo_start", {}, NOW)
        self.assertEqual(self.chat()["start"], "")
        with self.assertRaises(T.Refused):
            self.desk.act(self.n, "undo_start", {})

    def test_a_button_replaces_the_start(self) -> None:
        self.ask_to_start()
        self.desk.act(self.n, "close", {})
        self.assertIsNone(self.bot.pending_start(self.n))

    def test_a_run_starts_when_undo_is_over(self) -> None:
        self.ask_to_start()
        self.start.reset_mock()
        with mock.patch.object(D.R, "START_AFTER_S", 10**9):  # the test's clock stands still in the past
            self.dash.retry_helpers(NOW)
        self.start.assert_not_called()
        with mock.patch.object(D.R, "START_AFTER_S", 0):
            with mock.patch.object(self.dash, "run_busy", return_value=True):
                self.dash.retry_helpers(NOW)
                self.assertEqual(self.chat()["start"], "Work starts after the current task.")
            self.start.assert_not_called()
            self.dash.retry_helpers(NOW)
            self.dash.retry_helpers(NOW)
        self.start.assert_called_once_with(D.SERVICE)

    def test_a_start_while_paused(self) -> None:
        self.ask_to_start("queue")
        (self.home / "PAUSE").write_text("")
        self.start.reset_mock()
        with mock.patch.object(D.R, "START_AFTER_S", 0):
            self.dash.retry_helpers(NOW)
        self.start.assert_not_called()
        self.assertIn("goes in the queue when the pause ends", self.chat()["start"])

    def test_a_closed_task_can_be_talked_about(self) -> None:
        self.desk.act(self.n, "close", {})
        self.assertIn("comment", self.desk.view(self.n)["actions"])
        self.say()
        self.assertEqual((self.chat()["state"], self.status(self.n)), ("waiting", "closed"))

    def test_off_is_a_plain_comment(self) -> None:
        self.desk.chat = False
        self.assertEqual(self.say()["message"], "Comment added.")
        self.start.assert_not_called()
        self.assertIsNone(self.bot.next_chat())


class ChatWithSeveralClis(Chat):
    """The same with two CLIs: the page then looks up the task's repo to know which one answers."""

    config = (
        '[cli]\norder = ["claude", "codex"]\n[cli.claude]\nversion = "1.2.3"\nmodel = "m"\n'
        '[cli.codex]\nversion = "2.0.0"\nmodel = "n"\n[new_repos]\nbot_namespace = true\ncli = "codex"\n'
    )

    def setUp(self) -> None:
        other = type("Codex", (type(D.clis.CLIS["claude"]),), {"name": "codex", "label": "Codex", "tested": False})()
        patch = mock.patch.dict(D.clis.CLIS, codex=other)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        (self.home / "secrets/claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n")

    def codex_is_out(self) -> None:
        until = (NOW + dt.timedelta(hours=1)).isoformat()
        (self.home / "state/cooldown-codex.json").write_text(json.dumps({"until": until, "reason": "usage limit"}))

    def test_the_repo_names_the_cli(self) -> None:
        self.codex_is_out()
        self.say()
        self.assertEqual(self.chat()["wait"], "")  # Claude answers
        (self.home / "queue/repos.toml").write_text('[repo."Owner/app"]\ncli = "codex"\n')
        self.assertTrue(self.dash.changed())
        self.dash.load_config()
        self.assertIn("Codex usage limit", self.chat()["wait"])

    def test_a_repo_of_the_bot(self) -> None:
        self.codex_is_out()
        self.n = self.bot.create("Idea", "repo: robot/tool\n\nDo the thing.", labels="code")[0]
        self.say()
        self.dash.retry_helpers(NOW)
        self.start.assert_not_called()
        self.assertIn("Codex usage limit", self.chat()["wait"])

    def test_repos_toml_cant_be_read(self) -> None:
        path = self.home / "queue/repos.toml"
        for break_it in (lambda: path.write_text("[repo"), lambda: path.write_bytes(b"\xff"), path.unlink):
            break_it()
            with self.assertLogs(D.log, "ERROR"):
                dash = D.Dashboard(self.home)
            self.assertEqual(dash.probe.repos, {})


if __name__ == "__main__":
    unittest.main()
