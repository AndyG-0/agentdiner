"""Which agent CLI does a task: what config.toml and repos.toml say about it. No network, and no file but
the dashboard's switches: the runner knows which CLIs are free (Runner.cli_level) and asks here which ones a task may run
on, the preferred one first.

config.toml:

  [cli]
  order = ["claude", "agy"]             # the global priority; a CLI that isn't in it only gets what names it
  kinds = { research = ["agy"] }        # optional: by task kind or maintenance item

  [cli.claude]
  enabled = true
  auth = "subscription"                 # or "api_key", with daily_usd_cap
  version = "2.1.348"
  model = "opus"
  models = { docs-drift = "sonnet" }    # optional: by task kind or maintenance item
  window = { reset = "Tue 23:00 UTC", hours = 48, reserve_pct = 0 }
  task_timeout_min = 120                # optional: instead of the one in [limits] or of the runner
  work = ["maintenance", "research"]    # optional: the only task kinds and maintenance items it gets, or "basic" or "all"

With `auth = "none"`, a CLI works with the owner's own model server, in `server`: see server.py.

An older config has [claude] and [window] instead, which mean the same for Claude alone.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from . import server
from .base import Cli

log = logging.getLogger("queue")

LABEL = "cli:"  # `cli:<name>` on an issue: the owner chose the CLI for its runs
SAME, DIFFERENT = "same", "different"  # [review] cli: the author's CLI, or another one if it is free
SUBSCRIPTION, API_KEY, NO_LOGIN = "subscription", "api_key", "none"
SECTION_KEYS = {
    "enabled",
    "auth",
    "version",
    "model",
    "models",
    "window",
    "daily_usd_cap",
    "server",
    "task_timeout_min",
    "work",
}
WINDOW_KEYS = {"reset", "hours", "reserve_pct", "session_limit_cooldown_min"}
SWITCHES = (
    "cli-switches.json"  # in state/, {name: on}: what the dashboard turned on or off, before config.toml's `enabled`
)
IN_CONFIG = "enabled_in_config"  # what `enabled` was in a section that has a switch
SETTINGS = {"order", "kinds"}  # the keys of [cli] that aren't a CLI
CLAUDE = "claude"
ALL_WORK, BASIC_WORK = "all", "basic"  # what `work` can be besides a list, where "basic" can be one of the names
# The maintenance items for a model that isn't very strong: small, routine changes that the repo's tests can judge.
BASIC = ("lint-fix", "docs-drift", "dead-code-todo", "stale-branches", "deps-dependabot", "deps-audit")
TIMEOUT_MAX_MIN = 600  # systemd ends a whole run of the queue after 12 hours
LOGIN_ENDED = "its login has ended"  # the reason of a cooldown that isn't about a limit
SERVER_DOWN = "its model server doesn't answer"  # the other one
ONLY_HERE = (LOGIN_ENDED, SERVER_DOWN)  # they are about one machine, and a limit about the account
IMAGE = "localhost/agentdiner-agent:latest"  # built on this machine (build-image.sh)
EXTRAS = ("browser", "blender")  # the parts of the image that can be left out: see EXTRAS in the Containerfile


@dataclasses.dataclass(frozen=True)
class Setup:
    """A CLI as config.toml sets it up."""

    name: str
    enabled: bool = True
    in_config: bool = True  # what config.toml says about that
    switched: bool = False  # the dashboard's switch says it, and not config.toml
    auth: str = SUBSCRIPTION
    version: str = ""
    model: str = ""
    models: Mapping[str, str] = dataclasses.field(default_factory=dict)
    window: Mapping[str, Any] = dataclasses.field(default_factory=dict)  # without `reset`: always open
    cap: float = 0  # US dollars a day, with an API key
    server: Mapping[str, Any] = dataclasses.field(default_factory=dict)  # the owner's own, without a login: server.py
    timeout_min: float = 0  # for a task, 0: as for the others
    work: tuple[str, ...] | None = None  # the only task kinds and maintenance items it gets, None: all

    def does(self, kind: str, item: str = "") -> bool:
        return self.work is None or kind in self.work or item in self.work


def _table(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _names(value: object) -> list[str]:
    """A CLI's name or a list of them, as a list."""
    values = value if isinstance(value, list) else [value]
    return [v for v in values if isinstance(v, str)]


def _work(value: object, auth: str) -> tuple[str, ...] | None:
    """What a CLI may do. Unless config.toml says it, one with the owner's own model server gets only basic work: such a
    model is usually much smaller than the ones of a plan."""
    names = _names(value if value is not None else BASIC_WORK if auth == NO_LOGIN else ALL_WORK)
    if ALL_WORK in names:
        return None
    return tuple(dict.fromkeys(w for n in names for w in (BASIC if n == BASIC_WORK else (n,))))


def setups(cfg: dict) -> dict[str, Setup]:
    """The CLIs in config.toml, also the ones that are off, in the order they are written."""
    cli, old = _table(cfg.get("cli")), _table(cfg.get("claude"))
    sections = {name: _table(s) for name, s in cli.items() if name not in SETTINGS}
    if CLAUDE not in sections and ("claude" in cfg or not sections):
        sections = {CLAUDE: old, **sections}
    out = {}
    for name, s in sections.items():
        auth = s.get("auth") or SUBSCRIPTION
        window = _table(s.get("window"))
        if name == CLAUDE:
            window = window or _table(cfg.get("window"))
            s = {"version": s.get("claude_code_version", ""), **s}
        out[name] = Setup(
            name=name,
            enabled=s.get("enabled", True) is True,
            in_config=s.get(IN_CONFIG, s.get("enabled", True)) is True,
            switched=IN_CONFIG in s,
            auth=auth,
            version=str(s.get("version") or ""),
            model=str(s.get("model") or ""),
            models=_table(s.get("models")),
            window={} if auth == API_KEY else window,
            cap=float(s.get("daily_usd_cap") or 0),
            server=_table(s.get("server")) if auth == NO_LOGIN else {},
            timeout_min=float(s.get("task_timeout_min") or 0),
            work=_work(s.get("work"), auth),
        )
    return out


def switches(state: Path) -> dict[str, bool]:
    """What the dashboard turned on or off. A damaged file counts as none."""
    try:
        found = json.loads((state / SWITCHES).read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("%s can't be read, so config.toml says which CLIs are on: %s", SWITCHES, e)
        return {}
    return {n: on for n, on in _table(found).items() if isinstance(on, bool)}


def switch(cfg: dict, wanted: Mapping[str, bool]) -> dict:
    """Let the dashboard's switches go before `enabled`. For a config as it was read, so before fill_old(). A CLI that
    config.toml has off and that isn't in `[cli] order` goes last there, or it would get no work. Returns the same dict."""
    for name, setup in setups(cfg).items():
        if name not in wanted:
            continue
        cli = _table(cfg.get("cli"))
        section = cli[name] if isinstance(cli.get(name), dict) else cfg.setdefault(CLAUDE, {})
        section[IN_CONFIG], section["enabled"] = setup.enabled, wanted[name]
        first = cli.get("order")
        if wanted[name] and not setup.enabled and first is not None and name not in _names(first):
            cli["order"] = [*_names(first), name]
    return cfg


def fill_old(cfg: dict) -> dict:
    """Give a config with [cli] sections the old [claude] and [window] ones too, for the code that is only about Claude or
    about the server's weekly rhythm. Returns the same dict."""
    cli = _table(cfg.get("cli"))
    found = setups(cfg)
    if CLAUDE in _table(cli) or CLAUDE not in found:
        section = _table(cli.get(CLAUDE)) or {"enabled": False, "model": ""}
        cfg["claude"] = {**_table(cfg.get("claude")), **section}
        cfg["claude"].setdefault("claude_code_version", section.get("version", ""))
    claude = cfg.setdefault("claude", {})
    claude["image"] = _table(cfg.get("container")).get("image") or claude.get("image") or IMAGE
    if not cfg.get("window"):
        cfg["window"] = dict(next((s.window for s in found.values() if s.window.get("reset")), {}))
    return cfg


def extras(cfg: dict) -> list[str]:
    """The optional parts that the agent's image has. A config from before they were optional has them all."""
    wanted = _table(cfg.get("container")).get("extras")
    return list(EXTRAS) if wanted is None else [e for e in EXTRAS if e in _names(wanted)]


def installs(cfg: dict, clis: Mapping[str, Cli]) -> dict[str, str]:
    """The versions of the CLIs that the agent's image gets, but for Claude Code, which it always has. Also of those that
    are off: then the owner can log in to one and test it before it gets work."""
    return {n: s.version for n, s in setups(cfg).items() if s.version and n in clis and n != CLAUDE}


def order(cfg: dict) -> list[str]:
    """The enabled CLIs in their global priority."""
    on = [n for n, s in setups(cfg).items() if s.enabled]
    wanted = _table(cfg.get("cli")).get("order")
    return on if wanted is None else [n for n in _names(wanted) if n in on]


def model(setup: Setup, kind: str, item: str = "") -> str:
    return setup.models.get(item) or setup.models.get(kind) or setup.model


def review_setting(cfg: dict, repo: dict | None) -> tuple[str, object]:
    """(which CLI reviews, its model or a table of them by CLI). A repo that names a CLI says the model too."""
    ours, everywhere = _table((repo or {}).get("review")), _table(cfg.get("review"))
    cli = ours.get("cli") or everywhere.get("cli") or SAME
    return str(cli), ours.get("model") or ("" if ours.get("cli") else everywhere.get("model")) or ""


def review_model(cfg: dict, repo: dict | None, name: str) -> str:
    """The model that the review settings give this CLI, or "": then its own settings decide. A name on its own only says
    something about one CLI: the only one that config.toml turns on, whatever the dashboard's switches say."""
    cli, chosen = review_setting(cfg, repo)
    if isinstance(chosen, dict):
        return str(chosen.get(name) or "")
    return str(chosen) if cli == name or {n for n, s in setups(cfg).items() if s.in_config} <= {name} else ""


def choices(
    cfg: dict,
    clis: Mapping[str, Cli],
    *,
    kind: str,
    item: str = "",
    repo: dict | None = None,
    label: str = "",
    author: str = "",
    public: Callable[[], bool] = lambda: False,
    needs: Iterable[str] = (),
) -> list[str]:
    """The CLIs that may do a task, the preferred one first. Empty: none may, so it waits until the settings change.

    repo: its entry in repos.toml, None for a task without one. label: the CLI the owner chose on the issue. author: for
    a review, the CLI that wrote the commit. public: whether the repo is public. needs: what the CLI must be able to do.

    A CLI's `work` holds for the general lists: what names the CLI for this very kind goes before it.
    An untested CLI only gets a public repo's code, or what names it: another company gets to see it then."""
    found = setups(cfg)
    on = [n for n, s in found.items() if s.enabled and n in clis]

    def able(name: str) -> bool:
        return set(needs) <= clis[name].can

    if label in on and able(label) and kind != "review":
        return [label]
    entry, everywhere = repo or {}, _table(_table(cfg.get("cli")).get("kinds"))
    by_kind = _table(entry.get("cli_kinds"))

    def does(names: list[str]) -> list[str]:
        return [n for n in names if n not in found or found[n].does(kind, item)]

    here, in_repo = _names(by_kind.get(item) or by_kind.get(kind)), _names(entry.get("cli"))
    for_kind = _names(everywhere.get(item) or everywhere.get(kind))
    named = here or in_repo or (for_kind if repo is None else [])  # nothing else can name one for a task without a repo
    wanted = here or (does(in_repo) if in_repo else for_kind or does(order(cfg)))

    def allowed(name: str, by_name: bool) -> bool:
        return name in on and able(name) and (by_name or clis[name].tested or public())

    usual = [n for n in dict.fromkeys(wanted) if allowed(n, bool(named))]
    if kind != "review":
        return usual
    who, _ = review_setting(cfg, repo)
    seen = author in on and able(author) and (author in usual or found[author].does(kind))
    theirs = [author] if seen else []  # it has seen the code already
    if who == SAME:
        return theirs or usual
    if who == DIFFERENT:
        return [n for n in usual if n != author] + theirs
    by_repo = bool(_table(entry.get("review")).get("cli")) or who in named
    return [who] if allowed(who, by_repo) else theirs or usual


# ---- checks, for scripts/validate.py ---------------------------------------------------------------------------------
def check(cfg: dict, clis: Mapping[str, Cli], kinds: Iterable[str]) -> list[str]:
    """What is wrong with config.toml's CLI settings. kinds: the task kinds and maintenance items there are."""
    out, known = [], set(kinds)
    cli = cfg.get("cli", {})
    if not isinstance(cli, dict):
        return ["config.toml: [cli] must be a table"]
    if CLAUDE in cli and "claude" in cfg:
        out.append("config.toml: has both [claude] and [cli.claude]: keep [cli.claude]")
    for name, section in cli.items():
        if name in SETTINGS:
            continue
        at = f"config.toml: [cli.{name}]"
        if name not in clis:
            out.append(f"{at} is not a CLI this version knows ({', '.join(clis)})")
        elif not isinstance(section, dict):
            out.append(f"{at} must be a table")
        else:
            out += _check_section(at, section, clis[name]) + _check_work(at, section.get("work"), known)
    found = setups(cfg) if not out else {}
    if found and not any(s.enabled for s in found.values()):
        out.append("config.toml: no CLI is enabled")
    if "order" in cli:
        if not isinstance(cli["order"], list) or not cli["order"]:
            out.append("config.toml: [cli] order must be a list of CLI names")
        out += _check_names("config.toml: [cli] order", cli["order"], found)
    if "kinds" in cli:
        out += _check_kinds("config.toml: [cli] kinds", cli["kinds"], found, known)
    return out + _check_review("config.toml: [review]", _table(cfg.get("review")), found)


def check_repo(name: str, entry: dict, cfg: dict, kinds: Iterable[str]) -> list[str]:
    """What is wrong with a repo's CLI settings in repos.toml."""
    found, at, out = setups(cfg), f"repos.toml: {name}:", []
    if "cli" in entry:
        out += _check_names(f"{at} cli", entry["cli"], found)
    if "cli_kinds" in entry:
        out += _check_kinds(f"{at} cli_kinds", entry["cli_kinds"], found, set(kinds))
    if "review" in entry:
        review = entry["review"]
        if not isinstance(review, dict) or set(review) - {"cli", "model"}:
            return [*out, f"{at} review must be a table with cli, model or both"]
        out += _check_review(f"{at} review", review, found)
    return out


def check_new_repos(cfg: dict) -> list[str]:
    """What is wrong with the CLIs of the repos that the bot makes itself."""
    new = cfg.get("new_repos", {})
    return _check_names("[new_repos] cli", new["cli"], setups(cfg)) if "cli" in new else []


def _check_section(at: str, s: dict, cli: Cli) -> list[str]:
    out = [f"{at}: unknown key {k}" for k in s if k not in SECTION_KEYS]
    if not isinstance(s.get("enabled", True), bool):
        out.append(f"{at} enabled must be true or false")
    for key in ("version", "model"):
        if not isinstance(s.get(key), str) or not s[key]:
            out.append(f"{at} {key} is missing")
    if not isinstance(s.get("models", {}), dict):
        out.append(f"{at} models must be a table")
    window = s.get("window", {})
    if not isinstance(window, dict):
        out.append(f"{at} window must be a table")
    elif window:
        out += [f"{at} window: unknown key {k}" for k in window if k not in WINDOW_KEYS]
        out += [f"{at} window: {k} is missing" for k in ("reset", "hours") if k not in window]
    auth, cap = s.get("auth", SUBSCRIPTION), s.get("daily_usd_cap")
    if auth not in (SUBSCRIPTION, API_KEY, NO_LOGIN):
        out.append(f"{at} auth must be {SUBSCRIPTION}, {API_KEY} or {NO_LOGIN}")
    if auth == NO_LOGIN and "server" not in cli.can:
        out.append(f"{at}: {cli.label} can't use a model server of your own, so it needs a login")
    elif auth == NO_LOGIN:
        out += server.check(at, s.get("server"), [s.get("model"), *_table(s.get("models")).values()])
    elif "server" in s:
        out.append(f'{at} server is only for auth = "{NO_LOGIN}"')
    minutes = s.get("task_timeout_min", 1)
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 < minutes <= TIMEOUT_MAX_MIN:
        out.append(f"{at} task_timeout_min must be a number of minutes, at most {TIMEOUT_MAX_MIN}")
    if auth == API_KEY:
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0:
            out.append(f"{at} auth = {API_KEY} needs daily_usd_cap, in US dollars")
        if "cost" not in cli.can:
            out.append(f"{at}: {cli.label} doesn't report what a run costs, so an API key can't have a cap")
    elif cap is not None:
        out.append(f"{at} daily_usd_cap is only for auth = {API_KEY}")
    return out


def _check_work(at: str, value: object, known: set[str]) -> list[str]:
    if value is None or value in (ALL_WORK, BASIC_WORK):
        return []
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        return [f'{at} work must be "{ALL_WORK}", "{BASIC_WORK}" or a list of task kinds and maintenance items']
    return [f"{at} work: unknown kind or maintenance item {v}" for v in value if v not in known | {BASIC_WORK}]


def _check_names(at: str, value: object, found: Mapping[str, Setup]) -> list[str]:
    if not isinstance(value, str) and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
        return [f"{at} must be a CLI name or a list of them"]
    return [f"{at}: {n} has no [cli.{n}] in config.toml" for n in _names(value) if n not in found]


def _check_kinds(at: str, value: object, found: Mapping[str, Setup], known: set[str]) -> list[str]:
    if not isinstance(value, dict):
        return [f"{at} must be a table"]
    out = [f"{at}: unknown kind or maintenance item {k}" for k in value if k not in known]
    return out + [p for k, v in value.items() for p in _check_names(f"{at}.{k}", v, found)]


def _check_review(at: str, review: dict, found: Mapping[str, Setup]) -> list[str]:
    who, chosen = review.get("cli", SAME), review.get("model", "")
    out = [] if who in (SAME, DIFFERENT) else _check_names(f"{at} cli", who, found)
    if isinstance(who, list):
        out = [f"{at} cli must be {SAME}, {DIFFERENT} or one CLI"]
    if isinstance(chosen, dict):
        out += [f"{at} model: {n} has no [cli.{n}] in config.toml" for n in chosen if n not in found]
    elif not isinstance(chosen, str):
        out.append(f"{at} model must be a name, or a table with one for each CLI")
    elif chosen and who in (SAME, DIFFERENT) and sum(s.enabled for s in found.values()) > 1:
        out.append(f'{at} model: with cli = "{who}" and several CLIs, name the model of each: {{ claude = "…" }}')
    return out
