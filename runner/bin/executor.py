"""Runs a task's containers: the agent, and the clean re-run of a repo's tests.

The runner decides what runs and what comes of it. Everything between is here: podman, the egress gate (egress.py), the
CLI's login and the files with the MCP servers' secrets. What to run is an AgentJob or a SuiteJob: plain facts, and never
a podman command, a mount or a path to a secret. The executor makes those itself, so a job can't ask for other ones.

Chat, the usage check and the security scan aren't jobs: the runner starts those containers itself, always on its own
machine, with LocalExecutor's parts.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol

import clis
import egress as E
import mcp_servers

log = logging.getLogger("agentdiner")

AGENT_UID = 1000  # the `node` user the agent image runs as (USER in runner/container/Containerfile)
USERNS = f"--userns=keep-id:uid={AGENT_UID},gid={AGENT_UID}"
# The clean test re-run: no network but its own loopback, and package tools that use their cache instead of trying.
OFFLINE = ["--network", "none", "-e", "UV_OFFLINE=1", "-e", "npm_config_offline=true"]
OFFLINE_NOTE = (
    "agentdiner: these tests ran without a network. What they download has to come from `setup_cmd`, or the "
    "repo needs `test_network = true` in repos.toml."
)
EGRESS_ASKS_EVERY_S = 2  # how soon a refused address is on the task's page, and what the owner allows at the gate
PAGES_EVERY_S = 0.1  # how soon the gate knows which page the reader is about to fetch: the request is already waiting

USAGE_TIMEOUT_S = 60  # for LocalExecutor.read_usage(): it holds the CLI's login meanwhile


class ExecutorError(RuntimeError):
    """A job can't run here. The text says why."""


@dataclass(frozen=True)
class Limits:
    """What one container may use."""

    cpus: float
    memory: str
    pids: int


@dataclass(frozen=True)
class Egress:
    """What a container may reach, through a gate of its own: see egress.gate()."""

    rules: list[str]
    check: str  # a host that has to be reachable
    lan: list[str] = field(default_factory=list)
    block: bool = False
    web: bool = False
    pages: bool = False  # the agent's reader may fetch every page that it asks for


@dataclass(frozen=True)
class AgentJob:
    """One run of an agent CLI on a task."""

    id: str
    cli: str
    api_key: bool  # its login is an API key, not a subscription
    image: str
    limits: Limits
    timeout_s: float
    launch: clis.Launch
    read_only: bool  # it can't change the checkout
    system: str
    prompt: str
    egress: Egress | None = None  # None: an ordinary network
    mcp: Any = field(default_factory=mcp_servers.RunConfig, repr=False)  # holds secrets
    server: bool = False  # it uses the owner's own model server, and no login: /cfg says where that is


@dataclass(frozen=True)
class Folders:
    """An agent job's files: /work (the checkout), /cfg and /out. `home`: the CLI's own, if the run has a session id."""

    work: Path
    cfg: Path
    out: Path
    home: Path


@dataclass(frozen=True)
class AgentRun:
    """How it ended. What it printed is in the stream, and what it wrote in Folders."""

    code: int | None
    err: str
    timed_out: bool
    egress: Net


@dataclass(frozen=True)
class SuiteJob:
    """A repo's own checks on one commit."""

    id: str
    label: str  # tells the suites of one task apart
    image: str
    limits: Limits
    timeout_s: float  # for all of it
    setup: str
    tests: str
    network: bool  # the tests need one too
    egress: Egress | None = None


@dataclass(frozen=True)
class SuiteRun:
    ok: bool
    text: str
    egress: Net


@dataclass
class Net:
    """A container's way out: podman's options for it, and after the run what its gate saw."""

    options: list[str] = field(default_factory=list)
    seen: dict | None = None


class Owner(Protocol):
    """The task's page, for as long as a run goes on. Neither method may raise."""

    def allowed(self) -> list[str]:
        """The rules for what the owner allows for this task, as of now."""
        ...

    def refused(self, asks: list[E.Ask]) -> bool:
        """Show what the gate refused. False if that didn't work, and it has to come again."""
        ...


def with_options(cmd: list[str], options: list[str]) -> list[str]:
    """A `podman run` command with more of podman's own options."""
    return [*cmd[:2], *options, *cmd[2:]]


class LocalExecutor:
    """Runs jobs with this machine's podman."""

    def __init__(
        self,
        work: Path,
        secrets: Path,
        label: str,
        run: Callable[..., Any],
        env: Callable[[], dict[str, str]],
        mcp_ended: Callable[[str], None],
    ):
        """`label`: on every container. `run` and `env`: the runner's run() and clean_env(). `mcp_ended`: told the name of
        an MCP server whose login the service ended during a run."""
        self.work, self.secrets, self.label = work, secrets, label
        self.run, self.env, self.mcp_ended = run, env, mcp_ended

    # ---- the two jobs --------------------------------------------------------------------------------
    def agent_command(self, job: AgentJob, folders: Folders) -> list[str]:
        """podman's command for it, without the options for its gate."""
        cli = clis.get(job.cli)
        return [
            *self.podman_base(f"cq-{job.id}", job.limits),
            *cli.login_args(self.secrets, job.api_key),
            *cli.env_args(),
            *self.mcp_args(job.mcp, job.id),
            *("-v", f"{folders.work}:/work:{'ro,' if job.read_only else ''}Z"),
            *("-v", f"{folders.out}:/out:Z", "-v", f"{folders.cfg}:/cfg:ro,Z"),
            *(cli.home_args(folders.home, "/claude") if job.launch.session else []),
            *("--workdir", "/work", job.image),
            *cli.command(job.launch),
        ]

    def run_agent(self, job: AgentJob, folders: Folders, stream: Path, owner: Owner | None = None) -> AgentRun:
        """`stream`: the file that gets the agent's output as it is written. `owner`: who can allow more meanwhile.
        ExecutorError if its gate didn't start, clis.LoginError if its login can't be used, or
        clis.ServerDown."""
        cli, name = clis.get(job.cli), f"cq-{job.id}"
        cmd = self.agent_command(job, folders)
        with self.gate(name, job.image, job.egress, cli, owner, stream) as net, cli.ready(self.secrets, folders.cfg):
            code, err, timed_out = self.stream_with_mcp(
                job.mcp,
                job.id,
                with_options(cmd, net.options),
                name,
                job.timeout_s,
                cli.stdin(job.system, job.prompt, folders.cfg),
                stream,
                *([cli.stuck] if cli.watched else []),
            )
        return AgentRun(code, err, timed_out, net)

    def run_suite(self, job: SuiteJob, source: Path, ref: str, owner: Owner | None = None) -> SuiteRun:
        """`setup`, then `tests` on `ref` of the git repo `source`, in a fresh checkout. Only `setup` gets a network: the
        tests run in a second container without one, which finds what the first one left in /work and in the home folder
        (the caches of uv, npm and pnpm, and uv's Pythons). With `network` one container has it for all of it."""
        folder, home = self.work / job.id / job.label, self.work / job.id / f"{job.label}-home"
        for d in (folder, home):
            shutil.rmtree(d, ignore_errors=True)
        home.mkdir(parents=True)
        self.run(["git", "init", "--quiet", folder])
        self.run(["git", "-C", folder, "fetch", "--quiet", "--no-tags", source, ref])
        self.run(["git", "-C", folder, "checkout", "--quiet", "--detach", "FETCH_HEAD"])
        name = f"cq-{job.id}-{job.label}"
        steps: list[tuple[str, str, list[str]]]
        if job.network:
            steps = [(name, f"{job.setup} && {job.tests}" if job.setup else job.tests, [])]
        else:
            steps = [(f"{name}-setup", job.setup, [])] if job.setup else []
            steps.append((name, job.tests, OFFLINE))
        deadline = time.monotonic() + job.timeout_s
        text, ok, net = "", True, Net()
        for step, script, options in steps:
            cmd = [
                *self.podman_base(step, job.limits),
                *options,
                *("-v", f"{folder}:/work:Z", "-v", f"{home}:/home/node:Z", "--workdir", "/work"),
                *(job.image, "sh", "-c", script),
            ]
            gate = contextlib.nullcontext(net) if options else self.gate(step, job.image, job.egress, owner=owner)
            with gate as net:
                code, out, err, timed_out = self.run_container(
                    cmd if options else with_options(cmd, net.options), step, max(1, deadline - time.monotonic())
                )
            text += out + err
            ok = code == 0 and not timed_out
            if not ok:
                if options:
                    text += "\n" + OFFLINE_NOTE + "\n"
                elif no := E.refused(net.seen):
                    text += f"\nThe egress proxy refused: {', '.join(no[:20])}\n"
                break
        shutil.rmtree(home, ignore_errors=True)
        return SuiteRun(ok, text, net)

    # ---- containers ----------------------------------------------------------------------------------
    def podman_base(self, name: str, limits: Limits) -> list[str]:
        """Every agent-image container. The image runs as `node` (uid 1000, not root): keep-id maps this user to it,
        so the container can write the mounted /work, /out and homes, and what it writes is this user's on the host."""
        return [
            *("podman", "run", "--rm", "-i", "--name", name, "--label", self.label),
            *("--cpus", str(limits.cpus), "--memory", limits.memory, "--pids-limit", str(limits.pids)),
            *("--security-opt", "no-new-privileges", USERNS),
        ]

    def remove(self, name: str) -> None:
        subprocess.run(["podman", "rm", "-f", name], capture_output=True, env=self.env())

    def read_usage(
        self, cli: clis.Cli, name: str, image: str, limits: Limits, egress: Egress | None, cfg: Path
    ) -> tuple[int | None, str, str, bool]:
        """What cli.usage_command() prints, as run_container() returns it. Errors as in run_agent(); a LoginError also if
        a run has the login now."""
        cmd = [
            *self.podman_base(name, limits),
            *cli.login_args(self.secrets),
            *cli.env_args(),
            *("--workdir", "/tmp", image),
            *cli.usage_command(),
        ]
        with self.gate(name, image, egress, cli) as net, cli.ready(self.secrets, cfg, wait_s=0):
            return self.run_container(with_options(cmd, net.options), name, USAGE_TIMEOUT_S)

    def run_container(
        self, cmd: list[str], name: str, timeout_s: float, stdin: str | None = None
    ) -> tuple[int | None, str, str, bool]:
        """Returns (exit code, stdout, stderr, timed out)."""
        try:
            p = subprocess.run(cmd, input=stdin, text=True, capture_output=True, timeout=timeout_s, env=self.env())
            return p.returncode, p.stdout, p.stderr, False
        except subprocess.TimeoutExpired as e:
            self.remove(name)
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
            return None, out, err, True

    def stream_container(
        self,
        cmd: list[str],
        name: str,
        timeout_s: float,
        stdin: str,
        stream: Path,
        stuck: Callable[[str], bool] | None = None,
    ) -> tuple[int | None, str, bool]:
        """run_container for the agent: its output goes to `stream` as it is written, so the dashboard can follow it.
        Returns (exit code, stderr, timed out). `stuck`: gets each line of stderr, and says whether to stop there."""
        stream.unlink(missing_ok=True)  # a new file, so a reader that is part-way through the old one starts over
        if stuck:
            return self.watch_container(cmd, name, timeout_s, stdin, stream, stuck)
        with open(stream, "wb") as out:
            try:
                p = subprocess.run(
                    cmd, input=stdin.encode(), stdout=out, stderr=subprocess.PIPE, timeout=timeout_s, env=self.env()
                )
                return p.returncode, p.stderr.decode(errors="replace"), False
            except subprocess.TimeoutExpired as e:
                self.remove(name)
                return None, (e.stderr or b"").decode(errors="replace"), True

    def watch_container(
        self, cmd: list[str], name: str, timeout_s: float, stdin: str, stream: Path, stuck: Callable[[str], bool]
    ) -> tuple[int | None, str, bool]:
        """stream_container for a CLI that only says on stderr that it can't go on, and then waits."""
        lines: list[str] = []

        def feed(pipe: IO[bytes]) -> None:
            with contextlib.suppress(OSError), pipe:
                pipe.write(stdin.encode())

        def watch(pipe: IO[bytes]) -> None:
            stopped = False
            for raw in pipe:
                lines.append(raw.decode(errors="replace"))
                if not stopped and stuck(lines[-1]):
                    stopped = True
                    log.info("%s waits for a usage limit: stopped", name)
                    self.remove(name)

        with (
            open(stream, "wb") as out,
            subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.PIPE, env=self.env()) as p,
        ):
            threads = [
                threading.Thread(target=work, args=(pipe,), name=f"agent-{work.__name__}", daemon=True)
                for work, pipe in ((feed, p.stdin), (watch, p.stderr))
            ]
            for t in threads:
                t.start()
            timed_out = False
            try:
                p.wait(timeout_s)
            except BaseException as e:
                self.remove(name)
                p.kill()
                if not isinstance(e, subprocess.TimeoutExpired):
                    raise
                timed_out = True
            for t in threads:
                t.join()
        return None if timed_out else p.returncode, "".join(lines), timed_out

    # ---- MCP servers ---------------------------------------------------------------------------------
    @staticmethod
    def mcp_args(conf: Any, run_id: str) -> list[str]:
        """podman's options for the servers. The secrets are in a folder that stream_with_mcp makes: not in the
        environment, which podman writes to its own files while the container exists."""
        if not conf.servers:
            return []
        timeout = ["-e", f"MCP_TIMEOUT={mcp_servers.STARTUP_MS}"]
        if not conf.files:
            return timeout
        return [*timeout, "-v", f"{mcp_servers.runs_folder() / run_id}:{mcp_servers.AUTH_DIR}:ro,Z"]

    def stream_with_mcp(self, conf: Any, run_id: str, *args: Any) -> tuple[int | None, str, bool]:
        """stream_container, with the folder that holds the servers' secrets for as long as it runs."""
        if conf.files:
            with mcp_servers.Folder(mcp_servers.runs_folder() / run_id, conf, self.secrets, self.mcp_ended):
                return self.stream_container(*args)
        try:
            mcp_servers.remove_old_runs()
        except (OSError, RuntimeError) as e:
            log.debug("no old MCP folders removed: %s", e)
        return self.stream_container(*args)

    # ---- the way out ---------------------------------------------------------------------------------
    @contextlib.contextmanager
    def gate(
        self,
        name: str,
        image: str,
        rules: Egress | None,
        cli: clis.Cli | None = None,
        owner: Owner | None = None,
        stream: Path | None = None,
    ) -> Iterator[Net]:
        """The way out of the container `name`, for as long as it runs. None without `rules`: an ordinary network. The
        same if the gate can't be used while it only logs, as it refuses nothing then. If it blocks, that is an
        ExecutorError. `cli` and `stream`: whose reader asks for pages, and where."""
        net = Net()
        if rules is None:
            yield net
            return
        folder = self.work / f"{name}-gate"
        owner = owner if rules.block else None
        known: dict[str, int] = {}
        with contextlib.ExitStack() as stack:
            for again in (True, False):
                try:
                    net.options = stack.enter_context(
                        E.gate(
                            name,
                            image,
                            rules.rules,
                            folder,
                            USERNS,
                            rules.check,
                            self.env(),
                            lan=rules.lan,
                            block=rules.block,
                            web=rules.web,
                            pages=rules.pages,
                            label=self.label,
                            allowed=owner.allowed() if owner else None,
                        )
                    )
                    if owner:
                        known = stack.enter_context(self.ask_owner(name, owner, folder))
                    if rules.pages and rules.block and cli and stream:
                        stack.enter_context(self.pages_to_read(cli, stream, folder))
                    break
                except (E.EgressError, OSError) as e:
                    if not rules.block:
                        log.warning("%s runs without the egress gate: %s", name, e)
                        break
                    log.warning("%s: the egress gate didn't start: %s", name, e)
                    if not again:
                        raise ExecutorError(
                            "The proxy that limits what a run may reach didn't start, so the run didn't "
                            f'either ([egress] mode = "block" in config.toml): {e}'
                        ) from e
            yield net
        if net.options:
            net.seen = E.read(folder / E.RECORD)
            if net.seen is None:
                log.warning("%s: the egress gate left no record", name)
            else:
                log.info("%s egress: %s", name, E.summary(net.seen))
                if owner and (new := self.news(net.seen, known)):  # its last second
                    owner.refused(new)
        shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def news(record: dict | None, known: dict[str, int]) -> list[E.Ask]:
        """What was refused since `known`, which is passed on already. The owner may have decided about that one."""
        return [a for a in E.asks(record) if a.times != known.get(a.address)]

    @contextlib.contextmanager
    def ask_owner(self, name: str, owner: Owner, folder: Path) -> Iterator[dict[str, int]]:
        """While a run goes on: what its gate refuses goes to the owner, and what they allow goes to the gate. Best effort:
        at worst, the owner sees less and nothing more is allowed. Gives how often each address was refused when it was
        last passed on."""
        seen: dict[str, int] = {}
        rules, stop = owner.allowed(), threading.Event()

        def look() -> None:
            nonlocal rules
            try:
                if (new := self.news(E.read(folder / E.RECORD), seen)) and owner.refused(new):
                    seen.update((a.address, a.times) for a in new)
                if (now := owner.allowed()) != rules:
                    E.write_allowed(folder, now)
                    rules = now
                    log.info("%s: you allowed for its task: %s", name, ", ".join(now) or "nothing")
            except Exception as e:  # noqa: BLE001
                log.warning("%s: refused addresses not passed on: %s", name, str(e)[-300:])

        def keep_looking() -> None:
            while not stop.wait(EGRESS_ASKS_EVERY_S):
                look()

        thread = threading.Thread(target=keep_looking, daemon=True)
        thread.start()
        try:
            yield seen
        finally:
            stop.set()
            thread.join(30)

    @contextlib.contextmanager
    def pages_to_read(self, cli: clis.Cli, stream: Path, folder: Path) -> Iterator[None]:
        """While a run goes on: tells its gate which pages the agent's reader is about to fetch. They come from the CLI's own
        output, which the programs that the agent runs can't write to."""
        urls: list[str] = []
        stop = threading.Event()

        def follow() -> None:
            f, rest = None, b""
            try:
                while not stop.wait(PAGES_EVERY_S):
                    with contextlib.suppress(FileNotFoundError):
                        if f is None or not os.path.samestat(os.fstat(f.fileno()), stream.stat()):  # a new file
                            if f:
                                f.close()
                            f, rest = open(stream, "rb"), b""  # noqa: SIM115
                    if f is None:
                        continue
                    *lines, rest = (rest + f.read()).split(b"\n")
                    if new := [url for line in lines for url in cli.pages(line)]:
                        urls.extend(new)
                        E.write_pages(folder, urls)
            except Exception as e:  # noqa: BLE001  (then the reader has the list, like everything else)
                log.warning("the pages that the agent asks for are not passed on: %s", str(e)[-300:])
            finally:
                if f:
                    f.close()

        thread = threading.Thread(target=follow, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(30)
