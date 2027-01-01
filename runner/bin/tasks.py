"""Where queue tasks live. The runner reads and changes tasks only through a store with this interface, so the rest of
runner.py doesn't care which one is in use. Stdlib only.

A store returns tasks, comments and label events in the shape of `gh --json` (`author.login`, `labels[].name`,
`comments[]`, and events with `event`, `label.name`, `actor.login` and `created_at`), because the runner's trust and
lifecycle checks read that shape.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import names as N

log = logging.getLogger("runner")

STORES = ("github", "local")
ACTIVE_FILE = "task-store.json"  # in state/: the store in use. config.toml says which one it should be
DB_FILE = "tasks.db"  # in state/
LOCAL_START = 10_001  # local task numbers start here, clear of every issue number (branches and state files use them)
LOCAL_COMMENT_START = 10**15  # the same for comment ids: GitHub's stay far below
MOVED_MARK = N.mark("moved")  # in the comment left on an issue that moved to this server
COPIED_MARK = N.mark("copied")  # in a comment that carries local comments back to GitHub
STATUS_MARK = N.mark("status")  # runner.py's ISSUE_STATUS_MARKER
STATUS_MARKS = (STATUS_MARK, *(N.mark("status", old) for old in N.OLD_NAMES))
GITHUB_TEXT_MAX = 60_000  # GitHub refuses a body or comment over 65,536 characters
ISSUE_URL = re.compile(r"/issues/(\d+)$")
# Labels that approve or start something. They count only when the owner adds them, so a move never carries them over.
APPROVAL_LABELS = ("ready", "run-now", "allow-workflows", "approve-workflows", "approve-plan")
IMPORT_FIELDS = "number,title,body,author,labels,comments,createdAt,updatedAt,closedAt,state,stateReason,url"


def active_store(state: Path) -> str:
    """The store in use. A server that never switched has no file and uses GitHub."""
    try:
        store = json.loads((state / ACTIVE_FILE).read_text()).get("store")
    except FileNotFoundError:
        return "github"
    except (OSError, ValueError, AttributeError) as e:
        raise RuntimeError(f"can't read {state / ACTIVE_FILE}: {e}") from None
    if store not in STORES:
        raise RuntimeError(f"{state / ACTIVE_FILE} names an unknown task store")
    return store


def store_problem(cfg: dict, state: Path) -> str | None:
    """Why no task may start: config.toml asks for another store than the one in use."""
    want, have = cfg.get("tasks", {}).get("store", "github"), active_store(state)
    if want == have:
        return None
    return (
        f"config.toml asks for the {want!r} task store, but tasks are still in {have!r}. To move them, run on the "
        f"server: app/runner/bin/migrate-to-{want}.sh"
    )


class GitHubTasks:
    """Tasks are issues in the queue repo. Every call goes through the runner's `gh_json` (reads) and `gh_write` (writes,
    which honour --no-publish and defang mentions)."""

    kind = "github"

    def __init__(self, runner: Any):
        self.runner = runner

    @property
    def repo(self) -> str:
        return self.runner.queue_repo

    # ---- names -------------------------------------------------------------------------------------
    def url(self, number: int | str) -> str:
        return f"https://github.com/{self.repo}/issues/{number}"

    def ref(self, number: int | str) -> str:
        """How PR text and commits name a task."""
        return f"{self.repo}#{number}"

    def source(self, number: int | str) -> str:
        """Where a PR came from, for its description."""
        return f"queue issue {self.ref(number)}"

    def chat_started(self, number: int | str) -> dict[int, str]:
        return {}  # the chat needs local tasks

    # ---- reads -------------------------------------------------------------------------------------
    # best_effort: a failure is logged and gives an empty result instead of raising.
    def _read(self, *args: str, best_effort: bool) -> Any:
        return self.runner.gh_json(*args, check_ok=True) if best_effort else self.runner.gh_json(*args)

    def find(
        self,
        fields: str,
        *,
        label: str | None = None,
        state: str = "open",
        author: str | None = None,
        updated_since: str | None = None,
        limit: int = 1000,
        best_effort: bool = False,
    ) -> list[dict]:
        args = ["issue", "list", "-R", self.repo, "--state", state]
        if label:
            args += ["--label", label]
        if author:
            args += ["--author", author]
        if updated_since:
            args += ["--search", f"updated:>={updated_since}"]
        got = self._read(*args, "--json", fields, "--limit", str(limit), best_effort=best_effort)
        return got if isinstance(got, list) else []

    def view(self, number: int | str, fields: str, *, best_effort: bool = False) -> dict | None:
        return self._read("issue", "view", str(number), "-R", self.repo, "--json", fields, best_effort=best_effort)

    def events(self, number: int | str, *, best_effort: bool = False) -> list[dict]:
        """The label events, oldest first. Who added a label, and when, is what makes it an approval."""
        path = f"repos/{self.repo}/issues/{number}/events?per_page=100"
        return self._read("api", path, best_effort=best_effort) or []

    def all_events(self, number: int | str) -> list[dict]:
        """Every event of the issue: `events` stops at the first 100."""
        out: list[dict] = []
        page = 1
        while True:
            got = self._read(
                "api", f"repos/{self.repo}/issues/{number}/events?per_page=100&page={page}", best_effort=False
            )
            out += got or []
            if len(got or []) < 100:
                return out
            page += 1

    def last_edit(self, number: int | str) -> dict:
        """{body, lastEditedAt, editor{login}}: the text and who last changed it. Empty if it can't be read."""
        owner, name = self.repo.split("/")
        query = (
            "query($o:String!,$n:String!,$i:Int!){repository(owner:$o,name:$n){issue(number:$i)"
            "{body lastEditedAt editor{login}}}}"
        )
        args = ["-f", f"query={query}", "-f", f"o={owner}", "-f", f"n={name}", "-F", f"i={number}"]
        data = self._read("api", "graphql", *args, best_effort=True) or {}
        return ((data.get("data") or {}).get("repository") or {}).get("issue") or {}

    # ---- writes ------------------------------------------------------------------------------------
    # desc: what the log says. check=False: a failure is ignored.
    def _write(self, desc: str, *args: str, body: str | None = None, check: bool = True) -> str:
        kwargs: dict[str, Any] = {}
        if body is not None:
            kwargs["input"] = body
        if not check:
            kwargs["check"] = False
        return self.runner.gh_write(desc, *args, **kwargs)

    def create(
        self, title: str, body: str, *, labels: str = "", desc: str = "", check: bool = True
    ) -> tuple[int | None, str]:
        """File a task: (number, URL), or (None, "") when nothing was filed. `labels` is comma-separated."""
        args = ["issue", "create", "-R", self.repo, "--title", title]
        if labels:
            args += ["--label", labels]
        out = self._write(desc or "create issue", *args, "--body-file", "-", body=body, check=check)
        url = (out or "").strip()
        m = ISSUE_URL.search(url)
        return (int(m.group(1)) if m else None), url

    def edit(self, number: int | str, *, body: str, title: str = "", desc: str = "", check: bool = True) -> None:
        args = ["issue", "edit", str(number), "-R", self.repo, *(["--title", title] if title else [])]
        self._write(desc or f"edit #{number}", *args, "--body-file", "-", body=body, check=check)

    def label(self, number: int | str, *, add: str = "", remove: str = "", desc: str = "", check: bool = True) -> None:
        """Add and remove labels (comma-separated)."""
        args = ["issue", "edit", str(number), "-R", self.repo]
        if add:
            args += ["--add-label", add]
        if remove:
            args += ["--remove-label", remove]
        change = " ".join(f"{sign}{names}" for sign, names in (("+", add), ("-", remove)) if names)
        self._write(desc or f"label #{number} {change}", *args, check=check)

    def comment(self, number: int | str, body: str) -> None:
        args = ["issue", "comment", str(number), "-R", self.repo, "--body-file", "-"]
        self._write(f"comment on #{number}", *args, body=body)

    def add_status(self, number: int | str, body: str) -> int:
        """Post the status comment; its id is what `edit_comment` takes."""
        path = f"repos/{self.repo}/issues/{number}/comments"
        out = self._write(f"status comment on #{number}", "api", "-X", "POST", path, "-F", "body=@-", body=body)
        return json.loads(out)["id"]

    def edit_comment(self, number: int | str, comment_id: int | str, body: str) -> None:
        path = f"repos/{self.repo}/issues/comments/{comment_id}"
        self._write(f"update status on #{number}", "api", "-X", "PATCH", path, "-F", "body=@-", body=body)

    def close(self, number: int | str, reason: str = "", *, desc: str = "", check: bool = True) -> None:
        """`reason`: "completed" or "not planned"."""
        args = ["issue", "close", str(number), "-R", self.repo]
        if reason:
            args += ["--reason", reason]
        self._write(desc or f"close #{number}", *args, check=check)

    def reopen(self, number: int | str) -> None:
        self._write(f"reopen #{number}", "issue", "reopen", str(number), "-R", self.repo)

    def pin(self, number: int | str, *, desc: str = "") -> None:
        self._write(desc or f"pin #{number}", "issue", "pin", str(number), "-R", self.repo, check=False)

    def ensure_label(self, name: str, color: str, description: str, *, desc: str = "") -> None:
        args = ["label", "create", name, "-R", self.repo, "--color", color, "--description", description, "--force"]
        self._write(desc or f"{name} label", *args, check=False)


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
    number INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'OPEN',
    state_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT,
    version INTEGER NOT NULL DEFAULT 1,        -- counts edits of the title and body
    github_url TEXT NOT NULL DEFAULT '',       -- the issue it was imported from or moved to
    moved_to INTEGER,                          -- a local task that became this GitHub issue
    changed INTEGER NOT NULL DEFAULT 0,        -- changed here since it was imported
    seen_comment INTEGER NOT NULL DEFAULT 0,   -- the newest comment and event the owner has seen
    seen_event INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS labels (number INTEGER NOT NULL, name TEXT NOT NULL, PRIMARY KEY (number, name));
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY,
    number INTEGER NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    on_github INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS comments_by_task ON comments (number, id);
CREATE TABLE IF NOT EXISTS events (            -- append-only: who did what, and when
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    event TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_task ON events (number, id);
CREATE TRIGGER IF NOT EXISTS events_keep_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_keep_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TABLE IF NOT EXISTS pr_comments (       -- the owner's feedback on a project PR, written in the dashboard
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pr_comments_by_pr ON pr_comments (repo, number, id);
CREATE TABLE IF NOT EXISTS pr_actions (        -- what the owner asked for on a project PR; the runner does it
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    kind TEXT NOT NULL,                        -- comment, hold, unhold or merge
    actor TEXT NOT NULL,
    sha TEXT NOT NULL DEFAULT '',              -- merge: the commit the owner saw
    force INTEGER NOT NULL DEFAULT 0,          -- merge: also when not everything is green
    comment INTEGER NOT NULL DEFAULT 0,        -- comment: its pr_comments row
    status TEXT NOT NULL DEFAULT 'pending',    -- then running, then done, failed or unsure (it needs `force`)
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS pr_actions_by_pr ON pr_actions (repo, number, id);
CREATE TABLE IF NOT EXISTS chat_messages (     -- the owner's comments that `runner.py --chat` answers
    comment INTEGER PRIMARY KEY,
    number INTEGER NOT NULL,
    run INTEGER NOT NULL DEFAULT 0             -- the chat run that answered it; 0 while it waits
);
CREATE TABLE IF NOT EXISTS chat_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    upto INTEGER NOT NULL,                     -- the newest message it answers
    status TEXT NOT NULL DEFAULT 'running',    -- then done, failed (it said so in a reply) or stopped (no reply)
    log TEXT NOT NULL,                         -- its folder in logs/
    reply INTEGER NOT NULL DEFAULT 0,          -- the comment with the answer
    offer TEXT NOT NULL DEFAULT '',            -- the next step it offers, one of CHAT_OFFERS
    session TEXT NOT NULL DEFAULT '',          -- the Claude session, to go on with
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS chat_runs_by_task ON chat_runs (number, id);
CREATE TABLE IF NOT EXISTS chat_starts (       -- work the owner asked for in a message; the runner starts it
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    comment INTEGER NOT NULL,                  -- the owner's message
    kind TEXT NOT NULL,                        -- now or queue
    sha TEXT NOT NULL,                         -- runner.issue_digest() of the task's text at that time
    status TEXT NOT NULL DEFAULT 'pending',    -- then done, undone (by the owner) or dropped (not allowed any more)
    event INTEGER NOT NULL DEFAULT 0,          -- done: the event of the `ready` label it added
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS chat_starts_by_task ON chat_starts (number, id);
CREATE TABLE IF NOT EXISTS rule_requests (     -- egress rules the owner wants in the settings; the runner opens the PR
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,                        -- '' = for all repos
    rule TEXT NOT NULL,
    actor TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',    -- then running, then done or failed
    message TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',              -- the PR
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS egress_asks (       -- addresses that a task's runs were refused, and what the owner said
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    address TEXT NOT NULL,                     -- the rule that allows it, if it can have one
    private INTEGER NOT NULL DEFAULT 0,        -- on a private network: the owner can't allow it here
    status TEXT NOT NULL DEFAULT 'open',       -- or allowed or ignored
    actor TEXT NOT NULL DEFAULT '',            -- who decided
    asked_at TEXT NOT NULL,                    -- the last time
    decided_at TEXT,
    UNIQUE (number, address)
);
CREATE TABLE IF NOT EXISTS egress_urls (       -- the full addresses of some of these requests, the newest last
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number INTEGER NOT NULL,
    address TEXT NOT NULL,                     -- as in egress_asks
    method TEXT NOT NULL,
    url TEXT NOT NULL,
    cut INTEGER NOT NULL DEFAULT 0,            -- it was longer
    UNIQUE (number, address, method, url)
);
CREATE TABLE IF NOT EXISTS pr_seen (           -- project PRs the owner opened in the dashboard
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    sha TEXT NOT NULL,                         -- the head commit at that time
    seen_at TEXT NOT NULL,
    PRIMARY KEY (repo, number)
);
"""
# 2: pr_comments and pr_actions. 3: chat_messages and chat_runs. 4: chat_starts. 5: pr_seen. 6: rule_requests. 7: egress_asks
# 8: egress_urls
SCHEMA_VERSION = 8
EGRESS_ASKS_MAX = 50  # per task: an agent chooses the addresses
EGRESS_URLS_MAX = 5  # per address
PR_ACTIONS = ("comment", "hold", "unhold", "merge")
CHAT_OFFERS = ("run_now", "queue", "close")  # buttons of the task page
CHAT_STARTS = ("now", "queue")
NOT_STARTABLE = ("in-progress", "needs-user")  # labels of a task that a message can't start


class Conflict(Exception):
    """The task's text changed since the caller read it."""


def stamp() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def names(labels: str) -> list[str]:
    return [n for n in (x.strip() for x in labels.split(",")) if n]


class LocalTasks:
    """Tasks are rows in a SQLite file on the server.

    `actor` is who every write of this process is recorded as: the owner in the dashboard, the bot in the runner. The
    runner's trust checks read it from the events, as they read GitHub's, so it is never taken from a request.
    """

    kind = "local"

    def __init__(self, path: Path, *, owner: str, bot: str, actor: str, readonly: bool = False, create: bool = False):
        self.path, self.owner, self.bot, self.actor, self.readonly = Path(path), owner, bot, actor, readonly
        if create and not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        if not self.path.exists():
            raise RuntimeError(
                f"the task database {self.path} is missing. Backups are in {self.path.parent / 'backups'}"
            )
        with self._db(write=not readonly) as db:
            if not readonly:
                db.execute("PRAGMA journal_mode = WAL")
                found = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone()
                if not found or self._version(db) < SCHEMA_VERSION:
                    db.executescript(SCHEMA)
                    db.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))
            if self._version(db) > SCHEMA_VERSION:
                raise RuntimeError(f"{self.path} was written by a newer version of agentdiner")

    @staticmethod
    def _version(db: sqlite3.Connection) -> int:
        row = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
        return int(row[0]) if row else 0

    @contextlib.contextmanager
    def _db(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        """A connection for one operation. The runner and the dashboard's threads each open their own."""
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous = FULL")
            yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def _change(self) -> Iterator[sqlite3.Connection]:
        """One transaction: all of a change is saved, or none of it."""
        with self._db(write=True) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def _skip(self, desc: str) -> bool:
        log.info("[no-publish] would %s" if self.readonly else "%s", desc)
        return self.readonly

    # ---- names -------------------------------------------------------------------------------------
    def url(self, number: int | str) -> str:
        """Its page in the dashboard, without the server's address."""
        return f"#/task/{number}"

    def ref(self, number: int | str) -> str:
        """PRs can be public: no address, and no `#`, which GitHub would link to an unrelated issue."""
        return f"queue task {number}"

    def source(self, number: int | str) -> str:
        return self.ref(number)

    # ---- reads -------------------------------------------------------------------------------------
    @staticmethod
    def _login(name: str) -> dict:
        return {"login": name}

    def _shape(self, db: sqlite3.Connection, row: sqlite3.Row, fields: set[str]) -> dict:
        """The task as `gh --json <fields>` would print it."""
        n = row["number"]
        out: dict[str, Any] = {
            "number": n,
            "title": row["title"],
            "body": row["body"],
            "author": self._login(row["author"]),
            "state": row["state"],
            "stateReason": row["state_reason"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "closedAt": row["closed_at"],
            "url": self.url(n),
            "version": row["version"],
            "githubUrl": row["github_url"],
        }
        if "labels" in fields:
            got = db.execute("SELECT name FROM labels WHERE number = ? ORDER BY name", (n,))
            out["labels"] = [{"name": r["name"]} for r in got]
        if "comments" in fields:
            out["comments"] = [
                {
                    "id": r["id"],
                    "author": self._login(r["author"]),
                    "body": r["body"],
                    "createdAt": r["created_at"],
                    "updatedAt": r["updated_at"],
                    "url": f"{self.url(n)}#issuecomment-{r['id']}",
                }
                for r in db.execute("SELECT * FROM comments WHERE number = ? ORDER BY created_at, id", (n,))
            ]
        return {k: out[k] for k in fields}

    def find(
        self,
        fields: str,
        *,
        label: str | None = None,
        state: str = "open",
        author: str | None = None,
        updated_since: str | None = None,
        limit: int = 1000,
        best_effort: bool = False,
    ) -> list[dict]:
        where, args = ["1"], []
        if state != "all":
            where.append("state = ?")
            args.append(state.upper())
        if label:
            where.append("number IN (SELECT number FROM labels WHERE name = ?)")
            args.append(label)
        if author:
            where.append("lower(author) = lower(?)")
            args.append(author)
        if updated_since:
            where.append("updated_at >= ?")
            args.append(updated_since)
        sql = f"SELECT * FROM tasks WHERE {' AND '.join(where)} ORDER BY created_at DESC, number DESC LIMIT ?"
        try:
            with self._db() as db:
                return [self._shape(db, r, set(names(fields))) for r in db.execute(sql, (*args, limit)).fetchall()]
        except sqlite3.Error as e:
            if not best_effort:
                raise
            log.warning("tasks not read: %s", e)
            return []

    def view(self, number: int | str, fields: str, *, best_effort: bool = False) -> dict | None:
        try:
            with self._db() as db:
                row = db.execute("SELECT * FROM tasks WHERE number = ?", (int(number),)).fetchone()
                if row:
                    return self._shape(db, row, set(names(fields)))
        except sqlite3.Error as e:
            if not best_effort:
                raise
            log.warning("task %s not read: %s", number, e)
            return None
        if not best_effort:
            raise KeyError(f"there is no task {number}")
        return None

    def events(self, number: int | str, *, best_effort: bool = False) -> list[dict]:
        try:
            with self._db() as db:
                got = db.execute(
                    "SELECT * FROM events WHERE number = ? ORDER BY created_at, id", (int(number),)
                ).fetchall()
        except sqlite3.Error as e:
            if not best_effort:
                raise
            log.warning("events of task %s not read: %s", number, e)
            return []
        return [
            {
                "id": r["id"],
                "event": r["event"],
                "label": {"name": r["label"]},
                "actor": self._login(r["actor"]),
                "created_at": r["created_at"],
            }
            for r in got
        ]

    def last_edit(self, number: int | str) -> dict:
        return {}  # only the GitHub digest is read this way

    # ---- writes ------------------------------------------------------------------------------------
    def _event(self, db: sqlite3.Connection, number: int, event: str, label: str = "") -> None:
        db.execute(
            "INSERT INTO events (number, event, label, actor, created_at) VALUES (?, ?, ?, ?, ?)",
            (number, event, label, self.actor, stamp()),
        )

    @staticmethod
    def _touch(db: sqlite3.Connection, number: int) -> None:
        done = db.execute("UPDATE tasks SET updated_at = ?, changed = 1 WHERE number = ?", (stamp(), number))
        if not done.rowcount:
            raise KeyError(f"there is no task {number}")

    def _set_labels(self, db: sqlite3.Connection, number: int, add: list[str], remove: list[str]) -> None:
        for name in remove:
            if db.execute("DELETE FROM labels WHERE number = ? AND name = ?", (number, name)).rowcount:
                self._event(db, number, "unlabeled", name)
        for name in add:  # one that is already there makes no event, as on GitHub
            if db.execute("INSERT OR IGNORE INTO labels VALUES (?, ?)", (number, name)).rowcount:
                self._event(db, number, "labeled", name)

    def create(
        self, title: str, body: str, *, labels: str = "", desc: str = "", check: bool = True
    ) -> tuple[int | None, str]:
        if self._skip(desc or f"create task: {title[:80]}"):
            return None, ""
        with self._change() as db:
            top = db.execute("SELECT max(number) FROM tasks").fetchone()[0] or 0
            n, now = max(LOCAL_START, top + 1), stamp()
            db.execute(
                "INSERT INTO tasks (number, title, body, author, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (n, title, body, self.actor, now, now),
            )
            self._set_labels(db, n, names(labels), [])
        return n, self.url(n)

    def edit(
        self,
        number: int | str,
        *,
        body: str,
        title: str = "",
        desc: str = "",
        check: bool = True,
        version: int | None = None,
    ) -> None:
        """`version`: the one the caller read. Raises Conflict when the text has changed since."""
        if self._skip(desc or f"edit task {number}"):
            return
        n = int(number)
        with self._change() as db:
            self._touch(db, n)
            row = db.execute("SELECT title, version FROM tasks WHERE number = ?", (n,)).fetchone()
            if version is not None and version != row["version"]:
                raise Conflict(f"task {n} was changed in the meantime")
            db.execute(
                "UPDATE tasks SET title = ?, body = ?, version = version + 1 WHERE number = ?",
                (title or row["title"], body, n),
            )
            self._event(db, n, "edited")

    def label(self, number: int | str, *, add: str = "", remove: str = "", desc: str = "", check: bool = True) -> None:
        if self._skip(desc or f"label task {number} +[{add}] -[{remove}]"):
            return
        with self._change() as db:
            self._touch(db, int(number))
            self._set_labels(db, int(number), names(add), names(remove))

    def _add_comment(self, db: sqlite3.Connection, number: int, body: str) -> int:
        top = db.execute("SELECT max(id) FROM comments").fetchone()[0] or 0
        cid, now = max(LOCAL_COMMENT_START, top + 1), stamp()
        db.execute(
            "INSERT INTO comments (id, number, author, body, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (cid, number, self.actor, body, now, now),
        )
        return cid

    def _comment(self, number: int, body: str, touch: bool, ask: bool = False) -> int:
        with self._change() as db:
            if touch:
                self._touch(db, number)
            cid = self._add_comment(db, number, body)
            if ask:
                db.execute("INSERT INTO chat_messages (comment, number) VALUES (?, ?)", (cid, number))
        return cid

    def comment(self, number: int | str, body: str) -> None:
        if not self._skip(f"comment on task {number}"):
            self._comment(int(number), body, touch=True)

    # ---- chat --------------------------------------------------------------------------------------
    def ask(self, number: int, body: str) -> None:
        """A comment that `runner.py --chat` answers."""
        if not self._skip(f"message on task {number}"):
            self._comment(number, body, touch=True, ask=True)

    def next_chat(self) -> dict | None:
        """The task whose message has waited longest: {number, upto (its newest message), since}. All its waiting
        messages get one reply."""
        with self._db() as db:
            row = db.execute(
                "SELECT m.number, max(m.comment) AS upto, min(c.created_at) AS since FROM chat_messages m "
                "JOIN comments c ON c.id = m.comment WHERE m.run = 0 GROUP BY m.number ORDER BY min(m.comment) LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def chat_messages(self, number: int = 0, *, waiting: bool = False, best_effort: bool = False) -> set[int]:
        """The ids of the comments that went to the chat."""
        sql = "SELECT comment FROM chat_messages WHERE (:n = 0 OR number = :n) AND (NOT :waiting OR run = 0)"
        try:
            with self._db() as db:
                return {r["comment"] for r in db.execute(sql, {"n": number, "waiting": waiting})}
        except sqlite3.Error as e:  # a dry run may read a database from before this table
            if not best_effort:
                raise
            log.warning("chat messages not read: %s", e)
            return set()

    def start_chat(self, number: int, upto: int, log_id: str) -> int:
        with self._change() as db:
            got = db.execute(
                "INSERT INTO chat_runs (number, upto, log, started_at) VALUES (?, ?, ?, ?)",
                (number, upto, log_id, stamp()),
            )
            return got.lastrowid or 0

    def finish_chat(
        self,
        run: int,
        status: str,
        *,
        body: str = "",
        offer: str = "",
        session: str = "",
        start: tuple[str, str, int] | None = None,
        cancel: bool = False,
    ) -> int:
        """End a chat run. With a `body`, that is the reply and its messages are answered; without one they wait on.
        `start`: (now or queue, the digest of the task's text, the owner's message that asked for it). `cancel`: work
        that was about to start doesn't."""
        if offer and offer not in CHAT_OFFERS:
            raise ValueError(f"can't offer {offer!r}")
        if start and start[0] not in CHAT_STARTS:
            raise ValueError(f"can't start {start[0]!r}")
        with self._change() as db:
            row = db.execute("SELECT number, upto FROM chat_runs WHERE id = ?", (run,)).fetchone()
            reply = 0
            if body:
                self._touch(db, row["number"])
                reply = self._add_comment(db, row["number"], body)
                db.execute(
                    "UPDATE chat_messages SET run = ? WHERE number = ? AND comment <= ? AND run = 0",
                    (run, row["number"], row["upto"]),
                )
            db.execute(
                "UPDATE chat_runs SET status = ?, reply = ?, offer = ?, session = ?, finished_at = ? WHERE id = ?",
                (status, reply, offer, session, stamp(), run),
            )
            if start or cancel:
                self._undo_start(db, row["number"])
            if start:
                db.execute(
                    "INSERT INTO chat_starts (number, comment, kind, sha, created_at) VALUES (?, ?, ?, ?, ?)",
                    (row["number"], start[2], start[0], start[1], stamp()),
                )
        return reply

    def offered(self, number: int) -> str:
        """The button under the newest reply. It is about the task as it was: it goes once the task has moved on."""
        replied = next((r for r in self.chat_runs(number) if r["reply"]), None)
        if not replied or any(e["created_at"] > replied["finished_at"] for e in self.events(number)):
            return ""
        return replied["offer"]

    # ---- work that a message starts ----------------------------------------------------------------
    @staticmethod
    def _undo_start(db: sqlite3.Connection, number: int) -> bool:
        sql = "UPDATE chat_starts SET status = 'undone', finished_at = ? WHERE number = ? AND status = 'pending'"
        return db.execute(sql, (stamp(), number)).rowcount > 0

    def undo_start(self, number: int) -> bool:
        """The owner doesn't want it after all. False if nothing was about to start (any more)."""
        with self._change() as db:
            return self._undo_start(db, number)

    def pending_start(self, number: int) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM chat_starts WHERE number = ? AND status = 'pending'", (number,)).fetchone()
        return dict(row) if row else None

    def due_starts(self, after_s: int) -> list[dict]:
        """Work to start: asked for at least `after_s` seconds ago, and no newer message waits, as it may say stop."""
        until = (dt.datetime.now(dt.UTC) - dt.timedelta(seconds=after_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        sql = (
            "SELECT * FROM chat_starts s WHERE status = 'pending' AND created_at <= ? AND NOT EXISTS "
            "(SELECT 1 FROM chat_messages m WHERE m.number = s.number AND m.run = 0) ORDER BY id"
        )
        with self._db() as db:
            return [dict(r) for r in db.execute(sql, (until,))]

    def apply_start(self, start: int, digest: Callable[[dict], str]) -> str:
        """Queue the task the way the page's buttons do, if the owner's message still stands. Returns "" (done, or
        undone or answered meanwhile), or why it was dropped: text or state."""
        with self._change() as db:
            row = db.execute(
                "SELECT s.*, t.title, t.body, t.state, c.author FROM chat_starts s JOIN tasks t ON t.number = s.number "
                "LEFT JOIN comments c ON c.id = s.comment AND c.number = s.number "
                "WHERE s.id = ? AND s.status = 'pending' AND NOT EXISTS "
                "(SELECT 1 FROM chat_messages m WHERE m.number = s.number AND m.run = 0)",
                (start,),
            ).fetchone()
            if not row:
                return ""
            n = row["number"]
            labels = {r["name"] for r in db.execute("SELECT name FROM labels WHERE number = ?", (n,))}
            why, event = "", 0
            if (row["author"] or "").lower() != self.owner.lower() or row["state"] != "OPEN":
                why = "state"
            elif labels & set(NOT_STARTABLE):
                why = "state"
            elif digest({"title": row["title"], "body": row["body"]}) != row["sha"]:
                why = "text"
            else:
                extra = ["run-now"] if row["kind"] == "now" else []
                self._touch(db, n)
                self._set_labels(db, n, ["ready", *extra], ["ready", "done", *extra])  # newer than the last run's
                event = db.execute(
                    "SELECT max(id) FROM events WHERE number = ? AND event = 'labeled' AND label = 'ready'", (n,)
                ).fetchone()[0]
            db.execute(
                "UPDATE chat_starts SET status = ?, event = ?, finished_at = ? WHERE id = ?",
                ("dropped" if why else "done", event, stamp(), start),
            )
        return why

    def chat_started(self, number: int | str) -> dict[int, str]:
        """What the owner started by message: the event of the `ready` label, and the digest of the text it was for.
        This record is the approval. The label alone, which the bot adds, is none."""
        sql = "SELECT event, sha FROM chat_starts WHERE number = ? AND status = 'done'"
        try:
            with self._db() as db:
                return {r["event"]: r["sha"] for r in db.execute(sql, (int(number),))}
        except sqlite3.Error as e:  # a dry run may read a database from before this table
            log.warning("work started by message on task %s not read: %s", number, e)
            return {}

    def chat_runs(self, number: int = 0, *, status: str = "", since: str = "") -> list[dict]:
        """Chat runs, newest first. `since`: started at this time (as stamp() writes it) or later."""
        sql = (
            "SELECT * FROM chat_runs WHERE (:n = 0 OR number = :n) AND (:status = '' OR status = :status) "
            "AND started_at >= :since ORDER BY id DESC"
        )
        with self._db() as db:
            return [dict(r) for r in db.execute(sql, {"n": number, "status": status, "since": since})]

    def add_status(self, number: int | str, body: str) -> int:
        return 0 if self._skip(f"status comment on task {number}") else self._comment(int(number), body, touch=False)

    def edit_comment(self, number: int | str, comment_id: int | str, body: str) -> None:
        if self._skip(f"update status on task {number}"):
            return
        with self._change() as db:
            done = db.execute(
                "UPDATE comments SET body = ?, updated_at = ? WHERE id = ? AND number = ? AND lower(author) = lower(?)",
                (body, stamp(), int(comment_id), int(number), self.actor),
            )
            if not done.rowcount:
                raise KeyError(f"task {number} has no such comment by {self.actor}")

    def _set_state(self, number: int, state: str, reason: str) -> None:
        with self._change() as db:
            self._touch(db, number)
            if db.execute("SELECT state FROM tasks WHERE number = ?", (number,)).fetchone()["state"] == state:
                return
            db.execute(
                "UPDATE tasks SET state = ?, state_reason = ?, closed_at = ? WHERE number = ?",
                (state, reason, stamp() if state == "CLOSED" else None, number),
            )
            self._event(db, number, "closed" if state == "CLOSED" else "reopened")

    def close(self, number: int | str, reason: str = "", *, desc: str = "", check: bool = True) -> None:
        if not self._skip(desc or f"close task {number}"):
            self._set_state(int(number), "CLOSED", (reason or "completed").upper().replace(" ", "_"))

    def reopen(self, number: int | str) -> None:
        if not self._skip(f"reopen task {number}"):
            self._set_state(int(number), "OPEN", "REOPENED")

    def pin(self, number: int | str, *, desc: str = "") -> None:
        pass  # GitHub only: the dashboard shows its own lists

    def ensure_label(self, name: str, color: str, description: str, *, desc: str = "") -> None:
        pass  # a label needs no setting up here

    # ---- unread ------------------------------------------------------------------------------------
    def unread(self) -> set[int]:
        """Tasks with an answer from the bot, or one it handed over or closed, that the owner hasn't opened since."""
        sql = """
            SELECT number FROM tasks t WHERE EXISTS (
                SELECT 1 FROM comments c WHERE c.number = t.number AND c.id > t.seen_comment
                AND lower(c.author) = lower(:bot)
                AND NOT EXISTS (SELECT 1 FROM json_each(:status_marks) m WHERE instr(c.body, m.value))
            ) OR EXISTS (
                SELECT 1 FROM events e WHERE e.number = t.number AND e.id > t.seen_event
                AND lower(e.actor) = lower(:bot)
                AND (e.event = 'closed' OR e.event = 'labeled' AND e.label IN ('review', 'blocked'))
            )"""
        with self._db() as db:
            args = {"bot": self.bot, "status_marks": json.dumps(STATUS_MARKS)}
            return {r["number"] for r in db.execute(sql, args)}

    def mark_seen(self, number: int, comment: int, event: int) -> None:
        """The owner has seen the task up to this comment and event (not later ones, which came in meanwhile)."""
        if self._skip(f"mark task {number} as seen"):
            return
        with self._change() as db:
            db.execute(
                "UPDATE tasks SET seen_comment = max(seen_comment, ?), seen_event = max(seen_event, ?) WHERE number = ?",
                (comment, event, number),
            )

    # ---- project PRs -------------------------------------------------------------------------------
    def prs_seen(self) -> dict[tuple[str, int], str]:
        """The PRs the owner has opened in the dashboard, each with its head commit at that time."""
        with self._db() as db:
            return {(r["repo"], r["number"]): r["sha"] for r in db.execute("SELECT repo, number, sha FROM pr_seen")}

    def mark_pr_seen(self, repo: str, number: int, sha: str) -> None:
        """The owner has opened this PR while `sha` was its head commit."""
        if self._skip(f"mark {repo}#{number} as seen"):
            return
        with self._change() as db:
            db.execute("INSERT OR REPLACE INTO pr_seen VALUES (?, ?, ?, ?)", (repo, number, sha, stamp()))

    def pr_comments(self, repo: str, *, best_effort: bool = False) -> dict[int, list[dict]]:
        """The owner's dashboard comments on the PRs of `repo`, by PR number, as `gh pr --json comments` has them."""
        out: dict[int, list[dict]] = {}
        try:
            with self._db() as db:
                rows = db.execute("SELECT * FROM pr_comments WHERE repo = ? ORDER BY id", (repo,)).fetchall()
        except sqlite3.Error as e:  # a dry run may read a database from before this table
            if not best_effort:
                raise
            log.warning("comments on PRs of %s not read: %s", repo, e)
            return out
        for r in rows:
            out.setdefault(r["number"], []).append(
                {
                    "id": r["id"],
                    "author": self._login(r["author"]),
                    "body": r["body"],
                    "createdAt": r["created_at"],
                    "dashboard": True,
                }
            )
        return out

    def request_pr_action(
        self, repo: str, number: int, kind: str, *, sha: str = "", force: bool = False, body: str = ""
    ) -> int:
        """Ask the runner to do this on a PR. Raises Conflict while the same request, or a merge, is still open."""
        if kind not in PR_ACTIONS or self.readonly:
            raise ValueError(f"can't ask for {kind!r}")
        with self._change() as db:
            same = "SELECT 1 FROM pr_actions WHERE repo = ? AND number = ? AND status IN ('pending', 'running')"
            if kind != "comment":
                same += " AND kind != 'comment'"
                if db.execute(same, (repo, number)).fetchone():
                    raise Conflict(f"{repo}#{number} has a request that isn't finished")
            comment, now = 0, stamp()
            if kind == "comment":
                got = db.execute(
                    "INSERT INTO pr_comments (repo, number, author, body, created_at) VALUES (?, ?, ?, ?, ?)",
                    (repo, number, self.actor, body, now),
                )
                comment = got.lastrowid or 0
            got = db.execute(
                "INSERT INTO pr_actions (repo, number, kind, actor, sha, force, comment, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (repo, number, kind, self.actor, sha, int(force), comment, now),
            )
            return got.lastrowid or 0

    def pr_actions(self, *, status: str = "", repo: str = "", number: int = 0, limit: int = 200) -> list[dict]:
        """Requests, newest first."""
        sql = (
            "SELECT * FROM pr_actions WHERE (:status = '' OR status = :status) "
            "AND (:repo = '' OR repo = :repo AND number = :number) ORDER BY id DESC LIMIT :limit"
        )
        with self._db() as db:
            args = {"status": status, "repo": repo, "number": number, "limit": limit}
            return [dict(r) for r in db.execute(sql, args)]

    def next_pr_action(self) -> dict | None:
        """Take the oldest open request, with its comment's text. It is `running` until finish_pr_action."""
        with self._change() as db:
            row = db.execute(
                "SELECT a.*, coalesce(c.body, '') AS body FROM pr_actions a LEFT JOIN pr_comments c ON c.id = a.comment "
                "WHERE a.status = 'pending' ORDER BY a.id LIMIT 1"
            ).fetchone()
            if row:
                db.execute("UPDATE pr_actions SET status = 'running' WHERE id = ?", (row["id"],))
            return dict(row) if row else None

    def finish_pr_action(self, action_id: int, status: str, message: str) -> None:
        with self._change() as db:
            db.execute(
                "UPDATE pr_actions SET status = ?, message = ?, finished_at = ? WHERE id = ?",
                (status, message, stamp(), action_id),
            )

    # ---- egress rules for the settings ---------------------------------------------------------------
    def request_rule(self, repo: str, rule: str) -> int:
        """Ask the runner for a PR that adds this egress rule. `repo` is empty for all of them."""
        if self.readonly:
            raise ValueError("read-only")
        with self._change() as db:
            same = "SELECT 1 FROM rule_requests WHERE repo = ? AND rule = ? AND status IN ('pending', 'running')"
            if db.execute(same, (repo, rule)).fetchone():
                raise Conflict(f"{rule} has a request that isn't finished")
            got = db.execute(
                "INSERT INTO rule_requests (repo, rule, actor, created_at) VALUES (?, ?, ?, ?)",
                (repo, rule, self.actor, stamp()),
            )
            return got.lastrowid or 0

    def rule_requests(self, *, status: str = "", limit: int = 200) -> list[dict]:
        """Requests, newest first."""
        with self._db() as db:
            sql = "SELECT * FROM rule_requests WHERE (:status = '' OR status = :status) ORDER BY id DESC LIMIT :limit"
            return [dict(r) for r in db.execute(sql, {"status": status, "limit": limit})]

    def next_rule_request(self) -> dict | None:
        """Take the oldest open request. It is `running` until finish_rule_request."""
        with self._change() as db:
            row = db.execute("SELECT * FROM rule_requests WHERE status = 'pending' ORDER BY id LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE rule_requests SET status = 'running' WHERE id = ?", (row["id"],))
            return dict(row) if row else None

    def finish_rule_request(self, request_id: int, status: str, message: str, url: str = "") -> None:
        with self._change() as db:
            db.execute(
                "UPDATE rule_requests SET status = ?, message = ?, url = ?, finished_at = ? WHERE id = ?",
                (status, message, url, stamp(), request_id),
            )

    # ---- addresses that a task's runs were refused ----------------------------------------------------
    def note_refused(self, number: int, found: Iterable[tuple[str, bool, Iterable[tuple[str, str, bool]]]]) -> None:
        """(address, on a private network, the full addresses: method, URL, cut off). What the owner decided about one stays, unless it turns out to be on a private
        network: the gate only looks that up for a name that is allowed."""
        if self.readonly or not found:
            return
        with self._change() as db:
            known = {r[0] for r in db.execute("SELECT address FROM egress_asks WHERE number = ?", (number,))}
            for address, private, urls in found:
                if address not in known and len(known) >= EGRESS_ASKS_MAX:
                    continue
                known.add(address)
                db.execute(
                    "INSERT INTO egress_asks (number, address, private, asked_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (number, address) DO UPDATE SET private = max(private, excluded.private), "
                    "asked_at = excluded.asked_at, "
                    "status = CASE WHEN excluded.private AND status = 'allowed' THEN 'open' ELSE status END",
                    (number, address, int(private), stamp()),
                )
                db.executemany(
                    "INSERT OR REPLACE INTO egress_urls (number, address, method, url, cut) VALUES (?, ?, ?, ?, ?)",
                    [(number, address, method, url, int(cut)) for method, url, cut in urls],
                )
                db.execute(
                    "DELETE FROM egress_urls WHERE number = ? AND address = ? AND id NOT IN (SELECT id FROM egress_urls "
                    "WHERE number = ? AND address = ? ORDER BY id DESC LIMIT ?)",
                    (number, address, number, address, EGRESS_URLS_MAX),
                )

    def egress_asks(self, number: int) -> list[dict]:
        """In the order in which they came up. `urls`: the newest first."""
        with self._db() as db:
            asks = [dict(r) for r in db.execute("SELECT * FROM egress_asks WHERE number = ? ORDER BY id", (number,))]
            if asks and self._version(db) >= 8:  # not in a file that only the older runner has written so far
                urls = db.execute("SELECT * FROM egress_urls WHERE number = ? ORDER BY id DESC", (number,)).fetchall()
            else:
                urls = []
            keys = ("method", "url", "cut")
            return [
                {**a, "urls": [{k: u[k] for k in keys} for u in urls if u["address"] == a["address"]]} for a in asks
            ]

    def decide_address(self, number: int, ask_id: int, status: str) -> None:
        if self.readonly or status not in ("open", "allowed", "ignored"):
            raise ValueError(status)
        with self._change() as db:
            db.execute(
                "UPDATE egress_asks SET status = ?, actor = ?, decided_at = ? WHERE number = ? AND id = ?",
                (status, self.actor, stamp(), number, ask_id),
            )

    def allow_page(self, number: int, ask_id: int, rule: str) -> None:
        """Allow only this part of the address `ask_id`. The rest of it isn't decided: it comes back when a run asks for it
        again."""
        if self.readonly:
            raise ValueError(rule)
        with self._change() as db:
            db.execute(
                "INSERT INTO egress_asks (number, address, status, actor, asked_at, decided_at) "
                "SELECT number, ?, 'allowed', ?, asked_at, ? FROM egress_asks WHERE number = ? AND id = ? "
                "ON CONFLICT (number, address) DO UPDATE SET status = 'allowed', actor = excluded.actor, "
                "decided_at = excluded.decided_at",
                (rule, self.actor, stamp(), number, ask_id),
            )
            db.execute(
                "DELETE FROM egress_urls WHERE number = ? AND address = (SELECT address FROM egress_asks WHERE id = ?)",
                (number, ask_id),
            )
            db.execute("DELETE FROM egress_asks WHERE number = ? AND id = ? AND address != ?", (number, ask_id, rule))

    def allowed_addresses(self, number: int) -> list[str]:
        """What the owner allowed for this task."""
        return [
            a["address"]
            for a in self.egress_asks(number)
            if a["status"] == "allowed" and not a["private"] and a["actor"].lower() == self.owner.lower()
        ]

    # ---- backups -----------------------------------------------------------------------------------
    def backup(self, folder: Path, day: str, keep: int = 14) -> Path | None:
        """A copy for `day` (YYYY-MM-DD), once a day; the newest `keep` stay. None if today's is already there."""
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / f"tasks-{day}.db"
        if self.readonly or target.exists():
            return None
        tmp = target.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with self._db() as db, contextlib.closing(sqlite3.connect(tmp)) as out:
            db.backup(out)
        tmp.replace(target)
        for old in sorted(folder.glob("tasks-*.db"))[:-keep]:
            old.unlink()
        return target

    def export_lines(self) -> str:
        """Every task as one JSON object per line, readable without this code."""
        fields = "number,title,body,author,state,stateReason,createdAt,updatedAt,closedAt,labels,comments,githubUrl"
        out = [
            {**t, "events": [{k: v for k, v in e.items() if k != "id"} for e in self.events(t["number"])]}
            for t in reversed(self.find(fields, state="all", limit=-1))
        ]
        return "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in out)

    # ---- moving between stores ---------------------------------------------------------------------
    def import_issue(self, issue: dict, events: list[dict]) -> None:
        """Take over a GitHub issue under its own number, with its comments and events. GitHub's version wins, so an
        import that stopped half way can simply be run again."""
        n = int(issue["number"])
        with self._change() as db:
            db.execute(
                "INSERT INTO tasks (number, title, body, author, created_at, updated_at) VALUES (?, '', '', '', '', '') "
                "ON CONFLICT (number) DO NOTHING",
                (n,),
            )
            db.execute(
                "UPDATE tasks SET title = ?, body = ?, author = ?, state = ?, state_reason = ?, created_at = ?, "
                "updated_at = ?, closed_at = ?, github_url = ?, moved_to = NULL, changed = 0, version = version + 1 "
                "WHERE number = ?",
                (
                    issue.get("title") or "",
                    issue.get("body") or "",
                    (issue.get("author") or {}).get("login") or "ghost",
                    issue.get("state") or "OPEN",
                    issue.get("stateReason") or "",
                    issue["createdAt"],
                    issue.get("updatedAt") or issue["createdAt"],
                    issue.get("closedAt"),
                    issue.get("url") or "",
                    n,
                ),
            )
            db.execute("DELETE FROM labels WHERE number = ?", (n,))
            db.executemany("INSERT INTO labels VALUES (?, ?)", [(n, lb["name"]) for lb in issue.get("labels") or []])
            have_ours = db.execute("SELECT 1 FROM comments WHERE number = ? AND id >= ?", (n, LOCAL_COMMENT_START))
            ours = have_ours.fetchone() is not None
            for c in issue.get("comments") or []:
                by_bot = ((c.get("author") or {}).get("login") or "").lower() == self.bot.lower()
                text = N.current(c.get("body"))
                if by_bot and (MOVED_MARK in text or ours and COPIED_MARK in text):
                    continue  # written by a move: the originals are here
                m = re.search(r"#issuecomment-(\d+)$", c.get("url") or "")
                if m:
                    who, at = (c.get("author") or {}).get("login") or "ghost", c["createdAt"]
                    db.execute(
                        "INSERT OR REPLACE INTO comments VALUES (?, ?, ?, ?, ?, ?, 1)",
                        (int(m.group(1)), n, who, c.get("body") or "", at, at),
                    )
            cols = ("event", "label", "actor", "created_at")
            have = {tuple(r) for r in db.execute(f"SELECT {', '.join(cols)} FROM events WHERE number = ?", (n,))}
            for e in events:
                if e.get("event") not in ("labeled", "unlabeled", "closed", "reopened"):
                    continue
                label = (e.get("label") or {}).get("name") or ""
                row = (e["event"], label, (e.get("actor") or {}).get("login") or "ghost", e["created_at"])
                if row not in have:
                    db.execute(
                        "INSERT INTO events (number, event, label, actor, created_at) VALUES (?, ?, ?, ?, ?)", (n, *row)
                    )
            db.execute(
                "UPDATE tasks SET seen_comment = coalesce((SELECT max(id) FROM comments WHERE number = ?), 0), "
                "seen_event = coalesce((SELECT max(id) FROM events WHERE number = ?), 0) WHERE number = ?",
                (n, n, n),
            )

    def to_export(self) -> tuple[list[dict], list[dict]]:
        """What a move to GitHub has to carry over: (imported tasks changed here, open tasks filed here)."""
        fields = {"number", "title", "body", "author", "state", "stateReason", "labels", "comments", "githubUrl"}
        with self._db() as db:
            rows = db.execute("SELECT * FROM tasks WHERE moved_to IS NULL ORDER BY number").fetchall()
            local = {r["id"] for r in db.execute("SELECT id FROM comments WHERE on_github = 0")}
            changed: list[dict] = []
            filed: list[dict] = []
            for r in rows:
                if r["github_url"] and not r["changed"] or not r["github_url"] and r["state"] != "OPEN":
                    continue
                task = self._shape(db, r, fields)
                task["comments"] = [c for c in task["comments"] if c["id"] in local]
                (changed if r["github_url"] else filed).append(task)
        return changed, filed

    def mark_changed(self, number: int) -> None:
        """GitHub's copy is about to differ (closed as moved), so a move back has to write this task again."""
        with self._change() as db:
            db.execute("UPDATE tasks SET changed = 1 WHERE number = ?", (number,))

    def exported(self, number: int, moved_to: int | None = None, url: str = "") -> None:
        """GitHub now has everything this task has. `moved_to`: the new issue of a task that was filed here."""
        with self._change() as db:
            db.execute("UPDATE comments SET on_github = 1 WHERE number = ?", (number,))
            if moved_to:
                db.execute(
                    "UPDATE tasks SET moved_to = ?, github_url = ?, state = 'CLOSED', state_reason = 'NOT_PLANNED', "
                    "closed_at = ? WHERE number = ?",
                    (moved_to, url, stamp(), number),
                )
                self._event(db, number, "moved")
            db.execute("UPDATE tasks SET changed = 0 WHERE number = ?", (number,))


def use_store(state: Path, store: str) -> None:
    tmp = state / (ACTIVE_FILE + ".tmp")
    tmp.write_text(json.dumps({"store": store, "at": stamp()}) + "\n")
    tmp.replace(state / ACTIVE_FILE)


def to_import(github: GitHubTasks, local: LocalTasks | None, skip_label: str) -> list[int]:
    """The queue issues that aren't here yet, or that changed on GitHub since. No `local`: there is no database yet."""
    have = {t["number"]: t for t in local.find("number,updatedAt", state="all", limit=-1)} if local else {}
    issues = github.find("number,labels,updatedAt", state="all", limit=100_000)
    return [
        i["number"]
        for i in sorted(issues, key=lambda i: i["number"])
        if skip_label not in {lb["name"] for lb in i.get("labels") or []}
        and have.get(i["number"], {}).get("updatedAt") != i["updatedAt"]
    ]


def import_all(github: GitHubTasks, local: LocalTasks, skip_label: str) -> int:
    """Copy what `to_import` finds. GitHub is only read."""
    todo = to_import(github, local, skip_label)
    for done, n in enumerate(todo, 1):
        issue = github.view(n, IMPORT_FIELDS)
        if not issue:
            raise RuntimeError(f"issue #{n} could not be read")
        local.import_issue(issue, github.all_events(n))
        log.info("imported #%s (%s of %s)", n, done, len(todo))
    return len(todo)


def close_moved(github: GitHubTasks, local: LocalTasks, digest_label: str) -> int:
    """Close the open GitHub issues that now live here, and the bot's digest. Issues filed on GitHub since stay open."""
    moved = {t["number"] for t in local.find("number,githubUrl", state="all", limit=-1) if t["githubUrl"]}
    closed = 0
    for i in github.find("number,labels,author"):
        n = i["number"]
        by_bot = (i.get("author") or {}).get("login", "").lower() == local.bot.lower()
        digest = by_bot and digest_label in {lb["name"] for lb in i.get("labels") or []}
        if n not in moved and not digest:
            continue
        if n in moved:
            local.mark_changed(n)
        github.comment(n, f"{MOVED_MARK}\nThis task moved to the task list on the server. The work goes on there.")
        github.close(n, "not planned")
        closed += 1
    return closed


def chunks(text: str) -> list[str]:
    return [text[i : i + GITHUB_TEXT_MAX] for i in range(0, len(text), GITHUB_TEXT_MAX)]


def transcript(comments: list[dict], head: str) -> str:
    """Local comments as one text. The bot posts it, so it says who wrote what. The runner finds its own comments by
    their markers, so the copy has none, and the status checklist is left out: it gets a new one."""
    parts = [
        f"**{c['author']['login']}**, {c['createdAt'][:16].replace('T', ' ')} UTC:\n\n"
        + re.sub(r"<!--.*?-->\n?", "", c["body"], flags=re.S).strip()
        for c in comments
        if STATUS_MARK not in N.current(c["body"])
    ]
    return "\n\n---\n\n".join([head, *parts]) if parts else ""


def export_all(github: GitHubTasks, local: LocalTasks, state_labels: tuple[str, ...]) -> list[int]:
    """Bring GitHub up to date with what happened here. Returns the issues that were approved here: the bot can't
    approve anything on GitHub, so the owner has to add `ready` to them again."""
    changed, filed = local.to_export()
    again = []
    for t in changed:
        n, labels = t["number"], {lb["name"] for lb in t["labels"]}
        now = github.view(n, "title,body,labels,state,stateReason")
        if not now:
            raise RuntimeError(f"issue #{n} could not be read")
        there = {lb["name"] for lb in now.get("labels") or []}
        body = chunks(t["body"]) or [""]
        if (now["title"], now.get("body") or "") != (t["title"], body[0]):
            github.edit(n, title=t["title"], body=body[0])
        add, remove = labels - there - set(APPROVAL_LABELS), there - labels
        if add or remove:
            github.label(n, add=",".join(sorted(add)), remove=",".join(sorted(remove)))
        closed = "not planned" if t["stateReason"] == "NOT_PLANNED" else "completed"
        there_closed = (now.get("stateReason") or "").lower().replace("_", " ")
        if now["state"] == "CLOSED" and (t["state"] == "OPEN" or there_closed != closed):
            github.reopen(n)  # also to change the reason: GitHub takes one only when it closes an issue
            now["state"] = "OPEN"
        if t["state"] == "CLOSED" and now["state"] == "OPEN":
            github.close(n, closed)
        text = "".join(body[1:]) + transcript(t["comments"], "Comments from the server's task list:")
        for part in chunks(text):
            github.comment(n, f"{COPIED_MARK}\n{part}")
        local.exported(n)
        if t["state"] == "OPEN" and (labels - there) & set(APPROVAL_LABELS):
            again.append(n)
    for t in filed:
        labels = {lb["name"] for lb in t["labels"]}
        keep = labels - set(state_labels) - set(APPROVAL_LABELS) | {"proposed"}
        said = transcript(t["comments"], "## Comments so far")
        first, *rest = chunks(t["body"] + (f"\n\n{said}" if said else "")) or [""]
        new, url = github.create(t["title"], first, labels=",".join(sorted(keep)))
        if not new:
            raise RuntimeError(f"GitHub gave no number for task {t['number']}")
        local.exported(t["number"], moved_to=new, url=url)
        for part in rest:
            github.comment(new, f"{COPIED_MARK}\n{part}")
        if labels & set(APPROVAL_LABELS):
            again.append(new)
    return again
