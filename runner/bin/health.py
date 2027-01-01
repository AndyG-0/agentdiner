"""What is wrong on a runner, and how its owner fixes it.

A machine looks at itself with the checks of `agentdiner doctor` (admin.health_report()) and makes a report. A worker sends its
report to the hub, the server keeps its own in state/health.json. The dashboard, `agentdiner runner list` and the
notifications read both in the same form:

  {"at": when, "system": "mac" or "linux", "restart": command, "log": command,
   "problems": [{"id", "cli", "text", "hint", "command"}],
   "logins": {cli: {"changed": when its login was last made or renewed (0: there is none), "hint", "command"}}}

A problem's `hint` is for a person, and `command` is what they copy: one or more lines, or "". There is never anything of a
login itself in here.
"""

from __future__ import annotations

import re
from typing import Any

FILE = "health.json"  # in state/: the server's own report
PROBLEMS_MAX, TEXT_MAX, LINES_MAX = 10, 600, 12
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
ONE_COMMAND = re.compile(r"(Run|See|As root): (\S[^\n]*)")
IN_TEXT = re.compile(r"`((?:\S*/)?agentdiner [^`\n]+)`")
SAID = {"Run": "Run this there:", "See": "This shows why:", "As root": "Run this there as root:"}


def split(hint: str) -> tuple[str, str]:
    """A hint of `agentdiner doctor` as what to read and the command to copy, which is "" if it names none."""
    if found := ONE_COMMAND.fullmatch(hint):
        return SAID[found[1]], found[2]
    text, colon, rest = hint.rpartition(":\n")
    if colon:
        return f"{text}:", "\n".join(line.strip() for line in rest.splitlines())
    named = IN_TEXT.search(hint)
    return hint, named[1] if named else ""


def problem(id: str, text: str, hint: str = "", cli: str = "") -> dict[str, str]:
    hint, command = split(hint)
    return {"id": id, "cli": cli, "text": text, "hint": hint, "command": command}


def key(found: dict[str, str]) -> str:
    """What stays the same while it is the same problem."""
    return f"{found['id']} {found['cli']}".strip()


def plain(value: object, most: int = TEXT_MAX) -> str:
    """Line by line, as it ends up in a terminal and on the dashboard."""
    lines = (value if isinstance(value, str) else "").strip()[:most].splitlines()[:LINES_MAX]
    return "\n".join("".join(c if c.isprintable() else " " for c in line) for line in lines).strip()


def _name(value: object) -> str:
    return value if isinstance(value, str) and NAME.fullmatch(value) else ""


def clean(said: object, now: float) -> dict[str, Any]:
    """A report as another machine sent it, which can be anything. It gives the age of a login and not the time, as its
    clock may be wrong."""
    said = said if isinstance(said, dict) else {}
    problems, logins = said.get("problems"), said.get("logins")
    found = [p for p in problems if isinstance(p, dict)] if isinstance(problems, list) else []
    return {
        "at": now,
        "system": "mac" if said.get("system") == "mac" else "linux",
        "restart": plain(said.get("restart")),
        "log": plain(said.get("log")),
        "problems": [
            {"id": _name(p.get("id")) or "machine", "cli": _name(p.get("cli"))}
            | {k: plain(p.get(k)) for k in ("text", "hint", "command")}
            for p in found[:PROBLEMS_MAX]
        ],
        "logins": {
            name: {"changed": _changed(rec.get("age"), now), "hint": plain(rec.get("hint")), "command": plain(rec.get("command"))}
            for name, rec in (list(logins.items())[:20] if isinstance(logins, dict) else [])
            if _name(name) and isinstance(rec, dict)
        },
    }  # fmt: skip


def _changed(age: object, now: float) -> float:
    return max(0.0, now - age) if isinstance(age, (int, float)) and age >= 0 else 0
