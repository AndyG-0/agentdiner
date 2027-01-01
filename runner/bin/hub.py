"""The hub: where the other runners of this installation fetch their work. See wire.py for what is sent.

A small HTTPS server next to the runner. Workers connect to it, never the other way round, as they sleep, move and sit
behind NAT. It decides nothing and has no GitHub or AI login: a lane (remote.py) puts a job in a folder in state/hub, and
this hands it to the one runner it is for and stores what comes back. So it can restart in the middle of a job.

state/hub/
  cert.pem, key.pem    its own certificate, which a join code names
  runners.json         the runners and the hashes of their tokens
  joins.json           join codes that nobody has used yet
  seen/NAME.json       the last request of a runner, and its last report (health.py)
  code/                this code as a git bundle, for the workers
  jobs/NAME/KEY/       one job. `lock` is held by its lane: when that ends, the job is over, whatever its state
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import http.server
import json
import logging
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time
import tomllib
from pathlib import Path
from typing import IO, Any

import clis
import health
import mcp_servers
from runners import LOCAL, SETTINGS
import vault
import wire as W

log = logging.getLogger("agentdiner")

JOIN_S = 15 * 60
TOKEN = re.compile(r"cqw_([a-z0-9][a-z0-9-]{0,31})_([0-9a-f]{64})")
KEY = re.compile(r"[0-9a-f]{32}")
REQUESTS_MAX = 32  # at once
DRAIN_S = 5
NO_JOB = "this job is over"


class HubError(RuntimeError):
    """The text says what is wrong."""


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()  # of 256 random bits: nothing to guess, so no slow hash


class Hub:
    """The files. The server and the lanes use them, each in its own process."""

    def __init__(self, state: Path):
        self.state, self.folder = state, state / "hub"
        self.listening = self.folder / "listening"  # made by hub_service.py when it takes connections
        self.app, self.config = state.parent / "app", state.parent / "queue/config.toml"
        for d in (self.folder, *(self.folder / name for name in ("seen", "jobs", "code"))):
            d.mkdir(mode=0o700, exist_ok=True)

    # ---- who may connect -----------------------------------------------------------------------------
    def certificate(self) -> tuple[Path, Path]:
        """Made once: every worker knows it by its fingerprint."""
        cert, key = self.folder / "cert.pem", self.folder / "key.pem"
        with vault.locked(self.folder / ".cert.lock"):
            if not cert.exists():
                new = self.folder / "cert.new"
                cmd = [
                    *("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"),
                    *("-days", "36500", "-subj", "/CN=agentdiner-hub", "-keyout", str(key), "-out", str(new)),
                ]
                key.unlink(missing_ok=True)
                os.close(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))  # openssl keeps this mode
                try:
                    subprocess.run(cmd, check=True, capture_output=True, text=True)
                except FileNotFoundError:
                    raise HubError("openssl is missing: install it to use more than one runner") from None
                except subprocess.CalledProcessError as e:
                    raise HubError(f"openssl made no certificate: {e.stderr[-300:]}") from None
                new.replace(cert)
        return cert, key

    def fingerprint(self) -> str:
        return W.fingerprint(ssl.PEM_cert_to_DER_cert(self.certificate()[0].read_text()))

    def names(self) -> list[str]:
        return sorted(W.read_json(self.folder / "runners.json") or {})

    def invite(self, name: str, host: str, port: int) -> str:
        """A join code for a new runner, or for one that has to join again. It works once."""
        taken = (LOCAL, *SETTINGS)
        if not W.RUNNER_NAME.fullmatch(name) or name in taken:
            raise HubError(
                "a runner's name has lower-case letters, digits and -, at most 32, and isn't one of: "
                + ", ".join(taken)
            )
        secret = secrets.token_urlsafe(32)
        address = W.Address(host, port, self.fingerprint())
        with vault.locked(self.folder / ".runners.lock"):
            joins = {
                n: j for n, j in (W.read_json(self.folder / "joins.json") or {}).items() if j["until"] > time.time()
            }
            joins[name] = {"hash": _hash(secret), "until": time.time() + JOIN_S}
            W.write_json(self.folder / "joins.json", joins)
        return W.join_code(address, secret)

    def join(self, secret: str) -> tuple[str, str] | None:
        """The name and the token of the runner that has this code, or None."""
        with vault.locked(self.folder / ".runners.lock"):
            joins = W.read_json(self.folder / "joins.json") or {}
            for name, rec in joins.items():
                if hmac.compare_digest(rec["hash"], _hash(secret)) and rec["until"] > time.time():
                    break
            else:
                return None
            del joins[name]
            W.write_json(self.folder / "joins.json", joins)  # first: a code never works twice
            token = f"cqw_{name}_{secrets.token_hex(32)}"
            runners = W.read_json(self.folder / "runners.json") or {}
            runners[name] = {"hash": _hash(token), "joined": time.time()}
            W.write_json(self.folder / "runners.json", runners)
        return name, token

    def remove(self, name: str) -> bool:
        with vault.locked(self.folder / ".runners.lock"):
            runners, joins = (W.read_json(self.folder / f) or {} for f in ("runners.json", "joins.json"))
            known = [name in runners, name in joins]
            runners.pop(name, None)
            joins.pop(name, None)
            W.write_json(self.folder / "runners.json", runners)
            W.write_json(self.folder / "joins.json", joins)
        (self.folder / "seen" / f"{name}.json").unlink(missing_ok=True)
        return any(known)

    def runner_of(self, token: str) -> str | None:
        found = TOKEN.fullmatch(token)
        rec = (W.read_json(self.folder / "runners.json") or {}).get(found.group(1)) if found else None
        return found.group(1) if found and rec and hmac.compare_digest(rec["hash"], _hash(token)) else None

    # ---- who is there --------------------------------------------------------------------------------
    def saw(self, name: str, more: dict | None = None) -> None:
        path = self.folder / "seen" / f"{name}.json"
        W.write_json(path, {**(W.read_json(path) or {}), **(more or {}), "at": time.time()})

    def seen(self, name: str) -> dict:
        """`at`: when it was last heard of (0: never), and what it said about itself."""
        return {"at": 0, **(W.read_json(self.folder / "seen" / f"{name}.json") or {})}

    def away(self, name: str) -> str:
        """Why a runner can't get work now, or ""."""
        if name not in self.names():
            return "not set up"
        seen = self.seen(name)
        if time.time() - seen["at"] > W.ONLINE_S:
            return "offline"
        if seen.get("stuck"):
            return str(seen["stuck"])
        if seen.get("problem"):
            return f"can't update: {seen['problem']}"
        if seen.get("protocol") != W.PROTOCOL:
            return "on another version"
        if (version := self.version()) and seen.get("version") != version:
            return "updating"
        return ""

    def lane_runs(self, name: str) -> bool:
        """Whether the runner's process for it is there (Runner.lane_lock())."""
        try:
            with open(self.state / f"lane-{name}.lock") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except FileNotFoundError:
            pass
        return False

    # ---- the version that all have -------------------------------------------------------------------
    def version(self) -> str:
        """Of this machine. "" if the code isn't a checkout: then nobody can follow it, and nothing is compared."""
        commit = W.commit_of(self.app)
        return W.version_of(commit, self.settings()) if commit else ""

    def settings(self) -> str:
        """The part of config.toml that a worker needs, for its image and its logins. Nothing else leaves this machine."""
        try:
            cfg = tomllib.loads(self.config.read_text())
            return image_settings(clis.routing.switch(cfg, clis.routing.switches(self.state)))
        except (OSError, ValueError) as e:
            raise HubError(f"config.toml can't be read: {e}") from None

    def code(self) -> IO[bytes]:
        """The code that is checked out here, with its history, as a git bundle."""
        commit = W.commit_of(self.app)
        bundle = self.folder / "code" / f"{commit}.bundle"
        with vault.locked(self.folder / ".code.lock"):
            if not bundle.exists():
                for old in bundle.parent.iterdir():
                    old.unlink()
                new = bundle.with_suffix(".new")
                cmd = ["git", "-C", str(self.app), "bundle", "create", "--quiet", str(new), "HEAD"]
                made = subprocess.run(cmd, capture_output=True, text=True)
                if made.returncode:
                    raise HubError(f"git made no bundle of the code: {made.stderr[-300:]}")
                new.replace(bundle)
            return open(bundle, "rb")

    # ---- jobs ----------------------------------------------------------------------------------------
    def jobs(self, name: str) -> Path:
        return self.folder / "jobs" / name

    def job(self, name: str, key: str) -> Path | None:
        """The folder of this runner's job, if its lane still waits for it."""
        folder = self.jobs(name) / key
        if not KEY.fullmatch(key) or not (folder / "job.json").exists():
            return None
        try:
            with open(folder / "lock") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return folder
        except FileNotFoundError:
            pass
        return None

    def next_job(self, name: str, boot: str) -> dict | None:
        """The job that waits for this runner. `boot`: a worker's own word for this start of it. It asks only while it does
        nothing, so a job that it was given before is given again if the answer got lost, or is lost itself."""
        folders = sorted(self.jobs(name).iterdir()) if self.jobs(name).is_dir() else []
        for folder in folders:
            if not self.job(name, folder.name) or (folder / "done.json").exists() or (folder / "lost").exists():
                continue
            started = W.read_json(folder / "started.json")
            if started and started["boot"] != boot:
                (folder / "lost").touch()
                continue
            W.write_json(folder / "started.json", {"boot": boot})
            return {"key": folder.name, "job": W.read_json(folder / "job.json"), **self.news(folder)}
        return None

    def news(self, folder: Path) -> dict:
        """What can change during a job: what the owner allows for its task, and the secrets of its MCP servers."""
        job = W.read_json(folder / "job.json") or {}
        files = secrets_of(job["id"]) if job.get("servers") else {}
        return {"allowed": W.read_json(folder / "allowed.json") or [], "files": files}


def image_settings(cfg: dict) -> str:
    """As a config.toml, always written in the same way: its hash is a part of the version."""
    routing = clis.routing
    cfg = routing.fill_old(cfg)
    lines = ["# From the hub. Changes here are lost."]
    for name, setup in sorted(routing.setups(cfg).items()):
        lines += [f"[cli.{_toml(name)}]", f"enabled = {_toml(setup.enabled)}", f"auth = {_toml(setup.auth)}",
                  f"version = {_toml(setup.version)}"]  # fmt: skip
        if setup.server:  # each runner has to reach it, and says so if it can't
            inline = ", ".join(f"{k} = {_toml(v)}" for k, v in sorted(setup.server.items()))
            lines += [f"model = {_toml(setup.model)}", f"server = {{ {inline} }}"]
    lines += ["[container]", f"image = {_toml(cfg['claude']['image'])}", f"extras = {_toml(routing.extras(cfg))}"]
    return "\n".join(lines) + "\n"


def printable(text: object) -> str:
    """What a worker says ends up in a terminal and on the dashboard."""
    return "".join(c if c.isprintable() else " " for c in str(text or ""))


def _toml(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)  # the same for strings, lists of them, true and false


def secrets_of(task: str) -> dict[str, str]:
    """From the folder in memory that the lane keeps up to date for as long as the job runs (mcp_servers.Folder)."""
    out = {}
    with contextlib.suppress(OSError, RuntimeError):
        for path in (mcp_servers.runs_folder() / task).iterdir():
            if not path.name.startswith("."):
                with contextlib.suppress(OSError):
                    out[path.name] = path.read_text()
    return out


class Handler(http.server.BaseHTTPRequestHandler):
    server: Server
    timeout = 60
    server_version, sys_version = "agentdiner", ""
    # A job's requests: method and last part of the path -> the method here, and the most that it may send
    JOB = {
        ("GET", "input"): ("give_input", 0),
        ("POST", "beat"): ("beat", W.SMALL_MAX),
        ("POST", "stream"): ("stream", W.CHUNK_MAX),
        ("PUT", "branch"): ("branch", W.BRANCH_MAX),
        ("POST", "done"): ("done", W.DONE_MAX),
    }

    def setup(self) -> None:
        # Here and not where connections are accepted, so that one that says nothing keeps nobody else waiting.
        self.request.settimeout(self.timeout)
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def finish(self) -> None:
        super().finish()
        with contextlib.suppress(OSError):
            self.request.close()

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("hub: " + format, *args)

    def do_GET(self) -> None:
        self.handle_request("GET")

    def do_POST(self) -> None:
        self.handle_request("POST")

    def do_PUT(self) -> None:
        self.handle_request("PUT")

    def handle_request(self, method: str) -> None:
        try:
            self.route(method)
        except W.Refused as e:
            self.answer({"error": str(e)}, e.status)
            self.drain()
        except (ConnectionError, TimeoutError, ssl.SSLError) as e:
            log.debug("hub: connection ended: %s", e)
        except Exception:
            log.exception("hub: %s failed", method)
            with contextlib.suppress(OSError):
                self.answer({"error": "the hub has a problem, see its log"}, 500)

    def route(self, method: str) -> None:
        hub, parts = self.server.hub, self.path.partition("?")[0].strip("/").split("/")
        if (method, parts) == ("POST", ["join"]):
            got = hub.join(str(self.json(4000).get("secret")))
            if not got:
                raise W.Refused(403, "this join code was used already, or is older than 15 minutes")
            log.info("runner %s joined", got[0])
            return self.answer({"name": got[0], "token": got[1], "protocol": W.PROTOCOL})
        name = hub.runner_of((self.headers.get("Authorization") or "").removeprefix("Bearer "))
        if not name:
            raise W.Refused(401, "the hub doesn't know this runner (any more)")
        if (method, parts) == ("POST", ["next"]):
            said = self.json(W.SMALL_MAX)
            hub.saw(
                name,
                {k: printable(said.get(k))[:300] for k in ("version", "boot", "problem")}
                | {"protocol": said.get("protocol"), "stuck": ""},  # it asks for work, so it can do some
            )
            job = hub.next_job(name, str(said.get("boot"))) if said.get("protocol") == W.PROTOCOL else None
            if not job and hub.away(name) and not (said.get("protocol") == W.PROTOCOL and hub.lane_runs(name)):
                # Not in the middle of a task: its next job would have to wait for the new image.
                raise W.Refused(W.ANOTHER_VERSION, "the worker and the hub have different versions")
            return self.answer(job)
        if (method, parts) == ("POST", ["health"]):
            # Not a part of /next: that could give a job to a machine that has just found out that it can't do one.
            said = self.json(W.SMALL_MAX)
            hub.saw(name, {"health": health.clean(said, time.time()), "stuck": printable(said.get("stuck"))[:300]})
            return self.answer({})
        hub.saw(name)
        if (method, parts) == ("GET", ["version"]):
            commit, settings = W.commit_of(hub.app), hub.settings()
            return self.answer({"version": W.version_of(commit, settings), "commit": commit, "settings": settings})
        if (method, parts) == ("GET", ["code"]):
            with hub.code() as f:
                return self.send(f)
        if len(parts) != 3 or parts[0] != "jobs" or (method, parts[2]) not in self.JOB:
            raise W.Refused(404, "no such address")
        folder = hub.job(name, parts[1])
        if not folder or (folder / "lost").exists():
            raise W.Refused(410, NO_JOB)
        what, most = self.JOB[method, parts[2]]
        if (folder / "done.json").exists():
            if what != "done":
                raise W.Refused(410, NO_JOB)
            return self.answer({})  # sent again, because the first answer got lost
        return getattr(self, what)(folder, most)

    # ---- bodies --------------------------------------------------------------------------------------
    def length(self, most: int) -> int:
        size = self.headers.get("Content-Length") or ""
        if not size.isdecimal():
            raise W.Refused(411, "the length is missing")
        if int(size) > most:
            raise W.Refused(413, f"more than {most} bytes")
        return int(size)

    def drain(self) -> None:
        """Read what the other side still sends, as it looks at the answer only after that. Closing the connection with
        something unread would reset it, and the answer would be lost."""
        self.connection.settimeout(DRAIN_S)
        left = W.DONE_MAX
        with contextlib.suppress(OSError):
            while left > 0 and (block := self.rfile.read1(1 << 16)):
                left -= len(block)

    def json(self, most: int) -> dict:
        try:
            got = json.loads(self.rfile.read(self.length(most)))
        except (ValueError, RecursionError):
            got = None
        if not isinstance(got, dict):
            raise W.Refused(400, "not a JSON object")
        return got

    def answer(self, data: object, status: int = 200) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- a job's requests ----------------------------------------------------------------------------
    def give_input(self, folder: Path, most: int) -> None:
        with open(folder / "input", "rb") as f:
            self.send(f)

    def send(self, f: IO[bytes]) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
        self.end_headers()
        shutil.copyfileobj(f, self.wfile, 1 << 20)

    def beat(self, folder: Path, most: int) -> None:
        W.write_json(folder / "beat.json", self.json(most))
        self.answer(self.server.hub.news(folder))

    def stream(self, folder: Path, most: int) -> None:
        """The next piece of the agent's output. `?at=`: where it belongs. Anywhere but at the end, it is left out. The
        answer says how much there is, so the worker knows where to go on."""
        data = self.rfile.read(self.length(most))
        at = self.path.partition("?at=")[2]
        with self.server.writing, open(folder / "stream", "ab") as out:  # a link into the task's log folder
            size = out.tell()
            if at == str(size) and size + len(data) <= W.STREAM_MAX:
                out.write(data)
                size += len(data)
        self.answer({"size": size, "full": size + W.CHUNK_MAX > W.STREAM_MAX})

    def branch(self, folder: Path, most: int) -> None:
        left, part = self.length(most), folder / f"branch.{secrets.token_hex(4)}"
        try:
            with open(part, "wb") as out:
                while left:
                    block = self.rfile.read(min(left, 1 << 20))
                    if not block:
                        raise ConnectionError("the upload ended too early")
                    out.write(block)
                    left -= len(block)
            part.replace(folder / "branch")
        finally:
            part.unlink(missing_ok=True)
        self.answer({})

    def done(self, folder: Path, most: int) -> None:
        W.write_json(folder / "done.json", self.json(most))
        self.answer({})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, hub: Hub, host: str, port: int):
        self.hub, self.writing = hub, threading.Lock()
        self.slots = threading.BoundedSemaphore(REQUESTS_MAX)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(*hub.certificate())
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, port), Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        log.debug("hub: a connection failed", exc_info=True)  # a port scan, or another protocol
