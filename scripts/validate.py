#!/usr/bin/env python3
"""Static checks for the code and for one instance's config, run in CI and locally:
python3 scripts/validate.py [--instance <dir>]   (default: examples/instance)

Catches the mistakes the unit tests don't: a typo in config.toml or repos.toml, a repos.toml entry that loosens
the agent's sandbox, a weakened deny list in the container settings, a prompt placeholder the runner never fills,
a broken issue form, or a secrets file committed by accident. Standard library only; issue forms are YAML-checked
when PyYAML is installed (CI installs it). Exit code 1 if anything fails.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTANCE = ROOT / "examples" / "instance"  # config.toml, repos.toml and memory/; --instance <dir> checks another
errors: list[str] = []


def err(where: str, msg: str) -> None:
    errors.append(f"{where}: {msg}")


def own_or_default(name: str) -> Path:
    """The instance's own MAINTENANCE.md or STANDARDS.md, if it has one, otherwise the default (as the runner does)."""
    own = INSTANCE / name
    return own if own.is_file() else ROOT / name


def load_runner():
    spec = importlib.util.spec_from_file_location("runner", ROOT / "runner" / "bin" / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["runner"] = mod
    spec.loader.exec_module(mod)
    return mod


runner = load_runner()
sys.path.insert(0, str(ROOT / "runner" / "bin"))
import egress  # noqa: E402
import runners  # noqa: E402
from clis import CLIS, routing  # noqa: E402

# ---- permission rules ----------------------------------------------------------------------------------------
# Rules a repos.toml entry (or [new_repos]) may never allow: they would hand the agent a way to push, reach GitHub,
# exfiltrate data, or run anything at all. The container settings deny these too; this stops them being allowed
# by accident, which is the first thing to look at when reading a diff to repos.toml.
FORBIDDEN_ALLOW = re.compile(
    r"^Bash(\(\s*\*.*\)|\((sudo|su|git push|git remote|git config|git filter-branch|gh|curl|wget|ssh|scp|nc|rm -rf /)\b.*\)|)$"
)
TOOL_RULE = re.compile(r"^(Read|Edit|Write|Glob|Grep|WebSearch|WebFetch|Bash\(.+\)|Read\(.+\)|Edit\(.+\)|Write\(.+\))$")

# Deny rules that must stay in runner/container/settings.json.
REQUIRED_DENY = {
    "Bash(git push *)",
    "Bash(git remote *)",
    "Bash(git config *)",
    "Bash(gh *)",
    "Bash(curl *)",
    "Bash(wget *)",
    "Bash(ssh *)",
    "Read(**/.env)",
    "Read(**/.env.local)",
    "Read(**/.env.*.local)",
    "Read(**/.env.production)",
    "Read(**/*.pem)",
    "Read(**/*.key)",
}


def check_rules(where: str, rules) -> None:
    if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
        err(where, "allowed_tools must be a list of strings")
        return
    for r in rules:
        if not TOOL_RULE.match(r):
            err(where, f"not a Claude Code permission rule: {r!r}")
        elif FORBIDDEN_ALLOW.match(r):
            err(where, f"allows something the agent must never do: {r!r}")


# ---- config.toml ---------------------------------------------------------------------------------------------
Kinds = type | tuple[type, ...]  # what isinstance() takes: the type of a setting, or several


def check_config() -> dict:
    try:
        cfg = tomllib.loads((INSTANCE / "config.toml").read_text())
    except tomllib.TOMLDecodeError as e:
        err("config.toml", str(e))
        return {}
    required: dict[str, dict[str, Kinds]] = {
        "github": {"owner": str, "bot": str, "queue_repo": str, "data_branch": str},
        "window": {"reset": str, "hours": (int, float)},
        "limits": {"max_turns": int, "task_timeout_min": (int, float)},
        "claude": {"model": str, "claude_code_version": str, "image": str},
        "container": {"cpus": str, "memory": str, "pids_limit": int},
    }
    several = any(isinstance(s, dict) for n, s in cfg.get("cli", {}).items() if n not in routing.SETTINGS)
    if several:  # each CLI has its own section, which routing.check() looks at
        del required["window"], required["claude"]
    for section, keys in required.items():
        for key, kind in keys.items():
            val = cfg.get(section, {}).get(key)
            if val is None:
                err("config.toml", f"[{section}] {key} is missing")
            elif not isinstance(val, kind) or isinstance(val, bool):
                err("config.toml", f"[{section}] {key} has the wrong type ({type(val).__name__})")
    gh = cfg.get("github", {})
    if gh.get("queue_repo") and not re.fullmatch(runner.REPO_PATTERN, gh["queue_repo"]):
        err("config.toml", f"queue_repo {gh['queue_repo']!r} is not owner/name")
    for key, val in cfg.get("self", {}).items():
        if key != "repo":
            err("config.toml", f"[self] unknown key {key!r}" + (" (it goes in local.toml)" if key == "channel" else ""))
        elif not isinstance(val, str) or not re.fullmatch(runner.REPO_PATTERN, val):
            err("config.toml", f"[self] repo {val!r} is not owner/name")
    if gh.get("owner") and gh.get("bot") and gh["owner"].lower() == gh["bot"].lower():
        err("config.toml", "owner and bot must be different accounts")
    if gh.get("data_branch"):
        if gh["data_branch"] in ("main", "master") or gh["data_branch"].startswith(runner.BRANCH_PREFIXES):
            err("config.toml", "data_branch must not be a default branch or a agent/* or claude/* branch")
    image = cfg.get("container", {}).get("image", "")
    if not isinstance(image, str):
        err("config.toml", "[container] image must be a string")
    extras = cfg.get("container", {}).get("extras", [])
    if not isinstance(extras, list) or not all(e in routing.EXTRAS for e in extras):
        err("config.toml", f"[container] extras must be a list of: {', '.join(routing.EXTRAS)}")
    for name, setup in routing.setups(cfg).items():
        old = name == "claude" and not several
        window = "[window]" if old or (name == "claude" and "window" in cfg) else f"[cli.{name}] window:"
        if isinstance(setup.window.get("reset"), str):
            try:
                runner.next_reset(setup.window["reset"], runner.utcnow())
            except Exception as e:  # noqa: BLE001
                err("config.toml", f"{window} reset: {e}")
        elif "reset" in setup.window and not old:
            err("config.toml", f"{window} reset must be a string")
        hours = setup.window.get("hours")
        if isinstance(hours, (int, float)) and not 0 < hours <= 168:
            err("config.toml", f"{window} hours must be between 0 and 168")
        elif hours is not None and not isinstance(hours, (int, float)) and not old:
            err("config.toml", f"{window} hours must be a number")
        if not re.fullmatch(r"\d+\.\d+\.\d+", setup.version):
            err(
                "config.toml",
                ("[claude] claude_code_version" if old else f"[cli.{name}] version")
                + " must be pinned to an exact x.y.z version",
            )
    nr = cfg.get("new_repos", {})
    if nr.get("visibility", "private") != "private":
        err("config.toml", "[new_repos] visibility must be private")
    for problem in routing.check_new_repos(cfg):
        err("config.toml", problem)
    if "allowed_tools" in nr:
        check_rules("config.toml [new_repos]", nr["allowed_tools"])
    fu = cfg.get("followup", {})
    for key, most in (("max_auto_attempts", 5), ("max_total_attempts", 30)):
        val = fu.get(key, 0)
        if isinstance(val, bool) or not isinstance(val, int) or not 0 <= val <= most:
            err("config.toml", f"[followup] {key} must be an integer from 0 to {most}")
    check_preview_config(cfg.get("preview"))
    for key, val in cfg.get("edge", {}).items():
        typ = EDGE_KEYS.get(key)
        if typ is None:
            err("config.toml", f"[edge] unknown key {key!r}")
        elif not isinstance(val, typ) or (isinstance(val, bool) and typ is not bool):
            err("config.toml", f"[edge] {key} has the wrong type")
    if port_range(cfg.get("edge", {}).get("ports", "18000-18049")) is None:
        err("config.toml", "[edge] ports must look like 18000-18049")
    for section, keys in (("automerge", AUTOMERGE_KEYS), ("digest", DIGEST_KEYS), ("bundle", BUNDLE_KEYS)):
        for key, val in cfg.get(section, {}).items():
            typ = keys.get(key)
            if typ is None:
                err("config.toml", f"[{section}] unknown key {key!r}")
            elif not isinstance(val, typ) or (isinstance(val, bool) and typ is not bool):
                err("config.toml", f"[{section}] {key} has the wrong type")
    am = cfg.get("automerge", {})
    for key in ("quiet_hours", "quiet_hours_memory"):
        if isinstance(am.get(key), (int, float)) and not 1 <= am[key] <= 336:
            err("config.toml", f"[automerge] {key} must be 1 to 336")
    if am.get("method", "squash") not in ("squash", "merge", "rebase"):
        err("config.toml", "[automerge] method must be squash, merge or rebase")
    if isinstance(cfg.get("digest", {}).get("hour"), int) and not 0 <= cfg["digest"]["hour"] <= 23:
        err("config.toml", "[digest] hour must be 0 to 23")
    sevs = cfg.get("review", {}).get("fix_severities", [])
    if not isinstance(sevs, list) or not all(s in ("high", "medium", "low") for s in sevs):
        err("config.toml", "[review] fix_severities must be a list of high, medium and low")
    cap = cfg.get("limits", {}).get("max_open_prs_per_repo_issues")
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 0):
        err("config.toml", "[limits] max_open_prs_per_repo_issues must be an integer, 0 or more")
    for key, val in cfg.get("issues", {}).items():
        typ = ISSUES_KEYS.get(key)
        if typ is None:
            err("config.toml", f"[issues] unknown key {key!r}")
        elif not isinstance(val, typ) or (isinstance(val, bool) and typ is not bool):
            err("config.toml", f"[issues] {key} has the wrong type")
        elif key == "auto_close_days" and not 0 <= val <= 90:
            err("config.toml", "[issues] auto_close_days must be 0 (off) to 90")
        elif key == "sync_minutes" and not 5 <= val <= 1440:
            err("config.toml", "[issues] sync_minutes must be 5 to 1440")
    for key, val in cfg.get("tasks", {}).items():
        if key != "store":
            err("config.toml", f"[tasks] unknown key {key!r}")
        elif val not in ("github", "local"):
            err("config.toml", '[tasks] store must be "github" or "local"')
    for key, val in cfg.get("chat", {}).items():
        typ = CHAT_KEYS.get(key)
        if typ is None:
            err("config.toml", f"[chat] unknown key {key!r}")
        elif type(val) is not typ:
            err("config.toml", f"[chat] {key} must be {typ.__name__}")
        elif typ is int and isinstance(val, int) and val < (0 if key == "off_window_per_day" else 1):
            err("config.toml", f"[chat] {key} is too low")
    for key, val in cfg.get("notify", {}).items():
        if key != "ntfy":
            err("config.toml", f"[notify] unknown key {key!r}")
        elif not isinstance(val, bool):
            err("config.toml", "[notify] ntfy must be true or false")
    for key, val in cfg.get("standards", {}).items():
        typ = STANDARDS_KEYS.get(key)
        if typ is None:
            err("config.toml", f"[standards] unknown key {key!r}")
        elif not isinstance(val, typ) or (isinstance(val, bool) and typ is not bool):
            err("config.toml", f"[standards] {key} has the wrong type")
        elif key == "hold_labels_exempt" and not all(isinstance(x, str) for x in val):
            err("config.toml", "[standards] hold_labels_exempt must be a list of label names")
    eg = cfg.get("egress", {})
    for key in eg:
        if key not in egress.KEYS:
            err("config.toml", f"[egress] unknown key {key!r}")
    if eg.get("mode", "off") not in egress.MODES:
        err("config.toml", f"[egress] mode must be one of: {', '.join(egress.MODES)}")
    parts = eg.get("builtin", [])
    if not isinstance(parts, list) or any(part not in egress.BUILTIN for part in parts):
        err("config.toml", f"[egress] builtin must be a list with some of: {', '.join(egress.BUILTIN)}")
    check_egress("config.toml [egress]", "allow", eg.get("allow", []))
    check_egress("config.toml [egress]", "lan", eg.get("lan", []), egress.lan_problem)
    return cfg


def check_egress(where: str, key: str, rules, problem_of=egress.rule_problem) -> None:
    if not isinstance(rules, list):
        err(where, f"{key} must be a list")
        return
    for problem in filter(None, map(problem_of, rules)):
        err(where, f"{key}: {problem}")


PREVIEW_KEYS = {
    "enabled",
    "ports",
    "max_previews",
    "service_cpus",
    "service_memory",
    "pids_limit",
    "ttl_days",
    "compose_cmd",
    "spool",
    "gate_image",
    "run_budget_min",
    "max_defer_min",
}


def check_preview_config(pc) -> None:
    if pc is None:
        return
    where = "config.toml [preview]"
    for key in sorted(set(pc) - PREVIEW_KEYS):
        err(where, f"unknown key {key!r}")
    if not isinstance(pc.get("enabled", False), bool):
        err(where, "enabled must be true or false")
    for key in ("host", "link_host"):
        if key in pc:
            err(where, f"{key} doesn't belong in git: set it in /srv/claude-runner/local.toml on the server")
    ports = str(pc.get("ports", "18100-18149"))
    m = re.fullmatch(r"(\d+)-(\d+)", ports)
    if not m or not 1024 <= int(m.group(1)) <= int(m.group(2)) <= 65535:
        err(where, "ports must look like 18100-18149")
    if not (isinstance(pc.get("max_previews", 2), int) and 1 <= pc.get("max_previews", 2) <= 10):
        err(where, "max_previews must be 1-10")
    budget = pc.get("run_budget_min", 30)
    if isinstance(budget, bool) or not isinstance(budget, int) or not 5 <= budget <= 60:
        err(where, "run_budget_min must be 5-60 (minutes; the previewer unit stops after 2 hours)")
    defer = pc.get("max_defer_min", 20)
    if isinstance(defer, bool) or not isinstance(defer, int) or not 0 <= defer <= 720:
        err(where, "max_defer_min must be 0-720 (minutes; 0 = builds never wait for the agent)")
    cmd = pc.get("compose_cmd", ["podman", "compose"])
    if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd)):
        err(where, "compose_cmd must be a list of strings")
    gate = pc.get("gate_image")
    if gate is not None and (not isinstance(gate, str) or not re.fullmatch(r"\S+@sha256:[0-9a-f]{64}", gate)):
        err(where, "gate_image must be pinned by digest (image@sha256:...)")


# ---- repos.toml ----------------------------------------------------------------------------------------------
REPO_KEYS: dict[str, Kinds] = {
    "setup_cmd": str,
    "test_cmd": str,
    "test_network": bool,
    "allowed_tools": list,
    "maintenance": list,
    "enabled": bool,
    "allow_workflows": bool,
    "workflow_secrets": list,
    "preview": bool,
    "preview_profile": str,
    "e2e_ci": str,
    "coverage_cmd": str,
    "coverage_floor": (int, float, dict),
    "coverage_max_drop": (int, float),
    "preview_egress": list,
    "egress": list,
    "standards_na": list,
    "standards": bool,
    "edge_ports": dict,
    "edge_profile": str,
    "auto_merge": (str, dict),
    "priority": int,
    "cli": (str, list),
    "cli_kinds": dict,
    "review": dict,
    "runner": (str, list),
}


def is_level(value) -> bool:
    return isinstance(value, str) and value in (*runner.AUTO_MERGE_MODES, *runner.AUTO_MERGE_ALIASES, "off")


def check_levels(where: str, name: str, levels, items: list) -> None:
    """A table of auto-merge levels: config.toml [automerge.levels], or a repos.toml `auto_merge` table."""
    if not isinstance(levels, dict):
        return  # check_config reports the wrong type
    known = (*runner.AUTO_MERGE_CATEGORIES, *(i.id for i in items if i.mode == "pr"))
    for key, val in levels.items():
        if any(i.id == key and i.mode != "pr" for i in items):
            err(where, f"{name}: {key} only reports (mode: report), so it never opens a PR to merge")
        elif key not in known:
            err(where, f"{name}: unknown key {key!r} (known: {', '.join(known)})")
        if not is_level(val):
            err(where, f"{name}: {key} must be one of {', '.join(runner.AUTO_MERGE_MODES)} or off")


def cli_kinds(items: list) -> tuple[str, ...]:
    """What a model or a CLI can be set for: the kinds of task and the maintenance items."""
    return (*runner.MODEL_KINDS, "chat", *(i.id for i in items))


def check_models(models, items: list, at: str = "[claude.models]") -> None:
    """config.toml [claude.models] or a CLI's `models`: the model per kind of task or maintenance item."""
    if not isinstance(models, dict):
        err("config.toml", f"{at} must be a table")
        return
    known = cli_kinds(items)
    for key, val in models.items():
        if key not in known:
            err("config.toml", f"{at}: unknown key {key!r} (known: {', '.join(known)})")
        if not isinstance(val, str) or not re.fullmatch(r"[a-z0-9][\w.\[\]-]*", val):
            err("config.toml", f'{at}: {key} must be a model name or alias, like "sonnet"')


def check_repos(cfg: dict) -> None:
    try:
        repos = tomllib.loads((INSTANCE / "repos.toml").read_text())
    except tomllib.TOMLDecodeError as e:
        err("repos.toml", str(e))
        return
    extra = set(repos) - {"repo"}
    if extra:
        err("repos.toml", f'unexpected top-level keys {sorted(extra)} (entries go under [repo."owner/name"])')
    items = runner.parse_maintenance(own_or_default("MAINTENANCE.md").read_text())
    item_ids = {i.id for i in items}
    for name in sorted(item_ids & set(runner.AUTO_MERGE_CATEGORIES)):
        err("MAINTENANCE.md", f"item id {name!r} is reserved for the auto-merge levels")
    check_levels("config.toml", "[automerge.levels]", cfg.get("automerge", {}).get("levels", {}), items)
    check_models(cfg.get("claude", {}).get("models", {}), items)
    for name, section in cfg.get("cli", {}).items():
        if name not in routing.SETTINGS and isinstance(section, dict):
            check_models(section.get("models", {}), items, f"[cli.{name}] models")
    for problem in routing.check(cfg, CLIS, cli_kinds(items)):
        err(*problem.split(": ", 1))
    for problem in runners.check(cfg, cli_kinds(items)):
        err(*problem.split(": ", 1))
    std_ids = {s.id for s in check_standards()}
    edge_range = port_range(cfg.get("edge", {}).get("ports", "18000-18049"))
    preview_range = port_range(cfg.get("preview", {}).get("ports", "18100-18149"))
    if edge_range and preview_range and set(edge_range) & set(preview_range):
        err("config.toml", "[edge] ports must not overlap [preview] ports")
    dash = cfg.get("dashboard", {})
    for key in dash:
        if key != "port":
            err("config.toml", f"[dashboard] unknown key {key!r}")
    port = dash.get("port", 18080)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        err("config.toml", "[dashboard] port must be 1024 to 65535")
    elif port in (edge_range or []) or port in (preview_range or []):
        err("config.toml", "[dashboard] port must be outside the [preview] and [edge] ports")
    edge_used: dict[int, str] = {}
    for name, entry in repos.get("repo", {}).items():
        where = f'repos.toml [repo."{name}"]'
        if not re.fullmatch(runner.REPO_PATTERN, name):
            err(where, "the key must be owner/name")
        if not isinstance(entry, dict):
            err(where, "must be a table")
            continue
        for key, val in entry.items():
            if key not in REPO_KEYS:
                err(where, f"unknown key {key!r} (known: {', '.join(REPO_KEYS)})")
            elif not isinstance(val, REPO_KEYS[key]) or isinstance(val, bool) is not (REPO_KEYS[key] is bool):
                typ = REPO_KEYS[key]
                kinds = typ if isinstance(typ, tuple) else (typ,)
                err(where, f"{key} must be a {' or '.join(k.__name__ for k in kinds)}")
        for problem in routing.check_repo(name, entry, cfg, cli_kinds(items)):
            err(*problem.split(": ", 1))
        chosen = entry.get("runner", [])
        for runner_name in [chosen] if isinstance(chosen, str) else chosen if isinstance(chosen, list) else []:
            if not isinstance(runner_name, str) or not runner.LANE_NAME.fullmatch(runner_name):
                err(where, f"runner: {runner_name!r} is no name of a runner (lower-case letters, digits and -)")
        prio = entry.get("priority")
        if isinstance(prio, int) and not isinstance(prio, bool) and not 1 <= prio <= 99:
            err(where, "priority must be 1 (first) to 99 (last)")
        floor = entry.get("coverage_floor")
        floors = floor.values() if isinstance(floor, dict) else [floor] if floor is not None else []
        if any(isinstance(f, bool) or not isinstance(f, (int, float)) or not 0 <= f <= 100 for f in floors):
            err(where, "coverage_floor must be a percent (0-100), or a table of them per coverage name")
        if ("coverage_floor" in entry or "coverage_max_drop" in entry) and not entry.get("coverage_cmd"):
            err(where, "coverage_floor and coverage_max_drop need a coverage_cmd")
        for host in entry.get("preview_egress") or [] if isinstance(entry.get("preview_egress"), list) else []:
            if not isinstance(host, str) or not runner.EGRESS_HOST.fullmatch(host):
                err(
                    where,
                    f"preview_egress: {host!r} must be a lowercase host name or .domain (optionally :port), "
                    "not an IP address",
                )
        if "preview_egress" in entry and not entry.get("preview"):
            err(where, "preview_egress needs preview = true")
        if isinstance(entry.get("egress"), list):
            check_egress(where, "egress", entry["egress"])
        am = entry.get("auto_merge")
        if isinstance(am, dict):
            check_levels(where, "auto_merge", am, items)
        elif "auto_merge" in entry and not is_level(am):
            err(where, f"auto_merge must be one of {', '.join(runner.AUTO_MERGE_MODES)} or off, or a table of them")
        if "e2e_ci" in entry and not str(entry["e2e_ci"]).strip():
            err(where, "e2e_ci must name a GitHub Actions check (leave the key out if the repo has none)")
        if "preview_profile" in entry and entry["preview_profile"] not in runner.PREVIEW_PROFILES:
            err(where, f"preview_profile must be one of {', '.join(runner.PREVIEW_PROFILES)}")
        if isinstance(entry.get("allowed_tools"), list):
            check_rules(where, entry["allowed_tools"])
        for item in entry.get("maintenance", []) if isinstance(entry.get("maintenance"), list) else []:
            if item not in item_ids:
                err(where, f"maintenance item {item!r} is not in MAINTENANCE.md")
        ports = entry.get("edge_ports")
        for svc, port in ports.items() if isinstance(ports, dict) else []:
            if isinstance(port, bool) or not isinstance(port, int) or (edge_range and port not in edge_range):
                err(
                    where,
                    f"edge_ports.{svc} must be a port in [edge] ports ({cfg.get('edge', {}).get('ports', '18000-18049')})",
                )
            elif port in edge_used:
                err(where, f"edge_ports.{svc}: port {port} is already used by {edge_used[port]}")
            else:
                edge_used[port] = name
        if "edge_profile" in entry and entry["edge_profile"] not in runner.PREVIEW_PROFILES:
            err(where, f"edge_profile must be one of {', '.join(runner.PREVIEW_PROFILES)}")
        if "edge_profile" in entry and not ports:
            err(where, "edge_profile needs edge_ports")
        for sid in entry.get("standards_na", []) if isinstance(entry.get("standards_na"), list) else []:
            if sid not in std_ids:
                err(where, f"standards_na: {sid!r} is not an item in STANDARDS.md")


def port_range(spec) -> range | None:
    m = re.fullmatch(r"(\d+)-(\d+)", str(spec))
    if not m or not 1024 <= int(m.group(1)) <= int(m.group(2)) <= 65535:
        return None
    return range(int(m.group(1)), int(m.group(2)) + 1)


EDGE_KEYS: dict[str, Kinds] = {
    "enabled": bool,
    "ports": str,
    "check_min": (int, float),
    "service_cpus": str,
    "service_memory": str,
}


AUTOMERGE_KEYS: dict[str, Kinds] = {
    "quiet_hours": (int, float),
    "quiet_hours_medium": (int, float),
    "quiet_hours_high": (int, float),
    "quiet_hours_memory": (int, float),
    "method": str,
    "levels": dict,
}
DIGEST_KEYS: dict[str, Kinds] = {"enabled": bool, "hour": int}
BUNDLE_KEYS: dict[str, Kinds] = {"max_issues": int}
ISSUES_KEYS: dict[str, Kinds] = {
    "close_on_merge": bool,
    "close_fixed": bool,
    "close_already_done": bool,
    "auto_close_days": int,
    "status_comment": bool,
    "auto_ready": bool,
    "proposal_expire_days": int,
    "sync_minutes": int,
}
CHAT_KEYS: dict[str, type] = {
    "enabled": bool,
    "model": str,
    "max_turns": int,
    "timeout_min": int,
    "off_window_per_day": int,
}
STANDARDS_KEYS: dict[str, Kinds] = {
    "enabled": bool,
    "audit_hours": (int, float),
    "proposals": bool,
    "decline_days": int,
    "max_attempts": int,
    "gate": bool,
    "hold_labels_exempt": list,
    "retry_hours": (int, float),
}


def check_standards() -> list:
    """STANDARDS.md parses, with unique ids, a known fix kind and `after` pointing at an earlier item."""
    path = own_or_default("STANDARDS.md")
    if not path.exists():
        return []
    text = path.read_text()
    items = runner.parse_standards(text)
    heads = re.findall(r"^## (.+)$", text, re.M)
    if len(heads) != len(items):
        err("STANDARDS.md", "every `## ` heading must be an item id (lowercase letters, digits, dashes)")
    seen = set()
    for s in items:
        if s.id in seen:
            err("STANDARDS.md", f"item {s.id!r} appears twice")
        block = re.split(rf"^## {re.escape(s.id)}[ \t]*$", text, maxsplit=1, flags=re.M)[-1].split("\n## ")[0]
        if not re.search(r"^fix:\s*(pr|issue|owner)\s*$", block, re.M):
            err("STANDARDS.md", f"item {s.id!r} needs `fix: pr`, `fix: issue` or `fix: owner`")
        if s.after and s.after not in seen:
            err("STANDARDS.md", f"item {s.id!r}: `after: {s.after}` must name an item above it")
        if not s.text:
            err("STANDARDS.md", f"item {s.id!r} has no description")
        for t in s.templates:
            template = next((p for p in (ROOT / t, INSTANCE / t) if p.is_file()), None)
            if template is None:
                err("STANDARDS.md", f"item {s.id!r}: template {t!r} is not a file in this repo or the instance")
            elif t.endswith((".yml", ".yaml")) and "workflow" in s.text:
                for problem in runner.lint_workflow(template.read_text()):
                    err(t, f"fails the workflow checks: {problem}")
        seen.add(s.id)
    return items


# ---- container settings ----------------------------------------------------------------------------------------
def check_settings() -> None:
    path = ROOT / "runner" / "container" / "settings.json"
    try:
        s = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        err("runner/container/settings.json", str(e))
        return
    perms = s.get("permissions", {})
    if perms.get("defaultMode") != "dontAsk":
        err("runner/container/settings.json", "permissions.defaultMode must be dontAsk")
    missing = REQUIRED_DENY - set(perms.get("deny", []))
    if missing:
        err("runner/container/settings.json", f"deny list lost {sorted(missing)}")
    check_rules("runner/container/settings.json allow", perms.get("allow", []))
    overlap = set(perms.get("allow", [])) & set(perms.get("deny", []))
    if overlap:
        err("runner/container/settings.json", f"rules both allowed and denied: {sorted(overlap)}")


# ---- prompts ----------------------------------------------------------------------------------------------------
def check_prompts() -> None:
    src = (ROOT / "runner" / "bin" / "runner.py").read_text()
    for p in sorted((ROOT / "prompts").glob("*.md")):
        for name in sorted(set(re.findall(r"\{\{(\w+)\}\}", p.read_text()))):
            # The runner fills placeholders from dict literals ("name": ...) or keyword arguments (name=...).
            if not re.search(rf"[\"']{name}[\"']\s*:|\b{name}\s*=", src):
                err(f"prompts/{p.name}", f"placeholder {{{{{name}}}}} is never filled by runner.py")


# ---- memory ---------------------------------------------------------------------------------------------------
def check_memory() -> None:
    """Every memory file is sent with every prompt, so keep each under the cap the runner enforces."""
    d = INSTANCE / runner.MEMORY_DIR
    if not (d / "PREFERENCES.md").is_file():
        err("memory/PREFERENCES.md", "missing")
    for p in sorted(d.rglob("*.md")):
        rel = p.relative_to(INSTANCE).as_posix()
        if p.name == "README.md":
            continue
        if p.parent.name == "repos" and not runner.re.fullmatch(r"[\w.-]+__[\w.-]+\.md", p.name):
            err(rel, "repo notes must be named <owner>__<name>.md")
        size = p.stat().st_size
        if size > runner.MEMORY_MAX_BYTES:
            err(rel, f"{size} bytes, over the {runner.MEMORY_MAX_BYTES}-byte memory cap: prune it")


# ---- issue forms --------------------------------------------------------------------------------------------------
def check_issue_forms() -> None:
    try:
        import yaml  # type: ignore
    except ImportError:
        print("note: PyYAML not installed, issue forms not checked (pip install pyyaml)")
        return
    forms = [p for d in dict.fromkeys((ROOT, INSTANCE)) for p in (d / ".github" / "ISSUE_TEMPLATE").glob("*.yml")]
    for p in sorted(forms):
        where = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)
        try:
            doc = yaml.safe_load(p.read_text())
        except yaml.YAMLError as e:
            err(where, f"invalid YAML: {e}")
            continue
        if p.name == "config.yml":
            continue
        for key in ("name", "description", "body"):
            if not doc or key not in doc:
                err(where, f"issue form is missing {key!r}")
        ids = [b.get("id") for b in (doc or {}).get("body", []) if isinstance(b, dict) and b.get("id")]
        if len(ids) != len(set(ids)):
            err(where, "duplicate field ids")


# ---- tracked files ----------------------------------------------------------------------------------------------
SECRET_PATH = re.compile(r"(^|/)(\.env(\..*)?|secrets/.*|.*\.pem|.*\.key|id_rsa.*|id_ed25519.*|.*\.p12)$")
SECRET_TEXT = runner.SECRET_TEXT


def check_tracked_files() -> None:
    try:
        files = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        print("note: not a git checkout, tracked files not checked")
        return
    for f in files:
        if f.endswith(".example"):
            continue
        if SECRET_PATH.search(f):
            err(f, "looks like a secrets file; it must not be committed")
            continue
        path = ROOT / f
        if path.is_file() and path.stat().st_size < 1_000_000:
            try:
                if SECRET_TEXT.search(path.read_text(errors="ignore")):
                    err(f, "contains something that looks like a token or private key")
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    global INSTANCE
    ap = argparse.ArgumentParser(description="Check this repo and an instance's config.")
    ap.add_argument("--instance", type=Path, default=INSTANCE, help="folder with config.toml, repos.toml and memory/")
    INSTANCE = ap.parse_args(argv).instance.resolve()
    cfg = check_config()
    check_repos(cfg)
    check_settings()
    check_prompts()
    check_memory()
    check_issue_forms()
    check_tracked_files()
    for e in errors:
        print(f"ERROR {e}")
    print(f"validate: {len(errors)} problem(s)" if errors else "validate: ok")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
