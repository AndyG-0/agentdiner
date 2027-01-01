"""The services of a hub and its workers, and the commands that set them up. With real TLS and git, without systemd."""

import contextlib
import fcntl
import io
import json
import os
import shutil
import sys
import time
import tomllib
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import test_hub
from test_hub import git

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import admin as A
import clis
import hub_service
import runner as R
import wire as W
import worker_service

ROOT = Path(__file__).resolve().parents[2]
CONFIG = """
[github]
owner = "octo-owner"
queue_repo = "octo-owner/my-queue"
[cli.claude]
version = "2.1.0"
model = "opus"
[cli.codex]
enabled = true
version = "0.9"
auth = "api_key"
[container]
image = "localhost/agent"
extras = ["playwright"]
cpus = 2
"""
BUILD = (
    '#!/bin/bash\necho "$1 $CLAUDE_RUNNER_HOME" >> "$CLAUDE_RUNNER_HOME/built"\n[ ! -e "$CLAUDE_RUNNER_HOME/broken" ]\n'
)


class Installed(test_hub.HubTest):
    """A hub whose code is a checkout, and the machine of a worker, which has an older one."""

    def setUp(self) -> None:
        super().setUp()
        # git's maintenance runs on in the background after a fetch, and would write to .git while tearDown deletes it.
        no_maintenance = {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "maintenance.auto",
            "GIT_CONFIG_VALUE_0": "false",
            "GIT_CONFIG_KEY_1": "gc.auto",
            "GIT_CONFIG_VALUE_1": "0",
        }
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.home / "user"), **no_maintenance}))
        self.app = self.lane / "app"
        (self.app / "runner/bin").mkdir(parents=True)
        (self.app / "runner/bin/build-image.sh").write_text(BUILD)
        shutil.copytree(ROOT / "runner/systemd", self.app / "runner/systemd")
        git(self.app, "init", "-q", "-b", "main")
        self.commit("one")
        (self.lane / "queue").mkdir()
        (self.lane / "queue/config.toml").write_text(CONFIG)
        self.pc = self.home / "big-pc"
        self.pc.mkdir()
        git(self.home, "clone", "-q", str(self.app), str(self.pc / "app"))
        (self.pc / "state").mkdir()

    def commit(self, text: str) -> str:
        (self.app / "version").write_text(text)
        git(self.app, "add", ".")
        git(self.app, "commit", "-qm", text)
        return git(self.app, "rev-parse", "HEAD")

    def service(self) -> worker_service.Service:
        return worker_service.Service(self.pc)

    @contextlib.contextmanager
    def lane_running(self, name: str = "big-pc") -> Iterator[None]:
        with open(self.lane / f"state/lane-{name}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def built(self) -> int:
        file = self.pc / "built"
        return len(file.read_text().splitlines()) if file.exists() else 0


class Versions(Installed):
    def test_a_worker_follows_its_hub(self) -> None:
        self.join()
        new = self.commit("two")
        old = self.service()
        old.loop()  # ends by itself, for systemd to start the new code
        self.assertEqual(git(self.pc / "app", "rev-parse", "HEAD"), new)
        self.assertEqual((self.pc / "app/version").read_text(), "two")
        self.assertEqual((self.built(), self.hub.away("big-pc")), (0, "updating"))
        self.assertFalse((self.pc / "state/code.bundle").exists())

        worker = self.start(self.service())
        self.until(lambda: not self.hub.away("big-pc"))
        self.assertEqual(self.built(), 1)
        self.assertEqual(worker.version, self.hub.version())
        self.assertEqual(self.agent("exit 4").code, 4)

        self.commit("three")
        self.assertEqual(self.hub.away("big-pc"), "updating")
        self.until(worker.stop.is_set)
        self.assertEqual((self.pc / "app/version").read_text(), "three")

    def test_changed_settings_of_the_image(self) -> None:
        self.join()
        self.service().loop()
        worker = self.start(self.service())
        self.until(lambda: not self.hub.away("big-pc"))
        config = self.lane / "queue/config.toml"
        config.write_text(CONFIG.replace("opus", "sonnet"))
        self.assertEqual(self.hub.away("big-pc"), "")  # nothing that a worker has to know
        config.write_text(CONFIG.replace("2.1.0", "2.2.0"))
        self.until(worker.stop.is_set)
        self.assertIn("2.2.0", (self.pc / "queue/config.toml").read_text())

    def test_a_worker_gets_only_what_it_needs_of_the_settings(self) -> None:
        worker = self.worker()
        text = worker.call("GET", "/version")["settings"]
        for private in ("octo-owner", "my-queue", "cpus", "opus"):
            self.assertNotIn(private, text)
        routing, here, there = clis.routing, tomllib.loads(CONFIG), tomllib.loads(text)
        self.assertEqual(routing.installs(there, clis.CLIS), routing.installs(here, clis.CLIS))
        self.assertEqual(routing.extras(there), routing.extras(here))
        self.assertEqual(routing.fill_old(there)["claude"]["image"], "localhost/agent")
        self.assertEqual(routing.fill_old(there)["claude"]["claude_code_version"], "2.1.0")
        self.assertEqual(routing.setups(there)["codex"].auth, "api_key")

    def test_an_image_that_can_not_be_built(self) -> None:
        self.join()
        self.service().loop()
        (self.pc / "broken").touch()
        self.start(self.service())
        self.until(lambda: "can't be built" in self.hub.away("big-pc"))
        time.sleep(0.3)
        self.assertEqual(self.built(), 1)  # not again every few seconds
        with (
            mock.patch.object(worker_service, "RETRY_S", 0),
            mock.patch.object(worker_service.time, "monotonic") as now,
        ):
            now.return_value = time.time() * 1e6
            (self.pc / "broken").unlink()
            self.until(lambda: not self.hub.away("big-pc"))

    def test_not_in_the_middle_of_a_task(self) -> None:
        self.join()
        self.service().loop()
        worker = self.service()
        with self.assertRaises(W.Refused):
            worker.once()
        worker.outdated("")
        self.assertFalse(worker.once())
        self.commit("two")
        with self.lane_running():
            self.assertFalse(worker.once())
        with self.assertRaisesRegex(W.Refused, "different versions"):
            worker.once()

    def test_a_worker_from_before_another_protocol(self) -> None:
        worker = self.worker()
        with mock.patch.object(W, "PROTOCOL", 99):  # the hub's: what it is asked first has the worker's own
            with self.lane_running(), self.assertRaises(W.Refused) as e:
                W.call(worker.address, worker.token, "POST", "/next", {"protocol": 1, "boot": "b"})
            self.assertEqual(e.exception.status, W.ANOTHER_VERSION)
            self.assertEqual(self.hub.away("big-pc"), "on another version")
            self.assertEqual(worker.call("GET", "/version")["commit"], git(self.app, "rev-parse", "HEAD"))
            worker.call("GET", "/code", save=self.home / "code")
        self.assertIn("HEAD", git(self.app, "bundle", "list-heads", str(self.home / "code")))

    def test_strangers_get_no_code(self) -> None:
        worker = self.worker()
        for path in ("/version", "/code"):
            with self.assertRaises(W.Refused) as e:
                W.call(worker.address, "", "GET", path)
            self.assertEqual(e.exception.status, 401)

    def test_what_a_crash_left(self) -> None:
        worker = self.worker()
        (worker.work / "t1/repo").mkdir(parents=True)
        worker.clean_up()
        self.assertEqual(list(worker.work.iterdir()), [])


class LaneStarts(Installed):
    def setUp(self) -> None:
        super().setUp()
        self.join()
        self.started: list[str] = []
        self.lanes = hub_service.Lanes(self.hub, self.started.append)

    def ready(self, **more: Any) -> None:
        self.hub.saw("big-pc", {"protocol": W.PROTOCOL, "boot": "b", "version": self.hub.version(), **more})

    def starts(self, now: float) -> int:
        self.started.clear()
        self.lanes.look(now)
        self.assertLessEqual(set(self.started), {"agentdiner-lane@big-pc.service"})
        return len(self.started)

    def test_when(self) -> None:
        self.assertEqual(self.starts(0), 0)  # never heard of
        self.ready()
        self.assertEqual([self.starts(t) for t in (5, 10, 904, 906)], [1, 0, 0, 1])
        with self.lane_running("local"):  # the timer, or Run now
            self.assertEqual([self.starts(t) for t in (910, 915)], [1, 0])
        with self.lane_running():
            self.assertEqual([self.starts(t) for t in (920, 5000)], [0, 0])
        self.assertEqual([self.starts(t) for t in (5005, 5901)], [0, 1])

    def test_after_it_was_away(self) -> None:
        self.ready()
        self.assertEqual(self.starts(0), 1)
        with mock.patch.object(W, "ONLINE_S", -1):
            self.assertEqual(self.starts(5), 0)
        self.assertEqual(self.starts(10), 1)
        pause = self.hub.state / "pause-runner-big-pc"
        pause.touch()
        self.assertEqual(self.starts(5000), 0)
        pause.unlink()
        self.assertEqual(self.starts(5005), 1)
        self.ready(version="old")
        self.assertEqual(self.starts(5010), 0)

    def test_a_test_of_a_cli_starts_it_also_in_a_pause(self) -> None:
        self.ready()
        (self.hub.state / "pause-runner-big-pc").touch()
        self.assertEqual(self.starts(0), 0)
        tests = self.hub.state / R.CLI_TESTS_FILE
        W.write_json(tests, {"claude": {"big-pc": {"asked_at": R.utcnow().isoformat()}}})
        self.assertEqual([self.starts(t) for t in (5, 10, 70)], [1, 0, 1])
        W.write_json(tests, {"claude": {"big-pc": {"asked_at": R.utcnow().isoformat(), "state": "works"}}})
        self.assertEqual(self.starts(5000), 0)

    def test_a_start_that_fails(self) -> None:
        self.ready()
        lanes = hub_service.Lanes(self.hub, mock.Mock(side_effect=RuntimeError("no systemd")))
        with self.assertLogs("agentdiner", "ERROR"):
            lanes.look(0)

    def test_the_hubs_address(self) -> None:
        local = self.lane / "local.toml"
        self.assertEqual(hub_service.main(["--home", str(self.lane)]), hub_service.EXIT_CONFIG)
        local.write_text('[hub]\nhost = "192.0.2.10"\n')
        self.assertEqual(hub_service.address(self.lane), ("192.0.2.10", hub_service.PORT))
        for bad in ('host = "pc.example.com"', 'host = "192.0.2.10"\nport = "x"', "port = 80", "name = 1"):
            self.assertTrue(R.merge_local_config({}, f"[hub]\n{bad}\n"), bad)
        cfg = {"hub": {"host": "192.0.2.9"}}  # not from the repo
        R.merge_local_config(cfg, None)
        self.assertEqual(cfg, {})

    def test_the_hub_starts_anew_after_an_update(self) -> None:
        (self.lane / "local.toml").write_text(f'[hub]\nhost = "127.0.0.1"\nport = {self.port}\n')
        self.stop_server()
        self.stop_server = lambda: None
        seen = []

        def sleep(_: float) -> None:
            seen.append(W.call(self.service().address, self.service().token, "GET", "/version")["commit"])
            self.commit("two")

        with mock.patch.object(hub_service.time, "sleep", sleep):
            self.assertEqual(hub_service.main(["--home", str(self.lane)]), 0)
        self.assertEqual(len(seen), 1)
        self.assertTrue(self.hub.listening.exists())


class Commands(Installed):
    def setUp(self) -> None:
        super().setUp()
        self.calls: list[str] = []
        self.active, self.hub_starts = "active", True

        def systemctl(_: A.Server, *args: str) -> str:
            self.calls.append(" ".join(args))
            if args == ("restart", "agent-hub.service") and self.hub_starts:
                self.hub.listening.touch()
            return self.active if args[0] == "is-active" else ""

        self.enterContext(mock.patch.object(A.Server, "systemctl", systemctl))
        self.enterContext(mock.patch.object(A, "system_checks", return_value=[]))
        self.enterContext(mock.patch.object(A, "HUB_START_S", 0))
        self.api = self.enterContext(mock.patch.object(A.Server, "api", return_value=({}, "")))

    def do(self, home: Path, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_RUNNER_HOME": str(home)}):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = A.main(list(args))
        return code, out.getvalue()

    def add(self, *more: str) -> str:
        code, text = self.do(self.lane, "runner", "add", "big-pc", *more)
        self.assertEqual(code, 0, text)
        return next(line.split()[-1] for line in text.splitlines() if "worker join" in line)

    def test_from_adding_to_removing(self) -> None:
        local = self.lane / "local.toml"
        local.write_text('[preview]\nhost = "127.0.0.1"\n\n[self]\nchannel = "stable"')
        code = self.add("--port", str(self.port))
        self.assertEqual(tomllib.loads(local.read_text())["hub"], {"host": "127.0.0.1", "port": self.port})
        self.assertEqual(tomllib.loads(local.read_text())["self"], {"channel": "stable"})
        self.assertIn("restart agent-hub.service", self.calls)
        units = self.home / "user/.config/systemd/user"
        self.assertIn(f"{self.lane}/app/runner/bin/hub_service.py", (units / "agent-hub.service").read_text())
        self.assertIn("name=runner:big-pc", self.api.call_args.args)
        self.assertIn("only this server", self.do(self.lane, "runner", "list")[1])

        done, text = self.do(self.pc, "worker", "join", code)
        self.assertEqual(done, 0, text)
        self.assertIn("claude setup-token", text)
        self.assertIn("restart agentdiner-worker.service", self.calls)
        self.assertIn(f"{self.pc}/app/runner", (units / "agentdiner-worker.service").read_text())
        self.assertEqual((self.pc / "secrets").stat().st_mode & 0o777, 0o700)
        self.assertRegex(self.do(self.lane, "runner", "list")[1], r"big-pc +on another version")
        done, text = self.do(self.pc, "worker", "join", code)
        self.assertEqual((done, "used already" in text), (1, True), text)

        self.service().loop()
        self.start(self.service())
        self.until(lambda: not self.hub.away("big-pc"))
        self.assertRegex(self.do(self.lane, "runner", "list")[1], r"big-pc +ready\n")
        self.assertIn("ok    the hub answers", self.do(self.pc, "doctor")[1])
        self.assertIn("the hub decides", self.do(self.pc, "update")[1])

        self.assertEqual(self.do(self.lane, "runner", "remove", "big-pc")[0], 0)
        self.assertEqual(self.do(self.lane, "runner", "remove", "big-pc")[0], 1)
        self.assertIn("doesn't know this runner", self.do(self.pc, "doctor")[1])

    def test_a_second_runner_keeps_the_address(self) -> None:
        (self.lane / "local.toml").write_text(f'[hub]\nhost = "127.0.0.1"\nport = {self.port}\n')
        self.add()
        code, text = self.do(self.lane, "runner", "add", "nas", "--host", "192.0.2.1")
        self.assertEqual((code, "has an address already" in text), (1, True), text)

    def test_a_hub_that_does_not_start(self) -> None:
        self.hub_starts = False
        self.hub.listening.touch()  # from before
        code, text = self.do(self.lane, "runner", "add", "big-pc", "--host", "127.0.0.1", "--port", str(self.port))
        self.assertEqual((code, "the hub doesn't start" in text), (1, True), text)
        self.assertNotIn("cqj_", text)

    def test_what_is_refused(self) -> None:
        for name in ("local", "order", "Big PC", "-x"):
            code, text = self.do(self.lane, "runner", "add", "--", name)
            self.assertEqual((code, "a runner's name" in text), (1, True), text)
        self.assertFalse((self.lane / "local.toml").exists())
        self.assertIn("not a join code", self.do(self.pc, "worker", "join", "cqj_x")[1])
        (self.pc / "secrets").mkdir()
        (self.pc / "secrets/gh-bot.env").write_text("GH_TOKEN=x\n")
        self.assertIn("is a server already", self.do(self.pc, "worker", "join", "cqj_x")[1])

    def test_what_a_worker_says_is_only_text(self) -> None:
        worker = self.worker()
        worker.problem = "\x1b[2Jgone\n"
        with self.assertRaises(W.Refused):
            worker.once()
        text = self.do(self.lane, "runner", "list")[1]
        self.assertIn("gone", text)
        self.assertNotIn("\x1b", text)

    def test_a_worker_is_no_server(self) -> None:
        self.join()
        self.assertIn("is a worker itself", self.do(self.pc, "runner", "add", "nas")[1])
        self.active = "inactive"
        self.assertIn("FAIL  the worker isn't running", self.do(self.pc, "doctor")[1])
        public = self.do(self.pc, "doctor", "--public")[1]
        self.assertNotIn("127.0.0.1", public)

    def test_the_tasks_are_kept_here(self) -> None:
        (self.lane / "state" / A.tasks.ACTIVE_FILE).write_text(json.dumps({"store": "local"}))
        (self.lane / "local.toml").write_text(f'[hub]\nhost = "127.0.0.1"\nport = {self.port}\n')
        self.add()
        self.api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
