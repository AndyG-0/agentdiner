"""Which runner does a task, and how much of its machine: what config.toml says about it. No files, no network: what each
runner is doing is up to Runner and hub.py.

config.toml, all of it optional:

  [runners]
  order = ["big-pc", "local"]           # who picks first. Default: who gives a task the most CPUs, then memory
  kinds = { research = "local" }        # by task kind or maintenance item: only these runners do it

  [runners.big-pc]                      # instead of [container] and [limits], for the tasks on this runner
  cpus = "8"
  memory = "16g"
  task_timeout_min = 120

`local` is the server itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

LOCAL = "local"
SETTINGS = ("order", "kinds")  # the keys of [runners] that aren't a runner
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
MEMORY = re.compile(r"([0-9]+)([bkmg]?)")  # as podman takes it
UNITS = {"": 1, "b": 1, "k": 1 << 10, "m": 1 << 20, "g": 1 << 30}
HERE_ONLY = ("chat", "memory")  # they always run on the server


def _table(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def names(value: object) -> list[str]:
    """A runner's name or a list of them, as a list."""
    return [v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str) and v]


def own(cfg: Mapping, name: str) -> dict:
    """What config.toml says about one runner."""
    return {} if name in SETTINGS else _table(_table(cfg.get("runners")).get(name))


def container(cfg: Mapping, name: str) -> dict:
    """[container], with the runner's own cpus and memory."""
    return {**_table(cfg.get("container")), **{k: v for k, v in own(cfg, name).items() if k in ("cpus", "memory")}}


def timeout_min(cfg: Mapping, name: str) -> float:
    return own(cfg, name).get("task_timeout_min") or _table(cfg.get("limits")).get("task_timeout_min", 90)


def for_kind(cfg: Mapping, kind: str, item: str = "") -> list[str]:
    """The only runners for this kind of task, or [] if any may do it."""
    kinds = _table(_table(cfg.get("runners")).get("kinds"))
    return names(kinds.get(item) or kinds.get(kind))


def by_rank(cfg: Mapping, known: Iterable[str], order: list[str] | None = None) -> list[str]:
    """The runners, the one that picks first at the front. Between equals, the server comes last: it has other work too.
    `order`: one that counts instead of config.toml's."""
    first = order or names(_table(cfg.get("runners")).get("order"))

    def rank(name: str) -> tuple:
        has = container(cfg, name)
        at = first.index(name) if name in first else len(first)
        return at, -_cpus(has.get("cpus")), -_bytes(has.get("memory")), name == LOCAL, name

    return sorted(known, key=rank)


def _cpus(value: object) -> float:
    try:
        return float(str(value))
    except ValueError:
        return 0


def _bytes(value: object) -> int:
    found = MEMORY.fullmatch(str(value).lower())
    return int(found[1]) * UNITS[found[2]] if found else 0


# ---- checks, for scripts/validate.py ---------------------------------------------------------------------------------
def check(cfg: Mapping, kinds: Iterable[str]) -> list[str]:
    """What is wrong with [runners]. Which runners have joined is not in the settings, so a name is only checked for its
    form: a task for one that isn't there waits, and says so."""
    section, known, out = cfg.get("runners", {}), set(kinds), []
    if not isinstance(section, dict):
        return ["config.toml: [runners] must be a table"]
    for key, value in section.items():
        at = f"config.toml: [runners] {key}"
        if key == "order":
            out += _check_names(at, value)
            if isinstance(value, list) and len(set(map(str, value))) < len(value):
                out.append(f"{at} has a name twice")
        elif key == "kinds":
            if not isinstance(value, dict):
                out.append(f"{at} must be a table")
                continue
            for kind, chosen in value.items():
                if kind in HERE_ONLY:
                    out.append(f"{at}: {kind} always runs on the server")
                elif kind not in known:
                    out.append(f"{at}: unknown kind or maintenance item {kind}")
                out += _check_names(f"{at}.{kind}", chosen)
        else:
            out += _check_own(f"config.toml: [runners.{key}]", key, value)
    return out


def _check_names(at: str, value: object) -> list[str]:
    found = value if isinstance(value, list) else [value]
    if not found or not all(isinstance(v, str) for v in found):
        return [f"{at} must be a runner's name or a list of them"]
    return [
        f"{at}: {v!r} is no name of a runner (lower-case letters, digits and -)" for v in found if not NAME.fullmatch(v)
    ]


def _check_own(at: str, name: str, value: object) -> list[str]:
    if not NAME.fullmatch(name):
        return [f"{at} is no name of a runner (lower-case letters, digits and -)"]
    if not isinstance(value, dict):
        return [f"{at} must be a table"]
    out = [f"{at}: unknown key {k!r}" for k in value if k not in ("cpus", "memory", "task_timeout_min")]
    cpus, memory, minutes = value.get("cpus", "1"), value.get("memory", "1g"), value.get("task_timeout_min", 1)
    if not isinstance(cpus, str) or _cpus(cpus) <= 0:
        out.append(f'{at} cpus must be a number in quotes, like "8"')
    if not isinstance(memory, str) or not _bytes(memory):
        out.append(f'{at} memory must be like "16g"')
    if isinstance(minutes, bool) or not isinstance(minutes, int | float) or minutes <= 0:
        out.append(f"{at} task_timeout_min must be a number of minutes")
    return out
