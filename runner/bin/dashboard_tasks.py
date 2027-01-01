"""The dashboard's task pages: what a task's labels mean to the owner, and what the owner may do with it. Used only when
tasks live on this server ([tasks] store = "local"). Standard library only.

A button writes the labels the owner would have added on GitHub, so the runner has one set of rules. The page never
names an actor: the store is opened as the owner, and the password is what proves it.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import egress
import runner as R

TITLE_MAX = 200
RULE_MAX = 200  # of an egress rule; also in openapi.json
CLOSED_SHOWN = 100  # finished tasks listed at once
TASK_FIELDS = "number,title,body,author,labels,state,createdAt,updatedAt,url"
PREVIEW_LINK = re.compile(rf"(://){R.HOST_HIDDEN}(?![\w.-])")
RATED = re.compile(r"\brated (low|medium|high) risk", re.I)
CURSOR = re.compile(r"([0-9]{1,18})\.([0-9]{1,18})\.([0-9]{1,12})")  # last comment, last event, last edit
TASK_URL = re.compile(r"#/task/(\d+)$")

# The same sections as examples/instance/.github/ISSUE_TEMPLATE/*.yml (a test compares them): the runner reads both the same way.
REPO_HELP = "owner/name, from repos.toml."
FORMS: dict[str, dict[str, Any]] = {
    "code": {
        "label": "Code task",
        "help": "A change on a branch, opened as a PR.",
        "fields": [
            {
                "id": "repo",
                "label": "Repository",
                "required": True,
                "kind": "repo",
                "help": REPO_HELP,
                "example": "owner/name",
            },
            {
                "id": "task",
                "label": "Task",
                "required": True,
                "kind": "text",
                "help": "What should change, where, and why.",
                "example": 'The login page shows an empty error when the password is wrong. Show "Wrong password" '
                "under the field, and keep the username that was typed.",
            },
            {
                "id": "acceptance",
                "label": "Acceptance criteria",
                "required": False,
                "kind": "text",
                "help": "How you'll judge the PR.",
                "example": "- A wrong password shows the message\n- The username is still there\n- A test covers both",
            },
            {
                "id": "constraints",
                "label": "Constraints / out of scope",
                "required": False,
                "kind": "text",
                "help": "Files not to touch, libraries to avoid, size limits.",
                "example": "Don't change the API. No new dependencies.",
            },
        ],
    },
    "plan": {
        "label": "Plan",
        "help": "The agent reads the repo and posts a plan. Approve it, and it becomes a code task.",
        "fields": [
            {
                "id": "repo",
                "label": "Repository",
                "required": True,
                "kind": "repo",
                "help": REPO_HELP,
                "example": "owner/name",
            },
            {
                "id": "goal",
                "label": "What you want",
                "required": True,
                "kind": "text",
                "help": "The result you are after, and why.",
                "example": "Let people sign in with a passkey, next to the password. Existing accounts keep working.",
            },
            {
                "id": "constraints",
                "label": "Constraints / out of scope",
                "required": False,
                "kind": "text",
                "help": "What the plan must keep to or leave alone.",
                "example": "No new service. The mobile app comes later.",
            },
        ],
    },
    "research": {
        "label": "Research",
        "help": "A question. The answer is posted on the task.",
        "fields": [
            {
                "id": "repo",
                "label": "Repository",
                "required": False,
                "kind": "repo",
                "help": "Only if it is about one repo.",
                "example": "owner/name",
            },
            {
                "id": "question",
                "label": "Question",
                "required": True,
                "kind": "text",
                "help": "",
                "example": "Which library should we use for PDF export, and what would it cost us in image size?",
            },
            {
                "id": "context",
                "label": "Context / what a good answer looks like",
                "required": False,
                "kind": "text",
                "help": "",
                "example": "Compare two or three. It has to run offline on ARM. End with one recommendation.",
            },
        ],
    },
    "new-repo": {
        "label": "New project",
        "help": "Scaffold a project in a new repo.",
        "fields": [
            {
                "id": "repo",
                "label": "Repository",
                "required": True,
                "kind": "repo",
                "help": "Under the bot's account, the bot creates it. Under yours, create it first and add it to "
                "repos.toml.",
                "example": "owner/new-project",
            },
            {
                "id": "description",
                "label": "Project description",
                "required": True,
                "kind": "text",
                "help": 'What it does, the stack, the first features, and what "done" looks like.',
                "example": "A small web app that tracks which plants need water. Python and SQLite, in a container. "
                "First: add a plant, mark it as watered, list what is due. Done when it runs with one "
                "command and has tests.",
            },
        ],
    },
    "release": {
        "label": "Release",
        "help": "Promote a repo to a channel. No Claude run.",
        "fields": [
            {
                "id": "repo",
                "label": "Repository",
                "required": True,
                "kind": "repo",
                "help": REPO_HELP,
                "example": "owner/name",
            },
            {
                "id": "channel",
                "label": "Channel",
                "required": True,
                "kind": "choice",
                "options": ["test", "stable"],
                "help": "test takes what edge has. stable takes what test has.",
            },
            {
                "id": "version",
                "label": "Version",
                "required": False,
                "kind": "line",
                "help": "Like 1.4.0. Empty: the next version, from the merged PRs' labels.",
                "example": "1.4.0",
            },
        ],
    },
}
# How a code task counts in the queue (runner.ISSUE_GROUPS), and the label that says so. An uplift isn't chosen by hand.
EFFORTS = {"feature": "", **{kind: name for kind, (name, _, _) in R.TYPE_LABELS.items()}}

MODELS = {"": "", **{model: label for label, model in R.MODEL_LABELS.items()}}  # the owner's choice, and its label
# What the owner can do in each state. The page shows these and the server allows only these.
ACTIONS: dict[str, tuple[str, ...]] = {
    "proposal": ("queue", "run_now", "comment", "edit", "close"),
    "queued": ("run_now", "unqueue", "comment", "edit", "close"),
    "working": ("comment",),
    "approve": ("approve_push", "queue", "comment", "close"),
    "blocked": ("queue", "run_now", "comment", "edit", "close"),
    "review": ("queue", "run_now", "comment", "edit", "close"),
    "yours": ("comment", "edit", "close"),
    "idle": ("queue", "run_now", "comment", "edit", "close"),
    "closed": ("reopen",),
}
# The order of the task list. The app puts a heading above each group.
ORDER = ("approve", "blocked", "yours", "working", "queued", "review", "idle", "proposal", "closed")
EVENT_TEXT = {
    "ready": "queued it",
    "run-now": "asked to run it now",
    "in-progress": "started working on it",
    "review": "finished: ready for review",
    "blocked": "stopped: needs an answer",
    "done": "marked it done",
    "proposed": "proposed it",
    "needs-user": "marked it as something only you can do",
    "workflow-review": "held a workflow change for approval",
    "approve-workflows": "approved the held commit",
    "approve-plan": "approved the plan",
    "allow-workflows": "allowed workflow changes",
    "model:opus": "chose the model Opus",
    "model:sonnet": "chose the model Sonnet",
}
RUNNER_EVENT = "chose the runner"
OTHER_EVENTS = {"closed": "closed it", "reopened": "reopened it", "edited": "edited it", "moved": "moved it to GitHub"}


class Refused(Exception):
    """The request can't be done; the message is for the owner. `code` is the HTTP status."""

    def __init__(self, message: str, code: int = 409):
        super().__init__(message)
        self.code = code


def label_names(task: dict) -> set[str]:
    return {lb["name"] for lb in task.get("labels") or []}


def runner_labels(labels: set[str]) -> set[str]:
    return {name for name in labels if name.startswith(R.RUNNER_LABEL)}


def clean(value: Any) -> str:
    return value.replace("\r\n", "\n").strip() if isinstance(value, str) else ""


class Desk:
    """The owner's view of the local task store."""

    def __init__(
        self,
        store: Any,
        queue: Path,
        state: Path,
        chat: bool = False,
        preview_host: str = "",
        runners: Callable[[], list[str]] = list,
    ):
        self.store, self.queue, self.state = store, queue, state
        self.plans = R.Plans(state)
        self.preview_host = preview_host  # the server's address, for the bot's links on PR pages
        self.runners = runners  # asks for the names of all runners, as they come and go
        self.chat = chat  # [chat] enabled: `runner.py --chat` answers messages

    # ---- reading -----------------------------------------------------------------------------------
    def held(self) -> dict[str, dict]:
        """Workflow commits waiting for approval, by task number (the runner writes them)."""
        try:
            got = json.loads((self.state / R.PENDING_FILE).read_text())
        except (OSError, ValueError):
            return {}
        return got if isinstance(got, dict) else {}

    def status(self, task: dict, held: dict) -> str:
        """One word for the labels, by the runner's rules (is_queued, waiting_proposal, _workflow_push)."""
        labels, n = label_names(task), task["number"]
        if task["state"] == "CLOSED":
            return "closed"
        if "in-progress" in labels:
            return "working"
        if str(n) in held and R.APPROVE_WORKFLOWS in labels:
            return "queued"
        if labels & {"review", "blocked"}:
            if "ready" in labels and R.continued_at(self.store.events(n), self.store.owner, self.store.chat_started(n)):
                return "queued"
            return "approve" if str(n) in held else "blocked" if "blocked" in labels else "review"
        if "done" in labels:
            return "idle"
        if labels & {"ready", R.RUN_NOW}:
            return "queued"
        if R.NEEDS_USER in labels:
            return "yours"
        return "proposal" if R.waiting_proposal(task, self.store.bot) else "idle"

    def row(self, task: dict, held: dict, unread: set[int]) -> dict:
        labels, body = label_names(task), task["body"] or ""
        status = self.status(task, held)
        rated = RATED.search(body[:2000]) if status == "proposal" else None
        return {
            "number": task["number"],
            "title": task["title"],
            "url": task["url"],
            "repo": R.parse_issue_repo(body) or "",
            "type": next((t for t in FORMS if t in labels), "code"),
            "effort": R.work_effort(task, self.store.bot),
            "status": status,
            "run_now": R.RUN_NOW in labels,
            "model": next((m for m, label in MODELS.items() if label in labels), ""),
            "runner": min(runner_labels(labels), default="").removeprefix(R.RUNNER_LABEL),
            "unread": task["number"] in unread,
            "risk": rated.group(1).lower() if rated else "",
            "created": task["createdAt"],
            "updated": task["updatedAt"],
        }

    def rows(self, state: str = "open", query: str = "") -> list[dict]:
        held, unread, words = self.held(), self.store.unread(), query.lower().split()
        found = self.store.find(TASK_FIELDS, state=state)
        if words:
            found = [t for t in found if all(w in f"{t['number']} {t['title']} {t['body']}".lower() for w in words)]
        return [self.row(t, held, unread) for t in found]

    def listing(self, state: str, query: str) -> dict:
        """In the order of ORDER; the queue as the runner takes it, everything else newest change first."""
        rows = self.rows(state if state in ("open", "closed", "all") else "open", query)
        rows.sort(key=lambda r: r["updated"], reverse=True)
        queued = sorted((r for r in rows if r["status"] == "queued"), key=self.queue_key())
        by_status = {s: [r for r in rows if r["status"] == s] for s in ORDER} | {"queued": queued}
        closed = by_status["closed"]
        by_status["closed"] = closed[:CLOSED_SHOWN]
        return {"tasks": [r for s in ORDER for r in by_status[s]], "more": len(closed[CLOSED_SHOWN:])}

    def queue_key(self) -> Callable[[dict], tuple]:
        """Sort key for queued rows: approved workflow commits, then the runner's order (R.queue_order). Worked out from
        the tasks as they are now, because the runner's last look at the queue can be days old."""
        repos, held = self.repo_table(), self.held()
        order = {}
        for t in self.store.find(TASK_FIELDS, state="open"):
            push = str(t["number"]) in held and R.APPROVE_WORKFLOWS in label_names(t)
            priority = R.repo_priority(repos.get(R.parse_issue_repo(t["body"] or "") or ""))
            order[t["number"]] = (not push, *R.queue_order(t, self.store.bot, priority))
        return lambda r: order[r["number"]]

    def home(self, seen_queue: list[dict]) -> dict:
        """What the start page needs, fresh from the database. `seen_queue` is the runner's last look at the queue: it
        says why a task waits."""
        rows = self.rows()
        why = {q.get("number"): q.get("held") or "" for q in seen_queue}
        queued = [{**r, "held": why.get(r["number"], "")} for r in rows if r["status"] == "queued"]
        queued.sort(key=self.queue_key())
        needs = [r for r in rows if r["status"] in ("approve", "blocked", "yours")]
        needs.sort(key=lambda r: (("approve", "blocked", "yours").index(r["status"]), r["updated"]))
        return {
            "queue": queued,
            "needs": needs,
            "unread": [r for r in rows if r["unread"] and r not in needs] + self.unread_closed(),
            "proposals": sum(r["status"] == "proposal" for r in rows),
        }

    def unread_closed(self) -> list[dict]:
        held, unread = self.held(), self.store.unread()
        found = (self.store.view(n, TASK_FIELDS) for n in sorted(unread))
        return [self.row(t, held, unread) for t in found if t["state"] == "CLOSED"]

    def view(self, number: int) -> dict:
        try:
            task = self.store.view(number, f"{TASK_FIELDS},comments,version,githubUrl")
        except KeyError:
            raise Refused("There is no such task.", 404) from None
        events, held = self.store.events(number), self.held()
        row, labels = self.row(task, held, self.store.unread()), label_names(task)
        rec = held.get(str(number)) if row["status"] in ("approve", "queued") else None
        actions = self.actions(row, labels)
        plan = self.plans.get(number) if "approve_plan" in actions else None
        return {
            **row,
            "body": task["body"],
            "author": self.who(task["author"]["login"]),
            "version": task["version"],
            "github_url": task["githubUrl"],
            "prs": [
                f"https://github.com/{row['repo']}/pull/{n}"
                for n in R.issue_pr_numbers(task, row["repo"], self.store.bot)
                if row["repo"]
            ],
            "held": {k: rec.get(k) for k in ("sha", "repo", "branch", "files", "tests_ok")} if rec else None,
            "plan": {"sha": plan["sha"], "text": plan["text"]} if plan else None,
            "actions": actions + (["undo_start"] if self.pending_start(number) else []),
            "timeline": self.timeline(number, task["comments"], events),
            "chat": self.chat_state(number, row, labels),
            "addresses": self.addresses(row),
            "seen": {
                "comment": max((c["id"] for c in task["comments"]), default=0),
                "event": max((e["id"] for e in events), default=0),
            },
        }

    def who(self, login: str) -> str:
        known = {self.store.owner.lower(): "You", self.store.bot.lower(): "Bot"}
        return known.get(login.lower(), login)

    def chat_state(self, number: int, row: dict, labels: set[str]) -> dict:
        """What the page shows under the last message."""
        runs, waiting = self.store.chat_runs(number), bool(self.store.chat_messages(number, waiting=True))
        busy = runs[0] if runs and runs[0]["status"] == "running" else None
        start = self.pending_start(number)
        offer = "" if busy or waiting or start else self.store.offered(number)
        return {
            "enabled": self.chat,
            "state": "running" if busy else "waiting" if waiting and self.chat else "idle",
            "log": busy["log"] if busy else "",
            "wait": "",  # the dashboard fills it in
            "offer": offer if offer in self.actions(row, labels) else "",
            "start": start["kind"] if start else "",  # the dashboard makes it a sentence
        }

    def pending_start(self, number: int) -> dict | None:
        """Work that a message asked for and that hasn't started: it can be undone."""
        return self.store.pending_start(number) if self.chat else None

    def timeline(self, number: int, comments: list[dict], events: list[dict]) -> list[dict]:
        logs = {r["reply"]: r["log"] for r in self.store.chat_runs(number) if r["reply"]}
        out = [
            {
                "id": f"c{c['id']}",
                "at": c["createdAt"],
                "who": self.who(c["author"]["login"]),
                "kind": "status" if R.ISSUE_STATUS_MARKER in R.own_names(c["body"]) else "comment",
                "text": c["body"],
                "log": logs.get(c["id"], ""),
            }
            for c in comments
        ]
        for e in events:
            label = e["label"]["name"] if e["event"] == "labeled" else ""
            text = EVENT_TEXT.get(label) if label else OTHER_EVENTS.get(e["event"])
            if label.startswith(R.RUNNER_LABEL):
                text = f"{RUNNER_EVENT} {label.removeprefix(R.RUNNER_LABEL)}"
            if text:
                who = self.who(e["actor"]["login"])
                item = {"id": f"e{e['id']}", "at": e["created_at"], "who": who, "kind": "event", "text": text}
                out.append({**item, "log": ""})
        return sorted(out, key=lambda i: i["at"])  # a tie keeps comments first: the bot explains, then sets the label

    def messages(self, number: int, after: str, now: dt.datetime) -> dict:
        """The conversation, or what is new or edited in it since the cursor `after`. A message may come twice (same
        `id`): the later one counts."""
        try:
            comments = self.store.view(number, "comments")["comments"]
        except KeyError:
            raise Refused("There is no such task.", 404) from None
        events = self.store.events(number)
        since = CURSOR.fullmatch(after)
        if after and not since:
            raise Refused("Bad cursor.", 400)

        def edited(comment: dict) -> int:
            at = R.parse_time(comment["updatedAt"])
            return int(at.timestamp()) if at else 0

        cursor = (
            max((c["id"] for c in comments), default=0),
            max((e["id"] for e in events), default=0),
            # Times are whole seconds: one that just passed may still get another edit, so it is asked for again.
            max(0, min(max(map(edited, comments), default=0), int(now.timestamp()) - 2)),
        )
        if since:
            comment, event, time = map(int, since.groups())
            comments = [c for c in comments if c["id"] > comment or edited(c) > time]
            events = [e for e in events if e["id"] > event]
        return {"messages": self.timeline(number, comments, events), "cursor": ".".join(map(str, cursor))}

    def actions(self, row: dict, labels: set[str]) -> list[str]:
        out = list(ACTIONS[row["status"]])  # run_now also on a run-now task: a press during a pause overrides the pause
        if row["status"] == "closed" and self.chat:
            out.append("comment")
        if row["status"] != "closed" and row["type"] in ("code", "new-repo"):
            out.append("block_workflows" if R.ALLOW_WORKFLOWS in labels else "allow_workflows")
        if row["status"] == "review" and row["type"] == "plan" and self.plans.get(row["number"]):
            out.append("approve_plan")
        if row["status"] != "closed" and row["type"] != "release":  # a release doesn't run Claude
            out.append("set_model")
            if row["runner"] or len(self.runners()) > 1:
                out.append("set_runner")
        return out

    # ---- project PRs -------------------------------------------------------------------------------
    def prs(self) -> list[dict]:
        """The open PRs as the runner last saw them (state/prs.json), brought up to date with what was done since."""
        try:
            got = json.loads((self.state / R.PRS_FILE).read_text())
            found, seen_at = list(got["prs"]), R.parse_time(got["at"])
        except (OSError, ValueError, KeyError, TypeError):
            return []
        done: dict[tuple[str, int], list[dict]] = {}
        for a in reversed(self.store.pr_actions()):  # oldest first
            done.setdefault((a["repo"], a["number"]), []).append(a)
        out, opened = [], self.store.prs_seen()
        for p in found:
            repo, _, number = str(p["key"]).partition("#")
            p = {"effort": "", "merge_note": "", **p, "repo": repo, "number": int(number), "merged": False, "busy": ""}
            for a in done.get((repo, int(number)), []):
                if a["status"] in ("pending", "running") and a["kind"] != "comment":
                    p["busy"] = a["kind"]
                at = R.parse_time(a["finished_at"])
                if a["status"] == "failed" and a["message"] == R.ALREADY_MERGED:
                    p["merged"] = True  # on GitHub, since the runner's last look
                if a["status"] == "done" and at and seen_at and at >= seen_at.replace(microsecond=0):
                    p["merged"] = p["merged"] or a["kind"] == "merge"
                    if a["kind"] in ("hold", "unhold"):
                        p["hold"] = a["kind"] == "hold"
                        p["merge_note"] = ""  # from before that: the runner's next look says it anew
            if p["hold"]:
                p["merge_at"] = ""
            sha = opened.get((repo, int(number)))
            p["seen"] = "new" if sha is None else "seen" if sha == (p.get("head") or "") else "updated"
            out.append(p)
        return out

    def merged(self) -> set[str]:
        """PRs known to be merged that the runner's last look still has as open."""
        return {p["key"] for p in self.prs() if p["merged"]}

    def pr_listing(self) -> list[dict]:
        fields = (
            "effort",
            "key",
            "repo",
            "number",
            "url",
            "title",
            "group",
            "risk",
            "summary",
            "draft",
            "hold",
            "merge_at",
            "busy",
            "seen",
        )
        return [{k: p.get(k) for k in fields} for p in self.prs() if not p["merged"]]

    def pr(self, repo: str, number: int) -> dict:
        found = next((p for p in self.prs() if (p["repo"], p["number"]) == (repo, number)), None)
        if not found:
            raise Refused("This PR isn't open any more, or the runner hasn't seen it yet.", 404)
        requests = self.store.pr_actions(repo=repo, number=number, limit=50)
        by_comment = {a["comment"]: a for a in requests if a["kind"] == "comment"}
        ours = [
            {
                "at": c["createdAt"],
                "who": self.who(c["author"]["login"]),
                "text": c["body"],
                "status": by_comment.get(c["id"], {}).get("status", "done"),
                "message": by_comment.get(c["id"], {}).get("message", ""),
            }
            for c in self.store.pr_comments(repo).get(number, [])
        ]
        theirs = [
            {**c, "who": self.who(c["who"]), "text": self.real_links(c["who"], c["text"])}
            for c in found.get("comments") or []
        ]
        last = next((a for a in requests if a["kind"] != "comment"), None)
        return {
            **found,
            "comments": sorted(ours + theirs, key=lambda c: c["at"] or ""),
            "request": {k: last[k] for k in ("kind", "status", "message", "sha", "created_at")} if last else None,
            "actions": self.pr_buttons(found),
        }

    def real_links(self, login: str, text: str) -> str:
        """The bot's comment with the server's address back in its links: on a public repo, runner.redact_host() took it
        out. This page is only for the owner."""
        if not self.preview_host or login.lower() != self.store.bot.lower():
            return text
        return PREVIEW_LINK.sub(lambda m: m.group(1) + self.preview_host, text)

    @staticmethod
    def pr_buttons(p: dict) -> list[str]:
        if p["merged"]:
            return []
        out = ["comment"]
        if not p["busy"]:
            out.append("unhold" if p["hold"] else "hold")
            if not (p.get("draft") or p.get("conflict") or p.get("own_files")):
                out.append("merge")
        return out

    def pr_act(self, data: dict) -> str:
        """One of the PR page's buttons. It only asks: `runner.py --pr-actions` checks everything again and does it.
        `seen` is not a button: the page says that the owner has opened it."""
        repo, number, action = data.get("repo"), data.get("number"), data.get("action")
        if not isinstance(repo, str) or type(number) is not int or not isinstance(action, str):
            raise Refused("Bad request.", 400)
        pr, body, force = self.pr(repo, number), "", data.get("force") is True
        if action == "seen":  # the commit that was shown: a newer one, pushed meanwhile, is still unseen
            sha = data.get("sha")
            if not isinstance(sha, str) or len(sha) > 64:
                raise Refused("Bad request.", 400)
            self.store.mark_pr_seen(repo, number, sha)
            return ""
        if action not in pr["actions"]:
            raise Refused("The PR has changed meanwhile, so that isn't possible any more.")
        if action == "comment":
            body = self.text(clean(data.get("text")))
            if not body:
                raise Refused("Write something first.", 400)
        if action == "merge":
            if not pr["head"] or data.get("sha") != pr["head"]:
                raise Refused("The PR has a newer commit than the one you saw. Look at it first.")
            if pr["group"] != "ready" and not force:
                raise Refused("Not everything is green. Confirm that you want to merge it anyway.")
        try:
            self.store.request_pr_action(
                repo, number, action, sha=pr["head"] if action == "merge" else "", force=force, body=body
            )
        except R.load_tasks().Conflict:
            raise Refused("Another request for this PR isn't finished yet.") from None
        return {"comment": "Comment added.", "merge": "Merging."}.get(action, "Asked GitHub.")

    # ---- addresses that the task's runs were refused -------------------------------------------------
    def addresses(self, row: dict) -> list[dict]:
        """`choices`: what the owner can say about each. None once the task is closed."""
        if row["status"] == "closed":
            return []
        always = ["repo", "all"] if row["repo"] in self.repos() else ["all"]
        out = []
        for a in self.store.egress_asks(row["number"]):
            private = bool(a["private"])
            can = not private and not egress.rule_problem(a["address"])
            choices = ["undo"] if a["status"] != "open" else ["task", *always, "ignore"] if can else ["ignore"]
            urls = (
                [
                    {**u, "cut": bool(u["cut"]), "rule": "" if private or u["cut"] else self.page_rule(a["address"], u)}
                    for u in a["urls"]
                ]
                if a["status"] == "open"
                else []
            )
            if any(u["rule"] for u in urls):
                choices.insert(0, "page")
            shown = {k: a[k] for k in ("id", "address", "status", "asked_at")}
            out.append({**shown, "private": private, "urls": urls, "choices": choices})
        return out

    @staticmethod
    def page_rule(address: str, url: dict) -> str:
        """The rule for only this page. Empty if it is what the address allows anyway."""
        rule = egress.page_rule(url["method"], url["url"])
        return "" if rule.removeprefix("read:") == address.removeprefix("read:") else rule

    def decide(self, number: int, data: dict) -> tuple[str, bool, bool]:
        """What the owner says about a refused address. The runner passes it on to a run that is going on. Returns (what to
        tell the owner, whether the runner has a pull request to open, whether a run should start now)."""
        ask_id, choice = data.get("id"), data.get("choice")
        if type(ask_id) is not int or not isinstance(choice, str):
            raise Refused("Bad request.", 400)
        task = self.view(number)
        ask = next((a for a in task["addresses"] if a["id"] == ask_id), None)
        if not ask or choice not in ask["choices"]:
            raise Refused("That has changed meanwhile, so it isn't possible any more.")
        if choice in ("ignore", "undo"):
            self.store.decide_address(number, ask_id, "ignored" if choice == "ignore" else "open")
            return "Ignored for this task." if choice == "ignore" else "Undone for this task.", False, False
        if choice == "page":
            rule = data.get("rule")
            if not rule or rule not in [u["rule"] for u in ask["urls"]]:  # the one that the owner saw
                raise Refused("That has changed meanwhile, so it isn't possible any more.")
            self.store.allow_page(number, ask_id, rule)
        else:
            self.store.decide_address(number, ask_id, "allowed")
        message = "Allowed for this task."
        if choice in ("repo", "all"):
            try:
                self.store.request_rule(task["repo"] if choice == "repo" else "", ask["address"])
            except R.load_tasks().Conflict:
                pass  # the one that isn't finished does it
            message += " For always, merge the pull request that opens on the settings repo."
        if task["status"] == "blocked":
            self.act(number, "queue", {})
            message += " The task is queued again."
        elif task["status"] == "working":
            message += " The agent can use it in a few seconds."
        # Its `run-now` is from before, so unlike a new press of Run now this doesn't get past a pause.
        return message, choice in ("repo", "all"), task["status"] == "blocked" and task["run_now"]

    # ---- egress rules ------------------------------------------------------------------------------
    def rules(self) -> dict:
        """What the owner asked for with "Add to config", newest first, and the repos that a rule can be for."""
        keys = ("repo", "rule", "status", "message", "url", "created_at")
        return {
            "repos": self.repos(),
            "requests": [{k: r[k] for k in keys} for r in self.store.rule_requests(limit=100)],
        }

    def add_rule(self, data: dict) -> str:
        """It only asks: `runner.py --pr-actions` checks it again and opens the PR."""
        repo, rule = data.get("repo"), data.get("rule")
        if not isinstance(repo, str) or not isinstance(rule, str):
            raise Refused("Bad request.", 400)
        rule = rule.strip()
        if len(rule) > RULE_MAX or not rule.isprintable() or "`" in rule:
            raise Refused("That isn't a rule.", 400)
        if problem := egress.rule_problem(rule):
            raise Refused(problem, 400)
        if repo and repo not in self.repos():
            raise Refused(f"{repo} isn't an enabled repo in repos.toml.", 400)
        try:
            self.store.request_rule(repo, rule)
        except R.load_tasks().Conflict:
            raise Refused("You asked for this already, and it isn't finished yet.") from None
        return "Opening a pull request on the settings repo."

    # ---- changing ----------------------------------------------------------------------------------
    def repo_table(self) -> dict[str, dict]:
        return tomllib.loads((self.queue / "repos.toml").read_text()).get("repo", {})

    def repos(self) -> list[str]:
        return sorted((r for r, c in self.repo_table().items() if c.get("enabled", True)), key=str.lower)

    def form(self) -> dict:
        return {"forms": FORMS, "repos": self.repos(), "bot": self.store.bot}

    def create(self, data: dict) -> int:
        kind = data.get("type")
        given, effort = data.get("fields"), data.get("effort", "feature")
        if not isinstance(kind, str) or kind not in FORMS or not isinstance(given, dict) or effort not in list(EFFORTS):
            raise Refused("Bad request.", 400)
        model, runner = self.model(data.get("model", "")), self.runner(data.get("runner", ""))
        form = FORMS[kind]
        parts, first = [], ""
        for f in form["fields"]:
            value = clean(given.get(f["id"]))
            if f["kind"] != "text":
                value = " ".join(value.split())
            if f["required"] and not value:
                raise Refused(f"{f['label']} is missing.", 400)
            if f["kind"] == "repo" and value:
                self.check_repo(value, kind)
            if f["kind"] == "text" and not first:
                first = value.split("\n", 1)[0].lstrip("#*-> ").strip()
            parts.append(f"### {f['label']}\n\n{value or '_No response_'}")
        body = self.text("\n\n".join(parts))
        if kind == "release":
            _, _, problem = R.parse_release_request(body)
            if problem:
                raise Refused(problem.replace("`", ""), 400)
            first = f"Release {clean(given.get('repo'))} to {clean(given.get('channel'))}"
        title = self.title(clean(data.get("title")) or first)
        kinds = [EFFORTS[effort]] if kind == "code" and EFFORTS[effort] else []
        if kind != "release":
            kinds += [label for label in (MODELS[model], runner) if label]
        labels = [kind, "ready", *kinds, *([R.RUN_NOW] if data.get("run_now") is True else [])]
        number, _ = self.store.create(title, body, labels=",".join(labels))
        return number

    @staticmethod
    def model(name: object) -> str:
        if not isinstance(name, str) or name not in MODELS:
            raise Refused("There is no such model to choose.", 400)
        return name

    def runner(self, name: object) -> str:
        """The label that gives a task to this runner, or "" for any runner."""
        if not isinstance(name, str) or (name and name not in self.runners()):
            raise Refused("There is no such runner to choose.", 400)
        return name and f"{R.RUNNER_LABEL}{name}"

    def check_repo(self, repo: str, kind: str) -> None:
        if not re.fullmatch(R.REPO_PATTERN, repo):
            raise Refused("Repository must look like owner/name.", 400)
        ours = repo.lower().startswith(f"{self.store.bot.lower()}/")
        if kind != "new-repo" and not ours and repo not in self.repos():
            raise Refused(f"{repo} isn't an enabled repo in repos.toml.", 400)

    @staticmethod
    def title(text: str) -> str:
        text = " ".join(text.split())
        if not text:
            raise Refused("Title is missing.", 400)
        return text if len(text) <= TITLE_MAX else text[: TITLE_MAX - 1].rstrip() + "…"

    @staticmethod
    def text(text: str) -> str:
        if len(text) > R.load_tasks().GITHUB_TEXT_MAX:  # so that every task can still move to GitHub
            raise Refused("That is too long: 60,000 characters at most.", 400)
        return text

    def act(self, number: int, action: str, data: dict) -> tuple[str, bool]:
        """Do one of the task page's buttons. Returns (what to tell the owner, whether to start a run now)."""
        task = self.view(number)
        if action == "seen":
            comment, event = data.get("comment"), data.get("event")
            if type(comment) is not int or type(event) is not int:
                raise Refused("Bad request.", 400)
            self.store.mark_seen(number, min(comment, task["seen"]["comment"]), min(event, task["seen"]["event"]))
            return "", False
        if action not in task["actions"]:
            raise Refused("The task has changed meanwhile, so that isn't possible any more.")
        if action == "undo_start":
            if not self.store.undo_start(number):
                raise Refused("It was too late to undo that. See where the task stands now.")
            return "Undone. No work starts.", False
        if action in ("queue", "run_now", "unqueue", "approve_push", "close"):  # a button says what happens instead
            self.store.undo_start(number)
        status, fresh = task["status"], "ready"  # removed and added, so it is newer than the bot's last word
        if action == "queue":
            self.store.label(number, add=fresh, remove=f"{fresh},done")
            return "Queued.", False
        if action == "run_now":
            self.store.label(number, add=f"{fresh},{R.RUN_NOW}", remove=f"{fresh},{R.RUN_NOW},done")
            return "Queued to run now.", True
        if action == "unqueue":
            self.store.label(number, remove=f"ready,{R.RUN_NOW},{R.APPROVE_WORKFLOWS}")
            return "Taken out of the queue.", False
        if action == "approve_push":
            if not data.get("sha") or data["sha"] != (task["held"] or {}).get("sha"):
                raise Refused("The held commit has changed. Read the new diff first.")
            self.store.label(number, add=R.APPROVE_WORKFLOWS, remove=R.APPROVE_WORKFLOWS)
            return "Approved. The runner pushes exactly this commit.", True
        if action == "allow_workflows":
            self.store.label(number, add=R.ALLOW_WORKFLOWS)
            return "Workflow changes are allowed. Each one is still held for your approval.", False
        if action == "block_workflows":
            self.store.label(number, remove=R.ALLOW_WORKFLOWS)
            return "Workflow changes are no longer allowed.", False
        if action == "set_model":
            model = self.model(data.get("model"))
            # Removed and added, so that the newest event is the owner's.
            self.store.label(number, add=MODELS[model], remove=",".join(R.MODEL_LABELS))
            return f"The next run uses {model.capitalize() if model else 'the configured model'}.", False
        if action == "set_runner":
            label = self.runner(data.get("runner"))
            old = runner_labels(label_names(self.store.view(number, "labels")))
            self.store.label(number, add=label, remove=",".join(sorted(old)))
            said = f"Only {data['runner']} works on this task." if label else "Any runner may work on this task."
            return said, status == "queued"
        if action == "comment":
            text = self.text(clean(data.get("text")))
            if not text:
                raise Refused("Write something first.", 400)
            if self.chat:
                self.store.ask(number, text)
                return "Sent.", False
            self.store.comment(number, text)
            return "Comment added.", False
        if action == "edit":
            return self.edit(task, data), False
        if action == "close":
            self.store.close(number, "completed" if status in ("review", "yours") else "not planned")
            return "Closed.", False
        self.store.reopen(number)
        self.store.label(number, remove=f"done,ready,{R.RUN_NOW}")  # nothing starts until the owner says so
        return "Reopened. Press Queue to start it.", False

    def approve_plan(self, number: int, data: dict) -> tuple[int, str]:
        """File and queue the code task that carries out a plan. Returns (its number, what to tell the owner)."""
        effort, model = data.get("effort", "feature"), self.model(data.get("model", ""))
        runner = self.runner(data.get("runner", ""))
        if effort not in list(EFFORTS):
            raise Refused("Bad request.", 400)
        task = self.view(number)
        if "approve_plan" not in task["actions"]:
            raise Refused("The task has changed meanwhile, so that isn't possible any more.")
        self.check_repo(task["repo"], "code")
        self.store.undo_start(number)
        now = data.get("run_now") is True
        labels = ["code", "ready", EFFORTS[effort], MODELS[model], runner, R.RUN_NOW if now else ""]
        try:
            filed = self.plans.file(
                self.store, task, task["repo"], str(data.get("sha")), [n for n in labels if n], self.store.owner
            )
        except LookupError:
            raise Refused("The plan has changed. Read the new one first.") from None
        R.close_plan(self.store, number, filed)
        return filed, f"Approved. Task {filed} carries out the plan."

    def edit(self, task: dict, data: dict) -> str:
        title, body, version = clean(data.get("title")), clean(data.get("body")), data.get("version")
        if type(version) is not int or not body:
            raise Refused("The text is missing.", 400)
        try:
            self.store.edit(task["number"], title=self.title(title), body=self.text(body), version=version)
        except R.load_tasks().Conflict:
            raise Refused("Someone changed this task while you were editing. Copy your text and reload.") from None
        if task["status"] == "queued" and task["author"] != "You":
            # The runner ignores a proposal whose text changed after it was queued. This edit is the owner's.
            self.store.label(task["number"], add="ready", remove="ready")
        return "Saved."

    def triage(self, data: dict) -> str:
        """Queue or close several proposals. One that is no longer waiting is skipped."""
        action, numbers = data.get("action"), data.get("numbers")
        good = isinstance(numbers, list) and 0 < len(numbers) <= 200 and all(type(n) is int for n in numbers)
        if action not in ("queue", "close") or not good:
            raise Refused("Bad request.", 400)
        waiting = {r["number"] for r in self.rows() if r["status"] == "proposal"}
        todo = [n for n in dict.fromkeys(numbers or []) if n in waiting]
        for n in todo:
            if action == "queue":
                self.store.label(n, add="ready", remove="ready")
            else:
                self.store.close(n, "not planned")
        skipped = len(set(numbers or [])) - len(todo)
        note = f" {skipped} had changed meanwhile and were left alone." if skipped else ""
        return f"{'Queued' if action == 'queue' else 'Closed'} {len(todo)}.{note}"
