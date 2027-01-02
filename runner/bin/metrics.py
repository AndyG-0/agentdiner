"""What the queue used and got done, kept for the dashboard's Metrics page: every start of Claude, every finished task,
the usage limits as Claude Code reported them, the session burns, and what became of the bot's PRs and proposals. A
SQLite file in state/, apart from the tasks, so it is there with either task store. Stdlib only.

It holds what was reported, as it was reported. What it means (such as that a resumed session's numbers include its
earlier runs) is worked out when it is read, so a wrong idea about that never spoils the data.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clis  # noqa: E402  (next to this file)
import egress  # noqa: E402
import tool_problems  # noqa: E402

log = logging.getLogger("runner")

DB_FILE = "metrics.db"  # in state/
SCHEMA_VERSION = 6  # 2: call_ends, causes, prs and proposals. 3: call_tools. 4: run_hosts. 5: ran_on. 6: burn_clis
HOSTS_MAX = 200  # addresses kept of one run: the agent chooses them
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls (             -- one per start of Claude
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    log TEXT NOT NULL,                         -- its folder in logs/: day/task id. Can have several calls
    kind TEXT NOT NULL,                        -- the task's kind, chat, chat-start, usage-check or cli-test; '' = not known (imported)
    repo TEXT NOT NULL,
    model TEXT NOT NULL,                       -- the one asked for; call_models has those that ran
    started_at TEXT NOT NULL,
    minutes REAL NOT NULL,
    outcome TEXT NOT NULL,                     -- runner.classify(); '' = not known (log gone)
    session TEXT NOT NULL,                     -- Claude's session id
    resumed INTEGER NOT NULL,                  -- went on in that session, so the numbers can include earlier calls
    cost_usd REAL,                             -- Claude Code's estimate at API list prices; NULL = not reported
    burn TEXT NOT NULL,                        -- the session burn it ran for
    session_reset TEXT NOT NULL,               -- when the 5-hour limit it began in resets; '' = not known
    week_reset TEXT NOT NULL,                  -- the same for the weekly limit
    imported INTEGER NOT NULL                  -- read from the logs afterwards
);
CREATE INDEX IF NOT EXISTS calls_by_log ON calls (log);
CREATE INDEX IF NOT EXISTS calls_by_time ON calls (started_at);
CREATE INDEX IF NOT EXISTS calls_by_session ON calls (session, id);
CREATE TABLE IF NOT EXISTS call_models (
    call INTEGER NOT NULL REFERENCES calls (id),
    model TEXT NOT NULL,
    input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER,
    cost_usd REAL,
    PRIMARY KEY (call, model)
);
CREATE TABLE IF NOT EXISTS call_ends (         -- how Claude Code said a call ended; none if it was cut off
    call INTEGER PRIMARY KEY REFERENCES calls (id),
    turns INTEGER,                             -- NULL = not reported
    how TEXT NOT NULL                          -- success, error_max_turns, ...
);
CREATE TABLE IF NOT EXISTS call_tools (        -- the commands that a call couldn't run (tool_problems.py)
    call INTEGER NOT NULL REFERENCES calls (id),
    problem TEXT NOT NULL,                     -- refused (by the permission rules) or missing (not in the image)
    tool TEXT NOT NULL,                        -- a short name, never the whole command; '' = not clear which
    times INTEGER NOT NULL,
    PRIMARY KEY (call, problem, tool)
);
CREATE TABLE IF NOT EXISTS run_hosts (         -- the addresses that a run asked its egress gate for (egress.py)
    log TEXT NOT NULL,
    record TEXT NOT NULL,                      -- the gate's file in that folder: a task's test re-runs have their own
    repo TEXT NOT NULL,
    at TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    listed INTEGER NOT NULL,                   -- the run's list had it
    lan INTEGER NOT NULL,                      -- it is on a private network
    times INTEGER NOT NULL,
    failed INTEGER NOT NULL,                   -- of those, how often there was no connection
    PRIMARY KEY (log, record, host, port)
);
CREATE INDEX IF NOT EXISTS run_hosts_by_time ON run_hosts (at);
CREATE TABLE IF NOT EXISTS tasks (             -- one per finished task, also those that never started Claude
    log TEXT NOT NULL,
    started_at TEXT NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    repo TEXT NOT NULL,
    effort TEXT NOT NULL,
    outcome TEXT NOT NULL,
    link TEXT NOT NULL,
    minutes REAL NOT NULL,
    PRIMARY KEY (log, started_at)
);
CREATE INDEX IF NOT EXISTS tasks_by_time ON tasks (started_at);
CREATE TABLE IF NOT EXISTS causes (            -- why the runner refused what a task made; the rest is in its last call
    log TEXT NOT NULL,
    started_at TEXT NOT NULL,
    cause TEXT NOT NULL,                       -- runner.Task.cause
    PRIMARY KEY (log, started_at)
);
CREATE TABLE IF NOT EXISTS ran_on (            -- which runner did a task. None: from before there were several
    log TEXT NOT NULL,
    started_at TEXT NOT NULL,
    runner TEXT NOT NULL,                      -- `local` is the server
    PRIMARY KEY (log, started_at)
);
CREATE TABLE IF NOT EXISTS limits (            -- how much of a usage limit was used, each time that changed in a run
    window TEXT NOT NULL,                      -- five_hour, seven_day, or another that Claude Code names
    resets_at TEXT NOT NULL,
    at TEXT NOT NULL,
    used REAL NOT NULL,                        -- 0 to 1
    PRIMARY KEY (window, resets_at, at)
);
CREATE INDEX IF NOT EXISTS limits_by_time ON limits (at);
CREATE TABLE IF NOT EXISTS burns (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,                    -- '' = nobody ended it: it ended at resets_at
    resets_at TEXT NOT NULL                    -- '' = not known
);
CREATE TABLE IF NOT EXISTS burn_clis (         -- whose session a burn was about. None: Claude's
    id TEXT PRIMARY KEY,
    cli TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prs (               -- the bot's PRs, as GitHub last had them
    url TEXT PRIMARY KEY,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    branch TEXT NOT NULL,                      -- tells what it was for
    state TEXT NOT NULL,                       -- OPEN, MERGED or CLOSED (without merging)
    opened_at TEXT NOT NULL,
    ended_at TEXT NOT NULL                     -- merged or closed; '' = open
);
CREATE INDEX IF NOT EXISTS prs_by_time ON prs (opened_at);
CREATE TABLE IF NOT EXISTS proposals (         -- the tasks that the bot proposed, as the task list last had them
    number INTEGER PRIMARY KEY,
    repo TEXT NOT NULL,
    filed_at TEXT NOT NULL,
    closed_at TEXT NOT NULL,                   -- '' = open
    needs_user INTEGER NOT NULL,               -- only the owner can do it
    bundle INTEGER                             -- the task whose run and PR did this one too
);
CREATE INDEX IF NOT EXISTS proposals_by_time ON proposals (filed_at);
"""
SYNC_EVERY = dt.timedelta(hours=1)  # how often the runner reads the PRs and proposals
TOKENS = {
    "input": "inputTokens",
    "output": "outputTokens",
    "cache_read": "cacheReadInputTokens",
    "cache_write": "cacheCreationInputTokens",
}
RUN_ROW = re.compile(r"\| (\d{4}-\d\d-\d\d \d\d:\d\d) \| (.*) \| (\S+) \| (.*) \| (\S+) \| (\d+) \|")  # RUN_LOG.md


class Reading(NamedTuple):
    window: str
    resets_at: str
    at: str
    used: float


def stamp(t: dt.datetime) -> str:
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s: Any) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def number(value: Any) -> float | None:
    return value if type(value) in (int, float) else None


def reset_stamp(ts: Any) -> str:
    """A reset time (seconds since 1970) to the minute, so that every report of one window has the same."""
    if not number(ts):
        return ""
    try:
        return stamp(dt.datetime.fromtimestamp(round(ts / 60) * 60, dt.UTC))
    except (OverflowError, OSError, ValueError):
        return ""


def windows(info: Any) -> Iterator[tuple[str, str, float]]:
    """(window, reset, used) for each limit in a rate_limit_event's info."""
    found = info.get("unifiedWindows") if isinstance(info, dict) else None
    for name, w in found.items() if isinstance(found, dict) else ():
        reset = reset_stamp(w.get("resetsAt")) if isinstance(w, dict) else ""
        if reset and (used := number(w.get("utilization"))) is not None:
            yield str(name), reset, used


class Scanner:
    """Finds the limits in a transcript's lines, which can come a few at a time. These events have no time of their own,
    so each gets that of the message before it."""

    def __init__(self, start: dt.datetime, cli: clis.Cli | None = None):
        self.at, self.cli = start, cli or clis.get()

    def read(self, line: str, end: dt.datetime) -> Iterator[Reading]:
        """What the next line reports. `end`: a message can't be from after this."""
        for msg in self.cli.messages(line, ('"rate_limit_event"', '"timestamp"')):
            if (t := parse(msg.get("timestamp"))) and self.at <= t <= end:
                self.at = t
            if msg.get("type") == "rate_limit_event":
                for name, reset, used in windows(msg.get("rate_limit_info")):
                    yield Reading(name, reset, stamp(self.at), used)


def readings(stream: Path, start: dt.datetime, end: dt.datetime) -> list[Reading]:
    """The limits that a run's transcript reports, without repeats."""
    out: list[Reading] = []
    last: dict[str, tuple[str, float]] = {}
    scanner = Scanner(start)
    try:
        with open(stream, encoding="utf-8", errors="replace") as f:
            for line in f:
                for r in scanner.read(line, end):
                    if last.get(r.window) != (r.resets_at, r.used):
                        last[r.window] = r.resets_at, r.used
                        out.append(r)
    except OSError:
        pass
    return out


class LiveLimits:
    """The newest reading of each limit in the transcript of the run that is going on, which grows. Each look reads only
    what was added. After the run, its readings stay until another one starts."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.source: tuple[Path, bytes] | None = None
        self.offset = 0
        self.scanner = Scanner(dt.datetime.min.replace(tzinfo=dt.UTC))
        self.found: dict[str, Reading] = {}

    def look(self, stream: Path | None, start: dt.datetime, now: dt.datetime) -> list[Reading]:
        with self.lock:
            if stream:
                with contextlib.suppress(OSError):
                    self._read(stream, start, now)
            return list(self.found.values())

    def _read(self, stream: Path, start: dt.datetime, now: dt.datetime) -> None:
        with open(stream, "rb") as f:
            head = f.readline()
            if not head.endswith(b"\n"):
                return
            if self.source != (stream, head) or os.fstat(f.fileno()).st_size < self.offset:
                # Another run. A task can start Claude twice, and the second one's file has the same name.
                self.source, self.offset, self.scanner, self.found = (stream, head), 0, Scanner(start), {}
            f.seek(self.offset)
            for line in f:
                if not line.endswith(b"\n"):  # still being written
                    break
                self.offset += len(line)
                for r in self.scanner.read(line.decode(errors="replace"), now):
                    self.found[r.window] = r


def result(out: str) -> dict:
    """A run's final `result` message (Cli.last_result), or {} if there is none."""
    try:
        final = json.loads(out)
    except ValueError:
        return {}
    return final if isinstance(final, dict) else {}


class Metrics:
    """`readonly` never creates or changes the file: for the dashboard."""

    def __init__(self, state: Path, readonly: bool = False):
        self.path, self.readonly = Path(state) / DB_FILE, readonly
        if readonly:
            return
        if not self.path.exists():
            with contextlib.suppress(FileExistsError):  # another process was first
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with self.db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"{self.path} was written by a newer version of agentdiner")
        if version < SCHEMA_VERSION:
            with self.change() as db:
                for statement in SCHEMA.split(";\n"):  # executescript() would end the transaction
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextlib.contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        """A connection for one operation. The runner, the chat and the dashboard each open their own. No WAL: the
        writes are few and small, and a reader then needs no write access."""
        uri = f"{self.path.absolute().as_uri()}?mode={'ro' if self.readonly else 'rw'}"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            yield db

    @contextlib.contextmanager
    def change(self) -> Iterator[sqlite3.Connection]:
        """One transaction: all of it is saved, or nothing."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def latest_limits(self) -> list[Reading]:
        """The newest reading of each limit."""
        with self.db() as db:
            # SQLite takes the other columns from the row that has the MAX().
            found = db.execute("SELECT window, resets_at, MAX(at) AS at, used FROM limits GROUP BY window")
            return [Reading(**r) for r in found.fetchall()]

    # ---- writing -----------------------------------------------------------------------------------
    def add_call(
        self,
        folder: str,
        *,
        kind: str,
        repo: str | None,
        model: str,
        started: dt.datetime,
        ended: dt.datetime,
        outcome: str,
        out: str,
        stream: Path | None = None,
        resumed: bool = False,
        burn: str = "",
        session_reset: dt.datetime | None = None,
        week_reset: dt.datetime | None = None,
        imported: bool = False,
        cli: str = "",
        tools: Mapping[tuple[str, str], int] | None = None,
    ) -> None:
        """Record one start of an agent CLI. `out`: its `result` message. The resets are used if its transcript has none.
        The `limits` table is about Claude's: another CLI's aren't kept. `tools`: from tool_problems.find()."""
        final, limits = result(out), readings(stream, started, ended) if stream and not cli else []

        def reset(window: str, other: dt.datetime | None) -> str:
            first = next((r.resets_at for r in limits if r.window == window), "")  # later ones: the next session
            return first or (reset_stamp(other.timestamp()) if other else "")

        row = {
            "log": folder,
            "kind": kind,
            "repo": repo or "",
            "model": model,
            "started_at": stamp(started),
            "minutes": round((ended - started).total_seconds() / 60, 2),
            "outcome": outcome,
            "session": str(final.get("session_id") or ""),
            "resumed": int(resumed),
            "cost_usd": number(final.get("total_cost_usd")),
            "burn": burn,
            "session_reset": reset("five_hour", session_reset),
            "week_reset": reset("seven_day", week_reset),
            "imported": int(imported),
        }
        per_model = final.get("modelUsage")
        with self.change() as db:
            known = db.execute("SELECT id, imported FROM calls WHERE log = ?", (folder,)).fetchall()
            if imported and known:
                return
            for old in known:
                if old["imported"]:  # the import read this folder just before the run itself got here
                    db.execute("DELETE FROM call_models WHERE call = ?", (old["id"],))
                    db.execute("DELETE FROM call_ends WHERE call = ?", (old["id"],))
                    db.execute("DELETE FROM call_tools WHERE call = ?", (old["id"],))
                    db.execute("DELETE FROM calls WHERE id = ?", (old["id"],))
            marks = ", ".join(f":{k}" for k in row)
            call = db.execute(f"INSERT INTO calls ({', '.join(row)}) VALUES ({marks})", row).lastrowid
            for name, used in per_model.items() if isinstance(per_model, dict) else ():
                if isinstance(used, dict):
                    tokens = [number(used.get(f)) for f in TOKENS.values()]
                    db.execute(
                        "INSERT INTO call_models VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (call, name, *tokens, number(used.get("costUSD"))),
                    )
            self._add_end(db, call, final)
            self._add_tools(db, call, tools or {})
            db.executemany("INSERT OR IGNORE INTO limits VALUES (?, ?, ?, ?)", limits)

    @staticmethod
    def _add_end(db: sqlite3.Connection, call: int | None, final: dict) -> None:
        if final:
            turns = number(final.get("num_turns"))
            how = str(final.get("subtype") or "")
            db.execute("INSERT OR REPLACE INTO call_ends VALUES (?, ?, ?)", (call, turns, how))

    @staticmethod
    def _add_tools(db: sqlite3.Connection, call: int | None, tools: Mapping[tuple[str, str], int]) -> None:
        rows = [(call, problem, tool, times) for (problem, tool), times in tools.items()]
        db.executemany("INSERT OR IGNORE INTO call_tools VALUES (?, ?, ?, ?)", rows)

    def add_task(self, info: dict, started: dt.datetime, minutes: float, cause: str = "") -> None:
        """Record a finished task. `info`: the data of its `task_finished` event. `cause`: see the table."""
        with self.change() as db:
            self._add_task(db, info, stamp(started), minutes)
            if cause:
                db.execute("INSERT OR REPLACE INTO causes VALUES (?, ?, ?)", (info["log"], stamp(started), cause))
            if runner := info.get("runner"):
                db.execute("INSERT OR REPLACE INTO ran_on VALUES (?, ?, ?)", (info["log"], stamp(started), runner))

    @staticmethod
    def _add_task(db: sqlite3.Connection, info: dict, started: str, minutes: float) -> None:
        fields = ("id", "task_kind", "label", "repo", "effort", "outcome", "link")
        db.execute(
            "INSERT OR REPLACE INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (info["log"], started, *(str(info.get(f) or "") for f in fields), round(minutes, 1)),
        )

    def note_burn(self, old: dict | None, new: dict | None, now: dt.datetime, cli: str = "") -> None:
        """Follow a change of the record of a CLI's session burn (runner.change_burn)."""

        def reset(rec: dict) -> str:
            t = parse(rec.get("resets_at"))
            return stamp(t) if t else ""

        gone = old if old and old.get("id") and old["id"] != (new or {}).get("id") else None
        with self.change() as db:
            for rec in (gone, new):
                asked = parse(rec.get("asked_at")) if rec and rec.get("id") else None
                if rec and asked:
                    db.execute(
                        "INSERT INTO burns VALUES (?, ?, '', ?) ON CONFLICT (id) DO UPDATE SET resets_at = "
                        "CASE excluded.resets_at WHEN '' THEN resets_at ELSE excluded.resets_at END",
                        (rec["id"], stamp(asked), reset(rec)),
                    )
                    if cli:
                        db.execute("INSERT OR IGNORE INTO burn_clis VALUES (?, ?)", (rec["id"], cli))
            if gone:  # after its session, it ended at the reset: only its last task was still to be finished
                db.execute(
                    "UPDATE burns SET ended_at = :now WHERE id = :id AND ended_at = '' "
                    "AND (resets_at = '' OR resets_at > :now)",
                    {"now": stamp(now), "id": gone["id"]},
                )

    # ---- PRs and proposals -------------------------------------------------------------------------
    def last_read(self, what: str) -> dt.datetime | None:
        """When that was last read in full: a repo's PRs ("prs o/app"), the proposals, or all of it ("sync")."""
        with self.db() as db:
            row = db.execute("SELECT value FROM meta WHERE key = ?", (f"read {what}",)).fetchone()
        return parse(row["value"]) if row else None

    @staticmethod
    def _note_read(db: sqlite3.Connection, what: str, now: dt.datetime) -> None:
        db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (f"read {what}", stamp(now)))

    def note_sync(self, now: dt.datetime) -> None:
        with self.change() as db:
            self._note_read(db, "sync", now)

    def add_prs(self, repo: str, prs: Iterable[dict], now: dt.datetime) -> None:
        """`prs`: from `gh pr list`. `now`: when that was asked."""
        rows = [
            (
                *(p["url"], repo, p["number"], p.get("headRefName") or "", p["state"], p["createdAt"]),
                p.get("mergedAt") or p.get("closedAt") or "",
            )
            for p in prs
        ]
        with self.change() as db:
            db.executemany("INSERT OR REPLACE INTO prs VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            self._note_read(db, f"prs {repo}", now)

    def add_proposals(self, proposals: Iterable[dict], now: dt.datetime) -> None:
        """`proposals`: a dict of this table's columns each. A `bundle` once known stays: the runner's record of it is
        only a working file."""
        with self.change() as db:
            db.executemany(
                "INSERT INTO proposals VALUES (:number, :repo, :filed_at, :closed_at, :needs_user, :bundle) "
                "ON CONFLICT (number) DO UPDATE SET repo = excluded.repo, closed_at = excluded.closed_at, "
                "needs_user = excluded.needs_user, bundle = coalesce(excluded.bundle, bundle)",
                list(proposals),
            )
            self._note_read(db, "proposals", now)

    # ---- the runs from before this file existed ----------------------------------------------------
    def imported(self) -> bool:
        with self.db() as db:
            return db.execute("SELECT 1 FROM meta WHERE key = 'imported'").fetchone() is not None

    def import_old(
        self, logs: Path, data: Path, events: Iterable[dict], next_week: Callable[[dt.datetime], dt.datetime]
    ) -> tuple[int, int]:
        """Read the logs that are still there, and the run log in the clone of the data branch. What is here already
        stays as it is. Returns (calls, tasks) read."""
        about: dict[str, dict] = {}  # by log folder
        for event in events:
            if event.get("kind") in ("task_started", "task_finished") and isinstance(event.get("log"), str):
                about.setdefault(event["log"], {}).update(event)
        rows = run_log_rows(data)
        for started, info in rows:
            info.update(about.get(info["log"], {}), outcome=info["outcome"], label=info["label"])
            about[info["log"]] = info
        calls = 0
        for file in sorted(logs.glob("*/*/claude.json")):
            folder = f"{file.parent.parent.name}/{file.parent.name}"
            if not re.match(r"\d{4}-\d\d-\d\d/", folder):  # a dry run's
                continue
            try:
                calls += self._import_call(file, folder, about.get(folder, {}), next_week)
            except (OSError, ValueError) as e:
                log.warning("metrics: %s not read: %s", folder, str(e)[-200:])
        with self.change() as db:
            for started, info in rows:
                have = db.execute(
                    "SELECT 1 FROM tasks WHERE substr(started_at, 1, 16) = ? AND label = ?",
                    (started[:16], info["label"]),
                ).fetchone()
                if have:
                    continue
                call = db.execute("SELECT kind FROM calls WHERE log = ? LIMIT 1", (info["log"],)).fetchone()
                kind = info.get("task_kind") or (call["kind"] if call else "") or kind_of(info["id"])
                self._add_task(db, {**info, "task_kind": kind}, started, info["minutes"])
            db.execute("INSERT OR REPLACE INTO meta VALUES ('imported', ?)", (stamp(dt.datetime.now(dt.UTC)),))
        return calls, len(rows)

    def ends_read(self) -> bool:
        with self.db() as db:
            return db.execute("SELECT 1 FROM meta WHERE key = 'ends read'").fetchone() is not None

    def read_ends(self, logs: Path, outcome: Callable[[str, str, dict | None], str]) -> int:
        """Add from the logs how the calls ended that were recorded without it. `outcome` tells it from Claude's output,
        its stderr and the agent's result.json. Returns how many were found."""
        with self.db() as db:
            calls = db.execute(
                "SELECT id, log, session, outcome FROM calls WHERE id NOT IN (SELECT call FROM call_ends) ORDER BY id"
            ).fetchall()
        found = []
        for c in {(c["log"], c["session"]): c for c in calls}.values():  # a folder has the files of its last call
            folder = logs / c["log"]
            try:
                out = (folder / "claude.json").read_text(errors="replace")
                final = result(out)
                if not final or str(final.get("session_id") or "") != c["session"]:
                    continue
                err, said = folder / "claude.stderr", folder / "result.json"
                how = c["outcome"] or outcome(
                    out,
                    err.read_text(errors="replace") if err.exists() else "",
                    (result(said.read_text(errors="replace")) or None) if said.exists() else None,
                )
                found.append((c["id"], how, final))
            except (OSError, ValueError, TypeError) as e:
                if not isinstance(e, FileNotFoundError):
                    log.warning("metrics: the end of %s not read: %s", c["log"], str(e)[-200:])
        with self.change() as db:
            for call, how, final in found:
                db.execute("UPDATE calls SET outcome = ? WHERE id = ?", (how, call))
                self._add_end(db, call, final)
            db.execute("INSERT OR REPLACE INTO meta VALUES ('ends read', ?)", (stamp(dt.datetime.now(dt.UTC)),))
        return len(found)

    def tools_read(self) -> bool:
        with self.db() as db:
            return db.execute("SELECT 1 FROM meta WHERE key = 'tools read'").fetchone() is not None

    def read_tools(self, logs: Path, rules: Callable[[str], dict]) -> int:
        """Add from the logs which commands the tasks' calls couldn't run, from before that was kept. `rules`: a repo's
        permission rules, as they are now: the ones of then aren't known. Returns how many calls had any."""
        with self.db() as db:
            calls = db.execute(
                "SELECT id, log, repo FROM calls WHERE kind NOT IN ('chat', 'chat-start', 'usage-check', 'cli-test') ORDER BY id"
            ).fetchall()
        found = []
        for c in {c["log"]: c for c in calls}.values():  # a folder has the transcript of its last call
            stream = logs / c["log"] / "stream.jsonl"
            try:
                messages = clis.of_run(stream.parent).read(stream, tool_problems.WORDS)
                if tools := tool_problems.find(messages, rules(c["repo"])):
                    found.append((c["id"], tools))
            except (OSError, ValueError, LookupError, TypeError, AttributeError) as e:
                log.warning("metrics: the tools of %s not read: %s", c["log"], str(e)[-200:])
        with self.change() as db:
            for call, tools in found:
                self._add_tools(db, call, tools)
            db.execute("INSERT OR REPLACE INTO meta VALUES ('tools read', ?)", (stamp(dt.datetime.now(dt.UTC)),))
        return len(found)

    def add_hosts(self, folder: str, record: str, repo: str, seen: dict, when: dt.datetime) -> None:
        """Add what the egress gate of a run saw (egress.read()). A task can start the agent several times in one folder,
        so this adds up."""
        with self.change() as db:
            db.executemany(
                "INSERT INTO run_hosts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET at = excluded.at, "
                "listed = excluded.listed, lan = max(lan, excluded.lan), times = times + excluded.times, "
                "failed = failed + excluded.failed",
                host_rows(folder, record, repo, seen, when),
            )

    def hosts_read(self) -> bool:
        with self.db() as db:
            return db.execute("SELECT 1 FROM meta WHERE key = 'hosts read'").fetchone() is not None

    def read_hosts(self, logs: Path) -> int:
        """Add the gates' records in the logs from before they were kept here. Returns how many there were."""
        with self.db() as db:
            repos = {r["log"]: r["repo"] for r in db.execute("SELECT log, repo FROM calls ORDER BY id")}
        rows, files = [], sorted(logs.glob(f"*/*/*{egress.RECORD}"))
        for file in files:
            folder = f"{file.parent.parent.name}/{file.parent.name}"
            try:
                when = dt.datetime.fromtimestamp(file.stat().st_mtime, dt.UTC)
                rows += host_rows(folder, file.name, repos.get(folder) or "", egress.read(file) or {"hosts": []}, when)
            except (OSError, ValueError, LookupError, TypeError, AttributeError) as e:
                log.warning("metrics: %s of %s not read: %s", file.name, folder, str(e)[-200:])
        with self.change() as db:  # one that add_hosts() already has is complete
            db.executemany("INSERT OR IGNORE INTO run_hosts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            db.execute("INSERT OR REPLACE INTO meta VALUES ('hosts read', ?)", (stamp(dt.datetime.now(dt.UTC)),))
        return len(files)

    def _import_call(self, file: Path, folder: str, info: dict, next_week: Callable) -> bool:
        out = file.read_text(errors="replace")
        final = result(out)
        if not final:  # timed out, or never started: nothing to count
            return False
        command = file.with_name("podman-cmd.txt")
        cmd = command.read_text(errors="replace").split() if command.exists() else []
        ended = dt.datetime.fromtimestamp(file.stat().st_mtime, dt.UTC)
        started = ended - dt.timedelta(milliseconds=number(final.get("duration_ms")) or 0)
        kind = info.get("task_kind") or kind_of(file.parent.name)
        if not kind and cmd:
            kind = "research" if any(a.endswith(":/work:ro,Z") for a in cmd) else "code"
        self.add_call(
            folder,
            kind=kind,
            repo=info.get("repo"),
            model=cmd[cmd.index("--model") + 1] if "--model" in cmd[:-1] else "",
            started=started,
            ended=ended,
            outcome="",
            out=out,
            stream=file.with_name("stream.jsonl"),
            resumed="--resume" in cmd,
            week_reset=next_week(started),
            imported=True,
        )
        return True


def host_rows(folder: str, record: str, repo: str, seen: dict, when: dt.datetime) -> list[tuple]:
    hosts = sorted(seen["hosts"], key=lambda h: bool(h["listed"]))[:HOSTS_MAX]  # the ones that matter first
    return [
        (folder, record, repo, stamp(when), str(h["host"]), int(h["port"]))
        + (int(bool(h["listed"])), int(bool(h["lan"])), int(h["times"]), int(h["failed"]))
        for h in hosts
    ]


def kind_of(task_id: str) -> str:
    """The kind of task, as far as its id tells. An issue's (i12-…) doesn't."""
    kinds = {
        "m-": "maintenance",
        "r-": "review",
        "f-": "followup",
        "dream-": "dream",
        "memcondense-": "memory",
    }
    for start, kind in kinds.items():
        if task_id.startswith(start):
            return kind
    found = re.match(r"([cp])\d+-", task_id)
    return {"c": "chat", "p": "proposal"}[found[1]] if found else ""


def run_log_rows(data: Path) -> list[tuple[str, dict]]:
    """(start, what a `task_finished` event has) for each row of RUN_LOG.md. The task's id isn't in the row, but in the
    message of the commit that added it."""
    if not (data / ".git").exists():
        return []
    p = subprocess.run(
        ["git", "-C", str(data), "log", "--reverse", "--format=%x00%s", "-p", "-U0", "--no-color", "--no-ext-diff"]
        + ["--", "RUN_LOG.md"],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=300,
    )
    if p.returncode:
        raise RuntimeError(f"git log: {p.stderr.strip()[-200:]}")
    out = []
    for commit in p.stdout.split("\0")[1:]:
        subject, _, diff = commit.partition("\n")
        named = re.match(r"log: (\S+) ", subject)
        found = [m for line in diff.splitlines() if line[:1] == "+" and (m := RUN_ROW.fullmatch(line[1:].strip()))]
        for m in found:
            at, label, repo, outcome, link, minutes = m.groups()
            task_id = named[1] if named and len(found) == 1 else ""
            info = {
                "log": f"{at[:10]}/{task_id or 'unknown ' + label}",
                "id": task_id,
                "label": label,
                "repo": "" if repo == "-" else repo,
                "outcome": outcome,
                "link": link if link.startswith("https://") else "",
                "minutes": float(minutes),
            }
            out.append((f"{at[:10]}T{at[11:]}:00Z", info))
    return out
