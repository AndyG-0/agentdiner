"""The service agent-hub: the server that the other runners connect to (hub.py), and the start of their lanes here.

A lane is the runner's own process for one of them (runner.py --lane NAME). It ends when it finds nothing to do, so this
starts it again: when its runner comes online, when a run begins for the server itself, and every 15 minutes.
"""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hub as H  # noqa: E402  (next to this file)
import runner as _runner  # noqa: E402
import wire as W  # noqa: E402

R: Any = _runner  # not type-checked yet (mypy.ini)
log = logging.getLogger("agentdiner")

PORT = 18090
EXIT_CONFIG = 78
LOOK_EVERY_S = 5.0
START_EVERY_S = 15 * 60.0
TEST_EVERY_S = 60.0  # the same while a test of a CLI waits


def address(home: Path) -> tuple[str, int] | None:
    """Where the hub listens: [hub] in local.toml. None without it."""
    local, cfg = home / "local.toml", dict[str, Any]()
    for problem in R.merge_local_config(cfg, local.read_text() if local.exists() else None):
        log.warning("%s", problem)
    found = cfg.get("hub", {})
    return (found["host"], found.get("port", PORT)) if found.get("host") else None


def start_unit(unit: str) -> None:
    cmd = ["systemctl", "--user", "start", "--no-block", unit]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[-300:] or f"systemctl ended with {p.returncode}")


class Lanes:
    def __init__(self, hub: H.Hub, start: Callable[[str], None] = start_unit):
        self.hub, self.start = hub, start
        self.local = False
        self.due: dict[str, float] = {}  # when a runner's lane starts next. Not in it: at once
        self.tried: dict[str, float] = {}  # the same for a lane that has to test a CLI
        self.was: dict[str, str] = {}

    def tests(self, name: str) -> bool:
        """Whether the owner waits for a test of a CLI on this runner (Runner.test_clis)."""
        kept, now = W.read_json(self.hub.state / R.CLI_TESTS_FILE) or {}, R.utcnow()
        found = [R.cli_test(r.get(name), now) for r in kept.values() if isinstance(r, dict)]
        return any(test and test["state"] == "waiting" for test in found)

    def look(self, now: float) -> None:
        local = self.hub.lane_runs("local")
        began, self.local = local and not self.local, local
        for name in self.hub.names():
            paused = (self.hub.state / f"{R.RUNNER_PAUSE}{name}").exists()
            away = self.hub.away(name) or ("paused" if paused and not self.tests(name) else "")
            if away != self.was.get(name):
                log.info("runner %s is %s", name, away or "ready")
                self.was[name] = away
            if away:
                self.due.pop(name, None)
            elif self.hub.lane_runs(name):
                self.due[name] = now + START_EVERY_S
            elif began or now >= self.due.get(name, now) or self.tests(name) and now >= self.tried.get(name, now):
                self.due[name], self.tried[name] = now + START_EVERY_S, now + TEST_EVERY_S
                try:
                    self.start(f"agentdiner-lane@{name}.service")
                except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                    log.error("the lane of %s is not started: %s", name, e)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="agentdiner hub")
    ap.add_argument("--home", default=os.environ.get("CLAUDE_RUNNER_HOME", "/srv/claude-runner"))
    home = Path(ap.parse_args(argv).home).resolve()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    local = home / "local.toml"

    def build() -> tuple[str, str]:
        return W.commit_of(home / "app"), local.read_text() if local.exists() else ""

    started_with = build()
    where = address(home)
    if not where:
        log.error("no address to listen on: run `agentdiner runner add`, which writes [hub] in %s", local)
        return EXIT_CONFIG
    hub = H.Hub(home / "state")
    server = H.Server(hub, *where)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    hub.listening.touch()
    log.info("runners connect to %s:%d", *where)
    lanes = Lanes(hub)
    while build() == started_with:
        try:
            lanes.look(time.monotonic())
        except (OSError, ValueError, H.HubError) as e:
            log.error("can't look after the lanes: %s", e)
        time.sleep(LOOK_EVERY_S)
    log.info("the code or settings changed: restarting")
    # systemd starts it again. Workers ask again, also during a job.
    server.shutdown()
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
