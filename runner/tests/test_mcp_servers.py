"""Tests for the MCP servers: runner/bin/mcp_servers.py, what a run's container gets, and the API behind the page."""

import argparse
import datetime as dt
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import fake_creds
import test_chat
from test_api import V1
from test_dashboard import D, Home, says

M, R = D.M, D.R
ROOT = Path(__file__).resolve().parents[2]
NOW = dt.datetime(2026, 12, 25, 1, 20, tzinfo=dt.UTC)
SECRET = 'Bearer s3cr3t "quoted" $HOME'
WEB = {"type": "http", "url": "https://mcp.example/x", "values": {"Authorization": SECRET}}
BUILT_IN = M.BUILT_IN
LOCAL = {"type": "local", "command": "npx -y 'some server@1.2.3' --flag", "values": {"API_KEY": "another-secret"}}


def init(*servers: tuple[str, str]) -> str:
    """The first line of a transcript."""
    listed = [{"name": name, "status": status} for name, status in servers]
    return json.dumps({"type": "system", "subtype": "init", "mcp_servers": listed}) + "\n"


def built_in(test: unittest.TestCase, servers: dict) -> None:
    """These are the built-in servers for the rest of the test. The runner has its own copy of the module."""
    for module in (M, R.load_mcp()):
        patch: Any = mock.patch.object(module, "BUILT_IN", servers)
        patch.start()
        test.addCleanup(patch.stop)


def calls(*answers: tuple[str, str, bool]) -> str:
    """The lines of a transcript with these tool calls: the tool, the answer's text, and whether it is an error."""
    lines = []
    for i, (tool, text, failed) in enumerate(answers):
        use = {"type": "tool_use", "id": f"toolu_{i}", "name": tool, "input": {}}
        result = {"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": text}
        lines += [
            {"type": "assistant", "message": {"content": [use]}},
            {"type": "user", "message": {"content": [{**result, "is_error": True} if failed else result]}},
        ]
    return "".join(json.dumps(line) + "\n" for line in lines)


class Folders(unittest.TestCase):
    BUILT_IN = False  # whether the tests see the built-in servers

    def setUp(self) -> None:
        if not self.BUILT_IN:
            built_in(self, {})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state, self.secrets = self.home / "state", self.home / "secrets"
        for d in (self.state, self.secrets):
            d.mkdir()
        fake_creds.install(self)
        self.store = M.Store(self.state, self.secrets)

    def add(self, name: str, data: dict, **more: Any) -> dict:
        return self.store.create({"name": name, **data, **more}, NOW)

    def run_config(self, repo: str | None = "o/app", chat: bool = False) -> Any:
        return M.run_config(self.state, self.secrets, repo, chat)


class Settings(Folders):
    def test_added_changed_and_removed(self) -> None:
        made = self.add("docs", WEB)
        self.assertEqual(
            (made["values"], made["repos"], made["tasks"], made["chat"], made["enabled"], made["last"]),
            (["Authorization"], [], True, True, True, None),
        )
        got = self.store.change("docs", {"tools": ["look", "look"], "values": {"X-Team": "blue"}}, NOW)
        self.assertEqual((got["tools"], got["values"], got["url"]), (["look"], ["Authorization", "X-Team"], WEB["url"]))
        got = self.store.change("docs", {"values": {"Authorization": None}}, NOW)
        self.assertEqual(got["values"], ["X-Team"])
        self.assertEqual(self.store.secrets.read(), {"docs": {"X-Team": "blue"}})
        self.store.remove("docs")
        self.assertEqual((self.store.listing(), self.store.secrets.read()), ([], {}))
        for again in (lambda: self.store.remove("docs"), lambda: self.store.change("docs", {}, NOW)):
            with self.assertRaises(M.Refused) as e:
                again()
            self.assertEqual(e.exception.code, 404)

    def test_secrets_are_kept_apart(self) -> None:
        self.add("docs", WEB)
        self.add("my-local", LOCAL)
        self.assertEqual(stat.S_IMODE(self.store.secrets.path.stat().st_mode), 0o600)
        files = [p.read_text() for p in self.home.rglob("*") if p.is_file() and p.parent.name in ("state", "secrets")]
        for text in (*files, json.dumps(self.store.listing())):
            self.assertNotIn("s3cr3t", text)
            self.assertNotIn("another-secret", text)

    def test_nothing_is_saved_without_encryption(self) -> None:
        with mock.patch.object(M.V, "TOOL", "no-such-tool"), self.assertRaises(M.V.Problem):
            self.add("docs", WEB)
        self.assertEqual((self.store.listing(), os.listdir(self.secrets)), ([], []))
        with mock.patch.object(M.V, "TOOL", "no-such-tool"):
            self.add("open", {**WEB, "values": {}})  # it has no secret

    def test_values_from_before_are_encrypted(self) -> None:
        self.add("docs", WEB)
        self.store.secrets.path.unlink()
        (self.secrets / "mcp.json").write_text(json.dumps({"docs": {"Authorization": SECRET}}))
        self.assertEqual(M.Store(self.state, self.secrets).listing()[0]["values"], ["Authorization"])
        self.assertEqual([p.name for p in self.secrets.iterdir() if not p.name.startswith(".")], ["mcp.cred"])

    def test_what_is_refused(self) -> None:
        self.add("docs", WEB)
        for name, data in (
            ("", WEB),
            (None, WEB),
            ("Docs", WEB),
            ("a--b", WEB),
            ("a__b", WEB),
            ("-a", WEB),
            ("a" * 41, WEB),
            ("workspace", WEB),
            ("docs", WEB),
            ("x", {}),
            ("x", {**WEB, "type": "sse"}),
            ("x", {**WEB, "url": None}),
            ("x", {**WEB, "url": "ftp://mcp.example"}),
            ("x", {**WEB, "url": "https://"}),
            ("x", {**WEB, "url": "https://mcp.example:port"}),
            ("x", {**WEB, "url": "https://me:pw@mcp.example"}),
            ("x", {**WEB, "url": "https://token@mcp.example"}),
            ("x", {**WEB, "url": "https://mcp.example/${CLAUDE_CODE_OAUTH_TOKEN}"}),
            ("x", {**WEB, "values": {"Bad Name": "v"}}),
            ("x", {**WEB, "values": {"X-A": "one\ntwo"}}),
            ("x", {**WEB, "values": {"X-A": "  "}}),
            ("x", {**WEB, "values": {"X-A": 5}}),
            ("x", {**WEB, "values": ["X-A"]}),
            ("x", {**WEB, "values": {f"X-{i}": "v" for i in range(M.VALUES_MAX + 1)}}),
            ("x", {**LOCAL, "command": ""}),
            ("x", {**LOCAL, "command": "''"}),
            ("x", {**LOCAL, "command": "npx 'open"}),
            ("x", {**LOCAL, "command": "npx a\nb"}),
            ("x", {**LOCAL, "command": "run ${CLAUDE_CODE_OAUTH_TOKEN}"}),
            ("x", {**LOCAL, "values": {"NOT-A-VARIABLE": "v"}}),
            ("x", {**WEB, "repos": ["app"]}),
            ("x", {**WEB, "repos": "o/app"}),
            ("x", {**WEB, "tools": ["look(*)"]}),
            ("x", {**WEB, "chat": "yes"}),
            ("x", {**WEB, "changed": "2020"}),
        ):
            with self.assertRaises(M.Refused, msg=(name, data)):
                self.store.create({"name": name, **data}, NOW)
        self.assertEqual([s["name"] for s in self.store.listing()], ["docs"])
        with mock.patch.object(M, "SERVERS_MAX", 1), self.assertRaises(M.Refused):
            self.add("x", WEB)

    def test_a_status_counts_only_for_the_settings_it_is_about(self) -> None:
        self.add("docs", WEB)
        later = NOW + dt.timedelta(minutes=5)
        said = {"docs": {"status": "connected", "at": later.isoformat()}}
        (self.state / M.STATUS_FILE).write_text(json.dumps(said))
        self.assertEqual(self.store.listing()[0]["last"], said["docs"])
        self.store.change("docs", {"chat": False}, later + dt.timedelta(minutes=1))
        self.assertIsNone(self.store.listing()[0]["last"])
        (self.state / M.STATUS_FILE).write_text("broken")
        self.assertEqual(len(self.store.listing()), 1)

    def test_an_unreadable_file_is_kept(self) -> None:
        self.store.secrets.path.write_text("broken")
        with self.assertLogs("agentdiner", "WARNING"):
            with self.assertRaises(RuntimeError):
                self.add("docs", WEB)
            self.assertEqual(self.store.secrets.path.read_text(), "broken")
            self.assertFalse(self.store.settings.exists())
            servers, problem = self.store.overview()
            self.assertEqual((servers, "mcp.cred can't be decrypted" in str(problem)), ([], True))
            self.store.clear_unreadable()
        self.assertEqual(self.store.overview(), ([], None))
        with self.assertRaises(M.Refused):  # never by accident
            self.store.clear_unreadable()


class RunConfig(Folders):
    def test_nothing_set_up(self) -> None:
        self.assertEqual(self.run_config(), M.RunConfig())

    def test_who_gets_which(self) -> None:
        self.add("everywhere", WEB)
        self.add("app-only", WEB, repos=["o/app"], chat=False)
        self.add("talk", WEB, tasks=False, chat=True)
        self.add("off", WEB, chat=True, enabled=False)
        for repo, chat, names in (
            ("o/app", False, ["app-only", "everywhere"]),
            ("o/other", False, ["everywhere"]),
            (None, False, ["everywhere"]),
            ("o/app", True, ["everywhere", "talk"]),
        ):
            self.assertEqual(list(self.run_config(repo, chat).servers), names, (repo, chat))
            self.assertEqual(M.names(self.state, repo, chat), names, (repo, chat))

    def test_the_secrets_are_not_in_the_config(self) -> None:
        self.add("docs", WEB, tools=["look", "find"])
        self.add("my-local", LOCAL)
        got = self.run_config()
        self.assertEqual(json.loads(got.files["docs.json"]), {"Authorization": SECRET})
        self.assertNotIn("s3cr3t", repr(got))
        self.assertEqual(
            got.servers,
            {
                "docs": {"type": "http", "url": WEB["url"], "headersHelper": "cat /mcp-auth/docs.json"},
                "my-local": {"type": "stdio", "command": "sh", "args": ["/mcp-auth/my-local.sh"]},
            },
        )
        self.assertEqual(got.allow, ["mcp__docs__look", "mcp__docs__find", "mcp__my-local"])

    def test_without_secrets_there_are_no_files(self) -> None:
        self.add("docs", {**WEB, "values": {}})
        self.add("my-local", {**LOCAL, "values": {}})
        got = self.run_config()
        self.assertEqual(got.files, {})
        self.assertEqual(got.servers["docs"], {"type": "http", "url": WEB["url"]})
        self.assertEqual(
            got.servers["my-local"], {"type": "stdio", "command": "npx", "args": ["-y", "some server@1.2.3", "--flag"]}
        )

    def test_the_start_script_sets_the_variables(self) -> None:
        self.add("my-local", {**LOCAL, "command": "printenv API_KEY", "values": {"API_KEY": "it's $HOME `x`"}})
        script = self.home / "start.sh"
        script.write_text(self.run_config().files["my-local.sh"])
        self.assertEqual(subprocess.run(["sh", script], capture_output=True).stdout, b"it's $HOME `x`\n")

    def test_started(self) -> None:
        stream = self.home / "stream.jsonl"
        self.assertEqual(M.started(stream, ["docs"]), {})
        stream.write_text('{"type": "other", "text": "\\"init\\""}\n"init"\n{broken "init"\n')
        self.assertEqual(M.started(stream, ["docs"]), {})
        with open(stream, "a") as f:
            f.write(init(("docs", "failed"), ("else", "connected")))
        self.assertEqual(M.started(stream, ["docs", "gone"]), {"docs": "failed", "gone": "not loaded"})


class Containers(Folders):
    """What run_agent starts."""

    def setUp(self) -> None:
        super().setUp()
        r: Any = R.Runner.__new__(R.Runner)
        r.home, r.queue, r.readonly, r.state, r.secrets = self.home, ROOT, False, self.state, self.secrets
        r.work, r.owner, r.queue_repo, r.repos, r.new_repos = (
            self.home / "work",
            "owner",
            "owner/queue",
            {"o/app": {}},
            {},
        )
        r.args = argparse.Namespace(dry_run=False)
        r.cfg = {
            "container": {"cpus": 2, "memory": "4g", "pids_limit": 100},
            "claude": {"image": "agent", "model": "m"},
            "limits": {"max_turns": 5, "task_timeout_min": 1},
        }
        self.r, self.says, self.breaks = r, "", False
        self.auth: dict[str, str] = {}  # the files in /mcp-auth
        self.cfg: dict[str, str] = {}
        r.local.stream_container = self.container

    def container(self, cmd: list, name: str, timeout: float, stdin: str, stream: Path) -> tuple:
        mounts = {m.split(":")[1]: Path(m.split(":")[0]) for m in cmd if str(m).endswith(":ro,Z")}
        self.cfg = {p.name: p.read_text() for p in mounts["/cfg"].iterdir() if p.is_file()}
        folder = mounts.get("/mcp-auth")
        self.auth = {p.name: p.read_text() for p in folder.iterdir()} if folder else {}
        if folder:
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            self.assertEqual({stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()}, {0o600})
        if self.breaks:
            raise OSError("no podman")
        stream.write_text(self.says)
        return 0, "", False

    def start(self, kind: str = "code", repo: str | None = "o/app", burn: str = "") -> list[str]:
        """The command of one run."""
        logs = self.home / "logs" / kind
        logs.mkdir(parents=True, exist_ok=True)
        self.r.run_agent(R.Task(kind, f"t-{kind}", repo, burn=burn), "Do it", None, False, logs)
        self.assertNotIn("s3cr3t", "".join(p.read_text() for p in logs.iterdir()) + "".join(self.cfg.values()))
        self.assertEqual(self.folders(), [])
        return (logs / "podman-cmd.txt").read_text().split()

    def folders(self) -> list[str]:
        """The runs' folders that are still there."""
        runs = M.runs_folder()
        return [p.name for p in runs.iterdir() if p.is_dir()] if runs.is_dir() else []

    def test_without_servers_a_repos_own_config_is_ignored(self) -> None:
        cmd = self.start()
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--mcp-config", cmd)
        self.assertNotIn("mcp.json", self.cfg)
        self.assertEqual(self.auth, {})

    def test_a_task_gets_the_servers(self) -> None:
        self.add("docs", WEB, tools=["look"])
        self.says = init(("docs", "connected"))
        cmd = self.start()
        self.assertEqual(cmd[cmd.index("--mcp-config") + 1], "/cfg/mcp.json")
        self.assertIn("--strict-mcp-config", cmd)
        image = cmd.index("agent")
        self.assertLess(cmd.index("MCP_TIMEOUT=60000"), image)  # podman's option, not Claude Code's
        self.assertEqual(json.loads(self.auth["docs.json"]), {"Authorization": SECRET})
        self.assertEqual(list(json.loads(self.cfg["mcp.json"])["mcpServers"]), ["docs"])
        self.assertIn("mcp__docs__look", json.loads(self.cfg["settings.json"])["permissions"]["allow"])
        self.assertEqual(self.store.listing()[0]["last"]["status"], "connected")
        self.assertIn("set up for this run: docs.", self.cfg["system.md"])

    def test_a_task_in_a_session_burn_gets_them_too(self) -> None:
        self.add("docs", WEB)
        cmd = self.start(burn="b1")
        for option in ("--session-id", "--mcp-config", "--strict-mcp-config"):
            self.assertIn(option, cmd)
        self.assertEqual(list(self.auth), ["docs.json"])

    def test_the_secrets_are_gone_after_a_crash(self) -> None:
        self.add("docs", WEB)
        self.breaks = True
        with self.assertRaises(OSError):
            self.start()
        self.assertEqual((list(self.auth), self.folders()), (["docs.json"], []))
        left = M.runs_folder() / "t-killed"  # the runner itself was killed
        left.mkdir()
        (left / "docs.json").write_text(SECRET)
        self.breaks = False
        with M.Folder(M.runs_folder() / "t-other", self.run_config(), self.secrets):  # the chat's, at the same time
            M.remove_old_runs()
            self.assertEqual(self.folders(), ["t-other"])
        self.assertEqual(self.folders(), [])

    def test_no_memory_folder_means_no_servers(self) -> None:
        self.add("docs", WEB)
        with (
            mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.home / "none")}),
            self.assertLogs(R.log, "WARNING"),
        ):
            self.r.run_agent(R.Task("code", "t-code", "o/app"), "Do it", None, False, self.home)
        self.assertNotIn("mcp.json", self.cfg)

    def test_other_runs_get_none(self) -> None:
        self.add("docs", WEB, chat=True)
        for kind in ("review", "proposal", "dream", "memory"):
            cmd = self.start(kind)
            self.assertIn("--strict-mcp-config", cmd)
            self.assertNotIn("--mcp-config", cmd)
            self.assertEqual((self.auth, "mcp.json" in self.cfg), ({}, False))
            self.assertNotIn("mcp__", self.cfg["settings.json"])
            self.assertIn("set up for this run: none.", self.cfg["system.md"])

    def test_broken_settings_dont_stop_the_queue(self) -> None:
        for text in ("broken", '{"docs": {}}', '{"docs": 5}'):
            (self.state / M.SETTINGS_FILE).write_text(text)
            with self.assertLogs(R.log, "WARNING"):
                self.assertNotIn("--mcp-config", self.start())

    def test_statuses_are_kept_per_server(self) -> None:
        self.add("docs", WEB)
        self.add("app-only", WEB, repos=["o/app"])
        self.says = init(("docs", "connected"), ("app-only", "connected"))
        self.start()
        self.says = init(("docs", "failed"))
        with self.assertLogs(R.log, "WARNING"):
            self.start(repo="o/other")
        self.says = ""  # it ended before Claude Code said anything
        self.start()
        last = {s["name"]: s["last"]["status"] for s in self.store.listing()}
        self.assertEqual(last, {"docs": "failed", "app-only": "connected"})

    def test_after_a_limit_the_next_run_goes_without(self) -> None:
        built_in(self, BUILT_IN)
        self.says = init(("context7", "connected"), ("playwright", "connected")) + calls(LIMIT)
        with self.assertLogs(R.log, "WARNING") as logs:
            self.start()
        self.assertIn("context7 reached its usage limit", "".join(logs.output))
        self.assertIn("set up for this run: context7, playwright.", self.cfg["system.md"])
        self.says = init(("playwright", "connected"))
        self.start()
        self.assertEqual(list(json.loads(self.cfg["mcp.json"])["mcpServers"]), ["playwright"])
        self.assertIn("set up for this run: playwright.", self.cfg["system.md"])

    def test_new_code_ends_the_run(self) -> None:
        self.assertFalse(self.r.code_changed())
        with mock.patch.object(R, "LOADED_MCP_SHA", [*R.LOADED_MCP_SHA[:-1], "older"]):
            self.assertTrue(self.r.code_changed())


DOCS = "mcp__context7__query-docs"
# As Context7 words it for Claude Code without a key, and for its API's own answer 429
LIMIT = (DOCS, "Sign in free for 1,000 API calls/month. You've reached Context7's anonymous limit.", True)
LIMIT_429 = (DOCS, "Rate limited or quota exceeded. Create a free API key.", True)
FINE = (DOCS, "### Handling 429 Too Many Requests: you have reached the rate limit", False)


class BuiltIn(Folders):
    BUILT_IN = True

    def shown(self, name: str) -> dict:
        return next(s for s in self.store.listing() if s["name"] == name)

    def test_on_without_any_settings(self) -> None:
        self.assertEqual(
            [(s["name"], s["built_in"]) for s in self.store.listing()], [("context7", True), ("playwright", True)]
        )
        got = self.run_config()
        self.assertEqual(got.servers["context7"], {"type": "http", "url": "https://mcp.context7.com/mcp"})
        self.assertEqual(got.servers["playwright"]["command"], "playwright-mcp")
        self.assertEqual(got.files, {})
        self.assertIn("mcp__context7", got.allow)
        self.assertIn("mcp__playwright__browser_navigate", got.allow)
        for tool in ("browser_run_code_unsafe", "browser_evaluate", "browser_file_upload"):
            self.assertNotIn(f"mcp__playwright__{tool}", got.allow)
        self.assertEqual(list(self.run_config(chat=True).servers), ["context7"])

    def test_every_record_is_valid(self) -> None:
        for name, rec in M.BUILT_IN.items():
            self.assertTrue(M.NAME.fullmatch(name))
            self.assertEqual(M._check_settings(rec), rec)
        self.assertLessEqual(M.LIMITS.keys(), M.BUILT_IN.keys())

    def test_only_what_changed_is_stored(self) -> None:
        self.store.change("playwright", {"repos": ["o/app"], "command": M.BUILT_IN["playwright"]["command"]}, NOW)
        self.store.change("context7", {"enabled": False}, NOW)
        at = {"changed": NOW.isoformat()}
        self.assertEqual(
            json.loads(self.store.settings.read_text()),
            {"playwright": {"repos": ["o/app"], **at}, "context7": {"enabled": False, **at}},
        )
        self.assertEqual(M.names(self.state, "o/app", False), ["playwright"])
        self.assertEqual(M.names(self.state, "o/other", False), [])
        newer = {**M.BUILT_IN["playwright"], "command": "playwright-mcp --newer"}
        with mock.patch.dict(M.BUILT_IN, {"playwright": newer}):
            self.assertEqual(self.run_config().servers["playwright"]["args"], ["--newer"])
        self.store.change("context7", {"enabled": True}, NOW)
        self.assertEqual(M.names(self.state, "o/other", False), ["context7"])

    def test_what_is_refused(self) -> None:
        for name, data in (
            ("context7", {"url": "https://mcp.example/x"}),
            ("playwright", {"command": "npx something-else"}),
            ("playwright", {"type": "http", "url": "https://mcp.example/x"}),
        ):
            with self.assertRaises(M.Refused, msg=data):
                self.store.change(name, data, NOW)
        with self.assertRaises(M.Refused) as e:
            self.store.remove("context7")
        self.assertEqual(e.exception.code, 409)
        with self.assertRaises(M.Refused):
            self.add("context7", WEB)
        self.assertFalse(self.store.settings.exists())

    def test_a_key_is_a_secret(self) -> None:
        got = self.store.change("context7", {"values": {"CONTEXT7_API_KEY": "ctx7sk-secret"}}, NOW)
        self.assertEqual(got["values"], ["CONTEXT7_API_KEY"])
        self.assertNotIn("ctx7sk-secret", self.store.settings.read_text() + self.store.secrets.path.read_text())
        self.assertEqual(json.loads(self.run_config().files["context7.json"]), {"CONTEXT7_API_KEY": "ctx7sk-secret"})

    def test_a_server_of_ones_own_with_the_same_name(self) -> None:
        with mock.patch.object(M, "BUILT_IN", {}):  # it was added before there was a built-in one
            self.add("context7", {**WEB, "values": {}})
        self.assertEqual((self.shown("context7")["url"], self.shown("context7")["built_in"]), (WEB["url"], False))
        self.assertEqual(self.run_config().limits, {})
        self.assertEqual(self.store.change("context7", {"url": "https://mcp.example/y"}, NOW)["built_in"], False)
        self.store.remove("context7")
        self.assertEqual(
            (self.shown("context7")["url"], self.shown("context7")["built_in"]), ("https://mcp.context7.com/mcp", True)
        )


class Limits(Folders):
    BUILT_IN = True

    def setUp(self) -> None:
        super().setUp()
        self.now = NOW
        patch = mock.patch.object(M, "_now", lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)

    def note(self, *answers: tuple[str, str, bool], at: dt.datetime | None = None, conf: Any = None) -> dict:
        """What a run with these calls leads to. It started a minute ago."""
        stream = self.home / "stream.jsonl"
        stream.write_text(
            '{"type": "user", "message": {"content": "\\"tool_use\\""}}\n{broken "tool_use"\n' + calls(*answers)
        )
        at = at or self.now - dt.timedelta(minutes=1)
        return M.note_limits(self.state, conf or self.conf, stream, at, self.now)

    @property
    def conf(self) -> Any:
        return M.RunConfig(limits=M.LIMITS)

    def names(self) -> list[str]:
        self.assertEqual(list(self.run_config().servers), M.names(self.state, "o/app", False))
        return M.names(self.state, "o/app", False)

    def test_a_limit_pauses_the_server(self) -> None:
        self.assertEqual(list(self.run_config().limits), ["context7"])
        for limit in (LIMIT, LIMIT_429):
            self.assertEqual(self.note(FINE, limit), {"context7": 1})
            self.assertEqual(self.names(), ["playwright"])
            until = {s["name"]: s["paused_until"] for s in self.store.listing()}
            self.assertEqual(until, {"context7": (self.now + dt.timedelta(hours=1)).isoformat(), "playwright": None})
            self.now += dt.timedelta(hours=1, minutes=5)
            self.assertEqual(self.names(), ["context7", "playwright"])

    def test_the_pauses_get_longer_until_a_call_works(self) -> None:
        for hours in (1, 2, 4, 8, 16, 24, 24):
            self.assertEqual(self.note(LIMIT, LIMIT), {"context7": hours})
            self.now += dt.timedelta(hours=hours, minutes=5)
        self.assertEqual(self.note(FINE, LIMIT), {"context7": 1})  # it worked again for a while
        self.now += dt.timedelta(hours=1, minutes=5)
        self.assertEqual(self.note((DOCS, "No such library", True)), {})  # says nothing about the limit
        self.assertEqual(self.note(LIMIT), {"context7": 2})
        self.now += dt.timedelta(hours=2, minutes=5)
        self.assertEqual(self.note(LIMIT, FINE), {})
        self.assertEqual(self.note(LIMIT), {"context7": 1})

    def test_what_is_no_limit(self) -> None:
        self.assertEqual(self.note(FINE), {})
        self.assertEqual(self.note((DOCS, "Library not found", True)), {})
        self.assertEqual(self.note(("Bash", LIMIT[1], True), ("mcp__other__query-docs", LIMIT[1], True)), {})
        self.assertEqual(self.note(LIMIT, conf=M.RunConfig()), {})  # the server isn't the built-in one
        self.assertEqual(M.note_limits(self.state, self.conf, self.home / "none", NOW, NOW), {})
        self.assertEqual(self.names(), ["context7", "playwright"])

    def test_two_runs_at_the_same_time(self) -> None:
        began = self.now - dt.timedelta(minutes=9)
        self.assertEqual(self.note(LIMIT, at=began), {"context7": 1})
        self.assertEqual(self.note(LIMIT, at=began), {})  # not twice as long
        self.assertEqual(self.note(FINE, at=began), {})
        self.assertEqual(self.names(), ["playwright"])

    def test_a_change_ends_the_pause(self) -> None:
        began = self.now - dt.timedelta(minutes=9)
        self.note(LIMIT)
        self.assertIsNone(
            self.store.change("context7", {"values": {"CONTEXT7_API_KEY": "ctx7sk-1"}}, self.now)["paused_until"]
        )
        self.assertEqual(self.names(), ["context7", "playwright"])
        self.assertEqual(self.note(LIMIT, at=began), {})  # a run that had no key yet
        self.now += dt.timedelta(minutes=9)
        self.assertEqual(self.note(LIMIT), {"context7": 1})

    def test_a_broken_file_pauses_nothing(self) -> None:
        for text in ("broken", '{"context7": 5}', '{"context7": {"until": "soon", "hours": 1}}'):
            (self.state / M.PAUSES_FILE).write_text(text)
            with self.assertLogs("agentdiner", "WARNING"):
                self.assertEqual(self.names(), ["context7", "playwright"])
                self.assertEqual(self.note(LIMIT), {"context7": 1})


class Chat(test_chat.Lane):
    def setUp(self) -> None:
        super().setUp()
        built_in(self, {})

    def test_only_the_servers_for_chat(self) -> None:
        fake_creds.install(self)
        store = M.Store(self.r.state, self.r.secrets)
        store.create({"name": "docs", **WEB, "chat": False}, NOW)
        self.owner.ask(self.n, "One")
        self.run_chat()
        store.change("docs", {"chat": True}, NOW)
        self.owner.ask(self.n, "Two")
        self.run_chat()
        without, with_it = (c["cmd"] for c in self.calls)
        for cmd in (without, with_it):
            self.assertIn("--strict-mcp-config", cmd)
            self.assertNotIn("s3cr3t", " ".join(map(str, cmd)))
        self.assertNotIn("--mcp-config", without)
        self.assertIn("--mcp-config", with_it)
        self.assertEqual(["/mcp-auth" in c["mounts"] for c in self.calls], [False, True])

    def test_it_knows_what_the_run_gets(self) -> None:
        fake_creds.install(self)
        store = M.Store(self.r.state, self.r.secrets)
        store.create({"name": "docs", **WEB, "chat": False}, NOW)
        store.create({"name": "elsewhere", **WEB, "repos": ["o/app"]}, NOW)  # this task has no repo
        self.owner.ask(self.n, "One")
        self.run_chat()
        self.assertIn(
            "MCP servers: set up for a run on this task: docs; for this conversation: none\n", self.calls[0]["prompt"]
        )
        store.change("docs", {"chat": True}, NOW)
        self.owner.ask(self.n, "Two")
        self.run_chat()
        self.assertTrue(self.resumed(1))  # and a session that goes on hears of the change
        self.assertIn("for this conversation: docs\n", self.calls[1]["prompt"])

    def test_broken_settings_dont_stop_the_answer(self) -> None:
        (self.r.state / M.SETTINGS_FILE).write_text('{"docs": 5}')
        self.owner.ask(self.n, "One")
        with self.assertLogs(R.log, "WARNING"):
            self.run_chat()
        self.assertEqual(len(self.replies()), 1)


class Hiding(Home):
    def setUp(self) -> None:
        super().setUp()
        fake_creds.install(self)

    def test_stored_values_are_hidden_everywhere(self) -> None:
        self.dash.mcp.create(
            {"name": "docs", **WEB, "values": {"Authorization": 'Bearer to"ken-value', "X-A": "short"}}, NOW
        )
        shown = D.mask({"a": ['say to"ken-value', json.dumps('to"ken-value')], "b": "a short word"})
        self.assertEqual(shown, {"a": ["say [hidden]", '"[hidden]"'], "b": "a short word"})
        self.stream(says('It is to"ken-value.'))
        feed = self.dash.feed("2026-12-25/i1", None, "")
        assert feed
        self.assertIn("It is [hidden].", json.dumps(feed))
        self.dash.mcp.change("docs", {"values": {"Authorization": "Bearer the-next-value"}}, NOW)
        self.assertEqual(D.mask("the-next-value"), "[hidden]")
        self.dash.mcp.secrets.path.write_text("broken")
        with self.assertLogs("agentdiner", "WARNING"):
            self.assertEqual(D.mask("the-next-value"), "[hidden]")


class Page(V1):
    def setUp(self) -> None:
        super().setUp()
        built_in(self, {})
        fake_creds.install(self)
        (self.home / "queue/repos.toml").write_text('[repo."o/b"]\n[repo."o/A"]\n[repo."o/c"]\nenabled = false\n')

    def test_the_whole_life_of_a_server(self) -> None:
        nothing = {"servers": [], "repos": ["o/A", "o/b"], "problem": None}
        self.assertEqual(self.ask("GET", "/mcp-servers"), (200, nothing))
        status, made = self.ask("POST", "/mcp-servers", {"name": "docs", **WEB})
        self.assertEqual((status, made["values"]), (201, ["Authorization"]))
        status, got = self.ask("PATCH", "/mcp-servers/docs", {"enabled": False, "values": {"X-Team": "blue-team"}})
        self.assertEqual((status, got["enabled"], got["values"]), (200, False, ["Authorization", "X-Team"]))
        listed = self.ask("GET", "/mcp-servers")[1]
        self.assertEqual(listed["servers"], [got])
        self.assertNotIn("s3cr3t", json.dumps([made, got, listed]))
        self.assertEqual(self.ask("POST", "/mcp-servers", {"name": "docs", **WEB})[0], 409)
        self.assertEqual(self.ask("PATCH", "/mcp-servers/docs", {"url": "nope"})[0], 400)
        self.assertEqual(self.ask("DELETE", "/mcp-servers/docs")[0], 200)
        self.assertEqual(self.ask("DELETE", "/mcp-servers/docs")[0], 404)

    def test_an_address_comes_back_whole(self) -> None:
        """The page saves what it was given, so a hidden part would replace the original."""
        url = "https://mcp.example/blue-team?token=12345678"
        self.ask("POST", "/mcp-servers", {"name": "docs", **WEB, "url": url, "values": {"X-Team": "blue-team"}})
        self.assertEqual(self.ask("GET", "/mcp-servers")[1]["servers"][0]["url"], url)


if __name__ == "__main__":
    unittest.main()
