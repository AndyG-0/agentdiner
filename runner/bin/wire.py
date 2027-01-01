"""What the hub and a worker send each other: see hub.py (the server), remote.py (the hub's side of a job), worker.py.

A job goes out as plain facts, its checkout and its /cfg. What comes back is never unpacked as files: the agent's output,
two small files from /out as text, and its commits as a git bundle.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import http.client
import json
import os
import re
import ssl
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any

import clis
import executor as X
import mcp_servers

PROTOCOL = 1
BEAT_EVERY_S = 10.0
ONLINE_S = 60.0  # without a word for this long, a runner is shown as offline and gets no new work
LOST_S = 600.0  # and after this long its job counts as lost
CHUNK_MAX = 1_000_000  # of the agent's output, in one request
STREAM_MAX = 500_000_000
BRANCH_MAX = 1_000_000_000
DONE_MAX = 32_000_000
SMALL_MAX = 8_000_000  # any other request
OUT_FILES = {"result.json": 2_000_000, "statusline.json": 200_000}  # what a job may leave in /out, and how much of it
TEXT_MAX = 2_000_000  # of what a test suite or an agent's stderr says: the end of it
HEADS_MAX = 1000
RUNNER_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
CODE = "cqj_"
ANOTHER_VERSION = 409  # the hub's answer to a worker that has to update first
# GET /version and GET /code are how a worker of any older version gets there: what they answer must never change.


def write_json(path: Path, data: object) -> None:
    """Whole or not at all, and only for this user."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # mode 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def commit_of(app: Path) -> str:
    """The commit that is checked out in <home>/app, or "" if it isn't a checkout."""
    if not (app / ".git").exists():
        return ""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    cmd = ["git", "-C", str(app), "rev-parse", "--verify", "--quiet", "HEAD"]
    return subprocess.run(cmd, capture_output=True, text=True, env=env).stdout.strip()


def version_of(commit: str, settings: str) -> str:
    """What the hub and its workers must have in common: the code, and the settings of the agent's image."""
    return f"{commit} {hashlib.sha256(settings.encode()).hexdigest()[:16]}" if commit else ""


def read_json(path: Path) -> Any:
    """None if there is no such file."""
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


# ---- jobs ------------------------------------------------------------------------------------------------------------
def pack_job(job: X.AgentJob | X.SuiteJob) -> dict:
    """A job as JSON. Of the MCP servers only their settings: their secrets are never in here, see hub.secrets_of()."""
    plain = {f.name: getattr(job, f.name) for f in dataclasses.fields(job) if f.name != "mcp"}
    for key in ("limits", "launch", "egress"):
        if plain.get(key) is not None:
            plain[key] = dataclasses.asdict(plain[key])
    if isinstance(job, X.AgentJob):
        return {"kind": "agent", **plain, "servers": job.mcp.servers}
    return {"kind": "suite", **plain}


def unpack_job(data: dict, files: dict[str, str]) -> X.AgentJob | X.SuiteJob:
    """`files`: the secrets of its MCP servers. ValueError if this isn't a job that this version knows."""
    try:
        rest = dict(data)
        kind = rest.pop("kind")
        rest["limits"] = X.Limits(**rest["limits"])
        rest["egress"] = X.Egress(**rest["egress"]) if rest["egress"] is not None else None
        if kind == "suite":
            return X.SuiteJob(**rest)
        if kind != "agent":
            raise ValueError(f"unknown kind {kind!r}")
        rest["launch"] = clis.Launch(**rest["launch"])
        mcp = mcp_servers.RunConfig(servers=rest.pop("servers"), files=dict(files))
        return X.AgentJob(mcp=mcp, **rest)
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"not a job: {e}") from None


def pack_folders(target: Path, folders: dict[str, Path]) -> None:
    """Folders as one archive. Only ever from the hub to a worker, and before an agent has seen them."""
    with tarfile.open(target, "w:gz", compresslevel=1) as tar:
        for name, folder in folders.items():
            tar.add(folder, name)


def unpack_folders(source: Path, target: Path) -> None:
    """Links may lead anywhere, as in any checkout, but nothing is written through them. Python before 3.11.4 can't check
    that. It matters little: the archive is the hub's, made from real folders."""
    how: dict[str, Any] = {"filter": "tar"} if hasattr(tarfile, "tar_filter") else {}
    with tarfile.open(source, "r:gz") as tar:
        tar.extractall(target, **how)


# ---- the connection --------------------------------------------------------------------------------------------------
class Down(RuntimeError):
    """The hub can't be reached, or has a problem of its own. It may work later."""


class Refused(RuntimeError):
    """The hub answered, and said no."""

    def __init__(self, status: int, text: str):
        super().__init__(text or f"the hub answered {status}")
        self.status = status


@dataclasses.dataclass(frozen=True)
class Address:
    """Where a hub is, and the SHA-256 of its certificate. Nothing is sent to a server with another one."""

    host: str
    port: int
    fingerprint: str


def join_code(address: Address, secret: str) -> str:
    text = json.dumps([address.host, address.port, address.fingerprint, secret], separators=(",", ":"))
    return CODE + base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def read_join_code(code: str) -> tuple[Address, str]:
    try:
        if not code.startswith(CODE):
            raise ValueError
        text = code[len(CODE) :]
        host, port, fingerprint, secret = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
        if not isinstance(host, str) or not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise ValueError
        return Address(host, int(port), fingerprint), secret
    except (ValueError, TypeError):
        raise ValueError("this is not a join code, or not all of it") from None


class _Connection(http.client.HTTPSConnection):
    def __init__(self, address: Address, timeout: float):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False  # the certificate is self-signed: connect() compares all of it instead
        context.verify_mode = ssl.CERT_NONE
        super().__init__(address.host, address.port, timeout=timeout, context=context)
        self.fingerprint = address.fingerprint

    def connect(self) -> None:
        super().connect()
        if fingerprint(self.sock.getpeercert(binary_form=True) or b"") != self.fingerprint:
            self.close()
            raise Down(
                "the server at the hub's address has another certificate than the hub, so nothing was sent to it"
            )


def fingerprint(certificate: bytes) -> str:
    return hashlib.sha256(certificate).hexdigest()


def call(
    address: Address, token: str, method: str, path: str, body: dict | bytes | Path | None = None, *,
    save: Path | None = None, timeout: float = 60,
) -> Any:  # fmt: skip
    """One request. Gives the answer's JSON, or with `save` puts the answer there. Down or Refused if it didn't work."""
    con = _Connection(address, timeout)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data: Any = json.dumps(body).encode() if isinstance(body, dict) else body
    try:
        if isinstance(body, Path):
            with open(body, "rb") as f:
                con.request(method, path, f, {**headers, "Content-Length": str(body.stat().st_size)})
        else:
            con.request(method, path, data or b"", {**headers, "Content-Length": str(len(data or b""))})
        answer = con.getresponse()
        if answer.status >= 500:
            raise Down(f"the hub answered {answer.status}")
        if answer.status >= 400:
            raise Refused(answer.status, answer.read(1000).decode(errors="replace").strip())
        if save is None:
            return json.loads(answer.read() or b"null")
        left = int(answer.headers["Content-Length"])
        with open(save, "wb") as out:
            while block := answer.read(1 << 20):
                out.write(block)
                left -= len(block)
        if left:
            raise Down("the connection ended too early")
        return None
    except (OSError, http.client.HTTPException, ValueError, TypeError) as e:
        raise Down(f"no connection to the hub: {str(e) or type(e).__name__}") from None
    finally:
        con.close()
