"""`agentdiner`: set up, check, update and roll back a server. Runs as the runner's own user. Stdlib only.

setup     asks what it needs and installs everything. Safe to run again: it goes on where it stopped.
doctor    checks the installation and says what to do about each problem.
update    gets the newest code of the release channel now, and rebuilds and restarts what changed.
rollback  puts an earlier version back and holds the code there, until the next `update`.
runner    on the server: adds, lists and removes other machines that do its work.
worker    on such a machine: joins the server (the hub). From then on the hub decides which version it runs.

The runner updates itself before every run (run-queue.sh). While the file <home>/state/app-pin is there, it doesn't.
"""

from __future__ import annotations

import argparse
import configparser
import contextlib
import dataclasses
import datetime as dt
import fcntl
import getpass
import grp
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clis  # noqa: E402  (next to this file)
import health  # noqa: E402
import hub as H  # noqa: E402
import hub_service  # noqa: E402
import macos  # noqa: E402
import runner as _runner  # noqa: E402
import runners  # noqa: E402
import tasks  # noqa: E402
import wire as W  # noqa: E402
import worker as K  # noqa: E402

R: Any = _runner  # not type-checked yet (mypy.ini)
APP = Path(__file__).resolve().parents[2]
UNIT_HOME = "/srv/claude-runner"  # the home that the files in runner/systemd/ are written for
UNITS = ("agentdiner.service", "agentdiner.timer")
DASHBOARD_UNITS = ("agent-dashboard.service", "agent-actions.service", "agent-chat.service")
HUB_UNITS = ("agent-hub.service", "agentdiner-lane@.service")
WORKER_UNIT = "agentdiner-worker.service"
OLD_UNITS = ("claude-queue.timer", "claude-dashboard.service")  # from before the rename
POWERFUL_GROUPS = {"root", "sudo", "wheel", "admin", "docker", "lxd", "libvirt"}
PODMAN_MIN = (4, 3)  # --userns=keep-id:uid=...,gid=...
FIRST_BUILD_GB, LOW_DISK_GB = 15, 5
LOGIN = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"


class Stop(Exception):
    """Can't go on. The text says why, and what to do."""


@dataclasses.dataclass(frozen=True)
class Check:
    level: str  # ok, warn or fail
    text: str
    hint: str = ""  # what to do about it
    id: str = "machine"  # what it is about, for the dashboard: see health.py
    cli: str = ""


def ok(text: str) -> Check:
    return Check("ok", text)


def warn(text: str, hint: str = "") -> Check:
    return Check("warn", text, hint)


def fail(text: str, hint: str = "", id: str = "machine", cli: str = "") -> Check:
    return Check("fail", text, hint, id, cli)


def sh(*cmd: object, env: dict[str, str] | None = None, text: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a command and catch what it prints. A command that isn't there fails like any other."""
    args = [str(c) for c in cmd]
    try:
        return subprocess.run(args, capture_output=True, text=True, env=env or R.clean_env(), input=text, check=False)
    except OSError as e:
        return subprocess.CompletedProcess(args, 127, "", str(e))


def show(checks: list[Check], hide: Callable[[str], str] = str) -> bool:
    """Print the checks. Returns whether none failed."""
    for c in checks:
        print(hide(f"{c.level.upper() if c.level == 'fail' else c.level:<5} {c.text}"))
        for line in c.hint.splitlines():
            print(hide(f"      {line}"))
    return all(c.level != "fail" for c in checks)


def load_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise Stop(f"can't read {path}: {e}") from None


# ---- the server ---------------------------------------------------------------------------------------------------
def system_checks(need_gb: int, worker: bool = False) -> list[Check]:
    """What has to be there before anything is installed. A `worker` never talks to GitHub."""
    if macos.here() and worker:
        return _mac_checks(need_gb, default_home().resolve())
    if platform.system() != "Linux":
        return [fail(f"this is {platform.system()}; the runner needs Linux with systemd")]
    if os.getuid() == 0:
        return [fail("this is root", "Run it as the runner's own user: sudo machinectl shell <user>@")]
    user = getpass.getuser()
    out = [ok(f"Linux, Python {platform.python_version()}")]
    groups = {grp.getgrgid(g).gr_name for g in os.getgroups()} & POWERFUL_GROUPS
    if groups:
        hint = f"The runner's user must not be able to become root. As root: gpasswd --delete {user} <group>"
        out.append(fail(f"{user} is in the group {', '.join(sorted(groups))}", hint))
    if sh("systemctl", "--user", "show-environment").returncode:
        out.append(
            fail("systemd doesn't answer for this user", f"Log in with: sudo machinectl shell {user}@", "systemd")
        )
    elif sh("loginctl", "show-user", user, "-p", "Linger", "--value").stdout.strip() != "yes":
        out.append(
            fail("the user's services stop when it logs out", f"As root: loginctl enable-linger {user}", "systemd")
        )
    else:
        run = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        out.append(_bus_check(run, user))
    missing = [f for f in ("/etc/subuid", "/etc/subgid") if not _has_ids(Path(f), user)]
    if missing:
        hint = f"As root: usermod --add-subuids 200000-265535 --add-subgids 200000-265535 {user}"
        out.append(fail(f"{user} has no range in {' and '.join(missing)}", hint))
    if sh("git", "--version").returncode:
        out.append(fail("git is not installed", id="git"))
    out += [*([] if worker else [_gh_check()]), *_podman_checks(need_gb)]
    if "microsoft" in platform.release().lower():
        out.append(_wsl_check(Path("/etc/wsl.conf")))
    return out


def _mac_checks(need_gb: int, home: Path) -> list[Check]:
    """For a worker. What its containers could reach matters more than who this user is: they are in a VM."""
    if os.getuid() == 0:
        return [fail("this is root", "Run it as the user that is signed in on this Mac")]
    out = [ok(f"macOS {platform.mac_ver()[0]}, Python {platform.python_version()}")]
    if sh("git", "--version").returncode:
        out.append(fail("git is not installed", "Run: xcode-select --install", "git"))
    if sh("podman", "--version").returncode:
        return [*out, fail("podman is not installed", "Run: brew install podman", "podman")]
    if not macos.machine_state():
        hint = f"Make it, with as many CPUs and MiB of memory as it may have:\n{macos.make_command(home)}"
        return [*out, fail(f"there is no Podman machine with the name {macos.MACHINE}", hint, "podman-machine")]
    try:
        macos.start_machine()
        seen = macos.shared_folders()
    except macos.MacError as e:
        text = f"the Podman machine {macos.MACHINE} doesn't work: {e}"
        return [*out, fail(text, f"Run: podman machine start {macos.MACHINE}", "podman-machine")]
    if seen == [str(home)]:
        out.append(ok(f"the Podman machine {macos.MACHINE} sees only {home}"))
    else:
        again = f"podman machine rm {macos.MACHINE}\n{macos.make_command(home)}"
        text = f"the Podman machine {macos.MACHINE} sees {', '.join(seen) or 'no folder'} and not just {home}"
        out.append(fail(text, f"Make it anew:\n{again}", "podman-machine"))
    return [*out, *_podman_checks(need_gb)]


def _wsl_check(conf: Path) -> Check:
    """Whether Windows is out of reach. /proc doesn't tell: WSL registers Windows programs for all distributions at once."""
    found = configparser.ConfigParser(strict=False, interpolation=None, inline_comment_prefixes=("#",))
    with contextlib.suppress(OSError, configparser.Error, UnicodeDecodeError):
        found.read_string(conf.read_text())
    off = {
        part: found.get(part, "enabled", fallback="true").strip().lower() == "false"
        for part in ("automount", "interop")
    }
    if all(off.values()):
        return ok("WSL, with Windows' drives and programs turned off")
    reach = " and ".join(what for part, what in (("automount", "drives"), ("interop", "programs")) if not off[part])
    return warn(
        f"this WSL distribution can use Windows' {reach}",
        f"Turn them off in {conf}, as docs/guides/windows-runner.md says, then: wsl --terminate <distribution>",
    )


def _bus_check(run: Path, user: str) -> Check:
    """Podman starts containers through the user's D-Bus. It isn't there if its package came after the user's services
    had started, and Podman then fails with `sd-bus call: Interactive authentication required`."""
    if (run / "bus").exists():
        return ok("systemd runs this user's services")
    return fail(
        f"{user} has no D-Bus session, so podman can't start containers",
        "As root: install the package dbus-user-session (Debian, Ubuntu),\n"
        f"then run `systemctl restart user@{os.getuid()}` and log in again",
        "systemd",
    )


def _has_ids(file: Path, user: str) -> bool:
    try:
        return any(line.split(":")[0] in (user, str(os.getuid())) for line in file.read_text().splitlines())
    except OSError:
        return False


def _version(text: str) -> tuple[int, ...]:
    m = re.search(r"\d+(?:\.\d+)+", text)
    return tuple(map(int, m.group().split("."))) if m else ()


def _gh_check() -> Check:
    p, link = sh("gh", "--version"), "https://github.com/cli/cli/blob/trunk/docs/install_linux.md"
    if p.returncode:
        return fail("the GitHub CLI (gh) is not installed", f"See {link}")
    found, need = _version(p.stdout), R.GH_MIN_VERSION
    note = "" if found >= need else f" (moving tasks between GitHub and here needs {'.'.join(map(str, need))})"
    return ok(f"GitHub CLI {'.'.join(map(str, found))}{note}")


def _podman_checks(need_gb: int) -> list[Check]:
    p = sh("podman", "info", "--format", "json")
    if p.returncode:
        return [
            fail(
                "podman doesn't work",
                p.stderr.strip()[-300:] or "Install it with your distribution's package",
                "podman",
            )
        ]
    info = json.loads(p.stdout)
    version = str(info.get("version", {}).get("Version", ""))
    if not info.get("host", {}).get("security", {}).get("rootless"):
        return [fail("podman isn't rootless for this user", id="podman")]
    if _version(version) < PODMAN_MIN:
        return [fail(f"podman is {version}; {'.'.join(map(str, PODMAN_MIN))} or newer is needed", id="podman")]
    out = [ok(f"rootless podman {version}")]
    store = info.get("store", {})
    folder = Path(store.get("graphRoot") or Path.home())
    if macos.here():  # that folder is in the VM
        free = (store.get("graphRootAllocated", 0) - store.get("graphRootUsed", 0)) / 1e9
    else:
        while not folder.exists():
            folder = folder.parent
        free = shutil.disk_usage(folder).free / 1e9
    text = f"{free:.0f} GB free for the agent's image"
    hint = f"Free some space on {folder}: {need_gb} GB is needed"
    out.append(ok(text) if free >= need_gb else fail(text, hint, "disk"))
    return out


# ---- the installation -----------------------------------------------------------------------------------------------
class Server:
    def __init__(self, home: Path):
        self.home, self.app, self.queue = home, home / "app", home / "queue"
        self.state, self.secrets = home / "state", home / "secrets"
        self.pin = self.state / R.APP_PIN_FILE
        self.units = Path.home() / ".config/systemd/user"
        self.env = {"CLAUDE_RUNNER_HOME": str(home)}

    # ---- GitHub, as the bot --------------------------------------------------------------------------
    def token(self) -> str:
        file = self.secrets / "gh-bot.env"
        found = re.search(r"^GH_TOKEN=(\S+)$", file.read_text(), re.M) if file.exists() else None
        return found.group(1) if found else ""

    def api(self, *args: str, token: str = "") -> tuple[Any, str]:
        """(the answer, or None, and then what went wrong)"""
        p = sh("gh", "api", *args, env=R.clean_env(GH_TOKEN=token or self.token()))
        if p.returncode:
            return None, (p.stderr.strip() or p.stdout.strip())[-300:]
        return (json.loads(p.stdout) if p.stdout.strip() else {}), ""

    def bot_account(self, token: str) -> tuple[dict, list[str] | None, str]:
        """(the account a token belongs to, its scopes or None if it isn't a classic token, what went wrong)"""
        p = sh("gh", "api", "--include", "user", env=R.clean_env(GH_TOKEN=token))
        if p.returncode:
            return {}, None, (p.stderr.strip() or "GitHub doesn't accept it")[-300:]
        head, _, body = p.stdout.replace("\r\n", "\n").partition("\n\n")
        scopes = re.search(r"^x-oauth-scopes:[ \t]*(.*)$", head, re.M | re.I)
        return json.loads(body), [s.strip() for s in scopes.group(1).split(",") if s.strip()] if scopes else None, ""

    def repo_problem(self, repo: str, private: bool = False) -> str | None:
        """Why the bot can't work on this repo."""
        found, _ = self.api(f"repos/{repo}")
        if not found:
            return f"the bot can't reach {repo}"
        if not found.get("permissions", {}).get("push"):
            return f"the bot can only read {repo}"
        if private and not found.get("private"):
            return f"{repo} is public, and your settings and notes go there: make it private"
        return None

    def invitations(self) -> dict[str, int]:
        """The repos that the bot is invited to, in lower case."""
        found, _ = self.api("user/repository_invitations?per_page=100")
        return {i["repository"]["full_name"].lower(): i["id"] for i in found or []}

    def cloned_channel(self) -> str:
        """`stable` or `test` if app/ was cloned at that tag. Otherwise `main`, even when the tags exist: setup made the
        databases and services with this code, and an older release may not be able to read them."""
        if self.git(self.app, "symbolic-ref", "--quiet", "HEAD").returncode == 0:
            return "main"
        head = self.commit()
        return next((tag for tag in ("stable", "test") if head and self.commit(f"refs/tags/{tag}") == head), "main")

    def git(self, folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
        """git with the bot's token, which only github.com gets."""
        helper = f"credential.https://github.com.helper={R.CRED_HELPER}"
        env = {**R.clean_env(GH_TOKEN=self.token()), **R.GIT_ISOLATED}
        return sh("git", "-c", "credential.helper=", "-c", helper, "-C", folder, *args, env=env)

    # ---- settings ------------------------------------------------------------------------------------
    def config(self) -> dict:
        """The settings as the runner sees them."""
        cfg = load_toml(self.queue / "config.toml")
        local = self.home / "local.toml"
        R.merge_local_config(cfg, local.read_text() if local.exists() else None)
        return clis.routing.switch(cfg, clis.routing.switches(self.home / "state"))

    def repos(self) -> dict[str, dict]:
        return load_toml(self.queue / "repos.toml").get("repo", {})

    def script(self, name: str, *args: str) -> int:
        """Run one of the scripts next to this one, with its output on the terminal."""
        sys.stdout.flush()
        cmd = ["bash", str(self.app / "runner/bin" / name), *args]
        return subprocess.run(cmd, env=R.clean_env(**self.env), check=False).returncode

    # ---- versions ------------------------------------------------------------------------------------
    def commit(self, ref: str = "HEAD", folder: Path | None = None) -> str:
        return sh("git", "-C", folder or self.app, "rev-parse", "--verify", "--quiet", ref + "^{commit}").stdout.strip()

    def describe(self, commit: str) -> str:
        return (
            sh("git", "-C", self.app, "log", "-1", "--format=%h %s (%cs)", commit, "--").stdout.strip() or commit[:12]
        )

    def pinned(self) -> str:
        return self.pin.read_text().strip() if self.pin.exists() else ""

    @contextlib.contextmanager
    def idle(self) -> Iterator[None]:
        """No run may start while the code changes, and none may be going on."""
        with open(self.state / "lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stop("a run is in progress. Wait for it, or press Stop in the dashboard, and try again") from None
            yield

    def systemctl(self, *args: str) -> str:
        return sh("systemctl", "--user", *args).stdout.strip()

    def on(self, unit: str) -> bool:
        return self.systemctl("is-enabled", unit) == "enabled"

    def unit_text(self, unit: str) -> str:
        return (self.app / "runner/systemd" / unit).read_text().replace(UNIT_HOME, str(self.home))

    def stale_units(self) -> list[str]:
        """The installed units that aren't those of the code that is checked out."""
        return [
            u
            for u in (*UNITS, *DASHBOARD_UNITS, *HUB_UNITS, WORKER_UNIT)
            if (self.units / u).exists()
            and (self.app / "runner/systemd" / u).exists()  # not in a version from before the rename
            and (self.units / u).read_text() != self.unit_text(u)
        ]

    def install_units(self, *units: str) -> None:
        self.units.mkdir(parents=True, exist_ok=True)
        for unit in units:
            (self.units / unit).write_text(self.unit_text(unit))
        self.systemctl("daemon-reload")

    def renew_units(self) -> bool:
        """Whether there was one to renew."""
        stale = self.stale_units()
        if stale:
            self.install_units(*stale)
        return bool(stale)

    def refresh(self) -> None:
        """After the code changed: the units and the services. The runner is started anew by its timer."""
        self.renew_units()
        for unit in ("agent-dashboard.service", "agent-hub.service"):
            if self.on(unit):
                self.systemctl("restart", unit)

    def link(self) -> None:
        """The command, where the user's shell finds it."""
        link = Path.home() / ".local/bin/agentdiner"
        if not link.exists() and not link.is_symlink():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(self.app / "agentdiner")

    def is_worker(self) -> bool:
        return (self.secrets / K.LOGIN_FILE).exists()


# ---- doctor ---------------------------------------------------------------------------------------------------------
def secret_checks(s: Server) -> list[Check]:
    if not s.secrets.is_dir():
        return [fail(f"{s.secrets} is missing", "Run: agentdiner setup", "secrets")]
    loose = [p for p in (s.secrets, *s.secrets.glob("*.env")) if p.stat().st_mode & 0o077]
    out = [fail(f"others can read {p}", f"Run: chmod {700 if p.is_dir() else 600} {p}", "secrets") for p in loose]
    return out or [ok("only this user can read the secrets")]


def github_checks(s: Server, cfg: dict) -> list[Check]:
    bot = cfg.get("github", {}).get("bot", "")
    if not s.token():
        return [fail(f"no GH_TOKEN in {s.secrets / 'gh-bot.env'}", "Run: agentdiner setup")]
    account, scopes, problem = s.bot_account(s.token())
    if problem:
        return [fail("GitHub doesn't accept the bot's token", problem)]
    out = [scope_check(scopes)]
    if account["login"].lower() != bot.lower():
        out.append(fail(f"the bot's token belongs to {account['login']}, but config.toml says bot = {bot!r}"))
    before = len(out)
    queue = cfg.get("github", {}).get("queue_repo", "")
    names = {queue: True, **{r: False for r, v in s.repos().items() if v.get("enabled", True)}}
    invited = s.invitations()
    for name, private in names.items():
        if name.lower() in invited:
            out.append(fail(f"the bot hasn't accepted the invitation to {name}", "Run: agentdiner setup"))
        elif found := s.repo_problem(name, private):
            out.append(fail(found, "Invite it as a collaborator with write access"))
    if len(out) == before:
        count = len(names) - 1
        out.append(ok(f"the bot can work on {count} {'repo' if count == 1 else 'repos'} and your queue repo"))
    return out


def scope_check(scopes: list[str] | None) -> Check:
    if scopes is None:
        text = "the bot's token is not a classic one, so it may not reach repos where the bot is only a collaborator"
        return warn(text)
    if "repo" not in scopes:
        return fail("the bot's token has no `repo` scope", "Make a classic token with only that scope")
    if len(scopes) > 1:
        return warn(f"the bot's token can do more than it needs: {', '.join(scopes)}", "Only `repo` is needed")
    return ok("the bot's token works and has only the `repo` scope")


def login_checks(s: Server, cfg: dict) -> list[Check]:
    out = []
    for name, setup in clis.routing.setups(cfg).items():
        if not setup.enabled:
            continue
        if name not in clis.CLIS:
            out.append(fail(f"config.toml turns on {name!r}, which isn't supported"))
            continue
        cli = clis.CLIS[name]
        problem = cli.problem(s.secrets, setup)
        out.append(
            fail(*problem, "server" if setup.server else "login", name) if problem else ok(f"{cli.label} is ready")
        )
    return out


# ---- health: the same checks, for the dashboard ---------------------------------------------------------------------
def health_report(s: Server, more: Sequence[dict[str, str]] = ()) -> dict[str, Any]:
    """This machine's report, as health.clean() reads it: what is wrong here, and how the owner logs in to each CLI.
    `more`: problems that the caller knows of."""
    found: list[dict[str, str]] = []
    try:
        cfg = s.config()
    except Stop as e:
        cfg = {}
        if not s.is_worker():  # a new worker gets them from the hub in a moment
            found.append(health.problem("settings", str(e)))
    parts: list[Callable[[], list[Check]]] = [
        lambda: system_checks(LOW_DISK_GB, s.is_worker()),
        lambda: secret_checks(s),
        lambda: login_checks(s, cfg),
    ]
    for part in parts:
        try:
            checks = [c for c in part() if c.level == "fail"]
        except Exception as e:  # noqa: BLE001  (one broken check must not hide the others)
            checks = [fail(f"a check broke: {type(e).__name__}: {e}")]
        for c in checks:
            label = f"{clis.CLIS[c.cli].label} isn't ready: " if c.cli else ""
            found.append(health.problem(c.id, f"{label}{c.text}", c.hint, c.cli))
    now, logins = dt.datetime.now().timestamp(), {}
    for name, setup in clis.routing.setups(cfg).items():
        if name in clis.CLIS and not setup.server:
            cli, key = clis.CLIS[name], setup.auth == clis.routing.API_KEY
            hint, command = health.split(cli.login_help(s.secrets, key))
            changed = cli.login_changed(s.secrets, key)
            logins[name] = {"age": max(0.0, now - changed) if changed else None, "hint": hint, "command": command}
    report: dict[str, Any] = {"problems": [*found, *more], "logins": logins}
    report |= {"system": "mac" if macos.here() else "linux", "restart": restart_command(s), "log": log_command(s)}
    for rec in (*report["problems"], *logins.values()):
        # `agentdiner` is a link that the user's shell may not find
        rec["command"] = re.sub(r"^agentdiner ", f"{s.app}/agentdiner ", str(rec["command"]))
    return report


def keep_health(s: Server) -> None:
    """The server's own report, in state/. Best effort: nothing depends on it."""
    with contextlib.suppress(OSError):
        W.write_json(s.state / health.FILE, health.clean(health_report(s), dt.datetime.now().timestamp()))


def restart_command(s: Server) -> str:
    if not s.is_worker():
        return "systemctl --user start agentdiner.service"
    mac = f"launchctl kickstart -k gui/{os.getuid()}/{macos.LABEL}"
    return mac if macos.here() else f"systemctl --user restart {WORKER_UNIT}"


def log_command(s: Server) -> str:
    return worker_log(s) if s.is_worker() else "journalctl --user -u agentdiner -n 50"


def code_checks(s: Server, cfg: dict) -> list[Check]:
    head, pin = s.commit(), s.pinned()
    if not head:
        return [fail(f"{s.app} is not a git checkout", "Clone agentdiner there")]
    channel = cfg.get("self", {}).get("channel", "main")
    out = [ok(f"code: {s.describe(head)}, channel {channel}")]
    if pin:
        out.append(warn("the code is held at this version", "To get updates again: agentdiner update"))
        if head != pin:
            out.append(fail(f"the code should be held at {pin[:12]}, but isn't there"))
    if sh("git", "-C", s.app, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        hint = "Updates may fail. Keep your own changes in a fork"
        out.append(warn(f"files in {s.app} were changed", hint))
    last = s.state / R.LAST_PULL_FILE
    if last.exists() and dt.datetime.now().timestamp() - last.stat().st_mtime > 86400:
        out.append(warn("no update worked for more than a day", "See: journalctl --user -u agentdiner"))
    return out


def config_checks(s: Server) -> list[Check]:
    p = sh(sys.executable, APP / "scripts/validate.py", "--instance", s.queue)
    if p.returncode:
        return [fail("config.toml or repos.toml has problems", (p.stdout + p.stderr).strip()[-2000:])]
    local = s.home / "local.toml"
    wrong = R.merge_local_config({}, local.read_text() if local.exists() else None)
    return [fail(w) for w in wrong] or [ok("the settings are valid")]


def image_check(s: Server) -> Check:
    p = sh("bash", APP / "runner/bin/build-image.sh", "--check", env=R.clean_env(**s.env))
    if p.returncode == 3:
        hint = "The next run builds it. To do it now: agentdiner update"
        if s.is_worker():
            hint = f"The worker builds it by itself. See: {worker_log(s)}"
        return warn("the agent's image is missing or out of date", hint)
    return fail("can't check the agent's image", p.stderr.strip()[-300:]) if p.returncode else ok("the agent's image")


def service_checks(s: Server) -> list[Check]:
    out = []
    timer, dashboard = s.on("agentdiner.timer"), s.on("agent-dashboard.service")
    old = [u for u in OLD_UNITS if s.on(u)]
    if old:
        text = f"{' and '.join(old)} from before the rename still on"
        out.append(fail(text, f"Run: systemctl --user disable --now {' '.join(old)}") if timer else warn(text))
    if stale := s.stale_units():
        out.append(warn(f"not the current version of: {', '.join(stale)}", "Run: agentdiner update"))
    if timer:
        out.append(ok("the timer is on"))
    else:
        out.append(warn("the timer is off: nothing runs", "Run: systemctl --user enable --now agentdiner.timer"))
    if not dashboard:
        out.append(warn("the dashboard is not installed", f"Run: {s.app}/runner/bin/install-dashboard.sh"))
    elif s.systemctl("is-active", "agent-dashboard.service") != "active":
        out.append(fail("the dashboard isn't running", "See: journalctl --user -u agent-dashboard"))
    else:
        out.append(ok("the dashboard runs"))
    if s.config().get("hub"):
        if s.systemctl("is-active", "agent-hub.service") == "active":
            out.append(ok("the hub for the other runners runs"))
        else:
            out.append(fail("the hub for the other runners isn't running", "See: journalctl --user -u agent-hub"))
    if (result := s.systemctl("show", "agentdiner.service", "-p", "Result", "--value")) not in ("", "success"):
        out.append(fail(f"the last run ended with: {result}", "See: journalctl --user -u agentdiner"))
    today = dt.datetime.now(dt.UTC).date()
    for file in (s.home / "PAUSE", s.queue / "PAUSE"):
        if file.exists() and (why := R.pause_reason(file.read_text(), today)):
            out.append(warn(f"the queue is paused by {file} ({why})", "Resume it in the dashboard, or delete the file"))
    return out


def store_checks(s: Server, cfg: dict) -> list[Check]:
    try:
        problem = tasks.store_problem(cfg, s.state)
    except RuntimeError as e:
        problem = str(e)
    out = [fail(problem)] if problem else []
    for name in (tasks.DB_FILE, "metrics.db"):
        file = s.state / name
        if not file.exists():
            continue
        try:
            with contextlib.closing(sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True, timeout=20)) as db:
                answer = db.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.Error as e:
            answer = str(e)
        if answer != "ok":
            out.append(fail(f"{file} is damaged: {answer[:200]}", f"Daily copies are in {s.state / 'backups'}"))
    return out or [ok("the tasks can be read")]


def hider(s: Server, cfg: dict) -> Callable[[str], str]:
    """Takes names and addresses out of a text, so that it can go in a public issue."""
    gh, preview = cfg.get("github", {}), cfg.get("preview", {})
    names = [(gh.get("queue_repo"), "<queue repo>"), (gh.get("owner"), "<owner>"), (gh.get("bot"), "<bot>")]
    names += [(preview.get("host"), "<address>"), (preview.get("link_host"), "<host name>")]
    names += [(cfg.get("hub", {}).get("host"), "<address>")]
    if s.is_worker():
        names += [((W.read_json(s.secrets / K.LOGIN_FILE) or {}).get("host"), "<hub>")]
    names += [(getpass.getuser(), "<user>"), (socket.gethostname(), "<host name>")]
    for i, repo in enumerate(s.repos(), 1):
        names += [(repo, f"<repo {i}>"), (repo.partition("/")[2], f"<repo {i}>")]
    names += [(str(gh.get("queue_repo") or "").partition("/")[2], "<queue repo>")]
    pairs = sorted(((str(n), to) for n, to in names if n), key=lambda p: -len(p[0]))

    def hide(text: str) -> str:
        for name, to in pairs:
            text = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", to, text, flags=re.I)
        return text

    return hide


def doctor(s: Server, public: bool = False) -> int:
    if macos.here() and s.is_worker():
        macos.use_machine(s.home)
    checks = system_checks(LOW_DISK_GB, s.is_worker())
    cfg: dict = {}
    if s.is_worker():
        parts: list[Callable[[], list[Check]]] = [
            lambda: secret_checks(s),
            lambda: worker_checks(s),
            lambda: login_checks(s, cfg),
            lambda: [image_check(s)],
        ]
    elif not s.state.is_dir() or not (s.queue / "config.toml").exists():
        checks.append(fail(f"agentdiner is not set up in {s.home}", "Run: agentdiner setup"))
        parts = []
    else:
        parts = [
            lambda: config_checks(s),
            lambda: code_checks(s, cfg),
            lambda: secret_checks(s),
            lambda: github_checks(s, cfg),
            lambda: login_checks(s, cfg),
            lambda: [image_check(s)],
            lambda: store_checks(s, cfg),
            lambda: service_checks(s),
        ]
    try:
        cfg = s.config() if parts else {}
    except Stop as e:
        checks.append(fail(str(e)))
        parts = []
    if parts and not s.is_worker():
        keep_health(s)  # what the dashboard shows
    for part in parts:
        try:
            checks += part()
        except Exception as e:  # noqa: BLE001  (one broken check must not hide the others)
            checks.append(fail(f"a check broke: {type(e).__name__}: {e}"))
    hide: Callable[[str], str] = str
    if public:
        try:
            hide = hider(s, cfg)
        except Stop:
            cfg = {}
        if not cfg:
            print("The settings can't be read, so names aren't hidden. Look through this before you post it.\n")
    return 0 if show(checks, hide) else 1


# ---- update and rollback ----------------------------------------------------------------------------------------------
def update(s: Server, hold: bool = False) -> int:
    before, pin = s.commit(), s.pinned()
    if not before:
        raise Stop(f"{s.app} is not a git checkout")
    with s.idle():
        s.pin.unlink(missing_ok=True)
        if s.script("run-queue.sh", "--update-only"):
            if pin:
                s.pin.write_text(pin + "\n")
            raise Stop("the update failed: see above")
        s.refresh()
        after = s.commit()
        if hold:
            s.pin.write_text(after + "\n")
    print(f"{'Updated to' if after != before else 'Already at the newest version:'} {s.describe(after)}")
    if after != before:
        print("To go back: agentdiner rollback")
    if hold:
        print("It stays at this version until the next `agentdiner update`.")
    print()
    return doctor(s)


def last_version(s: Server) -> str:
    """The version that ran before this one."""
    head = s.commit()
    log = sh("git", "-C", s.app, "reflog", "show", "--format=%H", "HEAD", "--").stdout.split()
    return next((c for c in log if c != head), "")


def newer_data(s: Server, commit: str) -> str | None:
    """Why the code of this commit can't read the server's data: old code refuses a newer database."""
    for name, module, ask in (
        (tasks.DB_FILE, "tasks.py", "SELECT value FROM meta WHERE key = 'schema'"),
        ("metrics.db", "metrics.py", "PRAGMA user_version"),
    ):
        if not (s.state / name).exists():
            continue
        code = sh("git", "-C", s.app, "show", f"{commit}:runner/bin/{module}").stdout
        known = re.search(r"^SCHEMA_VERSION = (\d+)", code, re.M)
        with contextlib.closing(sqlite3.connect(f"{(s.state / name).as_uri()}?mode=ro", uri=True, timeout=20)) as db:
            row = db.execute(ask).fetchone()
        if known and row and int(row[0]) > int(known.group(1)):
            return f"{name} was already changed for newer code, and that version can't read it"
    return None


def rollback(s: Server, ref: str = "") -> int:
    if s.pinned() and not ref:
        raise Stop(
            "the code is already held at an earlier version. To go further back, name it: agentdiner rollback <ref>"
        )
    if ref.startswith("-"):
        raise Stop(f"{ref} is not a version")
    if ref and not s.commit(ref):
        s.git(s.app, "fetch", "--quiet", "--tags", "--force", "origin")
    commit = s.commit(ref) if ref else last_version(s)
    if not commit:
        raise Stop(
            f"there is no version {ref}" if ref else "no earlier version is known. Name one: agentdiner rollback <ref>"
        )
    if "app-pin" not in sh("git", "-C", s.app, "show", f"{commit}:runner/bin/run-queue.sh").stdout:
        raise Stop("that version can't be held: it would update itself at the next run")
    if problem := newer_data(s, commit):
        raise Stop(problem)
    with s.idle():
        s.pin.write_text(commit + "\n")
        if s.script("run-queue.sh", "--update-only") and s.commit() != commit:
            s.pin.unlink()
            raise Stop("nothing was rolled back: see above")
        s.refresh()
    print(f"Back at {s.describe(commit)}. It stays there until the next `agentdiner update`.\n")
    return doctor(s)


def old_install(s: Server) -> int:
    """Back to the units from before the rename, which run the code in <home>/queue."""
    timer = OLD_UNITS[0]
    if not (s.units / timer).exists():
        raise Stop(f"there is no {timer} on this server to go back to")
    with s.idle():
        new = [u for u in ("agentdiner.timer", "agent-dashboard.service") if (s.units / u).exists()]
        if new:
            s.systemctl("disable", "--now", *new)
        for unit in OLD_UNITS:
            if (s.units / unit).exists():
                s.systemctl("enable", "--now", unit)
    if not s.on(timer):
        raise Stop(f"{timer} didn't start: see systemctl --user status {timer}")
    print("The old installation runs again. To return: agentdiner setup")
    return 0


# ---- setup ----------------------------------------------------------------------------------------------------------
def ask(question: str, default: str = "", valid: Callable[[str], str | None] = lambda _: None) -> str:
    """Ask until the answer is fine. `valid` returns what is wrong with one."""
    while True:
        answer = input(f"{question}{f' [{default}]' if default else ''}: ").strip() or default
        problem = valid(answer)
        if not problem:
            return answer
        print(f"  {problem}")


def matches(pattern: str, example: str) -> Callable[[str], str | None]:
    return lambda text: None if re.fullmatch(pattern, text) else f"Like this: {example}"


def step(title: str) -> None:
    print(f"\n== {title}")


def wait_for(problem: Callable[[], str | None], first: str) -> None:
    """Tell the owner what to do, and wait until it is done."""
    found = problem()
    if found:
        print(first)
    while found:
        print(f"  Not yet: {found}")
        input("Press Enter to check again (Ctrl-C to stop; you can run setup again later). ")
        found = problem()


def fill(text: str, values: dict[str, dict[str, object]]) -> str:
    """Set keys in a config file and keep its comments. Every key has to be in the file already."""
    out, section, left = [], "", {(s, k) for s, keys in values.items() for k in keys}
    for line in text.splitlines():
        if m := re.fullmatch(r"\[([\w.]+)\]\s*", line):
            section = m.group(1)
        elif (m := re.fullmatch(r'(\w+) = ("[^"]*"|\[[^\]]*\]|[^\s#]+)(\s*#.*)?', line)) and (
            section,
            m.group(1),
        ) in left:
            left.remove((section, m.group(1)))
            line = f"{m.group(1)} = {toml(values[section][m.group(1)])}{m.group(3) or ''}"
        out.append(line)
    if left:
        raise Stop(f"the example config has no {sorted(left)}")
    return "\n".join(out) + "\n"


def toml(value: object) -> str:
    """A string or a list of strings: JSON writes them the same way."""
    return json.dumps(value, ensure_ascii=False)


def repos_toml(example: str, repos: dict[str, dict[str, str]]) -> str:
    """The example's explanation with these repos. The commands the agent may run come from the example too: they go by
    the tool in a repo's commands (npm, uv)."""
    known = {str(r["setup_cmd"]).split()[0]: r["allowed_tools"] for r in tomllib.loads(example)["repo"].values()}
    out = [re.split(r"^\[repo\.", example, maxsplit=1, flags=re.M)[0].rstrip()]
    for name, commands in repos.items():
        words = " ".join(commands.values()).split()
        allowed: list[str] = next((rules for tool, rules in known.items() if tool in words), [])
        lines = [f"{key} = {toml(command)}" for key, command in commands.items() if command]
        out.append("\n".join([f"[repo.{toml(name)}]", *lines, f"allowed_tools = {toml(allowed)}"]))
    return "\n\n".join(out) + "\n"


def own_address() -> str:
    """This server's address in its network. Nothing is sent: connecting a UDP socket only picks the way out."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            return str(sock.getsockname()[0])
    except OSError:
        return ""


def bad_reset(text: str) -> str | None:
    try:
        R.next_reset(text, dt.datetime.now(dt.UTC))
    except (R.RunnerError, ValueError):
        return "A day, a time and a time zone, like this: Tue 23:00 Europe/Berlin"
    return None


class Setup:
    def __init__(self, s: Server):
        self.s = s
        self.bot: dict = {}

    def run(self) -> int:
        s = self.s
        if APP != s.app.resolve():
            raise Stop(f"this checkout has to be {s.app} (it is {APP}): the services and updates use that path")
        step("This server")
        if not show(system_checks(FIRST_BUILD_GB if not (s.state / "image.hash").exists() else LOW_DISK_GB)):
            raise Stop("fix the lines with FAIL, then run setup again")
        for name in ("secrets", "mirrors", "work", "logs", "state"):
            (s.home / name).mkdir(exist_ok=True)
        s.secrets.chmod(0o700)
        first = not (s.units / "agentdiner.timer").exists()
        self.bot_login()
        if (s.queue / "config.toml").exists():
            step("Your settings")
            print(f"Using the ones in {s.queue}.")
        else:
            self.queue_repo()
        self.publish()
        self.repo_access()
        self.local_settings()
        checks = config_checks(s)
        if not show(checks):
            raise Stop("fix the settings in your queue repo, then run setup again")
        self.logins()
        self.store()
        if first and not (s.home / "PAUSE").exists():
            (s.home / "PAUSE").write_text("# Written by setup. Resume in the dashboard, or delete this file.\n")
        self.install()
        step("Check")
        code = doctor(s)
        print(self.last_words())
        return code

    def bot_login(self) -> None:
        s = self.s
        step("The bot's GitHub account")
        if not s.token():
            print(
                "agentdiner works with a second GitHub account of yours, the bot. Its pushes and comments are then not\n"
                "yours, and it reaches only the repos you invite it to. Create it on github.com if you have none yet.\n"
                "Signed in as the bot, make a classic token with only the `repo` scope:\n"
                "  https://github.com/settings/tokens/new?scopes=repo&description=agentdiner"
            )
        token = s.token()
        while True:
            token = token or getpass.getpass("The bot's token (not shown): ").strip()
            account, scopes, problem = s.bot_account(token) if token else ({}, None, "it is empty")
            if problem:
                print(f"  That doesn't work: {problem}")
            elif show([scope_check(scopes)]):
                break
            token = ""
        if token != s.token():
            write_secret(s.secrets / "gh-bot.env", f"GH_TOKEN={token}\n")
        self.bot = account
        print(f"The bot is {account['login']}.")

    def queue_repo(self) -> None:
        """Ask everything config.toml needs, and put the first settings in the owner's repo."""
        s, bot = self.s, self.bot["login"]
        step("Your settings")

        def not_bot(text: str) -> str | None:
            if text.lower() == bot.lower():
                return "That is the bot. The owner has to be another account: yours"
            return matches(LOGIN, "octocat")(text)

        owner = ask("Your own GitHub login (only this account can start work)", valid=not_bot)
        print("Your settings live in a private repo of your own, which this server follows.")
        repo = ask("Its name", f"{owner}/my-queue", matches(R.REPO_PATTERN, f"{owner}/my-queue"))
        if not (s.queue / ".git").exists():
            wait_for(
                lambda: self.join(repo, private=True),
                f"Create {repo} as a private repo: https://github.com/new\n"
                f"Then invite {bot} to it with write access: https://github.com/{repo}/settings/access",
            )
            p = s.git(s.home, "clone", "--quiet", f"https://github.com/{repo}.git", str(s.queue))
            if p.returncode:
                raise Stop(f"can't clone {repo}: {p.stderr.strip()[-300:]}")
        if (s.queue / "config.toml").exists():
            print("It has settings already, so those are used.")
            return
        self.first_files(owner, repo)

    def join(self, repo: str, private: bool = False) -> str | None:
        """Accept the owner's invitation to a repo they named, then say what still is in the way."""
        if (number := self.s.invitations().get(repo.lower())) is not None:
            self.s.api("--method", "PATCH", f"user/repository_invitations/{number}")
        return self.s.repo_problem(repo, private)

    def first_files(self, owner: str, repo: str) -> None:
        s, example = self.s, APP / "examples/instance"
        print(
            "\nWhich repos may the agent work on? You can add more later, in repos.toml.\n"
            "The agent may only run commands that go with the ones you give for a repo. With none, it can write code but\n"
            "not run it, and its PRs are untested."
        )
        repos: dict[str, dict[str, str]] = {}
        while True:
            pattern = rf"(?:{R.REPO_PATTERN})?"
            name = ask("A repo, or Enter for no more", valid=matches(pattern, f"{owner}/webapp"))
            if not name:
                break
            repos[name] = {
                "setup_cmd": ask("  Command that prepares it for its tests, e.g. npm ci (Enter: none)"),
                "test_cmd": ask("  Command that has to pass before a PR is opened, e.g. npm test (Enter: none)"),
            }
        print(
            "\nBy default the agent only works in the last 48 hours before your weekly usage limit resets, on what you\n"
            "would not have used. Claude Code shows the reset with /usage. You can change this later in config.toml."
        )
        reset = ask("When does it reset", "Tue 23:00 UTC", bad_reset)
        extras = [
            e
            for e, what in (
                ("browser", "a browser, for UI work and e2e tests"),
                ("blender", "Blender, for scripted art"),
            )
            if ask(f"Should the agent have {what}? (y/n)", "n", matches("[yYnN]", "y")).lower() == "y"
        ]
        shutil.copytree(example, s.queue, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.toml"))
        (s.queue / "repos.toml").write_text(repos_toml((example / "repos.toml").read_text(), repos))
        github: dict[str, object] = {"owner": owner, "bot": self.bot["login"], "queue_repo": repo}
        values: dict[str, dict[str, object]] = {
            "github": github,
            "cli.claude.window": {"reset": reset},
            "container": {"extras": extras},
        }
        # Last, because a config.toml means that all of this is done.
        (s.queue / "config.toml").write_text(fill((example / "config.toml").read_text(), values))

    def publish(self) -> None:
        """Commit and push the first settings, also when an earlier setup stopped before that."""
        s = self.s
        if not s.git(s.queue, "rev-parse", "--verify", "--quiet", "HEAD").returncode:
            if s.git(s.queue, "symbolic-ref", "--short", "HEAD").stdout.strip() != "main":
                raise Stop(f"the default branch of the repo in {s.queue} has to be main")
            if not s.git(s.queue, "ls-files", "--error-unmatch", "config.toml").returncode:
                return self.push()
        s.git(s.queue, "symbolic-ref", "HEAD", "refs/heads/main")
        email = f"{self.bot['id']}+{self.bot['login']}@users.noreply.github.com"
        who = ["-c", f"user.name={self.bot['login']}", "-c", f"user.email={email}"]
        s.git(s.queue, "add", "--all")
        p = s.git(s.queue, *who, "commit", "--quiet", "-m", "First settings, written by agentdiner setup")
        if p.returncode:
            raise Stop(f"can't commit the settings in {s.queue}: {(p.stderr or p.stdout).strip()[-300:]}")
        self.push()

    def push(self) -> None:
        s = self.s
        there = s.commit("refs/remotes/origin/main", s.queue)
        if there == s.commit(folder=s.queue):
            return
        if there and s.git(s.queue, "merge-base", "--is-ancestor", there, "HEAD").returncode:
            return  # behind: run-queue.sh pulls it
        p = s.git(s.queue, "push", "--quiet", "--set-upstream", "origin", "main")
        if p.returncode:
            raise Stop(f"can't push the settings: {p.stderr.strip()[-300:]}")
        print("The settings are in your repo. Change them there from now on.")

    def repo_access(self) -> None:
        for name, entry in self.s.repos().items():
            if entry.get("enabled", True):
                url = f"https://github.com/{name}/settings/access"
                wait_for(partial(self.join, name), f"Invite {self.bot['login']} with write access: {url}")

    def local_settings(self) -> None:
        """The two settings that aren't in the repo: this server's address, and which versions of the code it gets."""
        local = self.s.home / "local.toml"
        if local.exists():
            return
        step("The dashboard")
        print("It is a web page with a password, for your home network or VPN. Don't open it to the internet.")
        valid = matches(R.IPV4.pattern, "192.168.1.10")
        host = ask("This server's address in that network", own_address(), valid)
        channel = self.s.cloned_channel()
        local.write_text(
            f"# Only for this server, not in git.\n[preview]\nhost = {toml(host)}\n\n"
            f"[self]\nchannel = {toml(channel)}  # which versions of agentdiner it gets: stable, test, edge or main\n"
        )
        print(f"This server follows agentdiner's channel {channel}. Change it in {local}.")

    def logins(self) -> None:
        step("The agents' logins")
        for name, setup in clis.routing.setups(self.s.config()).items():
            if setup.enabled and name in clis.CLIS:
                cli, key = clis.CLIS[name], setup.auth == clis.routing.API_KEY
                if setup.server:  # nothing here has to wait for it
                    problem = cli.problem(self.s.secrets, setup)
                    show([fail(*problem, "server", name)] if problem else [ok(f"{cli.label} is ready")])
                    continue
                if isinstance(cli, clis.HomeCli) and not key and cli.problem(self.s.secrets, setup):
                    login(self.s, name)
                if problem := cli.problem(self.s.secrets, setup):
                    wait_for(partial(self.lacks, cli, setup), f"{cli.label}: {problem[1]}")
                if (file := cli.login_file(self.s.secrets, key)).exists():
                    file.chmod(0o600)
                print(f"{cli.label} is ready.")

    def lacks(self, cli: clis.Cli, setup: clis.routing.Setup) -> str | None:
        problem = cli.problem(self.s.secrets, setup)
        return problem[0] if problem else None

    def store(self) -> None:
        """A new server with `store = "local"` starts with an empty database. Tasks that are on GitHub are moved by hand."""
        s, cfg = self.s, self.s.config()
        if not tasks.store_problem(cfg, s.state):
            return
        gh = cfg["github"]
        issues, problem = s.api(f"repos/{gh['queue_repo']}/issues?state=all&per_page=1")
        if problem or issues or (s.state / tasks.ACTIVE_FILE).exists():
            print(tasks.store_problem(cfg, s.state))
            return
        who = {"owner": gh["owner"], "bot": gh["bot"], "actor": gh["bot"]}
        tasks.LocalTasks(s.state / tasks.DB_FILE, **who, create=True)
        tasks.use_store(s.state, "local")

    def install(self) -> None:
        s, repo = self.s, self.s.config()["github"]["queue_repo"]
        step("The agent's image and the services (the first time takes a while)")
        if s.script("install.sh", repo) or s.script("install-dashboard.sh"):
            raise Stop("the installation failed: see above. Run setup again once it is fixed")
        step("What a run would do now")
        if s.script("run-queue.sh", "--dry-run"):
            raise Stop("the dry run failed: see above. Run setup again once it is fixed")
        if s.script("install.sh", repo, "--enable-timer"):
            raise Stop("the timer can't be turned on: see above")
        s.link()

    def last_words(self) -> str:
        paused = (self.s.home / "PAUSE").exists()
        return (
            f"\n{'The queue is paused. ' if paused else ''}Open the dashboard at the address above"
            f"{', add a task, and press Resume when you are ready' if paused else ''}.\n"
            "PRs are never merged by themselves until you turn that on: [automerge] in config.toml."
        )


def login(s: Server, name: str) -> int:
    """Run a CLI's own login in the agent's image, with an empty home, and keep what it saved."""
    cli, cfg = clis.CLIS.get(name), clis.routing.fill_old(s.config())
    if cli is None:
        raise Stop(f"{name!r} isn't supported: use one of {', '.join(clis.CLIS)}")
    if not isinstance(cli, clis.HomeCli):
        raise Stop(f"{cli.label} has no login here. {cli.login_help(s.secrets)}")
    if (setup := clis.routing.setups(cfg).get(name)) and setup.server:
        raise Stop(f'{cli.label} needs no login: config.toml has auth = "none", with a model server of your own')
    if name not in clis.routing.installs(cfg, clis.CLIS):
        raise Stop(f"{cli.label} needs its section in config.toml first: [cli.{name}] with a version and a model")
    step(f"{cli.label}'s login")
    if macos.here() and s.is_worker():  # podman means agentdiner's own machine here, as for the worker
        macos.use_machine(s.home)
        try:
            macos.start_machine()
        except macos.MacError as e:
            raise Stop(f"{e}. `agentdiner doctor` says what to do") from None
    if s.script("build-image.sh", "--if-changed"):
        raise Stop("the agent's image can't be built: see above")
    folder = s.secrets / name
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix="login-") as home:
        run = [
            "podman",
            "run",
            "--rm",
            "-it",
            R.load_executor().USERNS,
            "-v",
            f"{home}:{cli.at}:Z",
            *cli.env_args(),
            cfg["claude"]["image"],
        ]
        code = subprocess.run([*run, *cli.login_command], env=R.clean_env(**s.env)).returncode
        if code:
            raise Stop(f"{cli.label}'s login ended with an error. The login from before, if any, is still there")
        try:
            cli.save_login(s.secrets, Path(home))
        except clis.LoginError as e:
            raise Stop(str(e)) from None
    waits = s.state / f"cooldown-{name}.json"
    with contextlib.suppress(OSError, ValueError, AttributeError):
        if json.loads(waits.read_text()).get("reason") == clis.routing.LOGIN_ENDED:
            waits.unlink()
    print(f"{cli.label} has a login.")
    if not s.is_worker():  # a worker tells the hub by itself
        keep_health(s)
    return 0


def write_secret(path: Path, text: str) -> None:
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        f.write(text)


# ---- more runners -----------------------------------------------------------------------------------------------------
HUB_START_S = 15


def invite(s: Server, name: str, host: str = "", port: int = 0) -> str:
    """The code with which a machine joins this server. The first time, this also starts the hub."""
    if s.is_worker():
        raise Stop("this machine is a worker itself. Run this on the server that it belongs to")
    taken = (R.LOCAL_LANE, *runners.SETTINGS)
    if not W.RUNNER_NAME.fullmatch(name) or name in taken:
        raise Stop(
            f"a runner's name has lower-case letters, digits and -, at most 32, and isn't one of: {', '.join(taken)}"
        )
    if port and not 1024 <= port <= 65535:
        raise Stop("--port must be a number from 1024 to 65535")
    local, cfg = s.home / "local.toml", s.config()
    if "hub" in load_toml(local):
        if host or port:
            raise Stop(f"the hub has an address already. Change it in {local}: the runners then have to join again")
    else:
        host = host or cfg.get("preview", {}).get("host") or own_address()
        if not R.IPV4.fullmatch(host):
            raise Stop("this server's address isn't known. Add it: --host <its address in your network>")
        before = local.read_text().rstrip() + "\n\n" if local.exists() else ""
        local.write_text(
            f"{before}[hub]  # where the other runners connect\n"
            f"host = {toml(host)}\nport = {port or hub_service.PORT}\n"
        )
    where = hub_service.address(s.home)
    if not where:
        raise Stop(f"[hub] in {local} has no usable host")
    hub = H.Hub(s.state)
    try:
        hub.fingerprint()  # makes the certificate
        hub.listening.unlink(missing_ok=True)
        s.install_units(*HUB_UNITS)
        s.systemctl("enable", "agent-hub.service")
        s.systemctl("restart", "agent-hub.service")
        # Not by connecting to it: the firewall rules in the manual keep this user off the network's addresses.
        until = time.monotonic() + HUB_START_S
        while not hub.listening.exists():
            if time.monotonic() >= until:
                raise Stop("the hub doesn't start. See: journalctl --user -u agent-hub")
            time.sleep(0.2)
        return hub.invite(name, *where)
    except H.HubError as e:
        raise Stop(str(e)) from None


def runner_add(s: Server, name: str, host: str, port: int) -> int:
    code = invite(s, name, host, port)
    label_for(s, s.config(), name)
    print(f"On {name}, as its own user for this (docs/guides/more-runners.md says how), within 15 minutes:\n")
    print(f"  agentdiner worker join {code}\n")
    print("The code works once. Whoever has it can take part in your tasks, so don't post it anywhere.")
    print("Afterwards `agentdiner runner list` shows whether it is ready.")
    return 0


def label_for(s: Server, cfg: dict, name: str) -> None:
    """The label that gives an issue to this runner. Tasks that are kept here need none made."""
    repo = cfg.get("github", {}).get("queue_repo")
    if not repo or tasks.active_store(s.state) == "local":
        return
    label, about = f"{R.RUNNER_LABEL}{name}", f"Only the runner {name} works on this"
    fields = [f"name={label}", "color=c5def5", f"description={about}"]
    _, problem = s.api("-X", "POST", f"repos/{repo}/labels", *(x for f in fields for x in ("-f", f)))
    if problem and "already_exists" not in problem:
        print(f"The label {label} can't be made ({problem}). You need it only to give {name} a certain task.\n")


def runner_list(s: Server) -> int:
    names = H.Hub(s.state).names() if (s.state / "hub").is_dir() else []
    if not names:
        print("There is only this server. To add another machine: agentdiner runner add <name>")
        return 0
    hub, probe = H.Hub(s.state), R.Runner.__new__(R.Runner)
    probe.state, probe.readonly, probe.home, probe.cfg = s.state, True, s.home, s.config()
    local = probe.problems(R.LOCAL_LANE)
    if local:
        print("this server needs you")
        show_problems(local)
    for name in names:
        at, away = hub.seen(name)["at"], probe.away(name)
        state = "working on a task" if not away and hub.jobs(name).is_dir() and any(hub.jobs(name).iterdir()) else ""
        seen = f", last seen {dt.datetime.fromtimestamp(at):%Y-%m-%d %H:%M}" if away == "offline" and at else ""
        print(f"{name:<20} {away or state or 'ready'}{seen}")
        show_problems(probe.problems(name))
    return 0


def show_problems(found: list[dict[str, str]]) -> None:
    for p in found:
        print(f"  {p['text']}")
        for line in filter(None, (p["hint"], *p["command"].splitlines())):
            print(f"    {line}")


def stop_command(s: Server, name: str) -> str:
    """How its owner ends the worker on that machine, which may be a Mac."""
    known = H.Hub(s.state).seen(name).get("health") or {} if (s.state / "hub").is_dir() else {}
    if known.get("system") == "mac":
        return f"launchctl bootout gui/$(id -u)/{macos.LABEL}; rm ~/Library/LaunchAgents/{macos.LABEL}.plist"
    return f"systemctl --user disable --now {WORKER_UNIT}"


def forget(s: Server, name: str) -> None:
    """Take a runner's access away, and what was set for it."""
    if not (s.state / "hub").is_dir() or not H.Hub(s.state).remove(name):
        raise Stop(f"there is no runner {name!r}: see `agentdiner runner list`")
    (s.state / f"{R.RUNNER_PAUSE}{name}").unlink(missing_ok=True)


def runner_remove(s: Server, name: str) -> int:
    stop = stop_command(s, name)
    forget(s, name)
    print(f"{name} can't connect any more. If it was working on a task, that goes back to the queue.")
    print(f"On {name}: {stop}")
    return 0


def worker_log(s: Server) -> str:
    """The command that shows it."""
    return f"tail -n 50 {macos.log_file(s.home)}" if macos.here() else f"journalctl --user -u {WORKER_UNIT} -n 50"


def worker_runs(s: Server) -> bool:
    return macos.service_runs() if macos.here() else s.systemctl("is-active", WORKER_UNIT) == "active"


def start_worker(s: Server) -> None:
    """Now, and at each start of the machine."""
    if macos.here():
        try:
            macos.install_service(s.home)
            macos.restart_service()
        except macos.MacError as e:
            raise Stop(str(e)) from None
        for _ in range(10):
            if worker_runs(s):
                break
            time.sleep(1)
    else:
        s.install_units(WORKER_UNIT)
        s.systemctl("enable", WORKER_UNIT)
        s.systemctl("restart", WORKER_UNIT)
    if not worker_runs(s):
        raise Stop(f"the worker doesn't start. See: {worker_log(s)}")


def worker_join(s: Server, code: str) -> int:
    """On a machine that is to do a server's work."""
    if s.token() or (s.queue / ".git").exists():
        raise Stop(f"{s.home} is a server already. A worker needs a user and a folder of its own")
    if not s.commit():
        raise Stop(f"{s.app} is no git checkout of agentdiner. Clone it there first: see docs/guides/more-runners.md")
    try:
        address, _ = W.read_join_code(code)
    except ValueError as e:
        raise Stop(str(e)) from None
    step("This machine")
    if macos.here():
        macos.use_machine(s.home)
    if not show(system_checks(FIRST_BUILD_GB, worker=True)):
        raise Stop("fix what failed, then run it again with the same code. After 15 minutes you need a new one")
    step("The hub")
    for folder in (s.state, s.secrets, s.queue, s.home / "work"):
        folder.mkdir(mode=0o700, exist_ok=True)
    s.secrets.chmod(0o700)
    try:
        name = K.join(s.home, code)
        token = W.read_json(s.secrets / K.LOGIN_FILE)["token"]
        (s.queue / "config.toml").write_text(W.call(address, token, "GET", "/version")["settings"])
    except W.Refused as e:
        raise Stop(f"the hub refused: {e}. Get a new code there: agentdiner runner add <name>") from None
    except W.Down as e:
        raise Stop(f"the hub at {address.host}:{address.port} doesn't answer: {e}") from None
    print(f"It is the runner {name} now. The hub decides which code and image it runs.")
    s.link()
    step("The agents' logins")
    later = []
    for cli_name, setup in clis.routing.setups(s.config()).items():
        if setup.enabled and cli_name in clis.CLIS:
            cli = clis.CLIS[cli_name]
            if problem := cli.problem(s.secrets, setup):
                later.append("\n".join(problem))
            else:
                print(f"{cli.label} is ready.")
    start_worker(s)
    if later:
        print(
            "This machine needs its own logins, of the same accounts. Until then the hub sends its tasks elsewhere.\n"
        )
        print("\n\n".join(later))
        print("\nThe worker sees a new login by itself, within a few seconds.")
    step("The rest goes by itself")
    print("It gets the hub's version and builds the agent's image, which takes a while the first time. To watch it:")
    print(f"  {worker_log(s)} -f")
    print("`agentdiner doctor` checks this machine, and `agentdiner runner list` on the server shows when it is ready.")
    return 0


def worker_checks(s: Server) -> list[Check]:
    out = []
    if s.stale_units():
        out.append(warn(f"not the current version of: {WORKER_UNIT}", f"Run: systemctl --user restart {WORKER_UNIT}"))
    if worker_runs(s):
        out.append(ok("the worker runs"))
    else:
        out.append(fail("the worker isn't running", f"See: {worker_log(s)}"))
    login = W.read_json(s.secrets / K.LOGIN_FILE) or {}
    token = login.pop("token", "")
    try:
        W.call(W.Address(**login), token, "GET", "/version", timeout=10)
        out.append(ok("the hub answers"))
    except (W.Down, W.Refused) as e:
        hint = "Is the server on, and does a firewall here or there block it?" if isinstance(e, W.Down) else ""
        out.append(fail(f"the hub at {login['host']}:{login['port']}: {e}", hint))
    return out


# ---- the command ------------------------------------------------------------------------------------------------------
def default_home() -> Path:
    """Where the server's files are: the folder around the checkout in <home>/app."""
    return Path(os.environ.get("CLAUDE_RUNNER_HOME") or (APP.parent if APP.name == "app" else UNIT_HOME))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agentdiner", description="Set up and look after an agentdiner server.")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="install everything; safe to run again")
    p = sub.add_parser("login", help="log in to an agent CLI that isn't Claude Code")
    p.add_argument("cli", help="its name in config.toml, like codex")
    p = sub.add_parser("doctor", help="check the installation")
    p.add_argument("--public", action="store_true", help="hide names and addresses, for a bug report")
    p = sub.add_parser("update", help="get the newest version now")
    p.add_argument("--then-hold", action="store_true", help="and stay there until the next `agentdiner update`")
    p = sub.add_parser("rollback", help="go back to the version before, and stay there")
    p.add_argument("ref", nargs="?", default="", help="a tag or commit, instead of the version before")
    p.add_argument("--old-install", action="store_true", help="go back to the claude-queue services on this server")
    p = sub.add_parser("runner", help="on the server: other machines that do its work")
    more = p.add_subparsers(dest="action", required=True)
    p = more.add_parser("add", help="get a join code for a machine")
    p.add_argument("name", help="what to call it, like big-pc")
    p.add_argument("--host", default="", help="this server's address in your network, if it isn't the dashboard's")
    p.add_argument("--port", type=int, default=0, help=f"where it listens for the others ({hub_service.PORT})")
    more.add_parser("list", help="show them, and whether they are there")
    more.add_parser("remove", help="shut one out").add_argument("name")
    p = sub.add_parser("worker", help="on such a machine")
    more = p.add_subparsers(dest="action", required=True)
    more.add_parser("join", help="take part in a server's work").add_argument("code", help="from agentdiner runner add")
    args = ap.parse_args(argv)
    s = Server(default_home().resolve())
    try:
        if args.command == "setup":
            return Setup(s).run()
        if args.command == "doctor":
            return doctor(s, args.public)
        if args.command == "worker":
            return worker_join(s, args.code)
        if not s.state.is_dir():
            raise Stop(f"agentdiner is not set up in {s.home}")
        if args.command == "login":
            return login(s, args.cli)
        if args.command == "runner":
            if args.action == "add":
                return runner_add(s, args.name, args.host, args.port)
            return runner_list(s) if args.action == "list" else runner_remove(s, args.name)
        if s.is_worker():
            raise Stop("the hub decides which version this machine runs: update or roll back there")
        if args.command == "update":
            return update(s, args.then_hold)
        return old_install(s) if args.old_install else rollback(s, args.ref)
    except Stop as e:
        print(f"\nagentdiner: {e}", file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        print("\nStopped. Nothing is lost: run it again to go on.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
