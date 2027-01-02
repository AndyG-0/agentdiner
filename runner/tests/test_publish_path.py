"""Pins what a run does with an agent's commits: the checks, and then the push, the hold or the refusal. Every case runs
Runner._execute or Runner._followup on real git repos and compares all it does to the outside, in order and with the full
texts, with publish-path.json. That decides what may be pushed, so read the difference before you accept a new file:
    UPDATE_PUBLISH_PATH=1 python3 -m unittest discover -s runner/tests -k PublishPath
"""

import contextlib
import datetime as dt
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("runner", Path(__file__).parents[1] / "bin" / "runner.py")
assert spec and spec.loader
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
EXPECTED = Path(__file__).parent / "publish-path.json"
WF = ".github/workflows/"
NOW = dt.datetime(2026, 12, 25, 4, tzinfo=dt.UTC)


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@x", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(clone, name, text="x\n"):
    (clone / name).parent.mkdir(parents=True, exist_ok=True)
    (clone / name).write_text(text)
    git(clone, "add", ".")
    git(clone, "commit", "-qm", name)


def rewrite(clone):
    git(clone, "commit", "-q", "--amend", "-m", "other")
    commit(clone, "a.py")


RESULT = {
    "summary": "Did it.",
    "comment": "My reply.",
    "pr_title": "Better app",
    "pr_body": "Changed a.py. Closes #12.",
    "test_plan": ["Open the page"],
    "proposed_issues": ["p"],
    "lessons": ["l"],
}
# name: (what the agent does in its clone, settings)
CASES = {
    "pushed": (lambda c: commit(c, "a.py"), {}),
    "pushed, no test_cmd": (lambda c: commit(c, "a.py"), {"tests": None}),
    "pushed, runs at startup": (lambda c: commit(c, ".vscode/tasks.json", "{}\n"), {}),
    "env file": (lambda c: commit(c, ".env", "A=1\n"), {}),
    "env file, taken back": (
        lambda c: (commit(c, ".env", "A=1\n"), git(c, "revert", "--no-edit", "HEAD"), commit(c, "a.py")),
        {},
    ),
    "env file and workflow": (lambda c: (commit(c, ".env", "A=1\n"), commit(c, WF + "new.yml", "on: push\n")), {}),
    "forced dependency": (lambda c: commit(c, "package.json", '{\n  "overrides": {\n    "x": "1.0.0"\n  }\n}\n'), {}),
    "workflow": (lambda c: commit(c, WF + "new.yml", "on: push\n"), {}),
    "workflow, taken back": (
        lambda c: (commit(c, WF + "new.yml", "on: push\n"), git(c, "revert", "--no-edit", "HEAD"), commit(c, "a.py")),
        {},
    ),
    "workflow, allowed": (lambda c: commit(c, WF + "new.yml", "on: push\n"), {"allow": True}),
    "workflow, allowed, tests fail": (
        lambda c: commit(c, WF + "new.yml", "on: push\n"),
        {"allow": True, "tests": False},
    ),
    "tests fail": (lambda c: commit(c, "a.py"), {"tests": False}),
    "no commits": (lambda c: None, {}),
    "needs input": (lambda c: commit(c, "a.py"), {"outcome": "needs_input"}),
    "failed": (lambda c: commit(c, "a.py"), {"outcome": "failed"}),
    "usage limit": (lambda c: commit(c, "a.py"), {"outcome": "usage_limit"}),
}
HELD = {"workflow, allowed", "workflow, allowed, tests fail"}
# kind: the cases it can't have, because a workflow change is held on a queue issue
KINDS = {"maintenance": HELD, "issue": set(), "follow-up": set(), "follow-up without an issue": HELD}


class PublishPathTests(unittest.TestCase):
    maxDiff = None

    def run_case(self, kind, work, allow=False, tests=True, outcome="done", bundle=False):
        """What the run returned, and everything it did."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root, did, names = Path(tmp.name).resolve(), [], {}
        src, mirror = root / "src", root / "m.git"
        src.mkdir()
        git(src, "init", "-q", "-b", "main")
        commit(src, "README.md", "one\n")
        commit(src, "package.json", "{}\n")
        names[git(src, "rev-parse", "HEAD")] = "MAIN"
        git(src, "switch", "-q", "-c", "agent/12-t")
        commit(src, "b.py", "one\n")
        head = git(src, "rev-parse", "HEAD")
        names[head] = "HEAD"
        git(src, "switch", "-q", "main")
        git(root, "clone", "-q", "--bare", "src", "m.git")

        def clean(x):
            text = json.dumps(x, default=str).replace(str(root), "ROOT")
            for sha, name in names.items():
                text = text.replace(sha, f"<{name}>").replace(sha[:12], f"<{name} short>")
            return json.loads(text)

        def note(name, answer=None):
            return lambda *a, **k: (did.append([name, *a, *([k] if k else [])]), answer)[1]

        def agent(task, prompt, clone, *a):
            work(clone)
            task.model = "some-model"
            names.setdefault(git(clone, "rev-parse", "HEAD"), "NEW")
            return outcome, "the detail" if outcome != "done" else "", dict(RESULT)

        r = runner.Runner.__new__(runner.Runner)
        r.owner, r.bot, r.readonly, r.queue_repo = "octo-owner", "octo-bot", False, "octo-owner/queue"
        r.app, r.work, r.mirrors = Path(__file__).parents[2], root / "work", root
        r.cfg, r.args = {"limits": {}}, type("A", (), {"dry_run": False})()
        r.repos = {"o/app": {"test_cmd": "pytest", **({"allow_workflows": True} if allow else {})}}
        r._open_pr_cache = {}
        r.now = lambda: NOW
        state = {"followups.json": {"o/app#7": {"ci_sha": "before"}}}
        self.state, self.did = state, did
        r.read_json = lambda name, default: json.loads(json.dumps(state.get(name, default)))
        r.write_json = lambda name, data: state.__setitem__(name, json.loads(json.dumps(data)))
        r.state_lock = lambda name, wait=True: contextlib.nullcontext(True)
        r.mirror, r.default_branch, r.bot_email = lambda repo: mirror, lambda repo: "main", lambda: "b@x"
        r.issue_comments = lambda n: ("", "")
        r.maintenance_context = lambda task: ""
        r.followup_context = lambda task: {}
        r.is_own = lambda repo: False
        r.in_bot_namespace = lambda repo: False
        r.workflows_allowed = lambda issue, repo: bool(issue) and allow
        r.start_over = lambda *a: False
        r.close_already_done = lambda *a: False
        r.saved_work = r.unpushed_commit = lambda *a: None
        r.run_agent = agent

        def run_tests(task, m, ref, logdir):
            did.append(["run_tests", r.rev(m, ref)])
            if tests == "gone":
                raise runner.RunnerGone("gone")
            return tests, "1 failed" if tests is False else ""

        r.run_tests = run_tests
        r.push = lambda repo, m, ref, branch, default: did.append(["push", repo, r.rev(m, ref), branch, default])
        r.request_preview = lambda repo, url, m, ref: did.append(["request_preview", repo, url, r.rev(m, ref)])
        r.record_gate = lambda repo, url, sha, ok, task: did.append(["record_gate", repo, url, sha, ok, task.id])
        r.file_proposed = lambda task, raw: did.append(["file_proposed", raw])
        r.propose_lessons = lambda task, raw: did.append(["propose_lessons", raw])
        r.limit_reached = lambda task, detail: did.append(["limit_reached", detail])
        r.set_state = lambda issue, to: did.append(["set_state", issue["number"], to])
        r.answer_review = lambda task, result: (did.append(["answer_review"]), "\n\nANSWERS")[1]
        r.stop_review_fixes = lambda task: did.append(["stop_review_fixes"])
        r.comment, r.pr_comment = note("comment"), note("pr_comment")
        r.post_long_comment = lambda issue, body: (did.append(["post_long_comment", issue["number"], body]), "link")[1]
        r.gh_write = note("gh_write", "https://github.com/o/app/pull/9\n")
        r.request_review, r.label_pr, r.drop_held = note("request_review"), note("label_pr"), note("drop_held")
        tasks = mock.Mock()
        tasks.ref = lambda n: f"octo-owner/queue#{n}"
        tasks.source = lambda n: f"octo-owner/queue#{n}"
        tasks.label = note("label")
        issue = {"number": 12, "title": "Better app", "body": "Make it better", "labels": [{"name": "in-progress"}]}
        if kind == "maintenance":
            task = runner.Task("maintenance", "m-1", "o/app", item=runner.MaintItem("lint-fix", 7, "pr", "Fix."))
        elif kind == "issue":
            task = runner.Task("code", "i12-1", "o/app", issue=issue)
            task.bundle = [{"number": 13, "title": "More", "body": "", "labels": [], "comments": []}] if bundle else []
        else:
            own = issue if kind == "follow-up" else None
            task = runner.Task(
                "followup",
                "f-1",
                "o/app",
                issue=own,
                origin=own,
                reasons=["feedback", "ci"],
                pr={
                    "number": 7,
                    "url": "https://github.com/o/app/pull/7",
                    "headRefOid": head,
                    "headRefName": "agent/12-t",
                    "baseRefName": "main",
                    "title": "Better app",
                    "labels": [],
                },
                feedback=[
                    {
                        "kind": "comment on the queue issue",
                        "at": NOW - dt.timedelta(hours=1),
                        "body": "please",
                        "author": "octo-owner",
                        "id": "c1",
                    }
                ],
            )
        with (
            mock.patch.object(runner.Runner, "tasks", tasks),
            mock.patch.object(runner, "utcnow", lambda: NOW),
            self.assertLogs(runner.log, "INFO"),
        ):
            runner.log.info("start")
            returned = r._execute(task, root / "logs")
        names.setdefault(r.rev(mirror, f"refs/runner/{task.id}"), "NEW")
        names.pop("", None)
        changed = {k: v for k, v in state.items() if k != "followups.json" or v["o/app#7"] != {"ci_sha": "before"}}
        pinned = git(mirror, "for-each-ref", "--format=%(refname) %(objectname)", "refs/pending").splitlines()
        return clean({"returned": returned, "cause": task.cause, "did": did, "state": changed, "pinned": pinned})

    def test_what_a_run_does_with_the_commits(self):
        got = {}
        for kind, left_out in KINDS.items():
            for name, (work, settings) in CASES.items():
                if name not in left_out:
                    got[f"{kind}: {name}"] = self.run_case(kind, work, **settings)
        got["follow-up: rewritten history"] = self.run_case("follow-up", rewrite)
        got["issue: workflow in a shared run"] = self.run_case("issue", CASES["workflow"][0], bundle=True)
        if os.environ.get("UPDATE_PUBLISH_PATH"):
            EXPECTED.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n")
        want = json.loads(EXPECTED.read_text())
        self.assertEqual(got.keys(), want.keys())
        for name, one in want.items():
            with self.subTest(name):
                self.assertEqual(got[name], one)

    def test_a_runner_that_goes_away_during_the_tests(self):
        """Nothing is pushed or refused, and the PR gets its follow-up again."""
        for kind in KINDS:
            with self.subTest(kind), self.assertRaises(runner.RunnerGone):
                self.run_case(kind, lambda c: commit(c, "a.py"), tests="gone")
            self.assertEqual(self.state["followups.json"], {"o/app#7": {"ci_sha": "before"}})
            self.assertEqual(self.did[-1][0], "run_tests")
            self.assertNotIn("push", [d[0] for d in self.did])

    def test_nothing_refused_is_pushed(self):
        """The same, read from the file: a refusal never pushes, and a push comes after the tests."""
        for name, one in json.loads(EXPECTED.read_text()).items():
            with self.subTest(name):
                calls = [d[0] for d in one["did"]]
                # Forcing a dependency is refused in maintenance only: an issue may ask for it.
                self.assertEqual(
                    "push" in calls,
                    ": pushed" in name or ": forced" in name and not name.startswith("maintenance"),
                    calls,
                )
                if "push" in calls:
                    self.assertLess(calls.index("run_tests"), calls.index("push"))
                    self.assertLess(calls.index("push"), calls.index("record_gate"))
                    self.assertEqual(
                        {
                            d[1] if d[0] == "run_tests" else d[2] if d[0] == "push" else d[3]
                            for d in one["did"]
                            if d[0] in ("run_tests", "push", "record_gate", "request_preview")
                        },
                        {"<NEW>"},
                    )


class EnvHistoryTests(unittest.TestCase):
    """Runner.env_history: a push publishes each commit, so each one counts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        commit(self.repo, "README.md")
        git(self.repo, "switch", "-q", "-c", "work")

    def problems(self, *revs):
        return runner.Runner.__new__(runner.Runner).env_history(self.repo, *(revs or ("work", "^main")))

    def test_a_token_in_a_template_taken_back(self):
        commit(self.repo, ".env.example", "KEY=\n")
        self.assertEqual(self.problems(), [])
        commit(self.repo, ".env.example", "KEY=ghp_" + "a1B2" * 9 + "\n")
        commit(self.repo, ".env.example", "KEY=\n")
        self.assertIn("looks like a real token", "".join(self.problems()))

    def test_a_first_commit(self):
        git(self.repo, "switch", "-q", "--orphan", "other")
        commit(self.repo, ".env.example", "KEY=ghp_" + "a1B2" * 9 + "\n")
        self.assertEqual(len(self.problems("other", "^main")), 1)

    def test_a_merge(self):
        commit(self.repo, "a.py")
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, ".env")  # already public, so it's no reason to refuse the work
        git(self.repo, "switch", "-q", "work")
        git(self.repo, "merge", "-q", "--no-commit", "main")
        git(self.repo, "commit", "-qm", "merge")
        self.assertEqual(self.problems(), [])
        commit(self.repo, "b.py")
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, "c.py")
        git(self.repo, "switch", "-q", "work")
        git(self.repo, "merge", "-q", "--no-commit", "main")
        commit(self.repo, ".env.local")  # added by the merge itself
        git(self.repo, "rm", "-q", ".env.local")
        git(self.repo, "commit", "-qm", "gone")
        self.assertEqual(["`.env.local`" in p for p in self.problems()], [True])


if __name__ == "__main__":
    unittest.main()
