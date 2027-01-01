"""The service agentdiner-worker: a worker (worker.py) that keeps itself at the version of its hub.

The hub gives no work to one with other code or another image. The worker then gets the code from the hub, not from
GitHub, and starts anew. The new code builds the image and says that it is ready.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clis  # noqa: E402  (next to this file)
import health  # noqa: E402
import macos  # noqa: E402
import runner as _runner  # noqa: E402
import wire as W  # noqa: E402
import worker as K  # noqa: E402

R: Any = _runner  # not type-checked yet (mypy.ini)
log = logging.getLogger("agentdiner")

EXIT_CONFIG = 78
RETRY_S = 10 * 60.0
UNIT = "agentdiner-worker.service"


class UpdateError(RuntimeError):
    """The text says what is wrong. The hub shows it."""


class Service(K.Worker):
    def __init__(self, home: Path):
        self.home, self.app, self.config = home, home / "app", home / "queue/config.toml"
        super().__init__(home, R.run, R.clean_env, R.SAFE_UPLOAD_PACK)  # with no version yet: see prepare()
        self.again = 0.0

    def facts(self) -> object:
        """Also the logins: a new one counts at once."""
        secrets = self.home / "secrets"
        changed = [cli.login_changed(secrets, key) for cli in clis.CLIS.values() for key in (False, True)]
        return super().facts(), changed

    def report(self) -> dict:
        import admin

        s, more = admin.Server(self.home), []
        log_command = f"See: {admin.worker_log(s)}"
        if self.problem:
            more.append(health.problem("update", f"it can't get the hub's version: {self.problem}", log_command))
        if self.failed:
            doctor = f"Run: {self.app}/agentdiner doctor"
            more.append(health.problem("job", f"the last job failed on this machine: {self.failed[-400:]}", doctor))
        with self.staying_online():  # it starts the Podman machine if that is off
            report = admin.health_report(s, more)
        if self.stuck and not any(p["id"] in ("podman", "podman-machine") for p in report["problems"]):
            report["problems"].append(health.problem("not-ready", self.stuck, log_command))
        return report

    def here(self) -> str:
        """The version of what is on the disk."""
        return W.version_of(W.commit_of(self.app), self.config.read_text() if self.config.exists() else "")

    def outdated(self, why: str) -> str:
        if self.problem and time.monotonic() < self.again:
            return self.problem
        try:
            with self.staying_online():
                self.update(self.call("GET", "/version"))
            self.problem = ""
        except (W.Down, W.Refused):
            raise
        except Exception as e:  # noqa: BLE001  (the hub shows it, and the next try may work)
            self.problem, self.again = str(e)[-300:] or type(e).__name__, time.monotonic() + RETRY_S
        return self.problem

    @contextlib.contextmanager
    def staying_online(self) -> Iterator[None]:
        """The hub hears of this machine while the image is built, which can take longer than it waits."""
        over = threading.Event()

        def beat() -> None:
            while not over.wait(W.BEAT_EVERY_S):
                with contextlib.suppress(W.Down, W.Refused):
                    self.call("GET", "/version")

        thread = threading.Thread(target=beat, name="beat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            over.set()
            thread.join()

    def update(self, new: dict) -> None:
        """One step towards the hub's version: its code and settings, or, if they are here already, the image."""
        if new["version"] == self.here():
            return self.prepare()
        if not W.SHA.fullmatch(new["commit"]):
            raise UpdateError("the hub's code is no git checkout")
        log.info("getting the hub's version: %s", new["commit"][:12])
        if new["commit"] != W.commit_of(self.app):
            self.switch(new["commit"])
        self.config.parent.mkdir(exist_ok=True)
        self.config.write_text(new["settings"])
        log.info("starting anew with it")
        self.stop.set()  # systemd starts the new code

    def switch(self, commit: str) -> None:
        bundle = self.home / "state/code.bundle"
        git = ["git", "-C", self.app]
        try:
            self.call("GET", "/code", save=bundle, timeout=300)
            self.run([*git, "fetch", "--quiet", "--no-tags", bundle, "HEAD"])
            self.run([*git, "checkout", "--quiet", "--force", "--detach", commit, "--"])
        except R.RunnerError as e:
            raise UpdateError(f"the hub's code can't be used: {e}") from e
        finally:
            bundle.unlink(missing_ok=True)

    def prepare(self) -> None:
        """After each start, as only the new code knows what it needs."""
        log.info("checking the agent's image. To build it can take 15 minutes")
        cmd = ["bash", str(self.app / "runner/bin/build-image.sh"), "--if-changed"]
        if subprocess.run(cmd, env=R.clean_env(CLAUDE_RUNNER_HOME=str(self.home)), check=False).returncode:
            where = f"see {macos.log_file(self.home)}" if macos.here() else f"journalctl --user -u {UNIT}"
            raise UpdateError(f"the agent's image can't be built. On that machine: {where}")
        import admin

        self.version = self.here()
        if admin.Server(self.home).renew_units():
            self.stop.set()
        log.info("this machine has the hub's version")


class MacService(Service):
    """On a Mac, podman needs its machine, and that may stop at any time."""

    def __init__(self, home: Path):
        macos.trim_log(home)
        macos.use_machine(home)
        super().__init__(home)
        self.looked = -macos.LOOK_EVERY_S
        signal.signal(signal.SIGTERM, self.end)

    def end(self, *_: object) -> None:
        """launchd has nothing like systemd's ExecStopPost. The hub then gives the job to another runner."""
        self.remove_containers()
        os._exit(0)

    def clean_up(self) -> None:
        with contextlib.suppress(W.Down):  # once() says it
            self.get_ready()
        super().clean_up()

    def get_ready(self) -> None:
        if time.monotonic() - self.looked >= macos.LOOK_EVERY_S:
            try:
                macos.start_machine()
                macos.mount_memory()
            except macos.MacError as e:
                self.stuck = f"this Mac isn't ready: {e}"
                raise W.Down(self.stuck) from e
            self.looked, self.stuck = time.monotonic(), ""

    def once(self) -> bool:
        self.get_ready()  # before it asks: a job that it can't run would be lost
        return super().once()

    def work_on(self, job: K.Job) -> None:
        with macos.awake():
            super().work_on(job)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="agentdiner worker")
    ap.add_argument("--home", default=os.environ.get("CLAUDE_RUNNER_HOME", "/srv/claude-runner"))
    home = Path(ap.parse_args(argv).home).resolve()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not (home / "secrets" / K.LOGIN_FILE).exists():
        log.error("this machine hasn't joined a hub: run `agentdiner worker join`")
        return EXIT_CONFIG
    worker = MacService(home) if macos.here() else Service(home)
    log.info("asking the hub at %s:%d for work", worker.address.host, worker.address.port)
    worker.loop()
    return 0  # for a new version. A stop from systemd ends it at once, and the hub then gives its job to another runner


if __name__ == "__main__":
    sys.exit(main())
