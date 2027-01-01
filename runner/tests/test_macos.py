"""A worker on a Mac, with scripts in place of podman, launchctl and the tools that make the RAM disk."""

import json
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import admin as A
import macos as M
import mcp_servers
import wire as W
import worker as K
import worker_service as WS


class MacTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.enterContext(mock.patch.dict(os.environ, {"CLAUDE_RUNNER_HOME": str(self.home), "HOME": str(self.home)}))
        self.enterContext(mock.patch.object(M, "here", return_value=True))
        self.calls: list[str] = []
        self.texts: list[str] = []
        self.state = "stopped"
        self.fails = ""  # a command that starts with this one
        self.seen = [str(self.home)]
        self.enterContext(mock.patch.object(M, "_run", self.run_command))

    def run_command(
        self, *cmd: object, text: str | None = None, timeout: float = 0
    ) -> subprocess.CompletedProcess[str]:
        line = " ".join(map(str, cmd))
        self.calls.append(line)
        self.texts += [text] if text else []
        out = ""
        if self.fails and line.startswith(self.fails):
            return subprocess.CompletedProcess([], 1, "", "it broke")
        if line.startswith("podman machine inspect"):
            if not self.state:
                return subprocess.CompletedProcess([], 125, "[]\n", "VM does not exist")
            out = json.dumps([{"State": self.state}])
        elif line.startswith("podman machine start"):
            self.state = "running"
        elif "findmnt" in line:
            out = "".join(f"{folder}\n" for folder in self.seen)
        elif line.startswith("hdiutil attach"):
            out = "/dev/disk9          \t         \t\n"
        elif line.startswith("launchctl print"):
            out = "gui/501/agentdiner-worker = {\n\tstate = running\n}"
        return subprocess.CompletedProcess([], 0, out, "")


class Machine(MacTest):
    def test_it_starts_once_and_gets_the_firewall_each_time(self) -> None:
        M.start_machine()
        M.start_machine()
        self.assertEqual(self.calls.count("podman machine start agentdiner"), 1)
        self.assertEqual(self.texts, [M.FIREWALL] * 2)

    def test_none_and_a_broken_one(self) -> None:
        self.fails = "podman machine start"
        with self.assertRaisesRegex(M.MacError, "it broke"):
            M.start_machine()
        self.state = ""
        with self.assertRaisesRegex(M.MacError, "no Podman machine"):
            M.start_machine()

    def test_podman_gets_its_own_machine_and_no_logins(self) -> None:
        M.use_machine(self.home)
        self.assertEqual(os.environ["CONTAINER_CONNECTION"], "agentdiner")
        self.assertEqual(json.loads(Path(os.environ["REGISTRY_AUTH_FILE"]).read_text()), {})


class Memory(MacTest):
    def test_secrets_need_the_ram_disk(self) -> None:
        with mock.patch.object(M.Path, "is_mount", return_value=False):
            M.mount_memory()
        folder = self.home / "secrets/memory"
        self.assertEqual(self.calls[-1], f"mount -t hfs -o nobrowse,nosuid,nodev,noexec /dev/disk9 {folder}")
        self.assertEqual(mcp_servers.runs_folder().parent, folder)
        with mock.patch.object(M.Path, "is_mount", return_value=True):
            M.mount_memory()
        self.assertEqual(sum(c.startswith("hdiutil attach") for c in self.calls), 1)

    def test_without_it_there_is_no_folder_for_them(self) -> None:
        self.fails = "mount"
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/old"}):
            with self.assertRaises(M.MacError):
                M.mount_memory()
            self.assertNotIn("XDG_RUNTIME_DIR", os.environ)
        self.assertEqual(self.calls[-1], "hdiutil detach /dev/disk9")


class Service(MacTest):
    def test_launchds_file(self) -> None:
        M.install_service(self.home)
        got = plistlib.loads((self.home / "Library/LaunchAgents/agentdiner-worker.plist").read_bytes())
        self.assertEqual(got["ProgramArguments"][-1], f"{self.home}/app/runner/bin/worker_service.py")
        self.assertTrue(got["AbandonProcessGroup"] and got["KeepAlive"])
        self.assertTrue(got["EnvironmentVariables"]["PATH"].endswith("/usr/bin:/bin:/usr/sbin:/sbin"))

    def test_nobody_is_signed_in(self) -> None:
        self.fails = "launchctl bootstrap"
        with mock.patch.object(M.time, "sleep"), self.assertRaisesRegex(M.MacError, "signed in"):
            M.restart_service()

    def test_a_long_log_starts_over(self) -> None:
        M.trim_log(self.home)
        log = M.log_file(self.home)
        log.parent.mkdir()
        log.write_text("short")
        M.trim_log(self.home)
        self.assertEqual(log.read_text(), "short")
        with mock.patch.object(M, "LOG_MAX", 2):
            M.trim_log(self.home)
        self.assertEqual(log.read_text(), "")

    def worker(self) -> WS.MacService:
        (self.home / "secrets").mkdir()
        W.write_json(self.home / "secrets" / K.LOGIN_FILE, {"host": "h", "port": 1, "fingerprint": "f", "token": "t"})
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        return WS.MacService(self.home)

    def test_it_says_why_the_mac_is_not_ready(self) -> None:
        worker, self.fails = self.worker(), "podman machine start"
        found: dict = {"problems": [], "logins": {}}
        with (
            mock.patch.object(worker, "call", return_value=None) as call,
            mock.patch("admin.health_report", side_effect=lambda s, more: {**found, "problems": list(more)}),
        ):
            with self.assertRaises(W.Down):
                worker.once()
            worker.tell()
            method, path, sent = call.call_args.args
            self.assertEqual((method, path, sent["problems"][0]["id"]), ("POST", "/health", "not-ready"))
            self.assertIn("isn't ready", sent["stuck"])
            worker.tell()  # nothing new, so it only says that it is there
            self.assertEqual(call.call_args.args, ("GET", "/version"))

    def test_it_asks_for_no_work_before_the_mac_is_ready(self) -> None:
        worker = self.worker()
        with mock.patch.object(worker, "call", return_value=None) as call:
            self.fails = "podman machine start"
            with self.assertRaisesRegex(W.Down, "isn't ready"):
                worker.once()
            call.assert_not_called()
            self.fails = ""
            self.assertFalse(worker.once())
            self.assertFalse(worker.once())
            self.assertEqual(call.call_count, 2)
        self.assertEqual(self.calls.count("podman machine inspect agentdiner"), 2)


class Checks(MacTest):
    def checks(self) -> dict[str, str]:
        done = subprocess.CompletedProcess([], 0, "", "")
        with (
            mock.patch.object(A, "sh", return_value=done),
            mock.patch.object(A, "_podman_checks", return_value=[]),
            mock.patch.object(A.os, "getuid", return_value=501),
        ):
            return {c.text: c.level for c in A.system_checks(1, worker=True)}

    def test_a_machine_that_sees_only_its_folder(self) -> None:
        self.assertEqual(set(self.checks().values()), {"ok"})

    def test_a_machine_that_sees_more(self) -> None:
        for self.seen in (["/Users", "/private"], [str(self.home), "/Users"], []):
            with self.subTest(self.seen):
                self.assertIn("fail", self.checks().values())

    def test_no_machine(self) -> None:
        self.state = ""
        self.assertIn("there is no Podman machine with the name agentdiner", self.checks())

    def test_the_disk_is_the_vms(self) -> None:
        info = {
            "version": {"Version": "6.2.1"},
            "host": {"security": {"rootless": True}},
            "store": {"graphRoot": "/var/home/core", "graphRootAllocated": 30e9, "graphRootUsed": 20e9},
        }
        with mock.patch.object(A, "sh", return_value=subprocess.CompletedProcess([], 0, json.dumps(info), "")):
            self.assertEqual([c.level for c in A._podman_checks(10)], ["ok", "ok"])
            self.assertEqual([c.level for c in A._podman_checks(11)], ["ok", "fail"])


if __name__ == "__main__":
    unittest.main()
