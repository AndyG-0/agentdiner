#!/usr/bin/env python3
"""agentdiner dashboard: a small web page on the server that shows what the runner is doing, with a few controls.
When tasks live on this server ([tasks] store = "local"), it is also where they are written, answered and approved
(dashboard_tasks.py). This file has the web server and what the page shows; api.py has the API that the page uses.

Runs as `claude-runner` in its own systemd user service, so it stays up between runs. Standard library only. It reads
the runner's state files and task logs and never calls GitHub, never reads the GitHub or Claude tokens, and never
starts Claude itself: its buttons write the same files you could write by hand, or start agentdiner.service.

Security (docs/guides/dashboard.md):
  * It listens only on the LAN address in local.toml ([preview] host) and refuses to start without a password.
  * Per-PR previews run on the same address, and browsers share cookies between the ports of a host. So there is no
    cookie: signing in returns a token that the page keeps in its own origin's storage and sends in a header. That
    also rules out cross-site request forgery; POSTs check the Origin as well, and every request the Host.
  * Agent output and issue text are untrusted: anything that looks like a token is masked here, and the page adds text
    only as text, under a content security policy that allows no inline script.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api as A  # noqa: E402  (next to this file)
import clis  # noqa: E402
import dashboard_tasks as T  # noqa: E402
import mcp_servers as M  # noqa: E402
import runner as R  # noqa: E402
import wire as W  # noqa: E402

log = logging.getLogger("agent-dashboard")

# The page is a React app: built from runner/dashboard-app and committed, so the server needs no Node. Names in assets/
# have a hash of the content, so a browser can keep them.
APP_DIR = Path(__file__).resolve().parent / "dashboard-ui" / "dist"
OLD_APP = ("/next", "/next/")  # where the app was at first: a phone may have it on its home screen
APP_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".png": "image/png",
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
SERVICE = "agentdiner.service"
ACTIONS_SERVICE = "agent-actions.service"  # runner.py --pr-actions: it has the GitHub token, this process doesn't
CHAT_SERVICE = "agent-chat.service"  # runner.py --chat: it answers the messages on task pages, and checks the usage
START_TRIES = 6  # one every 10 seconds
MIN_PASSWORD = 12
SESSION_DAYS = 30
LOGIN_TRIES, LOGIN_WINDOW_S = 5, 900
EXIT_CONFIG = 78  # the unit doesn't restart on this: a missing password or address needs a person

RUN_FIELDS = ("at", "label", "outcome", "minutes", "has_log", "log", "link", "needs_you", "cli", "model", "runner")
LOG_ID = re.compile(r"\d{4}-\d{2}-\d{2}/[A-Za-z0-9][A-Za-z0-9._-]{0,150}")
MORE_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"|\bcqt_[0-9a-f]{8}_[0-9a-f]{64}"
    r"|(?i:\bbearer\s+)[A-Za-z0-9._~+/-]{16,}"
    r"|(?i:(?<=token=)|(?<=password=)|(?<=secret=)|(?<=api_key=))[^\s\"'&]{8,}",
    re.S,
)
FEED_FIRST = 400_000  # bytes of the log shown when it is first opened
FEED_CHUNK = 1_000_000  # most bytes read per request
FEED_ITEMS = 200


# ---- text -------------------------------------------------------------------------------------------------------
_mcp_values: M.Hidden | None = None  # set by the Dashboard


def mask(value: Any) -> Any:
    """Hide the values given to MCP servers and anything that looks like a credential, in every string of a JSON-like
    value."""
    return _mask_tokens(M.hide(value, _mcp_values.pattern()) if _mcp_values else value)


def _mask_tokens(value: Any) -> Any:
    if isinstance(value, str):
        return R.SECRET_TEXT.sub("[hidden]", MORE_SECRETS.sub("[hidden]", value))
    if isinstance(value, dict):
        return {k: _mask_tokens(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_tokens(v) for v in value]
    return value


def clip(text: str, limit: int) -> str:
    text = mask(text.strip())  # before cutting, so half a token is never left over
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def names_text(names: Iterable[str]) -> str:
    """CLIs for a sentence: "Claude and Codex"."""
    labels = [clis.CLIS[n].label for n in names]
    return " and ".join(filter(None, (", ".join(labels[:-1]), *labels[-1:])))


def tool_summary(args: Any) -> str:
    """The one argument worth showing for a tool call."""
    if not isinstance(args, dict):
        return ""
    for key in ("command", "file_path", "notebook_path", "path", "pattern", "url", "query", "description", "prompt"):
        if isinstance(args.get(key), str) and args[key].strip():
            return clip(args[key].replace("/work/", ""), 300)
    return clip(json.dumps(args), 200) if args else ""


def block_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return ""


def feed_items(line: bytes, cli: clis.Cli | None = None) -> list[dict]:
    """What one line of stream.jsonl adds to the activity feed. Unknown messages add nothing."""
    cli = cli or clis.get()
    return [item for msg in cli.messages(line) for item in message_items(msg, cli.label)]


def message_items(msg: dict, label: str) -> list[dict]:
    at, kind = msg.get("timestamp"), msg.get("type")
    if kind == "system" and msg.get("subtype") == "init":
        return [{"at": at, "kind": "start", "text": clip(f"Started {msg.get('model') or label}", 200)}]
    if kind == "result":
        ok = not msg.get("is_error") and msg.get("subtype") == "success"
        turns = f" after {msg['num_turns']} turns" if isinstance(msg.get("num_turns"), int) else ""
        if ok:
            text = f"{label} finished{turns}. The runner checks the work next."
        else:
            text = f"{label} stopped{turns}: {msg.get('result') or msg.get('subtype')}"
        return [{"at": at, "kind": "result" if ok else "error", "text": clip(text, 600)}]
    message = msg.get("message")
    blocks = message.get("content") if isinstance(message, dict) else None
    if kind not in ("assistant", "user") or not isinstance(blocks, list):
        return []
    out = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if kind == "assistant" and b.get("type") == "text" and str(b.get("text") or "").strip():
            out.append({"at": at, "kind": "text", "text": clip(str(b["text"]), 2000)})
        elif kind == "assistant" and b.get("type") == "tool_use":
            out.append(
                {"at": at, "kind": "tool", "tool": clip(str(b.get("name")), 80), "text": tool_summary(b.get("input"))}
            )
        elif kind == "user" and b.get("type") == "tool_result" and b.get("is_error"):
            out.append({"at": at, "kind": "error", "text": clip(block_text(b.get("content")), 400)})
    return out


def read_feed(path: Path, offset: int | None, seen: str) -> dict | None:
    """New feed items since `offset`, or None if there is no log. `id` names the file's content (a second Claude run in
    one task starts a new file); when it isn't the one the page has `seen`, the page starts over."""
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            head = f.readline(65536)
            ident = hashlib.sha256(head).hexdigest()[:16] if head.endswith(b"\n") else ""
            fresh = offset is None or offset > size or seen != ident
            start = max(0, size - FEED_FIRST) if fresh or offset is None else offset
            f.seek(start)
            data = f.read(FEED_CHUNK)
    except OSError:
        return None
    end = data.rfind(b"\n") + 1
    if not end and len(data) == FEED_CHUNK:  # one huge line: skip over it
        end = len(data)
    lines = data[:end].split(b"\n")
    if fresh and start > 0:
        lines = lines[1:]  # the first one is cut off
    cli = clis.of_run(path.parent)
    items = [item for line in lines if line.strip() for item in feed_items(line, cli)]
    return {
        "id": ident,
        "offset": start + end,
        "fresh": fresh,
        "cut": bool(fresh and start) or len(items) > FEED_ITEMS,
        "items": items[-FEED_ITEMS:],
    }


# ---- sign-in ----------------------------------------------------------------------------------------------------
class Auth:
    """One password. Tokens are signed, not stored, so they survive a restart; changing the password ends them all."""

    def __init__(self, password: str, secret: str):
        self.password = password
        self.key = hashlib.sha256(f"{secret}\n{password}".encode()).digest()
        self.failures: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def sign(self, payload: str) -> str:
        return hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()

    def issue(self, now: float) -> str:
        payload = f"{int(now + SESSION_DAYS * 86400)}.{secrets.token_hex(8)}"
        return f"{payload}.{self.sign(payload)}"

    def valid(self, token: str, now: float) -> bool:
        payload, _, sig = token.rpartition(".")
        expiry = payload.partition(".")[0]
        if not (expiry.isascii() and expiry.isdigit()):
            return False
        return hmac.compare_digest(sig.encode(), self.sign(payload).encode()) and int(expiry) > now

    def login(self, password: str, address: str, now: float) -> str | None:
        """A token, or None for a wrong password. Raises PermissionError after too many wrong ones."""
        with self.lock:
            recent = [t for t in self.failures.get(address, []) if now - t < LOGIN_WINDOW_S]
            if len(recent) >= LOGIN_TRIES:
                raise PermissionError
            given = hashlib.sha256(password.encode()).digest()
            if hmac.compare_digest(given, hashlib.sha256(self.password.encode()).digest()):
                self.failures.pop(address, None)
                return self.issue(now)
            self.failures[address] = [*recent, now]
            return None


# ---- state and controls -----------------------------------------------------------------------------------------
def pid_is_runner(pid: Any) -> bool:
    """Whether the run in ui.json is still alive (after a crash the file still names it)."""
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmdline = Path(f"/proc/{pid}/cmdline")
    try:
        return b"runner.py" in cmdline.read_bytes() if Path("/proc/self").exists() else True
    except OSError:
        return False


@dataclass
class Asked:
    """The owner wants a task to run now."""

    at: dt.datetime
    despite_pause: bool
    tries: int = 0


SWITCH_ACTIONS = {"turn_on": True, "turn_off": False, "use_config": None}  # a CLI's, see Dashboard.switch_cli()


class Dashboard:
    def __init__(self, home: Path):
        self.home = home
        self.adding = threading.Lock()
        self.queue = home / "queue"
        self.state = home / "state"
        self.logs = home / "logs"
        # The runner's own reading of PAUSE files, cooldowns and state files, without starting a Runner (it needs the
        # GitHub token).
        self.probe = R.Runner.__new__(R.Runner)
        self.probe.home, self.probe.queue, self.probe.state, self.probe.readonly = home, self.queue, self.state, True
        self.probe.args = argparse.Namespace(ignore_window=False, now=None)
        self.load_config()
        self.mcp = M.Store(self.state, home / "secrets")
        global _mcp_values
        _mcp_values = M.Hidden(home / "secrets")
        self.build = fingerprint(self.watched())
        # Anyone who uses the page has a right to this code (AGPL, section 13): a fork links to itself.
        origin = R.github_repo(R.run(["git", "-C", R.APP_DIR, "remote", "get-url", "origin"], check=False).stdout)
        self.source = f"https://github.com/{origin}" if origin else R.N.SOURCE
        self._head: tuple[float, dict] = (0.0, {})
        self._desk: T.Desk | None = None
        self._start_errors: dict[str, str] = {}  # by unit
        self._live_limits = R.load_metrics().LiveLimits()
        self._asked: dict[int, Asked] = {}  # tasks that should run now, until a run has started since
        self._helper_bug = ""  # the last one that run_helpers() logged
        self._started_for = 0  # the newest chat_starts row that a run was started for

    def load_config(self) -> None:
        cfg = tomllib.loads((self.queue / "config.toml").read_text())
        local = self.home / "local.toml"
        for problem in R.merge_local_config(cfg, local.read_text() if local.exists() else None):
            log.warning("%s", problem)
        routing = clis.routing
        self.cfg: dict = routing.fill_old(routing.switch(cfg, routing.switches(self.state)))
        self.probe.cfg = self.cfg
        # chat_wait() looks up a task's repo with these.
        self.probe.bot = self.cfg.get("github", {}).get("bot", "")
        self.probe.new_repos = self.cfg.get("new_repos", {})
        try:
            self.probe.repos = tomllib.loads((self.queue / "repos.toml").read_text()).get("repo", {})
        except (OSError, ValueError) as e:  # the page has to start: what may be worked on is the runner's decision
            log.error("repos.toml not read: %s", e)
            self.probe.repos = {}

    def desk(self) -> T.Desk | None:
        """The task pages' side of the store, opened as the owner; None while tasks are GitHub issues."""
        store = R.load_tasks()
        if store.active_store(self.state) != "local":
            self._desk = None
        elif self._desk is None:
            gh = self.cfg["github"]
            db = store.LocalTasks(self.state / store.DB_FILE, owner=gh["owner"], bot=gh["bot"], actor=gh["owner"])
            preview = self.cfg.get("preview", {})
            self._desk = T.Desk(
                db,
                self.queue,
                self.state,
                chat=bool(self.probe.chat_cfg()["enabled"]),
                preview_host=preview.get("link_host") or preview.get("host") or "",
                runners=self.probe.runners,
            )
        return self._desk

    def task_url(self, number: int) -> str:
        """A task's page here, or its GitHub issue."""
        if R.load_tasks().active_store(self.state) == "local":
            return f"#/task/{number}"
        return f"https://github.com/{self.cfg['github']['queue_repo']}/issues/{number}"

    def repos(self) -> list[str]:
        """The enabled repos. Unlike the desk's, also while tasks are GitHub issues."""
        table = tomllib.loads((self.queue / "repos.toml").read_text()).get("repo", {})
        return sorted((r for r, c in table.items() if c.get("enabled", True)), key=str.lower)

    def store_problem(self) -> str | None:
        return R.load_tasks().store_problem(self.cfg, self.state)

    def watched(self) -> list[Path]:
        here = Path(__file__).resolve()
        return [
            here,
            *(
                here.with_name(name)
                for name in (
                    "runner.py",
                    "runners.py",
                    "names.py",
                    "cq_contract.py",
                    "tasks.py",
                    "metrics.py",
                    "tool_problems.py",
                    "egress.py",
                    "executor.py",
                    "hub.py",
                    "hub_service.py",
                    "admin.py",
                    "wire.py",
                    "dashboard_tasks.py",
                    "dashboard_metrics.py",
                    "mcp_servers.py",
                    "mcp_oauth.py",
                    "vault.py",
                    "api.py",
                    "openapi.json",
                )
            ),
            *R.CLI_PARTS,
            *app_files(),
            self.queue / "config.toml",
            self.queue / "repos.toml",
            self.home / "local.toml",
            self.home / "secrets" / "dashboard.env",
        ]

    def changed(self) -> bool:
        return fingerprint(self.watched()) != self.build

    def events(self, limit: int = 40, wanted: Callable[[dict], bool] = lambda event: True) -> list[dict]:
        """Finished tasks, newest first."""
        try:
            lines = (self.state / R.EVENTS_FILE).read_text().splitlines()
        except OSError:
            return []
        out: list[dict] = []
        for line in reversed(lines):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("kind") == "task_finished" and wanted(event):
                event.setdefault("effort", "")  # events from before there was one
                event.setdefault("cli", "")
                event.setdefault("runner", "")
                used = event.pop("used", None) or {}  # with its tokens: only for comparing models in the file
                event.setdefault("model", str(used.get("model") or ""))  # older events have it only there
                event["has_log"] = self.log_path(str(event.get("log"))) is not None
                event["needs_you"] = str(event.get("outcome")).startswith(("blocked", "gave up", "runner-error"))
                out.append(event)
                if len(out) >= limit:
                    break
        return out

    def log_path(self, log_id: str) -> Path | None:
        if not LOG_ID.fullmatch(log_id):
            return None
        path = self.logs / log_id / R.STREAM_FILE
        return path if path.is_file() else None

    def feed(self, log_id: str, offset: int | None, seen: str) -> dict | None:
        path = self.log_path(log_id)
        return read_feed(path, offset, seen) if path else None

    def checkout(self) -> dict:
        """The commit in the app's checkout (local git only)."""
        now = time.monotonic()
        if not self._head[1] or now - self._head[0] > 10:
            p = R.run(["git", "-C", R.APP_DIR, "log", "-1", "--format=%H%n%cI%n%s"], check=False)
            sha, at, subject = (p.stdout.strip().split("\n", 2) + ["", "", ""])[:3]
            self._head = (now, {"sha": sha, "at": at, "subject": subject})
        return self._head[1]

    def preview_link(self, key: str) -> str:
        repo, _, number = key.partition("#")
        spool = Path(self.cfg.get("preview", {}).get("spool", "/srv/cq-spool"))
        try:
            res = json.loads((spool / "results" / f"{R.preview_id(repo, int(number))}.json").read_text())
        except (OSError, ValueError):
            return ""
        return str(res.get("entry_url") or "") if isinstance(res, dict) and res.get("status") == "up" else ""

    def local_pause(self, now: dt.datetime) -> bool:
        path = self.home / "PAUSE"
        return path.exists() and R.pause_reason(path.read_text(), now.date()) is not None

    def local_stop(self, now: dt.datetime) -> bool:
        return self.local_pause(now) and R.pause_stops((self.home / "PAUSE").read_text())

    def queued(self, entry: dict, now: dt.datetime) -> dict:
        """A queued task as the runner last saw it, with what it waits for if that is a CLI. `clis`: the ones that may do
        it; the runner writes them when there are several."""
        shown = {k: v for k, v in entry.items() if k != "clis"}
        names = entry.get("clis")
        if names is None or entry.get("held") or set(names) & set(self.burning(now)):
            return shown
        resumed = self.probe.resumed(now)  # then the others wait
        if self.probe.may_use([n for n in names if not resumed or n in resumed], 1 if entry.get("run_now") else 3, now):
            return shown
        labels = [clis.CLIS[n].label for n in names if n in clis.CLIS]
        return {**shown, "held": f"waits for {' or '.join(labels)}" if labels else "none of the CLIs may work on it"}

    def tasks_home(self, ui: dict, now: dt.datetime) -> dict:
        """The snapshot's fields about tasks. A store that can't be read is a message, not a dead page."""
        prs = [{**p, "seen": "seen"} for p in ui.get("prs") or []]  # on GitHub nothing keeps what was opened
        out: dict = {
            "store": "github",
            "store_problem": None,
            "queue": [self.queued(q, now) for q in ui.get("queue") or []],
            "tasks": None,
            "prs": prs,
        }
        try:
            out["store_problem"] = self.store_problem()
            desk = self.desk()
            if desk:
                out["store"] = "local"
                home = desk.home(out["queue"])
                merged, seen = desk.merged(), {p["key"]: p["seen"] for p in desk.prs()}
                prs = [{**p, "seen": seen.get(p["key"], "seen")} for p in prs if p["key"] not in merged]
                out |= {"queue": home.pop("queue"), "tasks": home, "prs": prs}
        except (RuntimeError, sqlite3.Error, OSError) as e:
            log.error("tasks not read: %s", e)
            out |= {"store": "local", "store_problem": f"The tasks can't be read: {e}"}
        return out

    def tasks(self, state: str, query: str) -> dict:
        return self.local_desk().listing(state, query)

    def task(self, desk: T.Desk, number: int, now: dt.datetime) -> dict:
        """One task's page: what the store has, plus its finished runs."""
        view = desk.view(number)
        if view["chat"]["state"] == "waiting":
            view["chat"]["wait"] = self.probe.chat_wait(now, desk.store) or ""
        if view["chat"]["start"]:
            view["chat"]["start"] = self.start_text(view["chat"], now)
        for item in (*view["timeline"], view["chat"]):
            if item["log"] and not self.log_path(item["log"]):  # not started, or cleaned up
                item["log"] = ""
        mine = re.compile(rf"i{number}-")
        links = {f"#/task/{number}", *view["prs"]}
        runs = self.events(
            20, lambda e: bool(mine.match(str(e.get("id")))) or e.get("url") in links or e.get("link") in links
        )
        shown = mask(view)
        shown["runs"] = [{k: mask(e.get(k)) for k in RUN_FIELDS} for e in runs]
        # Saving a masked text would destroy the original.
        shown["masked"] = (shown["title"], shown["body"]) != (view["title"], view["body"])
        if shown["masked"]:
            shown["actions"] = [a for a in shown["actions"] if a != "edit"]
        return shown

    def local_desk(self) -> T.Desk:
        desk = self.desk()
        if not desk:
            raise T.Refused("Tasks are GitHub issues on this server, so they can't be read here.", 404)
        return desk

    def writable_desk(self) -> T.Desk:
        desk = self.local_desk()
        if self.store_problem():  # a move is about to copy the tasks: a change now could be missed
            raise T.Refused("Tasks are about to move to GitHub, so nothing can be changed here.")
        return desk

    def create_task(self, data: dict, now: dt.datetime) -> dict:
        number = self.writable_desk().create(data)
        started = self.start_task(number, now, despite_pause=True) if data.get("run_now") is True else ""
        return {"number": number, "message": f"Task {number} added.{started}"}

    def act_on_task(self, number: int, action: str, data: dict, now: dt.datetime) -> dict:
        desk = self.local_desk() if action == "seen" else self.writable_desk()
        if action == "approve_plan":
            filed, message = desk.approve_plan(number, data)
            started = self.start_task(filed, now, despite_pause=True) if data.get("run_now") is True else ""
            return {"number": filed, "message": message + started}
        message, start = desk.act(number, action, data)
        if action == "comment" and desk.chat and not self.probe.chat_wait(now, desk.store):
            self.start_helper(CHAT_SERVICE)  # if it fails, retry_helpers tries again
        # The runner pushes an approved commit during a pause if it is for a PR that is already open.
        held = self.probe.read_json(R.PENDING_FILE, {}).get(str(number)) or {}
        push = action == "approve_push" and bool(held.get("pr")) and not self.probe.stopped(now)
        if action == "run_now":
            started = self.start_task(number, now, despite_pause=True)
        else:
            started = self.start_now(now, despite_pause=push) if start else ""
        return {"number": number, "message": message + started}

    def act_on_pr(self, data: dict) -> dict:
        if data.get("action") == "seen":  # only a note: nothing for the runner to do
            return {"message": self.local_desk().pr_act(data)}
        message = self.writable_desk().pr_act(data)
        if not self.start_helper(ACTIONS_SERVICE):
            message += " The runner does it at its next sync."
        return {"message": message}

    def decide_address(self, number: int, data: dict, now: dt.datetime) -> dict:
        message, open_pr, start = self.writable_desk().decide(number, data)
        if start:
            message += self.start_task(number, now)
        if open_pr and not self.start_helper(ACTIONS_SERVICE):
            message += " The runner opens the pull request at its next sync."
        return {"number": number, "message": message}

    def add_rule(self, data: dict) -> dict:
        message = self.writable_desk().add_rule(data)
        if not self.start_helper(ACTIONS_SERVICE):
            message += " The runner does it at its next sync."
        return {"message": message}

    def pr(self, desk: T.Desk, repo: str, number: int) -> dict:
        view = desk.pr(repo, number)
        waiting = self.pr_waits(view, view.pop("todo", None) or {}, dt.datetime.now(dt.UTC))
        runs = self.events(20, lambda e: view["url"] in (e.get("url"), e.get("link")))
        return {
            **mask(view),
            "waiting": mask(waiting),
            "preview": self.preview_link(view["key"]),
            "runs": [{k: mask(e.get(k)) for k in RUN_FIELDS} for e in runs],
        }

    def pr_waits(self, pr: dict, todo: dict, now: dt.datetime) -> str:
        """What this PR still waits for, and why it doesn't happen yet. `todo` is from Runner.sync_confidence()."""
        ui, burning = self.probe.read_json(R.UI_FILE, {}), bool(self.burning(now))
        task = ui.get("task") if pid_is_runner((ui.get("run") or {}).get("pid")) else None
        work = str(todo.get("work") or "")
        if pr["merged"] or (task and task.get("url") == pr["url"]):
            return ""
        what = {
            "fix": "The automatic fix",
            "asked": "The work on your comment",
            "review": "The independent review",
        }.get(work, "The merge")
        stopped = self.probe.stopped(now)
        if stopped and (work and not burning or not work and todo.get("merge") and not pr["hold"]):
            until = "you press Resume" if self.local_stop(now) else "you remove the PAUSE file on GitHub"
            if (resumed := self.probe.resumed(now)) and work:
                goes = " or ".join(clis.CLIS[n].label for n in resumed)
                return f"Everything but {names_text(resumed)} is paused. {what} waits until {until}, unless {goes} may do it."
            return f"Everything is paused, so nothing happens here. {what} waits until {until}."
        if not work:
            return str(todo.get("help") or "")  # no more automatic fixes: what the user can do
        if cooling := self.probe.cooling_down(now):
            held = self.holding(now) or {"cli": "CLI", "until": cooling}
            if not held["until"]:
                return f"{what} waits until you resume {held['cli']} in Settings."
            if held.get("reason") == clis.routing.LOGIN_ENDED:
                return f"{what} waits until you log in to {held['cli']} again on the server."
            if held.get("reason") == clis.routing.SERVER_DOWN:
                return f"{what} waits until {held['cli']}'s model server answers again."
            return f"{what} waits for a {held['cli']} usage limit: {cooling}."
        reserve = self.probe.reserve_reason(now)  # work on open PRs doesn't wait for the burn window
        if reserve and not (burning or todo.get("urgent")):
            return f"{what} waits, because the usage reserve is reached: {reserve}."
        return f"{what} is queued. " + (
            "It starts after the current task, or after others that are due first."
            if task
            else "The runner looks for work every 15 minutes, and others may be due first."
        )

    def burns(self, now: dt.datetime) -> dict[str, dict]:
        """The session burns that are on, by CLI."""
        files = {n: self.probe.state_file(R.BURN_FILE, n) for n in self.clis_on()}
        found = {n: R.burn_in_force(self.probe.read_json(file, None), now) for n, file in files.items()}
        return {n: rec for n, rec in found.items() if rec}

    def burning(self, now: dt.datetime) -> list[str]:
        """The CLIs that take any task now because their session is burned."""
        active = [n for n, rec in self.burns(now).items() if rec["phase"] == "active"]
        return [n for n in active if not self.probe.blocked(n, now)]

    def end_burns(self) -> None:
        for name in clis.CLIS:
            R.change_burn(self.state, lambda old: None, name)

    def clis_on(self) -> list[str]:
        return [n for n, setup in clis.routing.setups(self.cfg).items() if setup.enabled and n in clis.CLIS]

    def own_servers(self) -> str:
        """The CLIs that work with the owner's own model server, for a sentence. Only `mode: stop` holds them."""
        return names_text(n for n in self.clis_on() if self.probe.setup(n).server)

    def paused(self, now: dt.datetime) -> str | None:
        """Why the runner takes no task, or None: a session burn overrides a pause until that session resets, and a CLI that
        was resumed works despite it."""
        return None if self.burning(now) or self.probe.resumed(now) else self.probe.paused(now)

    def window(self, ui: dict, now: dt.datetime) -> tuple[str | None, dt.datetime | None]:
        """(why the burn window is closed, when it opens), as the runner last saw it."""
        window = ui.get("window") or {}
        closed, opens = window.get("closed"), None
        if str(closed or "").startswith("outside burn window"):
            opens = dt.datetime.fromisoformat(window["reset"]) - dt.timedelta(hours=window["hours"])
            if opens <= now:  # it opened since the runner last looked
                closed = opens = None
        return closed, opens

    def burn_refused(self, name: str, ui: dict, now: dt.datetime, alone: bool = False) -> str | None:
        """Why a CLI's session can't be burned now, or None. `alone`: also if that changes nothing but which CLI gets a
        task first."""
        probe, setup, label = self.probe, self.probe.setup(name), clis.CLIS[name].label
        if not setup.enabled:
            return f"{label} is off."
        if setup.server:
            return f"{label} works with your own model server, which has no session to use up."
        if setup.auth == clis.routing.API_KEY:
            return f"{label} is paid by use, so it has no session to use up."
        if name in self.burns(now):
            return f"{label}'s session is burned already."
        if not probe.logged_in(name):
            return f"{label} has no login on this server."
        if why := probe.blocked(name, now):
            held = self.cli_held(name, now)
            if held and held[0] == "paused":
                return f"{label} is paused. Resume it first."
            return f"{label} has nothing to burn now: {held[2] if held else why}."
        if reserve := probe.reserve_of(name, now):
            return f"The usage reserve is reached: {reserve}."
        if problem := self.store_problem():
            return f"No task can run: {problem}"
        if probe.paused(now) or probe.closed(name, now) or name == clis.DEFAULT and self.window(ui, now)[0]:
            return None
        if not alone and len(self.clis_on()) > 1:
            return None
        return "Nothing holds the queue, so tasks run anyway."

    def burnable(self, ui: dict, now: dt.datetime) -> list[str]:
        """The CLIs whose sessions "Burn all sessions" burns: none if no burn would let more tasks run."""
        names = self.clis_on()
        if all(self.burn_refused(n, ui, now, alone=True) for n in names):
            return []
        return [n for n in names if not self.burn_refused(n, ui, now)]

    def burn_all(self, now: dt.datetime) -> str:
        ui = self.probe.read_json(R.UI_FILE, {})
        if names := self.burnable(ui, now):
            return self.burn_sessions(names, now)
        why = [refused for n in self.clis_on() if (refused := self.burn_refused(n, ui, now, alone=True))]
        raise T.Refused(" ".join(dict.fromkeys(why)) or "No CLI is on.", 409)

    def burn_sessions(self, names: list[str], now: dt.datetime) -> str:
        """Let tasks run on these CLIs until their current sessions reset, whatever the pause and the burn window say."""
        begun = []
        for name in names:
            reset = self.probe.session_reset(now, cli=name)
            record = {
                "id": uuid.uuid4().hex,
                "asked_at": now.isoformat(),
                "phase": "active",
                "resets_at": reset.isoformat() if reset else None,  # None: known after the first task
            }
            if self.begin_burn(name, record, now):
                begun.append(name)
        if not begun:
            raise T.Refused("A session burn is already on.", 409)
        what = "session: tasks run until it resets" if len(begun) == 1 else "sessions: tasks run until they reset"
        return f"Burning the {names_text(begun)} {what}.{self.start_now(now)}"

    def begin_burn(self, name: str, record: dict, now: dt.datetime) -> bool:
        """False if one was begun meanwhile."""
        return R.change_burn(self.state, lambda old: old if R.burn_in_force(old, now) else record, name) == record

    def burn_shown(self, now: dt.datetime) -> dict | None:
        """The burns that are on, as one: what Home says."""
        burns = self.burns(now)
        active = {n: rec for n, rec in burns.items() if rec["phase"] == "active"}
        shown = active or burns
        if not shown:
            return None
        ends = [rec["resets_at"] for rec in shown.values()]
        return {
            "phase": "active" if active else "finishing",
            "until": None if None in ends else max(ends),
            "clis": [clis.CLIS[n].label for n in shown],
        }

    def start_helper(self, unit: str) -> bool:
        try:
            self.start_service(unit)
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            if str(e) != self._start_errors.get(unit):  # once, not every 10 seconds
                log.error("%s not started: %s", unit, e)
            self._start_errors[unit] = str(e)
            return False
        self._start_errors.pop(unit, None)
        return True

    def retry_helpers(self, now: dt.datetime) -> None:
        """Start the service again while a request waits: starting it does nothing when it is just about to exit."""
        if any((check := self.usage_check(now, name)) and not check["error"] for name in clis.CLIS):
            self.start_helper(CHAT_SERVICE)
        try:
            desk = self.desk()
            if not desk or self.store_problem():
                return
            store = desk.store
            if store.pr_actions(status="pending", limit=1) or store.rule_requests(status="pending", limit=1):
                self.start_helper(ACTIONS_SERVICE)
            if desk.chat and desk.store.next_chat() and not self.probe.chat_wait(now, desk.store):
                self.start_helper(CHAT_SERVICE)
            self.start_asked(desk, now)
            self.start_missed(desk, now)
        except (RuntimeError, sqlite3.Error, OSError) as e:
            log.error("waiting requests not read: %s", e)

    def run_helpers(self, now: dt.datetime) -> None:
        """retry_helpers() for the main loop: a bug in it must not take the page down. The same one in a row is logged
        once."""
        try:
            self.retry_helpers(now)
            self._helper_bug = ""
        except Exception as e:  # noqa: BLE001  (the page matters more than the helpers, which the timer also starts)
            if repr(e) != self._helper_bug:
                log.exception("waiting requests not handled")
            self._helper_bug = repr(e)

    def run_busy(self) -> bool:
        return pid_is_runner((self.probe.read_json(R.UI_FILE, {}).get("run") or {}).get("pid"))

    def start_asked(self, desk: T.Desk, now: dt.datetime) -> None:
        """Start a run for work that a message asked for. The run checks the request and does it; one that is going on
        does so after its task. One try for each request: after that the timer has it."""
        due = desk.store.due_starts(R.START_AFTER_S) if desk.chat else []
        if not due or due[-1]["id"] <= self._started_for or self.run_busy():
            return
        if not self.paused(now) and not self.probe.cooling_down(now) and self.start_helper(SERVICE):
            self._started_for = due[-1]["id"]

    def start_task(self, number: int, now: dt.datetime, despite_pause: bool = False) -> str:
        self._asked[number] = Asked(now, despite_pause)
        return self.start_now(now, despite_pause)

    def start_missed(self, desk: T.Desk, now: dt.datetime) -> None:
        """Start a run for a task that should run now if none has started since: one that was about to exit no longer
        looked for tasks, and starting the service did nothing then. After START_TRIES the timer has it."""
        if not self._asked:
            return
        last = R.parse_time(self.probe.read_json(R.UI_FILE, {}).get("last_run"))
        for number, asked in list(self._asked.items()):
            try:
                waits = desk.view(number)["status"] == "queued"
            except T.Refused:
                waits = False
            if not waits or (last and last > asked.at) or asked.tries >= START_TRIES:
                if self._asked.get(number) is asked:  # not pressed again meanwhile
                    del self._asked[number]
            elif not (self.run_busy() or self.probe.cooling_down(now) or self.paused(now) and not asked.despite_pause):
                asked.tries += 1
                self.start_helper(SERVICE)
                return

    def start_text(self, chat: dict, now: dt.datetime) -> str:
        """What happens with the work that a message asked for."""
        what = "Work starts" if chat["start"] == "now" else "This goes in the queue"
        if chat["state"] != "idle":
            return f"{what} after the answer to your message."
        if paused := self.paused(now):
            return f"{what} when the pause ends: {paused}."
        if self.probe.cooling_down(now):
            return f"{what} {self.cli_wait(now)}."
        if self.run_busy():
            return f"{what} after the current task."
        return "Starting work." if chat["start"] == "now" else "Adding it to the queue."

    def start_now(self, now: dt.datetime, despite_pause: bool = False) -> str:
        """Start a run for something that shouldn't wait for the timer; returns when it begins. `despite_pause`: for Run
        now on a task, which the runner lets past a pause (Runner.overrides_pause)."""
        paused = self.paused(now)
        if paused and not despite_pause:
            return f" It waits while the queue is paused: {paused}."
        if self.probe.cooling_down(now):
            return f" It starts {self.cli_wait(now)}."
        if self.run_busy():
            return " It starts after the current task."
        try:
            self.start_service()
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            log.error("run not started: %s", e)
            return " It starts within 15 minutes."
        if not paused:
            return " A run is starting."
        own = self.own_servers()
        rest = "Besides it, only work on open PRs" + (f" and for {own} runs" if own else " runs")
        rest = "Only this task runs" if self.probe.stopped(now) else rest
        return f" A run is starting. {rest}; the queue stays paused."

    def usage_check(self, now: dt.datetime, name: str = clis.DEFAULT, limits: dict | None = None) -> dict | None:
        """The last Refresh of a CLI's usage. Without a failure that is older than `limits`, its newest reading."""
        check = R.usage_check(self.probe.read_json(self.probe.state_file(R.USAGE_CHECK_FILE, name), None), now)
        seen, asked = (R.parse_time((d or {}).get(k)) for d, k in ((limits, "at"), (check, "asked_at")))
        return None if check and check["error"] and seen and asked and seen > asked else check

    @staticmethod
    def refreshes(name: str) -> str:
        """What Refresh does for a CLI's usage: one small `call` of its model, or it is `free`, or there is `none`."""
        return "call" if name == clis.DEFAULT else "free" if clis.CLIS[name].usage_command() else "none"

    def refresh_usage(self, now: dt.datetime, name: str = clis.DEFAULT) -> str:
        """Ask a CLI for its limits. The chat service does it, as this process never starts one. It is no task, so it also
        works while the queue is paused, or this CLI is off."""
        label, setup = clis.CLIS[name].label, self.probe.setup(name)
        if self.refreshes(name) == "none" or setup.server:
            raise T.Refused(f"{label} doesn't say how much is used.", 409)
        if name != clis.DEFAULT and not setup.version:
            raise T.Refused(f"{label} isn't in the agent's image: set its `version` in config.toml.", 409)
        if not self.probe.logged_in(name):
            raise T.Refused(f"{label} has no login on this server.", 409)
        check = self.usage_check(now, name)
        if check and not check["error"]:
            raise T.Refused("The usage is being checked already.", 409)
        path = self.state / self.probe.state_file(R.USAGE_CHECK_FILE, name)
        path.write_text(json.dumps({"asked_at": now.isoformat()}))
        try:
            self.start_service(CHAT_SERVICE)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return "Checking the usage."

    def usage(self, ui: dict, task: dict | None, now: dt.datetime) -> dict | None:
        """The Claude usage limits, each as the newest message about it had them: from the running task, or from an
        earlier run or chat reply. The snapshot's are for a limit that neither has: their time is the end of a run."""
        metrics = R.load_metrics()
        try:
            seen = metrics.Metrics(self.state, readonly=True).latest_limits()
        except (sqlite3.Error, OSError) as e:  # there is none before the first run
            log.debug("no kept usage limits: %s", e)
            seen = []
        stream = self.log_path(str(task.get("log"))) if task else None
        started = metrics.parse(task.get("started")) if task else None
        seen += self._live_limits.look(stream, started or now, now)
        old = ui.get("limits")
        old = old if isinstance(old, dict) else {}
        found = old.get("unifiedWindows")
        windows = {
            k: {**w, "at": old.get("at")}
            for k, w in (found.items() if isinstance(found, dict) else ())
            if isinstance(w, dict)
        }
        for r in sorted(seen, key=lambda r: r.at):
            resets = metrics.parse(r.resets_at).timestamp()
            windows[r.window] = {"utilization": r.used, "resetsAt": resets, "at": r.at}
        if not windows:
            return None
        return {**old, "unifiedWindows": windows, "at": max(str(w["at"] or "") for w in windows.values())}

    # ---- the agent CLIs (docs/reference/agent-clis.md) ---------------------------------------------------------
    def holding(self, now: dt.datetime) -> dict | None:
        """What keeps every CLI from running anything, or None. Of several, the one that is free again first."""
        if not self.probe.cooling_down(now):
            return None
        found = []
        for name in self.probe.usable(now):
            if held := self.cli_held(name, now):
                found.append({"cli": clis.CLIS[name].label, "until": held[1], "reason": held[2]})
        return min(found, key=lambda h: (not h["until"], h["until"]), default=None)

    def cli_wait(self, now: dt.datetime) -> str:
        """When work goes on, while cooling_down() holds it."""
        held = self.holding(now)
        if held and not held["until"]:
            return f"when you resume {held['cli']}"
        if held and held["reason"] == clis.routing.LOGIN_ENDED:
            return f"when you log in to {held['cli']} again on the server"
        if held and held["reason"] == clis.routing.SERVER_DOWN:
            return f"when {held['cli']}'s model server answers again"
        return f"when the {held['cli'] if held else 'CLI'} usage limit ends"

    def cli_held(self, name: str, now: dt.datetime) -> tuple[str, str, str] | None:
        """What Runner.blocked() says about a CLI, as (state, until when or "", why), or None."""
        if not self.probe.setup(name).enabled:
            return "off", "", "off"
        if (self.state / f"{R.CLI_PAUSE}{name}").exists():
            return "paused", "", "paused"
        if cooldown := self.probe.cooldown(name, now):
            return "cooldown", str(cooldown["until"]), str(cooldown.get("reason") or "usage limit")
        if why := self.probe.blocked(name, now):  # what is left is the cap, which is about one UTC day
            midnight = dt.datetime.combine(now.astimezone(dt.UTC).date() + dt.timedelta(days=1), dt.time(), dt.UTC)
            return "cap", midnight.isoformat(), why
        return None

    def cli_state(self, name: str, now: dt.datetime) -> tuple[str, str, str]:
        """(what a CLI is doing, until when or "", why)."""
        probe, setup = self.probe, self.probe.setup(name)
        if not setup.enabled:
            return "off", "", ""
        if not probe.logged_in(name):
            return "server" if setup.server else "login", "", ""
        if held := self.cli_held(name, now):
            return held
        if why := probe.reserve_of(name, now):
            return "reserve", "", why
        return ("window", "", why) if (why := probe.closed(name, now)) else ("ready", "", "")

    def clis(self, limits: dict | None, now: dt.datetime) -> list[dict]:
        """The CLIs in config.toml, the ones in use first, by priority. `limits`: Claude's."""
        found, usable = clis.routing.setups(self.cfg), self.probe.usable(now)
        ui, burns, out = self.probe.read_json(R.UI_FILE, {}), self.burns(now), []
        for name in sorted((n for n in found if n in clis.CLIS), key=lambda n: usable.index(n) if n in usable else 99):
            setup, left = found[name], self.probe.budget(name, now)
            state, until, reason = self.cli_state(name, now)
            used = limits if name == clis.DEFAULT else self.probe.limits_of(name)
            out.append(
                {
                    "name": name,
                    "label": clis.CLIS[name].label,
                    "tested": clis.CLIS[name].tested,
                    "state": state,
                    "until": until,
                    "reason": reason,
                    "switched": setup.switched,
                    "note": self.cli_note(name),
                    "work": None if setup.work is None else list(setup.work),
                    "auth": setup.auth,
                    "model": setup.model,
                    "version": setup.version,
                    "cap": None if left is None else setup.cap,
                    "spent": None if left is None else round(setup.cap - left, 2),
                    "limits": used,
                    "refresh": "none" if setup.server else self.refreshes(name),
                    "usage_check": self.usage_check(now, name, used),
                    "burn": (rec := burns.get(name)) and {"phase": rec["phase"], "until": rec["resets_at"]},
                    "can_burn": (refused := self.burn_refused(name, ui, now)) is None,
                    "cannot_burn": refused or "",
                    "resumed": setup.enabled and self.probe.goes_on(name, now),
                    "tests": self.cli_tests(name, now),
                }
            )
        return out

    def cli_note(self, name: str) -> str:
        """What follows from a CLI being on or off, or "" if that is nothing special."""
        found, cli = clis.routing.setups(self.cfg), clis.CLIS[name]
        if found[name].enabled:
            notes = []
            if all(s.work is not None for n, s in found.items() if s.enabled and n in clis.CLIS):
                notes.append("No CLI that is on does every kind of work, so some tasks may wait.")
            if not cli.tested:
                notes.append(
                    f"It gets a private repo only if repos.toml or the label {clis.routing.LABEL}{name} names it. "
                    "Its reviews don't count for merging a PR automatically."
                )
            return " ".join(notes)
        if name == clis.DEFAULT:
            needs = set(R.CHAT_NEEDS)
            chat = any(s.enabled and n in clis.CLIS and needs <= clis.CLIS[n].can for n, s in found.items())
            if not chat:
                return f"While it is off, messages on tasks and work that only {cli.label} may do have to wait."
            return "Work that only it may do waits."
        return "Work that only it may do waits." if found[name].in_config else ""

    def switch_cli(self, name: str, on: bool | None) -> str:
        """Turn a CLI on or off for all runners. None: as config.toml says. They see it before their next task."""
        routing, label = clis.routing, clis.CLIS[name].label
        with self.probe.state_lock(routing.SWITCHES):
            self.load_config()
            found = routing.setups(self.cfg)
            goes = found[name].in_config if on is None else on
            if not goes and not any(s.enabled for n, s in found.items() if n != name and n in clis.CLIS):
                raise T.Refused(f"{label} is the only CLI that is on. Turn another one on first.", 409)
            wanted = {n: v for n, v in routing.switches(self.state).items() if n != name}
            W.write_json(self.state / routing.SWITCHES, wanted if on is None else {**wanted, name: on})
            self.load_config()
        if not goes:
            R.change_burn(self.state, lambda old: None, name)
        said = f"{label} is {'on' if goes else 'off'}{', as config.toml says' if on is None else ''}."
        if not goes:
            return f"{said} A task that it is working on finishes first."
        if self.probe.logged_in(name):
            return said
        why = "Its model server doesn't answer now." if found[name].server else "It has no login on this server yet."
        return f"{said} {why}"

    def cli_tests(self, cli: str, now: dt.datetime) -> list[dict]:
        """What came of "Test on all runners", for each runner there is."""
        recs = self.probe.read_json(R.CLI_TESTS_FILE, {}).get(cli)
        none = {"state": "untested", "at": "", "text": "", "hint": "", "command": ""}
        return [
            {"runner": name, **(R.cli_test((recs if isinstance(recs, dict) else {}).get(name), now) or none)}
            for name in self.probe.runners()
        ]

    def test_cli(self, name: str, now: dt.datetime) -> str:
        """Have each runner try a CLI. Their lanes do it between tasks: this process never starts an agent."""
        asked = {"asked_at": now.isoformat()}
        with self.probe.state_lock(R.CLI_TESTS_FILE):
            recs = self.probe.read_json(R.CLI_TESTS_FILE, {})
            W.write_json(self.state / R.CLI_TESTS_FILE, {**recs, name: dict.fromkeys(self.probe.runners(), asked)})
        if not self.run_busy():
            try:
                self.start_service()
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                log.error("run not started: %s", e)  # the timer starts one
        return f"Each runner tries {clis.CLIS[name].label} as soon as it has no task."

    def cli_act(self, name: str, action: str, now: dt.datetime) -> str:
        """A button of one CLI. ValueError: no such CLI or button."""
        if name not in clis.CLIS or name not in clis.routing.setups(self.cfg):
            raise ValueError(name)
        label, path = clis.CLIS[name].label, self.state / f"{R.CLI_PAUSE}{name}"
        again = self.state / f"{R.CLI_RESUME}{name}"
        if action == "pause" and self.probe.goes_on(
            name, now
        ):  # back to what holds the others, and no longer than that
            again.unlink(missing_ok=True)
            R.change_burn(self.state, lambda old: None, name)
            return f"{label} is paused with the rest. A task that it is working on finishes first."
        if action == "pause":
            path.write_text(f"Paused from the dashboard, {now:%Y-%m-%d %H:%M} UTC\n")
            R.change_burn(self.state, lambda old: None, name)
            return f"{label} is paused. A task that it is working on finishes first."
        if action == "resume":
            path.unlink(missing_ok=True)
            if not self.probe.stopped(now):
                return f"{label} is resumed."
            again.write_text(f"Resumed from the dashboard, {now:%Y-%m-%d %H:%M} UTC\n")
            starts = self.start_now(now) if name in self.probe.resumed(now) else ""
            return f"{label} is resumed. The rest stays paused.{starts}"
        if action == "clear_cooldown":
            (self.state / self.probe.state_file(R.COOLDOWN_FILE, name)).unlink(missing_ok=True)
            return "Cooldown cleared. If the limit still applies, the next task sets it again."
        if action == "test":
            return self.test_cli(name, now)
        if action == "refresh_usage":
            return self.refresh_usage(now, name)
        if action == "burn":
            if refused := self.burn_refused(name, self.probe.read_json(R.UI_FILE, {}), now):
                raise T.Refused(refused, 409)
            return self.burn_sessions([name], now)
        if action == "stop_burn":
            R.change_burn(self.state, lambda old: None, name)
            return f"{label}'s session burn is stopped. A task that it is working on finishes first."
        if action in SWITCH_ACTIONS:
            return self.switch_cli(name, SWITCH_ACTIONS[action])
        raise ValueError(action)

    def runners(self) -> list[dict]:
        """This server and the machines that joined it, the one that picks tasks first at the front."""
        claims, out = self.probe.read_json(R.CLAIMS_FILE, {}), []
        runs = self.probe.read_json(R.UI_FILE, {}).get("runs") or {}
        for name in self.probe.runners():
            away = self.probe.away(name)
            lane, task = self.state / f"lane-{name}.lock", (runs.get(name) or {}).get("task")
            working = (claims.get(name) or {}).get("task") and self.probe.is_locked(lane)
            known = away if away in ("paused", "offline", "updating") else "problem"
            seen = {} if name == R.LOCAL_LANE else self.probe.hub.seen(name)
            at = seen.get("at")
            out.append(
                {
                    "name": name,
                    "state": known if away else "working" if working else "ready",
                    "reason": away if known == "problem" else "",
                    "seen": dt.datetime.fromtimestamp(at, dt.UTC).isoformat() if at else "",
                    # also while it is away: the task goes on if it is soon back
                    "task": working and task and {"effort": "", "cli": "", "model": "", "runner": name, **task} or None,
                    "problems": self.probe.problems(name),
                }
            )
        return out

    def add_runner(self, name: object) -> dict:
        """What a machine needs to join this server. The first one also starts the hub, which changes local.toml, so this
        process starts anew afterwards: main() waits until the answer is out."""
        import admin  # only for this: it brings the rest of the installer

        if not isinstance(name, str):
            raise T.Refused("Give the runner a name.", 400)
        with self.adding:
            try:
                code = admin.invite(admin.Server(self.home), name.strip())
            except admin.Stop as e:
                raise T.Refused(f"{str(e)[:1].upper()}{str(e)[1:]}.", 409) from None
        github = R.load_tasks().active_store(self.state) != "local"
        label = (
            f" To give it a certain task, make the label {R.RUNNER_LABEL}{name.strip()} on GitHub." if github else ""
        )
        return {
            "name": name.strip(),
            "code": code,
            "message": f"The code works once, for 15 minutes.{label}",
        }

    def remove_runner(self, name: str) -> str:
        import admin

        stop = admin.stop_command(admin.Server(self.home), name)
        try:
            admin.forget(admin.Server(self.home), name)
        except admin.Stop:
            raise T.Refused("There is no such runner.", 404) from None
        return (
            f"{name} can't connect any more. If it was working on a task, that goes back to the queue. "
            f"On that machine, run: {stop}"
        )

    def order_runners(self, order: object) -> str:
        """Who picks tasks first. None: as config.toml says, or the largest first."""
        path = self.state / R.ORDER_FILE
        if order is None:
            path.unlink(missing_ok=True)
            return "The order is the default again."
        if not isinstance(order, list) or sorted(map(str, order)) != sorted(self.probe.runners()):
            raise T.Refused("The runners have changed meanwhile. Look at the list again.", 409)
        W.write_json(path, {"order": order})
        return f"{'This server' if order[0] == R.LOCAL_LANE else order[0]} picks first now."

    def runner_act(self, name: str, action: str, now: dt.datetime) -> str:
        """A button of one runner. ValueError: no such runner or button."""
        if name not in self.probe.runners():
            raise ValueError(name)
        path = self.state / f"{R.RUNNER_PAUSE}{name}"
        if action == "pause":
            path.write_text(f"Paused from the dashboard, {now:%Y-%m-%d %H:%M} UTC\n")
            return f"{name} is paused. A task that it is working on finishes first."
        if action == "resume":
            path.unlink(missing_ok=True)
            return f"{name} is resumed.{self.start_now(now)}"
        raise ValueError(action)

    def snapshot(self, now: dt.datetime) -> dict:
        ui = self.probe.read_json(R.UI_FILE, {})
        run = ui.get("run") or {}
        running = pid_is_runner(run.get("pid"))
        task = ui.get("task") if running else None
        paused = self.probe.paused(now)
        cooling = self.holding(now)
        closed, opens = self.window(ui, now)
        burn = self.burn_shown(now)
        if task:
            mode = "working"
        elif running:
            mode = "checking"
        elif paused and not burn:
            mode = "paused"
        elif cooling:
            mode = "cooldown"
        elif closed and not burn:
            mode = "window"
        else:
            mode = "idle"
        version, head = ui.get("version") or {}, self.checkout()
        tasks = self.tasks_home(ui, now)
        limits = self.usage(ui, task, now)
        try:
            last_pull = (self.state / R.LAST_PULL_FILE).read_text().strip()
        except OSError:
            last_pull = ""
        return mask(
            {
                "now": now.isoformat(),
                "build": self.build,
                "at": ui.get("at"),
                "synced_at": ui.get("synced_at"),
                "mode": mode,
                "task": task and {"effort": "", "cli": "", "model": "", "runner": "", **task},
                "crashed": bool(run and not running),
                "paused": paused,
                "stopped": self.probe.stopped(now) is not None,
                "local_pause": self.local_pause(now),
                "cooldown": cooling,
                "window": {"closed": closed, "opens": opens.isoformat() if opens else None},
                "burn": burn,
                "can_burn": bool(self.burnable(ui, now)),
                **tasks,
                "queue_at": ui.get("queue_at"),
                "blocked": ui.get("blocked") or [],
                "prs": [{"effort": "", **p, "preview": self.preview_link(p["key"])} for p in tasks["prs"]],
                "recent": self.events(),
                "limits": limits,
                "clis": self.clis(limits, now),
                "runners": self.runners(),
                "runner_order_set": bool(self.probe.own_order()),
                "usage_check": self.usage_check(now, limits=limits),
                "version": {
                    **(version or head),
                    "waiting": head if version.get("sha") and head["sha"] != version["sha"] else None,
                    "last_pull": last_pull,
                    "source": self.source,
                    "stop_requested": running and (self.state / R.STOP_FILE).exists(),
                },
            }
        )

    # The same things you could do by hand on the server (docs/guides/pausing.md and operate.md).
    def act(self, action: str, now: dt.datetime) -> str:
        """Do one of the page's buttons; returns what to tell the user. ValueError: no such button."""
        running = pid_is_runner((self.probe.read_json(R.UI_FILE, {}).get("run") or {}).get("pid"))
        after = " The current task finishes first." if running else ""
        if action in ("pause", "stop_everything"):  # one and the same; the second is the older name of it
            if not self.local_stop(now):
                path = self.home / "PAUSE"
                old = path.read_text().splitlines() if self.local_pause(now) else []
                until = [line for line in old if re.match(r"\s*until:", line)]  # a pause's end date stays
                lines = [f"Paused from the dashboard, {now:%Y-%m-%d %H:%M} UTC", "mode: stop", *until]
                path.write_text("\n".join(lines) + "\n")
            self.end_burns()
            for name in clis.CLIS:
                (self.state / f"{R.CLI_RESUME}{name}").unlink(missing_ok=True)
            return f"Everything is paused, also the work on open PRs.{after}"
        if action == "burn_session":
            return self.burn_all(now)
        if action == "refresh_usage":
            return self.refresh_usage(now)
        if action == "stop_burn":
            several = len(self.burns(now)) > 1
            self.end_burns()
            return f"Session burn{'s' if several else ''} stopped.{after}"
        if action == "resume":
            (self.home / "PAUSE").unlink(missing_ok=True)
            if left := self.probe.paused(now):
                return f"Still paused: {left}."
            return "Resumed." if running else "Resumed. The next run starts within 15 minutes, or press Check for work."
        if action == "clear_cooldown":
            for name in self.probe.usable(now):
                (self.state / self.probe.state_file(R.COOLDOWN_FILE, name)).unlink(missing_ok=True)
            if left := self.probe.cooling_down(now):
                return f"Still waiting: {left}."
            return "Cooldown cleared. If the limit still applies, the next task sets it again."
        if action == "run":
            if running:
                return "A run is already going."
            self.start_service()
            return "Starting a run. It pulls the latest version first."
        if action == "update":
            if running:
                (self.state / R.STOP_FILE).touch()
                return "The runner stops after the current task. The next run, within 15 minutes, uses the new version."
            self.start_service()
            return "Updating: a run is starting, and it pulls the latest version first."
        raise ValueError(action)

    def start_service(self, unit: str = SERVICE) -> None:
        p = subprocess.run(
            ["systemctl", "--user", "start", "--no-block", unit], capture_output=True, text=True, timeout=20
        )
        if p.returncode:
            raise RuntimeError(p.stderr.strip()[-300:] or f"systemctl exited with {p.returncode}")


def fingerprint(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in paths:
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"\0missing")
        h.update(b"\0")
    return h.hexdigest()[:16]


class Page(NamedTuple):
    body: bytes
    ctype: str
    cache: str = "no-store"
    small: bytes = b""  # gzipped


def app_files() -> list[Path]:
    return sorted(p for p in APP_DIR.rglob("*") if p.suffix in APP_TYPES and p.is_file())


def load_pages() -> dict[str, Page]:
    """URL path -> file. Read once, so an update on disk can't mix two versions; the server restarts for that."""
    pages = {}
    for file in app_files():
        name = file.relative_to(APP_DIR).as_posix()
        body, hashed = file.read_bytes(), name.startswith("assets/")
        pages["/" + ("" if name == "index.html" else name)] = Page(
            body,
            APP_TYPES[file.suffix],
            "private, max-age=31536000, immutable" if hashed else "no-store",
            b"" if file.suffix == ".png" else gzip.compress(body, mtime=0),
        )
    return pages


# ---- web server -------------------------------------------------------------------------------------------------
class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], dashboard: Dashboard, auth: Auth, names: list[str]):
        super().__init__(address, Handler)
        self.dashboard = dashboard
        self.auth = auth
        self.api = A.API(auth, A.Tokens(dashboard.state / A.TOKENS_FILE, auth.sign), dashboard.mcp, mask)
        self.hosts = {f"{n.lower()}:{self.server_address[1]}" for n in names if n}
        self.pages = load_pages()

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # HTTPServer's own looks up the host's name first, which can hang


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version = "agentdiner"
    sys_version = ""
    timeout = 15  # a client that stalls doesn't hold a thread

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("%s %s", self.address_string(), format % args)

    def reply(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        headers = {
            "Content-Type": ctype,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "Content-Security-Policy": CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin",
            **(extra or {}),
        }
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_page(self, page: Page) -> None:
        """A file of the page itself. It says nothing about the queue, so it needs no sign-in."""
        extra = {"Cache-Control": page.cache, "Vary": "Accept-Encoding"}
        body = page.body
        if page.small and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body, extra["Content-Encoding"] = page.small, "gzip"
        self.reply(200, body, page.ctype, extra)

    def json(self, code: int, data: dict) -> None:
        self.reply(code, json.dumps(data).encode(), "application/json")

    def host_ok(self) -> bool:
        """Only the configured names: a site that points its own DNS name here (rebinding) is refused."""
        if (self.headers.get("Host") or "").lower() in self.server.hosts:
            return True
        self.json(421, A.error(421, "Open the dashboard at its configured address."))
        return False

    def api(self) -> None:
        """Hand the request to the API, which checks the sign-in and the Origin."""
        if not self.host_ok():
            return
        if not urlsplit(self.path).path.startswith(f"{A.PREFIX}/"):
            # Most likely the page from before the app, still open. It shows this text; a 401 would sign it out.
            return self.json(404, {"error": "Not found. If this page was open during an update, reload it."})
        got = self.server.api.handle(
            self.server.dashboard, self.command, self.path, self.headers, self.rfile.read, self.client_address[0]
        )
        self.reply(got.status, json.dumps(got.data).encode(), "application/json", got.headers)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        page = self.server.pages.get(path)
        if not page and path not in OLD_APP:
            return self.api()
        if not self.host_ok():
            return
        if page:
            return self.send_page(page)
        self.reply(308, b"", "text/plain", {"Location": "/"})

    do_POST = do_PATCH = do_DELETE = api


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="agentdiner dashboard")
    ap.add_argument("--home", default=os.environ.get("CLAUDE_RUNNER_HOME", "/srv/claude-runner"))
    ap.add_argument("--host", help="listen here instead of [preview] host from local.toml (for trying it out)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    dashboard = Dashboard(Path(args.home))
    env_file = dashboard.home / "secrets" / "dashboard.env"
    env = R.read_env_file(env_file) if env_file.exists() else {}
    password, secret = env.get("DASHBOARD_PASSWORD", ""), env.get("DASHBOARD_SECRET", "")
    if len(password) < MIN_PASSWORD or len(secret) < 32:
        log.error("no usable password in %s: run runner/bin/install-dashboard.sh", env_file)
        return EXIT_CONFIG
    preview = dashboard.cfg.get("preview", {})
    host = args.host or preview.get("host")
    if not host:
        log.error('no address to listen on: set [preview] host = "<LAN IP>" in %s', dashboard.home / "local.toml")
        return EXIT_CONFIG
    port = int(dashboard.cfg.get("dashboard", {}).get("port", 18080))
    server = Server((host, port), dashboard, Auth(password, secret), [host, preview.get("link_host", "")])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("listening on http://%s:%d", host, port)
    while not dashboard.changed():
        dashboard.run_helpers(R.utcnow())
        time.sleep(10)
    with dashboard.adding:  # a runner is being added: its code is shown only once
        time.sleep(1)
    log.info("the code or settings changed: restarting")  # systemd starts it again
    server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
