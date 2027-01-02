"""For CLIs whose login is a file that they renew themselves.

Such a CLI changes the file during a run, and the old one may stop working then. So the file can't just be mounted
read-only, and two runs can't each have a copy. Each CLI has a folder in secrets/:

  secrets/<name>/login.json   the login. Written by `agentdiner login <name>`, and after a run that renewed it
  secrets/<name>/home/        the CLI's own folder (~/.codex and the like) while a run is on, with a copy of the login
  secrets/<name>/home.sha     which login that copy was made from. None for a run without a login (server.py)

The agent can read the login, as with every CLI, and can also write anything into its home. So nothing but the login is
taken back from there, and only if it still looks like one. The rest is deleted after the run.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

from . import server
from .base import LOGIN_WAIT_S, Cli, LoginError, ServerDown

log = logging.getLogger("queue")
MAX_LOGIN = 1_000_000  # bytes
LIMIT = re.compile(r"usage limit|rate[ _-]?limit|\b429\b|quota|RESOURCE_EXHAUSTED|usage exceeded", re.I)


class HomeCli(Cli):
    at = ""  # where the container has the home
    login_at = ""  # the login, in the home
    login_command: tuple[str, ...] = ()  # asks the owner to log in, in a terminal without a browser

    # ---- for each CLI ------------------------------------------------------------------------------------
    def wrong(self, login: dict) -> str | None:
        """Why this can't be used as a login, or None."""
        raise NotImplementedError

    def account(self, login: dict) -> str:
        """Whose login it is, or "" if it doesn't say."""
        return ""

    def home_files(self, home: Path, cfgdir: Path) -> None:
        """Write the CLI's settings into its home, from the files in /cfg."""

    # ---- the login ---------------------------------------------------------------------------------------
    def login_file(self, secrets: Path, api_key: bool = False) -> Path:
        return secrets / self.name / "login.json"

    def login_args(self, secrets: Path, api_key: bool = False) -> list[str]:
        return ["-v", f"{secrets / self.name / 'home'}:{self.at}:Z"]

    def login_problem(self, secrets: Path, api_key: bool = False) -> str | None:
        if api_key:
            return f"{self.label} works only with a subscription here, not with an API key"
        file = self.login_file(secrets)
        try:
            why = self._unusable(file.read_bytes())
        except OSError:
            return f"{file} is missing or can't be read"
        return f"{file} {why}" if why else None

    def login_help(self, secrets: Path, api_key: bool = False) -> str:
        return (
            f"On the machine that needs it, as the user that runs agentdiner there, run `agentdiner login {self.name}`. It "
            f"starts {self.label}'s own login, which shows an address to open in any browser."
        )

    def _unusable(self, data: bytes) -> str | None:
        try:
            login = json.loads(data)
        except ValueError:
            return "isn't valid JSON"
        return self.wrong(login) if isinstance(login, dict) and login else "has no login in it"

    def _read_login(self, home: Path, old: bytes = b"") -> bytes | None:
        """The login in a home, in the form of login.json. `old`: the one that the run started with."""
        return _read_inside(home, self.login_at)

    def _put_login(self, home: Path, login: bytes) -> None:
        """Write what is in login.json into a new home."""
        _write(home / self.login_at, login)

    def save_login(self, secrets: Path, home: Path) -> None:
        """Keep the login that the owner just made in `home`."""
        new = self._read_login(home)
        if new is None:
            files = sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file())[:20]
            raise LoginError(
                f"{self.label} saved no login in {self.login_at}. It wrote: {', '.join(files) or 'nothing'}"
            )
        if why := self._unusable(new):
            raise LoginError(f"{self.label}'s login {why}")
        _write(self.login_file(secrets), new)

    # ---- a run -------------------------------------------------------------------------------------------
    def last_result(self, stream: Path, model: str = "") -> tuple[str, dict]:
        out, limits = super().last_result(stream)
        final = parsed(out)
        used = table(final.get("modelUsage"))
        if "" in used:
            final["modelUsage"] = {model or self.name: used[""]}
            out = json.dumps(final, ensure_ascii=False) + "\n"
        return out, limits

    def usage_limit(self, text: str) -> str | None:
        """Always `session`, which waits an hour and tries again: when the limit ends isn't reported in a dependable form,
        and to wait for a week by mistake would be worse."""
        return "session" if LIMIT.search(text or "") else None

    @contextlib.contextmanager
    def ready(self, secrets: Path, cfgdir: Path, wait_s: float = LOGIN_WAIT_S) -> Iterator[None]:
        own = server.read(cfgdir)
        if own and (down := server.problem(own["url"], now=True)):
            raise ServerDown(f"{self.label}: {down[0]}")
        if not own and (problem := self.login_problem(secrets)):
            raise LoginError(problem)
        folder = secrets / self.name
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(folder / "lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            until = time.monotonic() + wait_s
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= until:
                        raise LoginError(f"another run is using {self.label} here") from None
                    time.sleep(0.5)
            home = folder / "home"
            self._finish(secrets)  # after a run that was cut off with the server
            if os.path.lexists(home):  # never start with what an agent left there
                raise LoginError(f"{home} can't be deleted")
            if own:
                (folder / "home.sha").unlink(missing_ok=True)
                login = b""
            else:
                login = self.login_file(secrets).read_bytes()
                _write(folder / "home.sha", _sha(login).encode())
            home.mkdir(mode=0o700)
            try:
                if login:
                    self._put_login(home, login)
                self.home_files(home, cfgdir)
                yield
            finally:
                self._finish(secrets)
        finally:
            os.close(lock)

    def _finish(self, secrets: Path) -> None:
        """Take a renewed login back from the home, and delete the home."""
        home = secrets / self.name / "home"
        if not os.path.lexists(home):
            return
        try:
            self._take_back(secrets, home)
        except OSError as e:
            log.warning("%s: a renewed login couldn't be saved: %s", self.name, e)
        _remove(home)

    def _take_back(self, secrets: Path, home: Path) -> None:
        if not (secrets / self.name / "home.sha").exists():
            return  # the run had no login, so this one is the agent's
        file = self.login_file(secrets)
        old = file.read_bytes()
        new = self._read_login(home, old)
        if new is None or new == old:
            return
        if (secrets / self.name / "home.sha").read_text() != _sha(old):
            return  # the owner has logged in again meanwhile
        why = self._unusable(new)
        if not why and self.account(json.loads(new)) != self.account(json.loads(old)):
            why = "is for another account"
        if why:
            log.warning("%s: the login that the run left %s, so the one from before stays", self.name, why)
            return
        _write(file, new)


def denied(cfgdir: Path, tool: str) -> list[str]:
    """What the rules in /cfg/settings.json forbid for a tool of Claude Code's: `git push` for `Bash(git push *)`, and
    for Read a pattern like `**/.env`."""
    rules = json.loads((cfgdir / "settings.json").read_text())["permissions"]["deny"]
    inner = [r[len(tool) + 1 : -1] for r in rules if r.startswith(f"{tool}(") and r.endswith(")")]
    if tool == "Bash":
        return [r.removesuffix(" *") for r in inner]
    return [f"**/{r[2:]}" if r.startswith("./") else r for r in inner]


def servers(cfgdir: Path) -> dict[str, dict]:
    """The MCP servers in /cfg/mcp.json."""
    try:
        return json.loads((cfgdir / "mcp.json").read_text())["mcpServers"]
    except FileNotFoundError:
        return {}


# ---- messages in the common form (base.py) -----------------------------------------------------------------
def parsed(line: str | bytes) -> dict:
    """A line of JSON. {} if it is cut off, or anything but an object."""
    try:
        msg = json.loads(line.decode(errors="replace") if isinstance(line, bytes) else line)
    except ValueError:
        return {}
    return msg if isinstance(msg, dict) else {}


def table(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def says(text: object) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": str(text or "")}]}}


def uses(call: object, name: object, args: object) -> dict:
    block = {"type": "tool_use", "id": str(call), "name": str(name), "input": table(args)}
    return {"type": "assistant", "message": {"content": [block]}}


def got(call: object, failed: bool, text: object) -> dict:
    block = {"type": "tool_result", "tool_use_id": str(call), "is_error": failed, "content": str(text or "")}
    return {"type": "user", "message": {"content": [block]}}


def ended(error: object = None, failed: bool = False, **more: object) -> dict:
    """`more`: what else is known. A key whose value is None is left out."""
    failed = failed or error is not None
    out = {"type": "result", "subtype": "error" if failed else "success", "is_error": failed, "result": error, **more}
    return {k: v for k, v in out.items() if v is not None}


def tokens(new: int, out: int, cached: int, stored: int = 0) -> dict:
    """What a run used. These CLIs don't say which model it was: HomeCli.last_result() fills that in."""
    used = {"inputTokens": new, "outputTokens": out, "cacheReadInputTokens": cached, "cacheCreationInputTokens": stored}
    return {"": used}


def count(used: object, name: str) -> int:
    n = table(used).get(name)
    return n if isinstance(n, int) and n > 0 else 0


def tools_of(cfgdir: Path, server: str) -> list[str]:
    """The only tools of an MCP server that the owner allows, or [] for all of them."""
    rules = json.loads((cfgdir / "settings.json").read_text())["permissions"]["allow"]
    start = f"mcp__{server}__"
    return [r.removeprefix(start) for r in rules if r.startswith(start)]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(file: Path, data: bytes) -> None:
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=f".{file.name}.")  # only for this user
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, file)
    except BaseException:
        os.unlink(tmp)
        raise


def _read_inside(folder: Path, name: str) -> bytes | None:
    """A file in a folder that an agent could write to, or None. A link is never followed: it could point to anything
    this user can read."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        *parents, last = name.split("/")
        for part in parents:
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = inner
        file = os.open(last, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except OSError:
        return None
    finally:
        os.close(fd)
    with os.fdopen(file, "rb") as f:
        info = os.fstat(f.fileno())
        return f.read() if stat.S_ISREG(info.st_mode) and info.st_size <= MAX_LOGIN else None


def _remove(folder: Path) -> None:
    """Delete a folder, also if the agent took away the right to look into parts of it."""
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
    for at, dirs, _ in os.walk(folder):
        for d in dirs:
            path = Path(at, d)
            if not path.is_symlink():
                with contextlib.suppress(OSError):
                    path.chmod(0o700)
    shutil.rmtree(folder, ignore_errors=True)
