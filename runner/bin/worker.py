"""A worker: runs the jobs that its hub has for it, with this machine's podman and this machine's AI logins.

It asks the hub for work, and nothing connects to it. It has no GitHub login and doesn't know what a task is about beyond
the job. It does trust its hub, as the code and the image it runs are the hub's choice.
"""

from __future__ import annotations

import contextlib
import logging
import os
import secrets
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import clis
import egress as E
import executor as X
import mcp_servers
import wire as W

log = logging.getLogger("agentdiner")

ASK_EVERY_S = 5.0
TICK_S = 1.0  # how soon new output is on the hub
HEALTH_EVERY_S = 5 * 60.0  # how often it looks for problems of this machine while nothing happens
LABEL = "agentdiner.lane=worker"
LOGIN_FILE = "hub.json"  # in secrets/


def join(home: Path, code: str) -> str:
    """Use a join code. Gives the name that the hub has for this machine."""
    address, secret = W.read_join_code(code)
    got = W.call(address, "", "POST", "/join", {"secret": secret})
    (home / "secrets").mkdir(mode=0o700, parents=True, exist_ok=True)
    W.write_json(
        home / "secrets" / LOGIN_FILE,
        {"host": address.host, "port": address.port, "fingerprint": address.fingerprint, "token": got["token"]},
    )
    return str(got["name"])


class Gone(RuntimeError):
    """Nobody waits for this job any more."""


class Job:
    """One job, while it runs here. It is also the owner (executor.Owner), as far as this machine knows them."""

    def __init__(self, worker: Worker, key: str, data: dict):
        self.worker, self.key = worker, key
        self.rules: list[str] = data["allowed"]
        self.files: dict[str, str] = data["files"]
        self.job = W.unpack_job(data["job"], self.files)
        self.folder = worker.work / self.job.id
        self.stream = self.folder / "stream"
        self.sent, self.sending = 0, threading.Lock()
        self.full = False
        self.gone = False
        self.asked: dict[str, E.Ask] = {}
        self.beat_at = 0.0

    def call(self, method: str, what: str, body: Any = None, save: Path | None = None) -> Any:
        try:
            return self.worker.call(method, f"/jobs/{self.key}/{what}", body, save=save, timeout=300)
        except W.Refused as e:
            if e.status in (401, 410):
                self.gone = True
                raise Gone(str(e)) from None
            raise

    def patiently(self, what: Callable[[], Any]) -> Any:
        """Until the hub answers. It may be restarting, or this machine has just woken up."""
        while True:
            if self.gone:
                raise Gone("the hub doesn't wait for it any more")
            try:
                return what()
            except W.Down as e:
                log.warning("%s: %s", self.job.id, e)
                if self.worker.stop.wait(self.worker.ask_every):
                    raise

    # ---- the owner -----------------------------------------------------------------------------------
    def allowed(self) -> list[str]:
        return self.rules

    def refused(self, asks: list[E.Ask]) -> bool:
        self.asked.update({a.address: a for a in asks})
        return True

    # ---- while it runs -------------------------------------------------------------------------------
    def report(self, over: threading.Event) -> None:
        """New output goes to the hub, and what changed there comes here. Once nobody waits, the containers stop."""
        while not over.wait(self.worker.tick):
            try:
                if self.gone:
                    self.worker.remove_containers()
                    continue
                self.send_output()
                if time.monotonic() - self.beat_at >= W.BEAT_EVERY_S:
                    self.beat()
            except Gone:
                log.warning("%s: the hub doesn't wait for it any more, so it stops", self.job.id)
            except (W.Down, W.Refused) as e:
                log.info("%s: %s", self.job.id, e)
            except Exception as e:  # noqa: BLE001  (the job itself goes on)
                log.warning("%s: not reported: %s", self.job.id, str(e)[-300:])

    def send_output(self) -> None:
        """What is new in the stream. Each piece has its place, so a repeated one does no harm."""
        with self.sending:
            while not self.full:
                try:
                    with open(self.stream, "rb") as f:
                        f.seek(self.sent)
                        data = f.read(W.CHUNK_MAX)
                except FileNotFoundError:
                    return
                if not data:
                    return
                got = self.call("POST", f"stream?at={self.sent}", data)
                self.sent, self.full = got["size"], got["full"]

    def beat(self) -> None:
        asks = [{**a._asdict(), "urls": list(a.urls)} for a in list(self.asked.values())]
        got = self.call("POST", "beat", {"asks": asks})
        self.beat_at = time.monotonic()
        self.rules = got["allowed"]
        folder = mcp_servers.runs_folder() / self.job.id if self.files else None
        for name, text in got["files"].items():  # a new token
            if folder and folder.is_dir() and name in self.files and text != self.files[name]:
                put_secret(folder, name, text)
                self.files[name] = text

    # ---- all of it -----------------------------------------------------------------------------------
    def do(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        over = threading.Event()
        reporter = threading.Thread(target=self.report, args=(over,), name="report", daemon=True)
        reporter.start()
        try:
            try:
                self.patiently(lambda: self.call("GET", "input", save=self.folder / "input"))
                done = self.agent() if isinstance(self.job, X.AgentJob) else self.suite(self.job)
                self.worker.failed = ""
            except clis.LoginError as e:
                self.worker.tell_at = 0.0
                done = {"error": {"kind": "server" if isinstance(e, clis.ServerDown) else "login", "text": str(e)}}
            except (Gone, W.Down):
                raise
            except Exception as e:  # noqa: BLE001  (the hub has to hear of it)
                log.warning("%s failed here: %s", self.job.id, e, exc_info=not isinstance(e, X.ExecutorError))
                done = {"error": {"kind": "failed", "text": self.worker.job_failed(e)}}
            self.patiently(self.send_output)
            with contextlib.suppress(W.Refused):
                self.patiently(self.beat)  # its last second
            self.patiently(lambda: self.call("POST", "done", done))
        finally:
            over.set()
            reporter.join()
            shutil.rmtree(self.folder, ignore_errors=True)

    def agent(self) -> dict:
        job = self.job
        assert isinstance(job, X.AgentJob)
        cli = clis.get(job.cli)
        if not job.server and (problem := cli.login_problem(self.worker.local.secrets, job.api_key)):
            raise clis.LoginError(problem)  # the hub gives the task to another runner
        W.unpack_folders(self.folder / "input", self.folder)
        (self.folder / "input").unlink()
        folders = X.Folders(*(self.folder / d for d in ("work", "cfg", "out", "home")))
        folders.out.mkdir()
        repo = not job.read_only and (folders.work / ".git").is_dir()
        before = self.commits(folders.work) if repo else []
        done = self.worker.local.run_agent(job, folders, self.stream, self)
        files = {name: small_file(folders.out / name, most) for name, most in W.OUT_FILES.items()}
        out: dict = {
            "code": done.code, "err": done.err[-W.TEXT_MAX:], "timed_out": done.timed_out, "seen": done.egress.seen,
            "files": {name: text for name, text in files.items() if text is not None},
        }  # fmt: skip
        if repo and not self.gone:
            out["heads"] = self.send_commits(folders.work, before)
        return out

    def suite(self, job: X.SuiteJob) -> dict:
        source = self.folder / "input"
        ref = self.worker.run(["git", "bundle", "list-heads", source]).stdout.split()[1]
        done = self.worker.local.run_suite(job, source, ref, self)
        return {"ok": done.ok, "text": done.text[-W.TEXT_MAX :], "seen": done.egress.seen}

    def commits(self, clone: Path) -> list[str]:
        """What the hub has already."""
        git = ["git", "-C", clone]
        refs = self.worker.run([*git, "for-each-ref", "--format=%(objectname)"]).stdout.split()
        return sorted({*refs, *self.worker.run([*git, "rev-parse", "HEAD"]).stdout.split()})

    def send_commits(self, clone: Path, before: list[str]) -> dict[str, str]:
        """The agent's branches, and a bundle with the commits that the hub lacks. The clone was the agent's to write, so
        only git's own protocol reads it, into a new repo."""
        bare, bundle = self.folder / "commits.git", self.folder / "branch"
        run, git = self.worker.run, ["git", "-C", bare]
        run(["git", "init", "--quiet", "--bare", bare])
        run([*git, "fetch", "--quiet", "--no-tags", f"--upload-pack={self.worker.upload_pack}", clone,
             "+refs/heads/*:refs/heads/*"])  # fmt: skip
        lines = run(
            [*git, "for-each-ref", "--format=%(refname:lstrip=2) %(objectname)", "refs/heads"]
        ).stdout.splitlines()
        heads = dict(line.rsplit(" ", 1) for line in lines)
        had = [f"^{sha}" for sha in before if not run([*git, "cat-file", "-e", sha], check=False).returncode]
        if heads and run([*git, "rev-list", "-1", "--branches", *had]).stdout:
            run([*git, "bundle", "create", "--quiet", bundle, "--branches", *had])
            if bundle.stat().st_size > W.BRANCH_MAX:
                raise X.ExecutorError("the agent's commits are too big to send")
            self.patiently(lambda: self.call("PUT", "branch", bundle))
        return heads


class Worker:
    ask_every, tick = ASK_EVERY_S, TICK_S

    def __init__(
        self,
        home: Path,
        run: Callable[..., Any],
        env: Callable[[], dict[str, str]],
        upload_pack: str,
        version: str = "",
    ):
        """`run`, `env` and `upload_pack`: the runner's run(), clean_env() and SAFE_UPLOAD_PACK."""
        self.work, self.run, self.env, self.upload_pack, self.version = home / "work", run, env, upload_pack, version
        self.work.mkdir(parents=True, exist_ok=True)
        login = W.read_json(home / "secrets" / LOGIN_FILE)
        if not login:
            raise RuntimeError("this machine hasn't joined a hub")
        self.token = login.pop("token")
        self.address = W.Address(**login)
        self.boot = secrets.token_hex(8)
        self.problem = ""  # why it can't get the hub's version, for the hub to show
        self.stuck = ""  # why it can't even ask for work
        self.failed = ""  # why the last job failed, if that was this machine's fault and not the agent's or the tests'
        self.tell_at = 0.0  # when its next report is due: see tell()
        self.told: object = None  # the facts() of the last one
        self.stop = threading.Event()
        self.local = X.LocalExecutor(self.work, home / "secrets", LABEL, run, env, lambda name: None)

    def call(self, method: str, path: str, body: Any = None, **more: Any) -> Any:
        return W.call(self.address, self.token, method, path, body, **more)

    def remove_containers(self) -> None:
        """All of this worker's. It has one job at a time."""
        cmd = ["podman", "ps", "-aq", "--filter", f"label={LABEL}"]
        found = subprocess.run(cmd, capture_output=True, text=True, env=self.env()).stdout.split()
        if found:
            subprocess.run(["podman", "rm", "-f", *found], capture_output=True, env=self.env())

    def once(self) -> bool:
        """Ask for a job and do it. False if there was none."""
        said = {"protocol": W.PROTOCOL, "version": self.version, "boot": self.boot, "problem": self.problem}
        got = self.call("POST", "/next", said)
        if not got:
            return False
        try:
            job = Job(self, got["key"], got)
            log.info("job %s", job.job.id)
            self.work_on(job)
            log.info("job %s is done", job.job.id)
        except Gone as e:
            log.warning("the job is over: %s", e)
        except W.Down:
            raise
        except Exception as e:  # noqa: BLE001  (without an answer, the hub would give it out again and again)
            log.exception("the job can't be done or reported")
            error = {"kind": "failed", "text": self.job_failed(e)}
            self.call("POST", f"/jobs/{got['key']}/done", {"error": error})
        return True

    def job_failed(self, e: Exception) -> str:
        self.failed, self.tell_at = str(e)[-2000:] or type(e).__name__, 0.0
        return self.failed

    def report(self) -> dict | None:
        """What is wrong here, for the hub to show: see worker_service.py."""
        return None

    def facts(self) -> object:
        """What makes a new report due at once when it changes. Asked every few seconds, so only quick things."""
        return self.stuck, self.problem, self.failed

    def tell(self) -> None:
        """Send a report if one is due: after a start, a failed job or a change, and every few minutes."""
        facts = self.facts()
        if time.monotonic() < self.tell_at and facts == self.told:
            if self.stuck:  # it doesn't ask for work, and is not offline either
                self.call("GET", "/version")
            return
        self.tell_at, self.told = time.monotonic() + HEALTH_EVERY_S, facts
        if (report := self.report()) is None:
            return
        try:
            self.call("POST", "/health", {**report, "stuck": self.stuck})
        except W.Refused as e:
            log.debug("the hub takes no report: %s", e)  # an older one. It says itself if it refuses this machine
        except W.Down:
            self.tell_at = time.monotonic() + W.BEAT_EVERY_S
            raise

    def work_on(self, job: Job) -> None:
        job.do()

    def outdated(self, why: str) -> str:
        """The hub has another version. Gives the problem, if there still is one: see worker_service.py."""
        return why

    def clean_up(self) -> None:
        """What a crash left."""
        self.remove_containers()
        for old in self.work.iterdir():
            with contextlib.suppress(RuntimeError):
                shutil.rmtree(mcp_servers.runs_folder() / old.name, ignore_errors=True)
            shutil.rmtree(old, ignore_errors=True)

    def loop(self) -> None:
        self.clean_up()
        said = ""
        while not self.stop.is_set():
            try:
                try:
                    self.tell()
                    busy, problem = self.once(), ""
                except W.Refused as e:
                    if e.status != W.ANOTHER_VERSION:
                        raise
                    busy, problem = False, self.outdated(str(e))
            except (W.Down, W.Refused) as e:
                busy, problem = False, str(e)
            except Exception as e:  # noqa: BLE001  (the next one may work)
                log.exception("a job failed")
                busy, problem = False, str(e)
            if problem != said:  # once, and not every few seconds while the hub is away
                log.warning("%s", problem or "the hub answers again")
                said = problem
            if not busy:
                self.stop.wait(self.ask_every)


def small_file(path: Path, most: int) -> str | None:
    """A file that the agent wrote. Not a link: it would lead to this machine's own files."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size > most:
            return None
        return f.read(most).decode(errors="replace")


def put_secret(folder: Path, name: str, text: str) -> None:
    tmp = folder / f".{name}.tmp"
    with contextlib.suppress(FileNotFoundError):  # the run has just ended
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(text)
        tmp.replace(folder / name)
