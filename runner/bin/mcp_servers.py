"""The MCP servers that the agent may use: what the dashboard's Settings page stores, and what a run gets. Standard
library only.

The settings are in state/mcp-servers.json. The values of headers and environment variables are in secrets/mcp.cred and
the logins in secrets/mcp-oauth.cred, both encrypted (vault.py), and nothing here gives them back to the page: a listing
has their names only. A run finds them in a folder of its own in memory, which its container sees as /mcp-auth: they are
in no config file, command line or container setting, and the folder is gone when the run ends.

A few servers are built in (BUILT_IN). For those, the settings hold only what the owner changed.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import logging
import os
import re
import shlex
import shutil
import sys
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clis  # noqa: E402  (next to this file)
import mcp_oauth as O  # noqa: E402
import vault as V  # noqa: E402

log = logging.getLogger("agent-queue")

SETTINGS_FILE = "mcp-servers.json"  # in state/
STATUS_FILE = "mcp-status.json"  # in state/, written by the runner: how each server started last time
PAUSES_FILE = "mcp-pauses.json"  # in state/: the servers whose usage limit is reached, and until when they are left out
SECRETS_FILE = "mcp.cred"  # in secrets/
AUTH_DIR = "/mcp-auth"  # in the container: the folder with this run's secrets
RUNS_DIR = "agent-queue-mcp"  # in $XDG_RUNTIME_DIR, which is in memory: those folders
REFRESH_EVERY_S = 10  # during a run: look whether another process or the clock made a new token necessary
SERVERS_MAX = 20
VALUES_MAX = 20
STARTUP_MS = 60_000  # npx and uvx download a local server when it first starts
PAUSE_H, PAUSE_MAX_H = 1, 24  # the first pause after a limit is reached, and the longest: each one doubles
MASK_MIN = 8  # characters: hiding a shorter value would blank out ordinary words

NAME = re.compile(r"[a-z0-9](?:-?[a-z0-9]){0,39}")
RESERVED = {"workspace", "computer-use", "claude-in-chrome"}  # Claude Code drops a server with one of these names
TOOL = re.compile(r"[A-Za-z0-9_.-]{1,100}")
REPO = re.compile(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}")
HEADER = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}")
VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
FIELDS = {"type", "url", "command", "values", "repos", "tasks", "chat", "tools", "enabled"}
CHOICES = ("repos", "tasks", "chat", "tools", "enabled")  # what the owner can change of a built-in server

# The servers that every installation has, free and without a login. The command of `playwright` is in the agent's image
# (runner/container/Containerfile). Its list of tools leaves out those that run code of their own or upload files.
BUILT_IN: dict[str, dict] = {
    "context7": {
        "type": "http",
        "url": "https://mcp.context7.com/mcp",
        "command": None,
        "repos": [],
        "tasks": True,
        "chat": True,
        "tools": [],
        "enabled": True,
    },
    "playwright": {
        "type": "local",
        "url": None,
        "command": "playwright-mcp --headless --isolated --no-sandbox --executable-path /opt/agent/chromium"
        " --output-dir /tmp/playwright",  # --no-sandbox: the agent is root in its container
        "repos": [],
        "tasks": True,
        "chat": False,
        "tools": [
            "browser_navigate",
            "browser_navigate_back",
            "browser_snapshot",
            "browser_find",
            "browser_click",
            "browser_type",
            "browser_fill_form",
            "browser_select_option",
            "browser_press_key",
            "browser_hover",
            "browser_wait_for",
            "browser_resize",
            "browser_take_screenshot",
            "browser_console_messages",
            "browser_network_requests",
            "browser_network_request",
            "browser_handle_dialog",
            "browser_tabs",
            "browser_close",
        ],
        "enabled": True,
    },
}
NEEDS = {
    "playwright": "browser"
}  # the extra of the agent's image ([container] extras) that a built-in server is part of
# What a failed call says when a built-in server's usage limit is reached. The server is then paused (note_limits).
# Context7 words it differently per client and kind of limit.
LIMITS = {
    "context7": re.compile(
        r"quota|rate.?limit|too many requests|\b429\b|reached [^.]{0,60}\blimit\b|limit reached", re.IGNORECASE
    )
}


class Refused(Exception):
    """A request that can't be done, with a message for the owner."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def _read(path: Path) -> dict:
    try:
        got = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise RuntimeError(f"{path.parent.name}/{path.name} can't be read ({type(e).__name__})") from None
    if not isinstance(got, dict):
        raise RuntimeError(f"{path.parent.name}/{path.name} can't be read (not an object)")
    return got


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(data, f, indent=1)
    tmp.replace(path)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


# ---- the settings -----------------------------------------------------------------------------------------------
def _servers(stored: dict) -> dict[str, dict]:
    """Every server: the stored ones over the built-in ones. A stored record without a type is the owner's changes to a
    built-in server; one with a type is a server of the owner's own, also under a built-in one's name."""
    out = {name: {**rec, "changed": "", "built_in": True} for name, rec in BUILT_IN.items()}
    for name, rec in stored.items():
        if "type" in rec:
            out[name] = {**rec, "built_in": False}
        elif name in BUILT_IN:
            out[name].update({k: v for k, v in rec.items() if k in (*CHOICES, "changed")})
        else:  # it was built in once
            log.warning("MCP server %s is ignored: its settings have no type", name)
    return dict(sorted(out.items()))


def _printable(text: Any, limit: int) -> str:
    return text.strip() if isinstance(text, str) and len(text) <= limit and text.isprintable() else ""


def _check_url(value: Any) -> str:
    url = _printable(value, 2000)
    try:
        parts = urlsplit(url)
        good = parts.scheme in ("http", "https") and parts.hostname and (parts.port or 1)
    except ValueError:
        good = False
    if not good or " " in url or "${" in url:
        raise Refused("Give the server's address, starting with https:// or http://.")
    if parts.username is not None or parts.password is not None:
        raise Refused("Leave the login out of the address, and put it in a header: the address is not kept secret.")
    return url


def _check_command(value: Any) -> str:
    command = _printable(value, 2000)
    try:
        words = shlex.split(command)
    except ValueError:
        raise Refused("The command has an opening quote without a closing one.") from None
    if not words or not words[0]:
        raise Refused("Give the command that starts the server, on one line.")
    if "${" in command:
        raise Refused("The command can't use ${…}. Give the server its secrets as environment variables.")
    return command


def _check_list(value: Any, pattern: re.Pattern[str], message: str) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > 200
        or not all(isinstance(v, str) and pattern.fullmatch(v) for v in value)
    ):
        raise Refused(message)
    return list(dict.fromkeys(value))


def _check_settings(rec: dict) -> dict:
    """A server's record with every field checked. `rec` has them all, from the request or from before."""
    kind = rec["type"]
    if kind not in ("http", "local"):
        raise Refused("Choose a type: http or local.")
    for flag in ("tasks", "chat", "enabled"):
        if not isinstance(rec[flag], bool):
            raise Refused(f"`{flag}` must be true or false.")
    return {
        "type": kind,
        "url": _check_url(rec["url"]) if kind == "http" else None,
        "command": _check_command(rec["command"]) if kind == "local" else None,
        "repos": _check_list(rec["repos"], REPO, "Name repos as owner/name."),
        "tasks": rec["tasks"],
        "chat": rec["chat"],
        "tools": _check_list(
            rec["tools"], TOOL, "A tool name has only letters, digits, dots, hyphens and underscores."
        ),
        "enabled": rec["enabled"],
    }


def _change_values(old: dict[str, str], change: Any, kind: str) -> dict[str, str]:
    """The stored values after a request: a text sets one, null removes it, and the others stay."""
    what, pattern = ("header", HEADER) if kind == "http" else ("variable", VARIABLE)
    if not isinstance(change, dict):
        raise Refused("Give the values as an object.")
    new = dict(old)
    for name, value in change.items():
        if value is None:
            new.pop(name, None)
            continue
        if not pattern.fullmatch(name):
            raise Refused(f"This isn't a valid {what} name: {name[:100]}")
        if not (text := _printable(value, 8000)):
            raise Refused(f"The value of {name} must be one line of text.")
        new[name] = text
    if len(new) > VALUES_MAX:
        raise Refused(f"A server can have up to {VALUES_MAX} values.")
    if any(not pattern.fullmatch(name) for name in new):
        raise Refused(f"A stored name isn't valid as a {what}. Remove it.")
    return new


def _authorization(values: dict) -> bool:
    return any(name.lower() == "authorization" for name in values)


class Store:
    """The servers, for the dashboard."""

    def __init__(self, state: Path, secrets: Path):
        self.state, self.settings, self.status = state, state / SETTINGS_FILE, state / STATUS_FILE
        self.secrets = V.File(secrets / SECRETS_FILE)
        self.logins = O.Logins(secrets)
        self.lock = threading.Lock()

    def _secrets(self) -> tuple[dict, dict, str | None]:
        """The values, the logins, and why some of them can't be read."""
        got: list[dict] = []
        problem = None
        for file in (self.secrets, self.logins.file):
            try:
                got.append(file.read())
            except V.Problem as e:
                got.append({})
                problem = problem or str(e)
        return got[0], got[1], problem

    def _shown(self, name: str, rec: dict, values: dict, logins: dict, status: dict, until: str | None = None) -> dict:
        last, login = status.get(name), logins.get(name)
        since = max(rec["changed"], login["at"]) if login else rec["changed"]
        if not isinstance(last, dict) or str(last.get("at")) < since:  # it is about the settings from before
            last = None
        mine = values.get(name) or {}
        sign_in = None
        if login:
            sign_in = self.logins.shown(login)
        elif rec["type"] == "http" and not _authorization(mine):
            needed = last is not None and last.get("status") == "needs-auth"
            sign_in = {"state": "needed" if needed else "possible", "service": None, "scopes": []}
        return {
            "name": name,
            **{k: v for k, v in rec.items() if k != "changed"},
            "values": sorted(mine),
            "sign_in": sign_in,
            "last": last and {"status": str(last.get("status")), "at": str(last["at"])},
            "paused_until": until,
        }

    def overview(self) -> tuple[list[dict], str | None]:
        """The servers, and why their secrets can't be read, if they can't."""
        with self.lock:
            servers = _servers(_read(self.settings))
            values, logins, problem = self._secrets()
        try:
            status = _read(self.status)
        except RuntimeError as e:
            log.warning("%s", e)
            status = {}
        until = paused(self.state, _now())
        return [self._shown(n, rec, values, logins, status, until.get(n)) for n, rec in servers.items()], problem

    def listing(self) -> list[dict]:
        return self.overview()[0]

    def create(self, data: dict, now: dt.datetime) -> dict:
        name = data.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Refused("The name can have up to 40 lowercase letters and digits, with single hyphens between them.")
        if name in RESERVED:
            raise Refused(f"Claude Code uses the name {name} itself. Choose another one.")
        return self._save(name, {k: v for k, v in data.items() if k != "name"}, now, new=True)

    def change(self, name: str, data: dict, now: dt.datetime) -> dict:
        return self._save(name, data, now, new=False)

    def _save(self, name: str, data: dict, now: dt.datetime, new: bool) -> dict:
        if unknown := sorted(data.keys() - FIELDS):
            raise Refused(f"Unknown field: {unknown[0][:100]}")
        with self.lock:
            kept_settings, stored = _read(self.settings), self.secrets.read()
            servers, values = _servers(kept_settings), dict(stored)
            if new and name in servers:
                raise Refused("There is a server with this name already.", 409)
            if new and len(servers) >= SERVERS_MAX:
                raise Refused(f"There are {SERVERS_MAX} servers already. Remove one first.", 409)
            if not new and name not in servers:
                raise Refused("There is no such server.", 404)
            unset: dict = {"type": None, "url": None, "command": None, "repos": [], "tools": []}
            old = servers.get(name) or {**unset, "tasks": True, "chat": True, "enabled": True}
            rec = _check_settings({**old, **{k: v for k, v in data.items() if k != "values"}})
            built_in = not new and old["built_in"]
            if built_in and any(rec[k] != old[k] for k in ("type", "url", "command")):
                raise Refused(
                    f"{name} is built in, so its address or command can't be changed. Turn it off, and add another."
                )
            kept = {} if new else values.get(name) or {}  # new: nothing left over from one that wasn't fully removed
            values[name] = _change_values(kept, data.get("values", {}), rec["type"])
            if not values[name]:
                del values[name]
            login = self.logins.all().get(name)
            if login and (new or login["url"] != rec["url"]):  # a login is for one address only
                self.logins.drop(name)
                login = None
            if login and _authorization(values.get(name) or {}):
                raise Refused("This server has a sign-in. Sign out before you give it an Authorization header.", 409)
            changed = {"changed": now.isoformat()}
            mine = {k: rec[k] for k in CHOICES if rec[k] != BUILT_IN[name][k]} if built_in else rec
            if values != stored:
                self.secrets.write(values)
            _write(self.settings, {**kept_settings, name: {**mine, **changed}})
            unpause(self.state, name)  # a new key may have a limit of its own
            shown = {**rec, **changed, "built_in": built_in}
            return self._shown(name, shown, values, {name: login} if login else {}, {})

    def remove(self, name: str) -> None:
        with self.lock:
            servers, values = _read(self.settings), self.secrets.read()
            rec = _servers(servers).get(name)
            if not rec:
                raise Refused("There is no such server.", 404)
            if rec["built_in"]:
                raise Refused(f"{name} is built in, so it can't be removed. Turn it off instead.", 409)
            self.logins.drop(name)
            del servers[name]
            _write(self.settings, servers)
            if values.pop(name, None) is not None:
                self.secrets.write(values)

    def clear_unreadable(self) -> None:
        """Start over with the secrets that can't be decrypted, such as after a reinstall."""
        with self.lock:
            cleared = False
            for file in (self.secrets, self.logins.file):
                try:
                    file.read()
                except V.Unreadable:
                    file.write({})
                    cleared = True
            if not cleared:
                raise Refused("The stored secrets can be read, so nothing was cleared.", 409)

    # ---- signing in -------------------------------------------------------------------------------------------
    def _remote(self, name: str) -> str:
        """The address of a server that may have a sign-in."""
        rec = _servers(_read(self.settings)).get(name)
        if not rec:
            raise Refused("There is no such server.", 404)
        if rec["type"] != "http":
            raise Refused("Only a remote server can have a sign-in.")
        if _authorization(self.secrets.read().get(name) or {}):
            raise Refused("This server has an Authorization header. Remove that before you sign in.", 409)
        return rec["url"]

    def sign_in(self, name: str, data: dict) -> dict:
        if unknown := sorted(data.keys() - {"scopes", "client_id", "client_secret"}):
            raise Refused(f"Unknown field: {unknown[0][:100]}")
        scopes = data.get("scopes")
        if scopes is not None:
            scopes = _check_list(scopes, O.SCOPE, "A permission is one word.")
        ident, secret = (_printable(data.get(k, ""), 2000) for k in ("client_id", "client_secret"))
        if any(data.get(k) and not v for k, v in (("client_id", ident), ("client_secret", secret))):
            raise Refused("The client ID and secret must be one line of text.")
        if secret and not ident:
            raise Refused("Give the client ID as well.")
        url = self._remote(name)
        try:
            return {"needs_client": None, **self.logins.start(name, url, scopes, ident, secret)}
        except O.NeedsClient as e:
            return {"needs_client": str(e), "link": None, "service": None, "scopes": [], "offered": []}
        except O.Refused as e:
            raise Refused(str(e)) from None

    def finish_sign_in(self, name: str, data: dict, now: dt.datetime) -> dict:
        pasted = data.get("address")
        if not isinstance(pasted, str) or len(pasted) > 20_000:
            raise Refused("Paste the address of the page that didn't load.")
        with self.lock:
            try:
                self.logins.finish(name, self._remote(name), pasted, now)
            except O.Refused as e:
                raise Refused(str(e)) from None
            unpause(self.state, name)
        return self._one(name)

    def sign_out(self, name: str) -> dict:
        with self.lock:
            if name not in _servers(_read(self.settings)):
                raise Refused("There is no such server.", 404)
            if not self.logins.drop(name):
                raise Refused("This server has no sign-in.", 409)
        return self._one(name)

    def _one(self, name: str) -> dict:
        return next(s for s in self.listing() if s["name"] == name)


# ---- a run ------------------------------------------------------------------------------------------------------
@dataclass
class RunConfig:
    """What one agent run gets."""

    servers: dict[str, dict] = field(default_factory=dict)  # `mcpServers` in the config file
    allow: list[str] = field(default_factory=list)  # permission rules
    files: dict[str, str] = field(default_factory=dict, repr=False)  # in AUTH_DIR: the secrets, by file name
    signed_in: dict[str, tuple[str, dict[str, str]]] = field(default_factory=dict, repr=False)  # address, other headers
    ended: dict[str, bool] = field(default_factory=dict)  # left out: the service ended the login. True: news
    limits: dict[str, re.Pattern[str]] = field(default_factory=dict)  # what their failed calls say at the usage limit

    def without(self, names: Collection[str]) -> RunConfig:
        """The same, but for some servers, of which nothing is left: no secret either."""
        rules = tuple(f"mcp__{name}__" for name in names)
        return RunConfig(
            servers={k: v for k, v in self.servers.items() if k not in names},
            allow=[rule for rule in self.allow if not f"{rule}__".startswith(rules)],
            files={k: v for k, v in self.files.items() if k.rsplit(".", 1)[0] not in names},
            signed_in={k: v for k, v in self.signed_in.items() if k not in names},
            ended=self.ended,
            limits={k: v for k, v in self.limits.items() if k not in names},
        )


def _gets(rec: dict, repo: str | None, chat: bool) -> bool:
    """Whether an agent of this kind gets the server when it works on this repo."""
    return bool(rec["enabled"] and rec["chat" if chat else "tasks"] and (not rec["repos"] or repo in rec["repos"]))


def _chosen(state: Path, repo: str | None, chat: bool, extras: Collection[str] | None) -> dict[str, dict]:
    """The servers that an agent of this kind gets now: not a paused one, nor one that isn't in the image. `extras`: what
    the image has; None: everything."""
    out = set(paused(state, _now()))
    servers = _servers(_read(state / SETTINGS_FILE))
    if extras is not None:
        out |= {name for name, extra in NEEDS.items() if extra not in extras and servers[name]["built_in"]}
    return {name: rec for name, rec in servers.items() if _gets(rec, repo, chat) and name not in out}


def names(state: Path, repo: str | None, chat: bool, extras: Collection[str] | None = None) -> list[str]:
    """The servers that the settings give to an agent of this kind. Whether one starts shows only in the run."""
    return list(_chosen(state, repo, chat, extras))


def run_config(
    state: Path, secrets: Path, repo: str | None, chat: bool = False, extras: Collection[str] | None = None
) -> RunConfig:
    """The servers that are on for this repo and this kind of agent."""
    out = RunConfig()
    settings = _chosen(state, repo, chat, extras)
    logins = O.Logins(secrets)
    values = V.File(secrets / SECRETS_FILE).read() if settings else {}
    known = logins.all() if settings else {}
    for name, rec in settings.items():
        mine = values.get(name) or {}
        if rec["type"] == "http":
            if name in known:
                try:
                    token = logins.token(name, rec["url"])
                except O.Unusable as e:
                    log.warning("MCP server %s is left out: %s", name, e)
                    if e.rejected:
                        out.ended[name] = e.first
                    continue
                out.signed_in[name] = (rec["url"], mine)
                mine = {**mine, "Authorization": f"Bearer {token}"}
            out.servers[name] = {"type": "http", "url": rec["url"]}
            if mine:  # Claude Code runs this when it connects, and again when the server answers 401
                out.files[f"{name}.json"] = json.dumps(mine)
                out.servers[name]["headersHelper"] = f"cat {AUTH_DIR}/{name}.json"
        else:
            command = shlex.split(rec["command"])
            if mine:
                lines = [f"export {key}={shlex.quote(value)}" for key, value in sorted(mine.items())]
                out.files[f"{name}.sh"] = "\n".join([*lines, f"exec {shlex.join(command)}", ""])
                command = ["sh", f"{AUTH_DIR}/{name}.sh"]
            out.servers[name] = {"type": "stdio", "command": command[0], "args": command[1:]}
        if rec["built_in"] and name in LIMITS:
            out.limits[name] = LIMITS[name]
        out.allow += [f"mcp__{name}__{tool}" for tool in rec["tools"]] or [f"mcp__{name}"]
    return out


def runs_folder() -> Path:
    """Where the runs' folders are: in memory, and only for this user."""
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not base.is_dir():
        raise RuntimeError(f"{base} is missing, and secrets are never put on the disk instead")
    return base / RUNS_DIR


def _remove_old(runs: Path) -> None:
    """Remove the folders of runs that crashed. One in use is locked."""
    for path in runs.iterdir():
        if not path.is_dir():
            continue
        fd = os.open(path, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(path)
        except BlockingIOError:
            pass
        finally:
            os.close(fd)


def remove_old_runs() -> None:
    runs = runs_folder()
    if runs.is_dir():
        with V.locked(runs / ".lock"):
            _remove_old(runs)


class Folder:
    """A run's secrets while it runs. New tokens replace the old ones in it, so that a long run keeps its access.
    `ended` is called with the name of a server whose login the service ended meanwhile."""

    def __init__(self, path: Path, conf: RunConfig, secrets: Path, ended: Any = None):
        self.path, self.conf, self.ended = path, conf, ended
        self.logins = O.Logins(secrets)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fd = -1

    def __enter__(self) -> Folder:
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        with V.locked(self.path.parent / ".lock"):
            _remove_old(self.path.parent)
            self.path.mkdir(mode=0o700)
            self._fd = os.open(self.path, os.O_RDONLY)
            fcntl.flock(self._fd, fcntl.LOCK_EX)
        try:
            for name, text in self.conf.files.items():
                self._put(name, text)
            if self.conf.signed_in:
                self._thread = threading.Thread(target=self._keep, name="mcp-tokens", daemon=True)
                self._thread.start()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()  # not cut off: a new refresh token has to be saved
        shutil.rmtree(self.path, ignore_errors=True)
        os.close(self._fd)

    def _put(self, name: str, text: str) -> None:
        tmp = self.path / f".{name}.tmp"
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(text)
        tmp.replace(self.path / name)

    def _keep(self) -> None:
        said: set[str] = set()
        while not self._stop.wait(REFRESH_EVERY_S):
            for name in self.conf.signed_in:
                try:
                    self.renew(name)
                except Exception as e:  # noqa: BLE001  (the run goes on with what it has)
                    if name not in said:
                        log.warning("MCP server %s gets no new token: %s", name, str(e) or type(e).__name__)
                    said.add(name)
                    if isinstance(e, O.Unusable) and e.first and self.ended:
                        self.ended(name)

    def renew(self, name: str) -> None:
        url, headers = self.conf.signed_in[name]
        text = json.dumps({**headers, "Authorization": f"Bearer {self.logins.token(name, url)}"})
        if text != self.conf.files[f"{name}.json"]:
            self._put(f"{name}.json", text)
            self.conf.files[f"{name}.json"] = text


def started(stream: Path, names: list[str]) -> dict[str, str]:
    """How each of these servers started, from the run's transcript: `connected`, `failed` or another word of Claude
    Code's. Empty if the run didn't get that far."""
    for msg in clis.of_run(stream.parent).read(stream, ('"init"',)):
        if msg.get("type") == "system" and msg.get("subtype") == "init":
            listed = [s for s in msg.get("mcp_servers") or [] if isinstance(s, dict)]
            got = {str(s.get("name")): str(s.get("status")) for s in listed}
            return {name: got.get(name, "not loaded") for name in names}
    return {}


# ---- a usage limit that is reached --------------------------------------------------------------------------------
# A server at its limit would cost every run a failed call and the context for its tools. So it is left out for a while,
# then one run tries it again. When a limit ends isn't known, so the pauses get longer until a call works.
def _pauses(state: Path) -> dict:
    """What is known of each server's limit: `until`, and `hours`, the length of that pause. It stays when the pause is
    over, until a call works."""
    try:
        got = _read(state / PAUSES_FILE)
        return {n: {"until": dt.datetime.fromisoformat(p["until"]), "hours": int(p["hours"])} for n, p in got.items()}
    except (RuntimeError, KeyError, TypeError, ValueError) as e:
        log.warning("%s is ignored: %s", PAUSES_FILE, str(e) or type(e).__name__)
        return {}


def _keep_pauses(state: Path, pauses: dict) -> None:
    _write(state / PAUSES_FILE, {n: {**p, "until": p["until"].isoformat()} for n, p in pauses.items()})


def paused(state: Path, now: dt.datetime) -> dict[str, str]:
    """The servers that are left out now, and until when."""
    return {name: p["until"].isoformat() for name, p in _pauses(state).items() if p["until"] > now}


def unpause(state: Path, name: str) -> None:
    with V.locked(state / f".{PAUSES_FILE}.lock"):
        pauses = _pauses(state)
        if pauses.pop(name, None):
            _keep_pauses(state, pauses)


def _calls(stream: Path, limits: dict[str, re.Pattern[str]]) -> dict[str, list[bool]]:
    """The calls to these servers in a run's transcript, in the order they were answered. True: it was refused because of
    the usage limit. False: it worked. Other failures are left out: they say nothing about the limit."""
    asked: dict[str, str] = {}  # the id of a call -> its server
    out: dict[str, list[bool]] = {}
    for msg in clis.of_run(stream.parent).read(stream, ('"tool_use', '"tool_result"')):
        message = msg.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use":
                for name in limits:
                    if str(part.get("name")).startswith(f"mcp__{name}__"):
                        asked[str(part.get("id"))] = name
            elif part.get("type") == "tool_result" and (server := asked.get(str(part.get("tool_use_id")))):
                if not part.get("is_error"):
                    out.setdefault(server, []).append(False)
                elif limits[server].search(json.dumps(part.get("content"))):
                    out.setdefault(server, []).append(True)
    return out


def note_limits(state: Path, conf: RunConfig, stream: Path, at: dt.datetime, now: dt.datetime) -> dict[str, int]:
    """After a run: pause the servers that refused its last call because of their usage limit, and forget the pauses of
    those that work again. `at`: when the run read the settings. Returns the new pauses, in hours."""
    calls = _calls(stream, conf.limits) if conf.limits else {}
    if not calls:
        return {}
    new = {}
    with V.locked(state / f".{PAUSES_FILE}.lock"):
        pauses, servers = _pauses(state), _servers(_read(state / SETTINGS_FILE))
        for name, refused in calls.items():
            before = pauses.get(name)
            if before and before["until"] > at:
                continue  # another run paused it while this one was going, and knows better
            if not refused[-1]:
                pauses.pop(name, None)
            elif name in servers and servers[name]["changed"] < at.isoformat():  # else: that was with another key
                hours = PAUSE_H
                if before and False not in refused:
                    hours = min(before["hours"] * 2, PAUSE_MAX_H)
                pauses[name] = {"until": now + dt.timedelta(hours=hours), "hours": hours}
                new[name] = hours
        _keep_pauses(state, pauses)
    return new


# ---- keeping the values out of sight ----------------------------------------------------------------------------
def pattern(values: dict, logins: dict | None = None) -> re.Pattern[str] | None:
    """Matches every stored value, also the token alone in "Bearer <token>", and as JSON writes it."""
    texts: set[str] = set()
    for value in [v for stored in values.values() for v in stored.values()] + O.texts(logins or {}):
        for text in (value, *value.split()):
            texts |= {text, json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]}
    found = sorted((t for t in texts if len(t) >= MASK_MIN), key=len, reverse=True)
    return re.compile("|".join(re.escape(t) for t in found)) if found else None


def hide(value: Any, found: re.Pattern[str] | None) -> Any:
    """`value`, JSON-like, with every match in its strings replaced."""
    if not found:
        return value
    if isinstance(value, str):
        return found.sub("[hidden]", value)
    if isinstance(value, dict):
        return {k: hide(v, found) for k, v in value.items()}
    if isinstance(value, list):
        return [hide(v, found) for v in value]
    return value


class Hidden:
    """The pattern for the values that are stored now. It is made again when a file changes."""

    def __init__(self, secrets: Path):
        self.files = (V.File(secrets / SECRETS_FILE), V.File(secrets / O.FILE))
        self._seen: tuple = (None, None)
        self._pattern: re.Pattern[str] | None = None
        self._again = 0.0

    def pattern(self) -> re.Pattern[str] | None:
        seen = tuple(f.signature() for f in self.files)
        if seen != self._seen and time.monotonic() >= self._again:
            try:
                self._pattern = pattern(*(f.read() for f in self.files))
                self._seen = seen  # from before reading: a change meanwhile is seen next time
            except (V.Problem, AttributeError, KeyError, TypeError) as e:  # keep hiding what was known
                log.warning("some values can't be hidden: %s", e)
                self._again = time.monotonic() + 60
        return self._pattern
