"""Pins what reaches podman: every command of an agent run, a test re-run, a chat reply and a scan, with its stdin and
time limit, in order. They decide what an agent can see and reach, so read the difference before you accept a new file:
    UPDATE_PODMAN_COMMANDS=1 python3 -m unittest discover -s runner/tests -k PodmanCommands
"""

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import clis
import egress as E
import fake_creds
import remote
import runner as R
import wire as W

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = Path(__file__).parent / "podman-commands.json"
SESSION = "00000000-0000-4000-8000-000000000001"
NOW = dt.datetime(2026, 12, 25, 1, 20, tzinfo=dt.UTC)
SEEN = {
    "hosts": [
        {"host": "no.example.com", "port": 443, "listed": False, "lan": False, "times": 1, "failed": 0, "refused": 1}
    ],
    "more": 0,
}
WEB = {"type": "http", "url": "https://mcp.example.com/x", "values": {"Authorization": "Bearer s3cr3t"}}
LOGINS = {
    "codex": {"tokens": {"access_token": "a", "refresh_token": "r", "account_id": "x"}},
    "opencode": {"some-provider": {"type": "oauth", "access": "a", "refresh": "r", "expires": 1}},
}


class PodmanCommands(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = home = Path(tmp.name).resolve()
        fake_creds.install(self)
        r: Any = R.Runner.__new__(R.Runner)
        r.home, r.queue, r.readonly = home, ROOT, False
        r.state, r.logs, r.work, r.secrets = (home / d for d in ("state", "logs", "work", "secrets"))
        for d in (r.state, r.logs, r.work, r.secrets):
            d.mkdir()
        r.owner, r.queue_repo, r.repos, r.new_repos = "octo-owner", "octo-owner/queue", {"o/app": {}}, {}
        r.args = argparse.Namespace(dry_run=False, now=None)
        r.cfg = {
            "container": {"cpus": 2, "memory": "4g", "pids_limit": 100},
            "claude": {"image": "agent", "model": "m"},
            "limits": {"max_turns": 5, "task_timeout_min": 1},
        }
        r._tasks = mock.Mock(kind="local")
        r._tasks.allowed_addresses.return_value = ["ok.example.com"]
        self.r = r
        self.did: list[dict] = []
        self.exits: dict[str, Any] = {}
        self.real_run, self.real_popen = subprocess.run, subprocess.Popen
        for patch in (
            mock.patch.object(subprocess, "run", self.run_any),
            mock.patch.object(subprocess, "Popen", self.popen_any),
            mock.patch.object(uuid, "uuid4", return_value=SESSION),
            mock.patch.dict(os.environ, {"GH_TOKEN": "never-in-a-container"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def note(self, cmd: list, **more: Any) -> None:
        self.assertNotIn("GH_TOKEN", more.pop("env"))
        self.did.append({"cmd": cmd[1:], **{k: v for k, v in more.items() if v is not None}})

    def run_any(self, cmd: list, **kw: Any) -> Any:
        if cmd[0] != "podman":
            with mock.patch.object(subprocess, "Popen", self.real_popen):
                return self.real_run(cmd, **kw)
        said = kw.get("input")
        limit = kw.get("timeout")
        self.note(cmd, env=kw["env"], stdin=said.decode() if isinstance(said, bytes) else said,
                  timeout=limit and round(limit, -1))  # fmt: skip
        if "-d" in cmd:
            folder = next(a for a in cmd if a.endswith(":/record:Z")).split(":")[0]
            (Path(folder) / E.RECORD).write_text(json.dumps(SEEN))
        name = cmd[cmd.index("--name") + 1] if "--name" in cmd else ""
        code, out = self.exits.get(name, (0, ""))
        if kw.get("text"):
            return subprocess.CompletedProcess(cmd, code, out, "")
        if hasattr(kw.get("stdout"), "write"):
            kw["stdout"].write(out.encode())
        return subprocess.CompletedProcess(cmd, code, out.encode(), b"")

    def popen_any(self, cmd: list, **kw: Any) -> Any:
        if cmd[0] != "podman":
            return self.real_popen(cmd, **kw)
        self.note(cmd, env=kw["env"], watched=True)
        return self.real_popen(["sh", "-c", "cat; echo told >&2"], **kw)

    def logdir(self, name: str) -> Path:
        path = self.r.logs / "2026-12-25" / name
        path.mkdir(parents=True)
        return path

    def agent(self, kind: str, name: str, **more: Any) -> tuple:
        task, logs = R.Task(kind, name, "o/app", issue={"number": 7}, **more), self.logdir(name)
        return self.r.run_agent(task, "Do it", None, kind in R.READ_ONLY_KINDS, logs)[:2], sorted(
            p.name for p in logs.iterdir()
        )

    def mirror(self) -> Path:
        src = self.home / "src"
        who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        self.real_run(["git", "init", "-q", "-b", "main", src], check=True)
        (src / "a.py").write_text("x\n")
        self.real_run(["git", "-C", src, "add", "."], check=True)
        self.real_run(["git", *who, "-C", src, "commit", "-qm", "one"], check=True)
        (src / "a.py").write_text("y\n")
        self.real_run(["git", *who, "-C", src, "commit", "-qam", "two"], check=True)
        self.real_run(["git", "-C", src, "branch", "base", "HEAD^"], check=True)
        return src / ".git"

    def suite(self, name: str, mirror: Path, **repo: str | bool) -> tuple:
        self.r.repos = {"o/app": {"test_cmd": "pytest", **repo}}
        logs = self.logdir(name)
        return self.r.suite(R.Task("code", name, "o/app", issue={"number": 7}), mirror, "main", logs, "verify"), {
            p.name: p.read_text() for p in sorted(logs.iterdir())
        }

    def compare(self, case: str, *answers: Any) -> None:
        text = json.dumps({"podman": self.did, "gave": answers}, default=str).replace(str(self.home), "HOME")
        text = text.replace(os.environ["XDG_RUNTIME_DIR"], "RUN").replace(str(ROOT), "APP")
        self.assertNotIn("s3cr3t", text)
        got = json.loads(text)
        known = json.loads(EXPECTED.read_text()) if EXPECTED.exists() else {}
        if os.environ.get("UPDATE_PODMAN_COMMANDS"):
            EXPECTED.write_text(json.dumps({**known, case: got}, indent=1, sort_keys=True) + "\n")
            return
        self.assertEqual(got, known[case])

    def test_agent_without_a_gate(self) -> None:
        self.compare("agent", self.agent("code", "t-1"), self.agent("research", "t-2"))

    def test_agent_behind_the_gate(self) -> None:
        self.r.cfg["egress"] = {"mode": "block", "allow": ["example.com/docs"], "lan": ["nas.example.lan"]}
        mcp = R.load_mcp()
        with mock.patch.object(mcp, "BUILT_IN", {}):
            mcp.Store(self.r.state, self.r.secrets).create({"name": "docs", **WEB}, NOW)
            self.compare("agent, block", self.agent("code", "t-1"), self.agent("research", "t-2"))

    def test_agent_behind_a_gate_that_logs(self) -> None:
        self.r.cfg["egress"] = {"mode": "log"}
        self.compare("agent, log", self.agent("code", "t-1"))

    def test_agent_that_may_go_on_later(self) -> None:
        kept = self.r.work / "t-2" / "session" / f"{SESSION}.jsonl"
        kept.parent.mkdir(parents=True)
        kept.write_text("{}\n")
        first = self.agent("code", "t-1", burn="b1")
        self.compare("agent, sessions", first, self.agent("code", "t-2", resume={"session": SESSION}))

    def elsewhere(self, **does: Any) -> Any:
        """This lane's work runs on another runner, which does this."""
        self.r.lane, self.r.ntfy = "big-pc", mock.Mock()
        W.write_json(self.r.hub.folder / "runners.json", {"big-pc": {}})
        self.r.hub.saw("big-pc", {"protocol": W.PROTOCOL, "boot": "one"})
        self.r._executor = mock.Mock(**does)
        return self.r._executor

    def test_another_runner_that_goes_away(self) -> None:
        gone = remote.RunnerLost("Runner big-pc stopped answering.")
        there = self.elsewhere(**{"run_agent.side_effect": gone, "run_suite.side_effect": gone})
        self.r.cfg["preview"] = {"enabled": True}
        task = R.Task("code", "t-1", "o/app", issue={"number": 7}, burn="b1")
        self.assertEqual(self.r.run_agent(task, "Do it", None, False, self.logdir("t-1")), ("usage_limit", "lost", {}))
        self.assertEqual(task.lost, str(gone))
        self.assertFalse(there.run_agent.call_args.args[0].launch.session)  # it can't go on there later
        with self.assertRaisesRegex(R.RunnerGone, "stopped answering"):
            self.suite("t-2", self.mirror())
        self.assertEqual(self.r.read_json(R.LOST_FILE, {}), {"#7": {"big-pc": 2}})
        self.assertEqual(self.did, [])

    def test_another_runner_that_needs_a_login(self) -> None:
        self.elsewhere(**{"run_agent.side_effect": clis.LoginError("no login")})
        self.assertEqual(self.agent("code", "t-1")[0], ("usage_limit", "login"))
        self.assertIn("new login", self.r.away("big-pc"))
        self.assertEqual(self.r.read_json(R.LOST_FILE, {}), {})

    def test_what_stays_here(self) -> None:
        there = self.elsewhere()
        (self.r.secrets / "claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n")
        self.agent("memory", "t-1")
        there.run_agent.assert_not_called()
        self.assertTrue(self.did)

    def test_agent_with_an_api_key(self) -> None:
        self.r.cfg["claude"] |= {"auth": "api_key", "daily_usd_cap": 2}
        self.compare("agent, API key", self.agent("code", "t-1"))

    def test_other_clis(self) -> None:
        self.r.cfg["cli"] = {name: {"enabled": True, "version": "1", "model": "x"} for name in LOGINS}
        for name, login in LOGINS.items():
            (self.r.secrets / name).mkdir()
            (self.r.secrets / name / "login.json").write_text(json.dumps(login))
        self.compare("other CLIs", *(self.agent("code", f"t-{name}", cli=name) for name in LOGINS))

    def test_a_cli_without_its_login(self) -> None:
        self.r.cfg["cli"] = {"codex": {"enabled": True, "version": "1", "model": "x"}}
        with self.assertLogs("agentdiner", "WARNING"):
            self.compare("no login", self.agent("code", "t-1", cli="codex"))

    def test_suite(self) -> None:
        mirror = self.mirror()
        both = self.suite("t-1", mirror, setup_cmd="npm ci", coverage_cmd="cq-coverage app=c.xml")
        self.r.cfg["egress"] = {"mode": "block"}
        self.exits = {"cq-t-3-verify-setup": (1, "no\n"), "cq-t-4-verify": (1, "no\n"), "cq-t-5-verify": (1, "no\n")}
        self.compare(
            "suite",
            both,
            self.suite("t-2", mirror, setup_cmd="npm ci"),
            self.suite("t-3", mirror, setup_cmd="npm ci"),
            self.suite("t-4", mirror, setup_cmd="npm ci", test_network=True),
            self.suite("t-5", mirror),
        )

    def test_chat_and_scan(self) -> None:
        self.r.cfg["egress"] = {"mode": "block"}
        clone, mirror = self.home / "clone", self.mirror()
        clone.mkdir()
        logs = self.logdir("c7")
        chat = self.r.run_chat_agent("c7", "Rules", "Hello", clone, logs, None, "o/app", "claude")[:2]
        self.exits = {"cq-t-1-scan": (0, '{"tools": {}, "results": []}')}
        task, logs = R.Task("code", "t-1", "o/app"), self.logdir("t-1")
        self.compare("chat and scan", chat, self.r.security_scan(task, mirror, clone, "base", "main", logs))

    def test_the_run_does_not_start_without_its_gate(self) -> None:
        self.r.cfg["egress"] = {"mode": "block"}
        for run in (lambda: self.agent("code", "t-1"), lambda: self.suite("t-2", self.mirror(), test_network=True)):
            self.did.clear()
            with (
                mock.patch.object(E, "gate", side_effect=E.EgressError("it broke")),
                self.assertLogs("agentdiner", "WARNING"),
                self.assertRaisesRegex(R.RunnerError, "it broke"),
            ):
                run()
            self.assertEqual(self.did, [])
