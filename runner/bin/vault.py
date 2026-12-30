"""Encrypted files for secrets that the runner and the dashboard store. Standard library only.

systemd does the encryption (`systemd-creds --user`, systemd 256 or newer): AES-256-GCM, with a key that only root can
read, for this user on this machine. The text goes through pipes, never through a file or a command line. There is no
fallback to plain text: when encryption doesn't work, saving fails.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("claude-queue")

TOOL = "systemd-creds"
TIMEOUT_S = 30


class Problem(RuntimeError):
    """Encryption doesn't work here, or a file can't be read. The message has no secret in it."""


class Unreadable(Problem):
    """The file is there, but its content can't be had."""


def _creds(verb: str, name: str, data: bytes) -> bytes:
    """`data` encrypted or decrypted. The name is part of the encryption, so one file can't take another's place."""
    env = {"PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C"}
    try:
        # A session of its own has no terminal, so nothing can ask for a password there.
        got = subprocess.run(
            [TOOL, verb, "--user", f"--name={name}", "-", "-"],
            input=data,
            capture_output=True,
            timeout=TIMEOUT_S,
            env=env,
            start_new_session=True,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Problem(f"{TOOL} {verb} doesn't work ({type(e).__name__}). It needs systemd 256 or newer.") from None
    if got.returncode or not got.stdout:
        said = got.stderr.decode(errors="replace").strip().splitlines()
        log.warning("%s %s %s: %s", TOOL, verb, name, said[-1][:300] if said else f"exit code {got.returncode}")
        raise Problem(f"{TOOL} {verb} failed for {name}. The log says why.")
    return got.stdout


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold a lock that other processes and threads respect. Not re-entrant."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


class File:
    """One encrypted JSON object. `<name>.cred` replaces the plain `<name>.json` from before, which the first read
    converts. Keeps what it decrypted until the file changes."""

    def __init__(self, path: Path):
        self.path, self.plain = path, path.with_suffix(".json")
        self._seen: tuple | None = None
        self._text = b""

    def signature(self) -> tuple | None:
        """Changes with the file. None: nothing is stored."""
        for path in (self.path, self.plain):
            try:
                st = path.stat()
                return (path.name, st.st_mtime_ns, st.st_size, st.st_ino)
            except FileNotFoundError:
                continue
        return None

    def _object(self, text: bytes, name: str) -> dict:
        try:
            got = json.loads(text)
        except ValueError:
            got = None
        if not isinstance(got, dict):
            raise Unreadable(f"secrets/{name} can't be read")
        return got

    def read(self) -> dict:
        if self.plain.exists():
            self._convert()
        seen = self.signature()
        if seen is None:
            return {}
        if seen != self._seen:
            try:
                text = _creds("decrypt", self.path.name, self.path.read_bytes())
            except (OSError, Problem) as e:
                why = str(e) if isinstance(e, Problem) else type(e).__name__
                raise Unreadable(f"secrets/{self.path.name} can't be decrypted: {why}") from None
            self._object(text, self.path.name)
            self._text, self._seen = text, seen
        return self._object(self._text, self.path.name)

    def write(self, data: dict) -> None:
        """Replace the content, once the new file is known to decrypt."""
        text = json.dumps(data).encode()
        sealed = _creds("encrypt", self.path.name, text)
        if _creds("decrypt", self.path.name, sealed) != text:
            raise Problem("A test showed that the encrypted text can't be read back. Nothing was saved.")
        tmp = self.path.with_name(f"{self.path.name}.tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(sealed)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.path)
        self.plain.unlink(missing_ok=True)

    def _convert(self) -> None:
        """Encrypt the plain file from before, and delete it."""
        with locked(self.path.with_name(f".{self.path.name}.convert")):
            if self.path.exists():  # done already, by another process or before a crash
                self.plain.unlink(missing_ok=True)
                return
            try:
                text = self.plain.read_bytes()
            except FileNotFoundError:
                return
            except OSError as e:
                raise Unreadable(f"secrets/{self.plain.name} can't be read ({type(e).__name__})") from None
            self.write(self._object(text, self.plain.name))
            log.info("secrets/%s is encrypted now, as %s", self.plain.name, self.path.name)
