"""A lane's side of a job that runs on another machine. The same two calls as executor.LocalExecutor."""

from __future__ import annotations

import contextlib
import fcntl
import logging
import re
import secrets
import shutil
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import clis
import egress as E
import executor as X
import hub as H
import mcp_servers
import wire as W

log = logging.getLogger("agentdiner")

LOOK_EVERY_S = 1.0


class RunnerLost(X.ExecutorError):
    """The runner stopped answering, or has started anew. The task isn't to blame: it can run again."""


class RemoteExecutor:
    def __init__(
        self,
        hub: H.Hub,
        name: str,
        local: X.LocalExecutor,
        run: Callable[..., Any],
    ):
        """`name`: the runner's. `local`: for what stays on this machine. `run`: the runner's run()."""
        self.hub, self.name, self.local, self.run = hub, name, local, run

    def agent_command(self, job: X.AgentJob, folders: X.Folders) -> list[str]:
        """What a run of it here would be: the worker makes its own, from the same code."""
        return self.local.agent_command(job, folders)

    def run_agent(self, job: X.AgentJob, folders: X.Folders, stream: Path, owner: X.Owner | None = None) -> X.AgentRun:
        """As LocalExecutor.run_agent(). RunnerLost if the runner went away. Of what the agent writes in its checkout, only
        commits come back, so a job that is about other files (condensing the memory) runs here."""
        repo = (folders.work / ".git").is_dir()
        if not job.read_only and not repo and any(folders.work.iterdir()):
            return self.local.run_agent(job, folders, stream, owner)
        if job.launch.session:
            raise X.ExecutorError("a session can't be kept or continued on another machine")
        stream.unlink(missing_ok=True)
        stream.touch()
        with self.job(job) as folder, self.mcp(job):
            (folder / "stream").symlink_to(stream.resolve())
            W.pack_folders(folder / "input", {"work": folders.work, "cfg": folders.cfg})
            done = self.wait(job, folder, owner)
            files = done.get("files")
            for name, most in W.OUT_FILES.items():
                text = files.get(name) if isinstance(files, dict) else None
                if isinstance(text, str) and len(text) <= most:
                    (folders.out / name).write_text(text)
            if repo and not job.read_only:
                self.take_commits(folders.work, folder / "branch", done.get("heads"))
        code = done.get("code")
        return X.AgentRun(
            code if isinstance(code, int) else None,
            str(done.get("err") or ""),
            done.get("timed_out") is True,
            net(done),
        )

    def run_suite(self, job: X.SuiteJob, source: Path, ref: str, owner: X.Owner | None = None) -> X.SuiteRun:
        """As LocalExecutor.run_suite(). RunnerLost if the runner went away."""
        with self.job(job) as folder:
            mark = f"refs/runner/suite-{folder.name}"  # a bundle needs a name for what is in it
            self.run(["git", "-C", source, "update-ref", mark, ref])
            try:
                self.run(["git", "-C", source, "bundle", "create", "--quiet", folder / "input", mark])
            finally:
                self.run(["git", "-C", source, "update-ref", "-d", mark], check=False)
            done = self.wait(job, folder, owner)
        return X.SuiteRun(done.get("ok") is True, str(done.get("text") or ""), net(done))

    @contextlib.contextmanager
    def job(self, job: X.AgentJob | X.SuiteJob) -> Iterator[Path]:
        """A folder for the job. This lane has only one, so others are left from a crash. The worker gets the job when
        wait() writes job.json, and it is over when this ends."""
        shutil.rmtree(self.hub.jobs(self.name), ignore_errors=True)
        folder = self.hub.jobs(self.name) / secrets.token_hex(16)
        folder.mkdir(mode=0o700, parents=True)
        with open(folder / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield folder
            finally:
                shutil.rmtree(folder, ignore_errors=True)

    def mcp(self, job: X.AgentJob) -> contextlib.AbstractContextManager[Any]:
        """The servers' secrets, in memory and renewed. The hub's server reads them there, for this job's runner."""
        if not job.mcp.files:
            return contextlib.nullcontext()
        return mcp_servers.Folder(mcp_servers.runs_folder() / job.id, job.mcp, self.local.secrets, self.local.mcp_ended)

    def wait(self, job: X.AgentJob | X.SuiteJob, folder: Path, owner: X.Owner | None) -> dict:
        """Hand the job over, and wait for its end. Meanwhile, what its gate refuses goes to the owner, and what they allow
        goes to the worker."""
        owner = owner if job.egress and job.egress.block else None
        rules = owner.allowed() if owner else []
        known: dict[str, int] = {}
        W.write_json(folder / "allowed.json", rules)
        W.write_json(folder / "job.json", W.pack_job(job))
        log.info("%s goes to runner %s", job.id, self.name)
        began = time.time()
        while True:
            done = W.read_json(folder / "done.json")
            if owner:
                new = [a for a in asks(W.read_json(folder / "beat.json")) if a.times != known.get(a.address)]
                if new and owner.refused(new):
                    known.update((a.address, a.times) for a in new)
                if (now := owner.allowed()) != rules:
                    W.write_json(folder / "allowed.json", now)
                    rules = now
            if done is not None:
                break
            if (folder / "lost").exists():
                raise RunnerLost(f"Runner {self.name} restarted during the task.")
            if self.name not in self.hub.names():
                raise RunnerLost(f"Runner {self.name} was removed during the task.")
            started = (folder / "started.json").exists()
            if time.time() - (max(began, self.hub.seen(self.name)["at"]) if started else began) > W.LOST_S:
                raise RunnerLost(f"Runner {self.name} {'stopped answering' if started else 'did not take the task'}.")
            time.sleep(LOOK_EVERY_S)
        error = done.get("error")
        if isinstance(error, dict):
            text = f"On runner {self.name}: {error.get('text')}"
            kinds = {"login": clis.LoginError, "server": clis.ServerDown}
            raise kinds.get(str(error.get("kind")), X.ExecutorError)(text)
        return done

    def take_commits(self, clone: Path, bundle: Path, heads: object) -> None:
        """Bring the agent's branches into the clone it was sent, which no agent has touched. As in a clone that an agent
        did work in, what the branches hold isn't to be trusted: the runner checks that next."""
        git = ["git", "-C", clone]
        if not isinstance(heads, dict) or len(heads) > W.HEADS_MAX:
            raise X.ExecutorError(f"Runner {self.name} didn't say which commits the agent made.")
        if bundle.exists():
            try:
                self.run([*git, "bundle", "unbundle", bundle])
            except Exception as e:  # noqa: BLE001
                raise X.ExecutorError(f"The commits from runner {self.name} can't be read: {str(e)[-500:]}") from e
        listed = self.run([*git, "for-each-ref", "--format=%(refname)", "refs/heads"]).stdout.split()
        for ref in listed:  # first: a new name can be one that git refuses next to the old one
            if ref.removeprefix("refs/heads/") not in heads:
                self.run([*git, "update-ref", "-d", ref])
        for name, sha in heads.items():
            ref = f"refs/heads/{name}"
            ok = isinstance(sha, str) and re.fullmatch(W.SHA, sha)
            if not ok or self.run(["git", "check-ref-format", ref], check=False).returncode:
                raise X.ExecutorError(f"Runner {self.name} sent a branch that can't be used.")
            if self.run([*git, "update-ref", ref, sha], check=False).returncode:
                raise X.ExecutorError(f"Commits are missing in what runner {self.name} sent.")


def net(done: dict) -> X.Net:
    seen = done.get("seen")
    return X.Net(seen=seen if isinstance(seen, dict) and isinstance(seen.get("hosts"), list) else None)


def asks(beat: dict | None) -> list[E.Ask]:
    """What the gate on the worker refused so far. Anything that doesn't look right is left out."""
    out = []
    listed = (beat or {}).get("asks")
    for a in listed if isinstance(listed, list) else []:
        with contextlib.suppress(TypeError, ValueError, KeyError):
            urls = tuple((str(method), str(url), bool(cut)) for method, url, cut in a["urls"])
            out.append(E.Ask(str(a["address"]), bool(a["private"]), int(a["times"]), urls))
    return out
