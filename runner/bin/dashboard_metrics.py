"""What the dashboard's Metrics page shows, worked out from state/metrics.db (metrics.py), which it only reads.
Stdlib only."""

from __future__ import annotations

import datetime as dt
import math
import re
import sqlite3
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from zoneinfo import ZoneInfo

import egress
import metrics as M
import names as N
from clis import CLIS, DEFAULT
from runners import LOCAL

DAYS = (7, 30, 90, 365)
SESSION, WEEK = dt.timedelta(hours=5), dt.timedelta(days=7)
SESSIONS_MAX = 60  # the newest ones
TOOLS_MAX = 40  # the ones that the most runs couldn't use
HOSTS_MAX = 100  # addresses, those that aren't on the list first
WEEKS_DRAWN = 6  # the newest weeks come with their readings
OUTCOMES = ("pr", "done", "blocked", "limit", "failed")
PROBLEMS = ("blocked", "failed")  # the outcomes of a task that stopped before it was done
VERDICTS = ("clean", "low", "medium", "high")  # of the independent review
ENDED = {  # why a task stopped, where its outcome says it
    "blocked (setup)": "setup",
    "gave up": "fixes",
    "workflow-review": "approval",
    "runner-error": "crash",
    "review-error": "review",
    "needs_input": "question",
    "timeout": "timeout",
}
SOURCES = ("task", "proposal", "maintenance", "memory", "other")  # what a PR was for
USED = ("input", "output", "cache_read", "cache_write", "cost_usd")


def outcome_group(outcome: str) -> str:
    """One of OUTCOMES, for an outcome as the run log has it."""
    if outcome == "review" or outcome.startswith("review ("):
        return "pr"
    if outcome.startswith(("blocked", "gave up", "workflow-review", "needs_input")):
        return "blocked"
    if outcome.startswith(("usage_limit", "runner-lost")):  # both are due again
        return "limit"
    failed = ("failed", "timeout", "runner-error", "review-error", "rejected")
    return "failed" if outcome.startswith(failed) else "done"


def cause_of(task: dict, call: dict | None) -> str:
    """Why a task stopped. `call`: its last start of Claude."""
    if task["cause"]:
        return task["cause"]
    if found := next((c for o, c in ENDED.items() if task["outcome"].startswith(o)), None):
        return found
    if task["kind"] == "release":
        return "release"
    if not call or not call["outcome"]:
        return "failed" if task["outcome"] == "failed" else "unknown"
    if call["outcome"] == "done":  # so what it made was refused, from before the runner kept why
        return "check"
    if call["outcome"] == "failed":
        return "turns" if call["how"] == "error_max_turns" else "failed"
    return ENDED.get(call["outcome"], "unknown")


def main_model(call: dict) -> str:
    """The one that cost the most: most runs also use a small one a little."""
    used = call["models"]
    return max(used, key=lambda m: (used[m]["cost_usd"] or 0, used[m]["output"] or 0)) if used else call["model"]


def at(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp)


def same(resets: Iterable[str], apart: dt.timedelta) -> dict[str, str]:
    """The reset time that stands for each of these. Reports of one window can differ a little, and one that comes from
    config.toml can differ by hours. `resets` in order of trust: the first of a group stands for it."""
    kept: list[tuple[dt.datetime, str]] = []
    out: dict[str, str] = {}
    for reset in resets:
        if reset and reset not in out:
            t = at(reset)
            out[reset] = next((name for k, name in kept if abs(k - t) < apart), reset)
            if out[reset] == reset:
                kept.append((t, reset))
    return out


def own_use(calls: list[dict]) -> None:
    """Take from each resumed call what its session had used before, if its numbers include that: they do when none of
    them is lower than before."""
    before: dict[str, dict] = {}
    for call in calls:
        total = {"cost": call["cost_usd"], "models": {m: dict(u) for m, u in call["models"].items()}}
        old = before.get(call["session"]) if call["session"] and call["resumed"] else None
        if old and total["models"]:
            grown = (total["cost"] or 0) >= (old["cost"] or 0) and all(
                (total["models"].get(m, {}).get(k) or 0) >= (v or 0)
                for m, u in old["models"].items()
                for k, v in u.items()
            )
            if grown:
                if call["cost_usd"] is not None:
                    call["cost_usd"] -= old["cost"] or 0
                for m, u in call["models"].items():
                    for k, v in old["models"].get(m, {}).items():
                        u[k] = (u[k] or 0) - (v or 0)
        if total["models"] and call["session"]:
            before[call["session"]] = total


def middle(minutes: list[float]) -> float | None:
    return round(statistics.median(minutes), 1) if minutes else None


def between(start: str, end: str) -> float:
    """Minutes, never below 0: the times come from different clocks."""
    return max(0.0, (at(end) - at(start)).total_seconds() / 60)


def issue_of(branch: str) -> int | None:
    """The task that a PR's branch (agent/12-some-words) is for, as runner.pr_origin()."""
    found = re.match(rf"{N.BRANCH_START}(\d+)-", branch)
    return int(found[1]) if found else None


class Report:
    def __init__(
        self,
        state: Path,
        now: dt.datetime,
        days: int,
        timezone: str,
        week_hours: float,
        task_url: Callable[[int], str],
    ):
        self.now, self.days, self.tz, self.timezone = now, days, ZoneInfo(timezone), timezone
        self.week_hours, self.task_url = week_hours, task_url
        today = now.astimezone(self.tz).date()
        self.start = self.midnight(today - dt.timedelta(days=days - 1))
        self.before = self.midnight(today - dt.timedelta(days=2 * days - 1))
        self.calls: list[dict] = []
        self.tasks: list[dict] = []
        self.limits: list[dict] = []
        self.burns: list[dict] = []
        self.of_log: dict[str, list[dict]] = defaultdict(list)  # the calls in each log folder
        self.prs: list[dict] | None = None  # None: the runner hasn't read them yet
        self.proposals: list[dict] = []
        self.tool_rows: list[dict] | None = None  # None: the runner doesn't keep them yet
        self.host_rows: list[dict] | None = None  # the same
        self.since: str | None = None
        if (Path(state) / M.DB_FILE).exists():
            with M.Metrics(state, readonly=True).db() as db:
                if db.execute("PRAGMA user_version").fetchone()[0]:  # else the runner is just making it
                    self.load(db)

    def midnight(self, day: dt.date) -> dt.datetime:
        return dt.datetime.combine(day, dt.time(), self.tz)

    def load(self, db: sqlite3.Connection) -> None:
        """All that the period and the one before it need, in the order it happened."""
        db.execute("BEGIN")  # one moment for all of it
        version = db.execute("PRAGMA user_version").fetchone()[0]
        new = version >= 2  # else without the tables that came with 2
        first, week = M.stamp(self.before), M.stamp(min(self.before, self.start - WEEK))
        calls = {
            row["id"]: {**dict(row), "models": {}, "turns": None, "how": ""}
            for row in db.execute(
                "SELECT * FROM calls WHERE started_at >= :t OR (session != '' AND session IN "
                "(SELECT session FROM calls WHERE started_at >= :t AND resumed)) ORDER BY started_at, id",
                {"t": week},
            )
        }
        for row in db.execute("SELECT * FROM call_models"):
            if row["call"] in calls:
                calls[row["call"]]["models"][row["model"]] = {k: row[k] for k in USED}
        for row in db.execute("SELECT * FROM call_ends") if new else ():
            if row["call"] in calls:
                calls[row["call"]].update(turns=row["turns"], how=row["how"])
        self.calls = list(calls.values())
        own_use(self.calls)
        self.calls = [c for c in self.calls if c["started_at"] >= week]
        self.tasks = [
            dict(r) for r in db.execute("SELECT * FROM tasks WHERE started_at >= ? ORDER BY started_at", (week,))
        ]
        causes = {(r["log"], r["started_at"]): r["cause"] for r in db.execute("SELECT * FROM causes")} if new else {}
        on = (
            {(r["log"], r["started_at"]): r["runner"] for r in db.execute("SELECT * FROM ran_on")}
            if version >= 5
            else {}
        )
        for call in self.calls:
            self.of_log[call["log"]].append(call)
        for task in self.tasks:
            task["runner"] = on.get((task["log"], task["started_at"]), LOCAL)
            task["cause"] = causes.get((task["log"], task["started_at"]), "")
            task["group"] = outcome_group(task["outcome"])
            task["ended_at"] = M.stamp(at(task["started_at"]) + dt.timedelta(minutes=task["minutes"]))
        self.limits = [dict(r) for r in db.execute("SELECT * FROM limits WHERE at >= ? ORDER BY at", (week,))]
        self.burns = [
            dict(r) for r in db.execute("SELECT * FROM burns WHERE started_at >= ? ORDER BY started_at DESC", (first,))
        ]
        whose = {r["id"]: r["cli"] for r in db.execute("SELECT * FROM burn_clis")} if version >= 6 else {}
        for burn in self.burns:
            burn["cli"] = whose.get(burn["id"], DEFAULT)
        self.since = db.execute(
            "SELECT min(t) FROM (SELECT min(started_at) AS t FROM calls UNION ALL SELECT min(started_at) FROM tasks)"
        ).fetchone()[0]
        if new and db.execute("SELECT 1 FROM meta WHERE key = 'read sync'").fetchone():
            self.prs = [dict(r) for r in db.execute("SELECT * FROM prs ORDER BY opened_at")]
            self.proposals = [dict(r) for r in db.execute("SELECT * FROM proposals ORDER BY filed_at")]
        if version >= 3:
            self.tool_rows = [dict(r) for r in db.execute("SELECT * FROM call_tools")]
        if version >= 4:
            sql = "SELECT * FROM run_hosts WHERE at >= ? ORDER BY at, log, record"
            self.host_rows = [dict(r) for r in db.execute(sql, (M.stamp(self.start),))]

    def recent(self, rows: list[dict]) -> list[dict]:
        return [r for r in rows if r["started_at"] >= M.stamp(self.start)]

    @staticmethod
    def use(calls: list[dict]) -> dict:
        """`cost` is None if no run reported one."""
        costs = [c["cost_usd"] for c in calls if c["cost_usd"] is not None]
        return {"minutes": round(sum(c["minutes"] for c in calls), 1), "cost": round(sum(costs), 4) if costs else None}

    @staticmethod
    def finished(tasks: list[dict]) -> int:
        """A task that a usage limit stopped, or whose runner went away, goes on later, and counts then."""
        return sum(t["group"] != "limit" for t in tasks)

    def finished_with(self, tasks: list[dict]) -> dict:
        return {"tasks": self.finished(tasks), "stopped": sum(t["group"] in PROBLEMS for t in tasks)}

    def data(self) -> dict:
        self.compare = bool(self.since) and at(self.since or "") <= self.before
        return {
            "days": self.days,
            "start": M.stamp(self.start),
            "since": self.since,
            "timezone": self.timezone,
            "week_hours": self.week_hours,
            "totals": self.totals(self.start, None),
            "before": self.totals(self.before, self.start) if self.compare else None,
            "problems": self.problems(),
            "tools": self.tools(),
            "addresses": self.addresses(),
            "results": self.results(),
            "fixes": self.fixes(),
            "reviews": self.reviews(),
            "by_model": self.by_model(),
            "weeks": self.weeks(),
            "sessions": self.sessions(),
            "models": self.models(),
            "kinds": self.kinds(),
            "run_times": self.run_times(),
            "prs": self.pr_results(),
            "proposals": self.proposal_path(),
            "repos": self.repos(),
            "runners": self.runners(),
            "burns": [self.burn(b) for b in self.recent(self.burns)],
        }

    def totals(self, start: dt.datetime, end: dt.datetime | None) -> dict:
        first, last = M.stamp(start), M.stamp(end) if end else "9"
        calls = [c for c in self.calls if first <= c["started_at"] < last]
        tasks = [t for t in self.tasks if first <= t["started_at"] < last]
        prs = {t["link"] or t["log"] for t in tasks if t["group"] == "pr" and t["kind"] != "followup"}
        return {"tasks": self.finished(tasks), "prs": len(prs), "runs": len(calls), **self.use(calls)}

    def problems(self) -> dict:
        """The tasks that stopped before they were done, by why. What they used is that of all their runs."""
        rows: dict[str, list[dict]] = defaultdict(list)
        before: dict[str, int] = defaultdict(int)
        earlier = [t for t in self.tasks if M.stamp(self.before) <= t["started_at"] < M.stamp(self.start)]
        recent = self.recent(self.tasks)
        for t in [*earlier, *recent]:
            if t["group"] in PROBLEMS:
                calls = self.of_log[t["log"]]
                cause = cause_of(t, calls[-1] if calls else None)
                if t["started_at"] < M.stamp(self.start):
                    before[cause] += 1
                else:
                    rows[cause].append(t)
        causes = []
        for cause, tasks in rows.items():
            causes.append(
                {
                    "cause": cause,
                    "tasks": len(tasks),
                    "before": before[cause] if self.compare else None,
                    **self.use_of(tasks),
                    "last": self.example(tasks[-1]),
                }
            )
        return {
            **self.finished_with(recent),
            "before": self.finished_with(earlier) if self.compare else None,
            **self.use_of([t for tasks in rows.values() for t in tasks]),
            "causes": sorted(causes, key=lambda c: (-c["tasks"], c["cause"])),
        }

    def example(self, task: dict) -> dict:
        issue = re.match(r"i(\d+)-", task["id"])
        url = task["link"] or (self.task_url(int(issue[1])) if issue else "")
        return {"at": task["started_at"], "label": task["label"], "url": url}

    def tools(self) -> list[dict] | None:
        """The commands that runs couldn't use, the one that stood in the way of the most runs first."""
        if self.tool_rows is None:
            return None
        calls = {c["id"]: c for c in self.recent(self.calls)}
        tasks = {t["log"]: t for t in self.tasks}
        found: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for row in self.tool_rows:
            if row["call"] in calls:
                found[row["problem"], row["tool"]].append(row)
        out = []
        for (problem, tool), rows in found.items():
            of = sorted((calls[r["call"]] for r in rows), key=lambda c: (c["started_at"], c["id"]))
            last = tasks.get(of[-1]["log"])  # none while it is still going
            out.append(
                {
                    "tool": tool,
                    "problem": problem,
                    "runs": len(rows),
                    "times": sum(r["times"] for r in rows),
                    "repos": sorted({c["repo"] for c in of if c["repo"]}),
                    "last": self.example(last) if last else {"at": of[-1]["started_at"], "label": "", "url": ""},
                }
            )
        return sorted(out, key=lambda t: (-t["runs"], -t["times"], t["tool"], t["problem"]))[:TOOLS_MAX]

    def addresses(self) -> list[dict] | None:
        """What runs asked their egress gate for. `listed` is as the newest run had it: a rule may have been added."""
        if self.host_rows is None:
            return None
        tasks = {t["log"]: t for t in self.tasks}
        found: dict[tuple[str, int], list[dict]] = defaultdict(list)
        for row in self.host_rows:
            found[row["host"], row["port"]].append(row)
        out = []
        for (host, port), rows in found.items():
            newest, lan = rows[-1], any(r["lan"] for r in rows)
            last = tasks.get(newest["log"])  # none while it is still going, or for a chat
            out.append(
                {
                    "host": host,
                    "port": port,
                    "listed": bool(newest["listed"]),
                    "private": lan,
                    "rule": "" if newest["listed"] else egress.suggestion(host, port, lan),
                    "runs": len({r["log"] for r in rows}),
                    "times": sum(r["times"] for r in rows),
                    "failed": sum(r["failed"] for r in rows),
                    "repos": sorted({r["repo"] for r in rows if r["repo"]}),
                    "last": self.example(last) if last else {"at": newest["at"], "label": "", "url": ""},
                }
            )
        return sorted(out, key=lambda a: (a["listed"], -a["runs"], -a["times"], a["host"], a["port"]))[:HOSTS_MAX]

    def use_of(self, tasks: list[dict]) -> dict:
        return self.use([c for log in dict.fromkeys(t["log"] for t in tasks) for c in self.of_log[log]])

    def day(self, row: dict) -> str:
        return f"{at(row['started_at']).astimezone(self.tz):%Y-%m-%d}"

    def results(self) -> list[dict]:
        """How the tasks ended, per day that had any."""
        rows: dict[str, dict] = defaultdict(lambda: dict.fromkeys(OUTCOMES, 0))
        for t in self.recent(self.tasks):
            rows[self.day(t)][t["group"]] += 1
        return [{"day": d, **r} for d, r in sorted(rows.items())]

    def fixes(self) -> dict:
        """What the bot had to go back to its PRs for, and how many merged ones of the period never needed that."""
        found: dict[str, list[str]] = defaultdict(list)
        again = set()
        for t in self.tasks:
            about = re.match(r"(\S+#\d+) follow-up \((.+)\)", t["label"])
            if not about or t["kind"] != "followup" or t["group"] == "limit":
                continue
            again.add(about[1])
            if t["started_at"] >= M.stamp(self.start):
                for reason in about[2].split(", "):  # one follow-up can have several
                    found[reason].append(about[1])
        merged = [
            f"{p['repo']}#{p['number']}"
            for p in self.prs or []
            if p["state"] == "MERGED" and p["opened_at"] >= M.stamp(self.start)
        ]
        reasons = [{"reason": r, "times": len(prs), "prs": len(set(prs))} for r, prs in found.items()]
        return {
            "reasons": sorted(reasons, key=lambda r: (-r["times"], r["reason"])),
            "merged": None if self.prs is None else len(merged),
            "at_once": None if self.prs is None else sum(p not in again for p in merged),
        }

    def reviews(self) -> dict:
        """How the independent reviews turned out: the worst finding of each."""
        out = dict.fromkeys(VERDICTS, 0)
        for t in self.recent(self.tasks):
            found = re.fullmatch(r"reviewed \((\w+)\)", t["outcome"])
            if found and found[1] in out:
                out[found[1]] += 1
        return out

    def by_model(self) -> list[dict]:
        """How the tasks went per model: the main one of a task's last run."""
        rows: dict[str, list[dict]] = defaultdict(list)
        for t in self.recent(self.tasks):
            if calls := self.of_log.get(t["log"]):
                rows[main_model(calls[-1])].append(t)
        out = [{"model": m, **self.finished_with(tasks), **self.use_of(tasks)} for m, tasks in rows.items()]
        return sorted(out, key=lambda r: (-r["tasks"], r["model"]))

    def windows(self, name: str, column: str, length: dt.timedelta, apart: dt.timedelta) -> list[dict]:
        """The 5-hour sessions or the weeks that reach into the period, oldest first, with what ran in each."""
        seen = [r for r in self.limits if r["window"] == name]
        resets = same([r["resets_at"] for r in seen] + [c[column] for c in self.calls], apart)
        calls, points = defaultdict(list), defaultdict(list)
        for c in self.calls:
            if c[column]:
                calls[resets[c[column]]].append(c)
        for r in seen:
            points[resets[r["resets_at"]]].append(r)
        out = []
        for reset in sorted(set(resets.values())):
            start = M.stamp(at(reset) - length)
            if at(reset) <= self.start:
                continue
            tasks = [t for t in self.tasks if start <= t["ended_at"] < reset]
            top, line = -1.0, []
            for r in points[reset]:  # of runs side by side, one can report an older number than the other
                if r["used"] > top:
                    top = r["used"]
                    line.append({"at": r["at"], "used": top})
            out.append(
                {
                    "start": start,
                    "reset": reset,
                    "tasks": self.finished(tasks),
                    "runs": len(calls[reset]),
                    **self.use(calls[reset]),
                    "used": top if line else None,
                    "points": line,
                    "burn": any(c["burn"] for c in calls[reset]),
                }
            )
        return out

    def weeks(self) -> list[dict]:
        out = self.windows("seven_day", "week_reset", WEEK, dt.timedelta(days=1))
        return [
            {
                **{k: v for k, v in w.items() if k != "burn"},
                "points": w["points"] if i >= len(out) - WEEKS_DRAWN else [],
            }
            for i, w in enumerate(out)
        ]

    def sessions(self) -> list[dict]:
        out = self.windows("five_hour", "session_reset", SESSION, dt.timedelta(minutes=30))
        return [{k: v for k, v in s.items() if k != "points"} for s in out[-SESSIONS_MAX:]]

    def models(self) -> list[dict]:
        """Per day and model. A run counts for its main one."""
        rows: dict[tuple[str, str], dict] = defaultdict(lambda: {"runs": 0, "output": 0, "cost": 0.0})
        for call in self.recent(self.calls):
            day = self.day(call)
            rows[day, main_model(call)]["runs"] += 1
            for name, u in call["models"].items():
                rows[day, name]["output"] += int(u["output"] or 0)
                rows[day, name]["cost"] += u["cost_usd"] or 0
        return [{"day": d, "model": m, **r, "cost": round(r["cost"], 4)} for (d, m), r in sorted(rows.items())]

    @staticmethod
    def kind(kind: str, effort: str) -> str:
        """The kind of work of a code task if known, else the kind of task."""
        return effort if effort and kind in ("code", "") else kind

    def kinds(self) -> list[dict]:
        """How the tasks of each kind ended."""
        rows: dict[str, dict] = defaultdict(lambda: dict.fromkeys(OUTCOMES, 0))
        for t in self.recent(self.tasks):
            rows[self.kind(t["kind"], t["effort"])][t["group"]] += 1
        return [{"kind": k, **r} for k, r in sorted(rows.items(), key=lambda i: (-sum(i[1].values()), i[0]))]

    def run_times(self) -> list[dict]:
        """How long the runs of each kind took, the kind with the longest typical run first."""
        about = {t["log"]: t for t in self.tasks}
        rows: dict[str, list[float]] = defaultdict(list)
        turns: dict[str, list[float]] = defaultdict(list)
        for c in self.recent(self.calls):
            task = about.get(c["log"], {"kind": "", "effort": ""})
            kind = self.kind(c["kind"] or task["kind"], task["effort"])
            rows[kind].append(c["minutes"])
            if c["turns"] is not None and not c["resumed"]:  # a resumed run only did the rest of the work
                turns[kind].append(c["turns"])
        out = [
            {
                "kind": k,
                "runs": len(took),
                "median": middle(took),
                "most": round(sorted(took)[math.ceil(len(took) * 0.9) - 1], 1),
                "longest": round(max(took), 1),
                "total": round(sum(took), 1),
                "turns": middle(turns[k]),
            }
            for k, took in rows.items()
        ]
        return sorted(out, key=lambda r: (-r["median"], r["kind"]))

    def pr_results(self) -> dict | None:
        """What became of the PRs opened in the period, by what they were for."""
        if self.prs is None:
            return None
        proposed = {p["number"] for p in self.proposals}
        rows = {s: {"merged": 0, "closed": 0, "open": 0} for s in SOURCES}
        took = []
        for pr in self.prs:
            if pr["opened_at"] < M.stamp(self.start):
                continue
            issue, branch = issue_of(pr["branch"]), pr["branch"]
            if issue is not None:
                source = "proposal" if issue in proposed else "task"
            elif re.match(f"{N.BRANCH_START}maint-", branch):
                source = "maintenance"
            else:
                source = "memory" if re.match(f"{N.BRANCH_START}memory-", branch) else "other"
            rows[source][pr["state"].lower()] += 1
            if pr["state"] == "MERGED":
                took.append(between(pr["opened_at"], pr["ended_at"]))
        return {
            "sources": [{"source": s, **r} for s, r in rows.items() if any(r.values())],
            "to_merge": middle(took),
        }

    def proposal_path(self) -> dict | None:
        """How far the proposals filed in the period got: each is in exactly one of the endings."""
        if self.prs is None:
            return None
        prs: dict[int, list[dict]] = defaultdict(list)
        runs: dict[int, str] = {}
        for pr in self.prs:
            if (issue := issue_of(pr["branch"])) is not None:
                prs[issue].append(pr)
        for t in self.tasks:  # oldest first
            if found := re.match(r"i(\d+)-", t["id"]):
                runs.setdefault(int(found[1]), t["started_at"])
        ends = dict.fromkeys(("waiting", "dropped", "no_pr", "open", "closed", "merged"), 0)
        waits: dict[str, list[float]] = {"run": [], "pr": [], "merge": []}
        needs_user = 0
        for p in self.proposals:
            if p["filed_at"] < M.stamp(self.start):
                continue
            if p["needs_user"]:
                needs_user += 1
                continue
            run = runs.get(p["number"]) or runs.get(p["bundle"])
            mine = prs[p["number"]] or prs[p["bundle"]]  # one of its own says more than the one it was bundled into
            if run:
                waits["run"].append(between(p["filed_at"], run))
            if not mine:
                ends["no_pr" if run or p["bundle"] else "dropped" if p["closed_at"] else "waiting"] += 1
                continue
            if run and run <= mine[0]["opened_at"]:  # else its first run isn't known
                waits["pr"].append(between(run, mine[0]["opened_at"]))
            pr = next((x for s in ("MERGED", "OPEN", "CLOSED") for x in mine if x["state"] == s), mine[-1])
            ends[pr["state"].lower()] += 1
            if pr["state"] == "MERGED":
                waits["merge"].append(between(mine[0]["opened_at"], pr["ended_at"]))
        return {**ends, "needs_user": needs_user, **{f"to_{k}": middle(v) for k, v in waits.items()}}

    def repos(self) -> list[dict]:
        calls, tasks = defaultdict(list), defaultdict(list)
        for c in self.recent(self.calls):
            calls[c["repo"]].append(c)
        for t in self.recent(self.tasks):
            tasks[t["repo"]].append(t)
        out = [
            {"repo": r, **self.finished_with(tasks[r]), "runs": len(calls[r]), **self.use(calls[r])}
            for r in {*calls, *tasks}
        ]
        return sorted(out, key=lambda r: (-r["minutes"], r["repo"]))

    def runners(self) -> list[dict]:
        """What each runner did. The time is that of its tasks, with the tests."""
        tasks = defaultdict(list)
        for t in self.recent(self.tasks):
            tasks[t["runner"]].append(t)
        out = [
            {"runner": name, **self.finished_with(done), "minutes": round(sum(t["minutes"] for t in done), 1)}
            for name, done in tasks.items()
        ]
        return sorted(out, key=lambda r: (-r["minutes"], r["runner"]))

    def burn(self, b: dict) -> dict:
        end = b["ended_at"] or b["resets_at"]
        over = bool(end) and at(end) <= self.now
        logs = {c["log"] for c in self.calls if c["burn"] == b["id"]}
        seen = [
            r
            for r in self.limits
            if r["window"] == "five_hour"  # what is kept is about Claude's limits
            and b["cli"] == DEFAULT
            and b["resets_at"]
            and abs(at(r["resets_at"]) - at(b["resets_at"])) < SESSION / 10
        ]
        earlier = [r["used"] for r in seen if r["at"] <= b["started_at"]]
        later = [r["used"] for r in seen if not end or r["at"] <= end]
        return {
            "cli": CLIS[b["cli"]].label if b["cli"] in CLIS else b["cli"],
            "start": b["started_at"],
            "end": end if over else None,
            "tasks": len(logs),
            "used_from": max(earlier) if earlier else None,
            "used_to": max(later) if later else None,
        }
