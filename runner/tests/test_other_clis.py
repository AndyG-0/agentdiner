"""Tests for agy, Codex and OpenCode (runner/bin/clis/): their transcripts, settings and logins.

transcripts/ has the output of the real programs, recorded against a model server that only pretends:
  ok, denied (a `git push`), limit (the plan is used up) and auth (the login has expired).
"""

import fcntl
import json
import os
import shutil
import sys
import tempfile
import threading
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from test_dashboard import D

R = D.R
clis = R.load_clis()
X = R.load_executor()
HERE = Path(__file__).resolve().parent
DEFAULTS = HERE.parents[1] / R.SETTINGS_DEFAULTS
DONE = {"status": "done"}
LOGINS: dict[str, dict] = {
    "agy": {"token": "one"},
    "codex": {"tokens": {"access_token": "one", "refresh_token": "r", "account_id": "me"}},
    "opencode": {"openai": {"type": "oauth", "access": "one", "accountId": "me"}},
}
RENEWED = {n: json.loads(json.dumps(login).replace('"one"', '"two"')) for n, login in LOGINS.items()}


class Others(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.secrets, self.cfg = Path(tmp.name, "secrets"), Path(tmp.name, "cfg")
        self.cfg.mkdir()
        for name, login in LOGINS.items():
            self.file(name).parent.mkdir(parents=True)
            self.file(name).write_text(json.dumps(login))

    def each(self):
        for name in LOGINS:
            with self.subTest(cli=name):
                yield clis.get(name)

    def file(self, name: str) -> Path:
        return self.secrets / name / "login.json"

    def login(self, cli) -> dict:
        return json.loads(self.file(cli.name).read_text())

    def settings(self, cli, servers: dict | None = None, allow: tuple[str, ...] = ()) -> None:
        cli.settings_files(self.cfg, DEFAULTS, list(allow), ["Read(./deploy/.env.odd)"])
        (self.cfg / "system.md").write_text('Say "hi" to C:\\temp\x7f\n')
        if servers:
            cli.mcp_files(self.cfg, servers)

    def run_(self, cli, **how):
        self.settings(cli)
        return cli.ready(self.secrets, self.cfg, **how)

    def home(self, cli) -> Path:
        return self.secrets / cli.name / "home"


class Usage(unittest.TestCase):
    """What `agy usage --json` of 1.6.7 prints."""

    OUT = json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "remaining_fraction": 0.75,
                                    "reset_time": "2027-01-08T22:49:05Z",
                                },
                                {"id": "gemini-5h", "remaining_fraction": 0, "reset_time": "2027-01-02T03:49:05Z"},
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {"id": "3p-weekly", "remaining_fraction": 1},
                                {"id": "3p-5h", "remaining_fraction": 1},
                            ],
                        },
                    ]
                },
            },
        }
    )

    def test_by_model(self) -> None:
        agy = clis.get("agy")
        self.assertEqual(
            agy.usage(self.OUT, "gemini-x-high"),
            {
                "unifiedWindows": {
                    "five_hour": {"utilization": 1, "resetsAt": 1798861745},
                    "seven_day": {"utilization": 0.25, "resetsAt": 1799448545},
                }
            },
        )
        unused = {"five_hour": {"utilization": 0}, "seven_day": {"utilization": 0}}
        self.assertEqual(agy.usage(self.OUT, "claude-x"), {"unifiedWindows": unused})

    def test_anything_else(self) -> None:
        for out in ("", "Error: not signed in", "[]", "{}", '{"command": {"data": {"groups": [1, {"buckets": [2]}]}}}'):
            self.assertEqual(clis.get("agy").usage(out, "gemini-x"), {}, out)


class Transcripts(Others):
    def outcome(self, cli, case: str, result: dict | None, code: int = 1) -> tuple:
        log = HERE / f"transcripts/{cli.name}-{case}.log"
        out, _ = cli.last_result(HERE / f"transcripts/{cli.name}-{case}.jsonl", "some-model")
        return cli.classify(code, False, out, log.read_text() if log.exists() else "", result)

    def blocks(self, cli, case: str) -> list[dict]:
        lines = (HERE / f"transcripts/{cli.name}-{case}.jsonl").read_text().splitlines()
        return [b for li in lines for m in cli.messages(li) if "message" in m for b in m["message"]["content"]]

    def test_outcomes(self) -> None:
        for cli in self.each():
            self.assertEqual(self.outcome(cli, "ok", DONE, 0), ("done", None))
            self.assertEqual(self.outcome(cli, "ok", None, 0)[0], "failed")
            self.assertEqual(self.outcome(cli, "limit", None), ("usage_limit", "session"))
            self.assertEqual(self.outcome(cli, "auth", None), ("usage_limit", "login"))
            self.assertEqual(cli.classify(None, True, "", "", None), ("timeout", None))

    def test_what_a_run_shows(self) -> None:
        for cli in self.each():
            shown = self.blocks(cli, "ok")
            self.assertEqual([b["type"] for b in shown], ["text", "tool_use", "tool_result", "text"])
            self.assertEqual((shown[0]["text"].strip(), shown[1]["name"]), ("I will run it.", "Bash"))
            self.assertIn("echo hello", shown[1]["input"]["command"])
            self.assertEqual((shown[2]["tool_use_id"], shown[2]["is_error"]), (shown[1]["id"], False))
            self.assertIn("hello", shown[2]["content"])

    def test_a_refused_command_shows_as_failed(self) -> None:
        for cli in self.each():
            self.assertEqual([b["is_error"] for b in self.blocks(cli, "denied") if "is_error" in b], [True])

    def test_tokens(self) -> None:
        for cli in self.each():
            out, _ = cli.last_result(HERE / f"transcripts/{cli.name}-ok.jsonl", "some-model")
            used = json.loads(out)["modelUsage"]
            self.assertEqual(list(used), ["some-model"])
            self.assertEqual((used["some-model"]["inputTokens"], used["some-model"]["cacheReadInputTokens"]), (120, 80))
            self.assertNotIn("total_cost_usd", json.loads(out))

    def test_cut_off_output(self) -> None:
        for cli in self.each():
            whole = (HERE / f"transcripts/{cli.name}-ok.jsonl").read_bytes()
            for size in range(0, len(whole), 97):
                (self.cfg / "stream").write_bytes(whole[:size])
                out, _ = cli.last_result(self.cfg / "stream", "m")
                self.assertEqual(cli.classify(137, False, out, "", None)[0], "failed")

    def test_only_opencode_is_stopped_at_its_limit(self) -> None:
        self.assertEqual([c.name for c in clis.CLIS.values() if c.watched], ["opencode"])
        cli = clis.get("opencode")
        self.assertTrue(any(map(cli.stuck, (HERE / "transcripts/opencode-limit.log").read_text().splitlines())))
        self.assertFalse(any(map(cli.stuck, (HERE / "transcripts/opencode-auth.log").read_text().splitlines())))


class Settings(Others):
    LOCAL = {"type": "stdio", "command": "npx", "args": ["-y", 'a "b"']}
    REMOTE = {"type": "http", "url": "https://example.com/mcp"}

    def test_the_owners_rules_reach_each_cli(self) -> None:
        for cli in self.each():
            with self.run_(cli):
                files = [p for p in (*self.home(cli).rglob("*"), self.cfg / "opencode.json") if p.is_file()]
                text = "\n".join(p.read_text() for p in files if p.name != Path(cli.login_at).name)
            self.assertRegex(text, r'git push|"git", "push"')
            if cli.name != "codex":  # it has no rules for reading
                self.assertIn("**/deploy/.env.odd", text)

    def test_codex(self) -> None:
        cli = clis.get("codex")
        self.settings(cli, {"docs": self.LOCAL, "my-web": self.REMOTE}, ("mcp__my-web__find", "Bash(make *)"))
        with cli.ready(self.secrets, self.cfg):
            got = tomllib.loads((self.home(cli) / "config.toml").read_text())
        self.assertEqual(got["developer_instructions"], (self.cfg / "system.md").read_text())
        servers = got["mcp_servers"]
        self.assertEqual((servers["docs"]["command"], servers["docs"]["args"]), ("npx", self.LOCAL["args"]))
        self.assertNotIn("enabled_tools", servers["docs"])
        self.assertEqual((servers["my-web"]["url"], servers["my-web"]["enabled_tools"]), (self.REMOTE["url"], ["find"]))

    def test_opencode(self) -> None:
        cli = clis.get("opencode")
        self.settings(cli, {"docs": self.LOCAL, "web": self.REMOTE}, ("mcp__web__find",))
        with cli.ready(self.secrets, self.cfg):
            got = json.loads((self.cfg / "opencode.json").read_text())
        self.assertEqual(got["mcp"]["docs"]["command"], ["npx", *self.LOCAL["args"]])
        rules = got["permission"]
        self.assertEqual((rules["web_*"], rules["web_find"]), ("deny", "allow"))
        self.assertLess(list(rules).index("web_*"), list(rules).index("web_find"))
        self.assertNotIn("docs_*", rules)
        self.assertEqual((rules["bash"]["git push *"], rules["read"]["**/deploy/.env.odd"]), ("deny", "deny"))

    def test_a_server_with_a_key_is_left_out(self) -> None:
        for name in ("codex", "opencode"):
            self.assertTrue(clis.get(name).mcp_usable(self.REMOTE))
            self.assertFalse(clis.get(name).mcp_usable({**self.REMOTE, "headersHelper": "x"}))

    def test_agy_gets_a_long_prompt_as_a_file(self) -> None:
        cli = clis.get("agy")
        for prompt, in_file in (("Do it.", False), ("é" * 60_000, True)):
            line = cli.stdin("RULES", prompt, self.cfg)
            self.assertEqual(line.count("\n"), 1)
            text = json.loads(line)["message"]["content"]
            self.assertTrue(text.startswith("RULES\n"))
            self.assertLess(len(line), 5000)
            self.assertIs(prompt in text, not in_file)
            self.assertIs((self.cfg / "prompt.md").exists(), in_file)
        self.assertEqual((self.cfg / "prompt.md").read_text(), "é" * 60_000)


class Login(Others):
    def leave(self, cli, data: str | bytes) -> None:
        """A run that ends with this in the place of the login."""
        with self.run_(cli):
            at = self.home(cli) / cli.login_at
            self.assertEqual(json.loads(at.read_text()), LOGINS[cli.name])
            self.assertEqual(at.stat().st_mode & 0o777, 0o600)
            at.write_bytes(data if isinstance(data, bytes) else data.encode())
        self.assertFalse(self.home(cli).exists())

    def test_a_renewed_login_is_kept(self) -> None:
        for cli in self.each():
            self.leave(cli, json.dumps(RENEWED[cli.name]))
            self.assertEqual(self.login(cli), RENEWED[cli.name])
            self.assertEqual(self.file(cli.name).stat().st_mode & 0o777, 0o600)

    def test_also_after_a_failed_run_and_a_crash(self) -> None:
        for cli in self.each():
            with self.assertRaises(KeyError), self.run_(cli):
                (self.home(cli) / cli.login_at).write_text(json.dumps(RENEWED[cli.name]))
                raise KeyError
            self.assertEqual(self.login(cli), RENEWED[cli.name])
            # The server went off during a run: the next one finds the home of that one.
            self.file(cli.name).write_text(json.dumps(LOGINS[cli.name]))
            with mock.patch.object(type(cli), "_finish"), self.run_(cli):
                (self.home(cli) / cli.login_at).write_text(json.dumps(RENEWED[cli.name]))
                (self.home(cli) / "planted").write_text("x")
            with self.run_(cli):
                self.assertFalse((self.home(cli) / "planted").exists())
            self.assertEqual(self.login(cli), RENEWED[cli.name])

    def test_what_is_no_login_is_not_kept(self) -> None:
        for cli in self.each():
            for data in ("", "{", "{}", "[]", b"\xff\xfe", '{"a": "' + "x" * 1_000_001 + '"}'):
                self.leave(cli, data)
                self.assertEqual(self.login(cli), LOGINS[cli.name])

    def test_another_account_is_not_kept(self) -> None:
        for name in ("codex", "opencode"):
            cli = clis.get(name)
            self.leave(cli, json.dumps(RENEWED[name]).replace('"me"', '"them"'))
            self.assertEqual(self.login(cli), LOGINS[name])

    def test_links_are_not_followed(self) -> None:
        for cli in self.each():
            other = self.secrets / "other.json"
            other.write_text(json.dumps(RENEWED[cli.name]))
            with self.run_(cli):
                at = self.home(cli) / cli.login_at
                at.unlink()
                at.symlink_to(other)
            self.assertEqual(self.login(cli), LOGINS[cli.name])
            with self.run_(cli):
                shutil.rmtree(self.home(cli))
                self.home(cli).symlink_to(self.secrets)
            self.assertEqual(self.login(cli), LOGINS[cli.name])
            self.assertTrue(other.exists())

    def test_the_owners_new_login_wins(self) -> None:
        for cli in self.each():
            newer = json.loads(json.dumps(LOGINS[cli.name]).replace('"one"', '"three"'))
            with self.run_(cli):
                (self.home(cli) / cli.login_at).write_text(json.dumps(RENEWED[cli.name]))
                self.file(cli.name).write_text(json.dumps(newer))
            self.assertEqual(self.login(cli), newer)

    def test_one_run_at_a_time(self) -> None:
        for cli in self.each():
            with open(self.secrets / cli.name / "lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaisesRegex(clis.LoginError, "another run"), self.run_(cli, wait_s=0):
                    pass
                timer = threading.Timer(0.2, fcntl.flock, (lock, fcntl.LOCK_UN))  # a usage reading that ends
                timer.start()
                with self.run_(cli):
                    pass
                timer.join()
            with self.run_(cli):
                pass

    def test_no_login(self) -> None:
        for cli in self.each():
            self.assertIsNone(cli.login_problem(self.secrets))
            self.assertIn("API key", cli.login_problem(self.secrets, api_key=True))
            self.file(cli.name).unlink()
            self.assertIn("missing", cli.login_problem(self.secrets))
            self.assertIn(f"agentdiner login {cli.name}", cli.login_help(self.secrets))
            with self.assertRaises(clis.LoginError), self.run_(cli):
                pass

    def test_a_login_that_is_paid_by_use(self) -> None:
        key = {"type": "api", "key": "k"}
        for name, login, ok in (
            ("codex", {"OPENAI_API_KEY": "k"}, False),
            ("codex", {**LOGINS["codex"], "OPENAI_API_KEY": None}, True),
            ("opencode", {"openai": key}, False),
            ("opencode", {**LOGINS["opencode"], "openrouter": key}, False),
            ("opencode", {"opencode-go": key}, True),
        ):
            self.file(name).write_text(json.dumps(login))
            self.assertIs(clis.get(name).login_problem(self.secrets) is None, ok, login)

    def test_saving_a_new_login(self) -> None:
        for cli in self.each():
            home = self.secrets / "new"
            shutil.rmtree(home, ignore_errors=True)
            home.mkdir()
            (home / "elsewhere.json").write_text("{}")
            with self.assertRaisesRegex(clis.LoginError, "elsewhere.json"):
                cli.save_login(self.secrets, home)
            at = home / cli.login_at
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_text("{}")
            with self.assertRaisesRegex(clis.LoginError, "no login"):
                cli.save_login(self.secrets, home)
            self.assertEqual(self.login(cli), LOGINS[cli.name])
            at.write_text(json.dumps(RENEWED[cli.name]))
            cli.save_login(self.secrets, home)
            self.assertEqual(self.login(cli), RENEWED[cli.name])


class AgyUnifiedLogin(Others):
    """agy 1.6.7 and later write two files, in a form that isn't documented."""

    def setUp(self) -> None:
        super().setUp()
        self.cli = clis.get("agy")
        self.token, self.flag = self.cli.unified
        self.log_in(b'{"token": "one"}', b"\xff\x00 any bytes")

    def log_in(self, *files: bytes) -> None:
        new = Path(tempfile.mkdtemp(dir=self.secrets))
        self.fill(new, *files)
        self.cli.save_login(self.secrets, new)

    def fill(self, home: Path, *files: bytes) -> None:
        for name, data in zip(self.cli.unified, files, strict=False):
            (home / name).parent.mkdir(parents=True, exist_ok=True)
            (home / name).write_bytes(data)

    def next_run(self) -> tuple[bytes, bytes]:
        with self.run_(self.cli):
            home = self.home(self.cli)
            self.assertFalse((home / self.cli.login_at).exists())
            self.assertEqual((home / self.token).stat().st_mode & 0o777, 0o600)
            return (home / self.token).read_bytes(), (home / self.flag).read_bytes()

    def test_a_run_gets_both_files_as_they_were(self) -> None:
        self.assertIsNone(self.cli.login_problem(self.secrets))
        self.assertEqual(self.next_run(), (b'{"token": "one"}', b"\xff\x00 any bytes"))

    def test_a_renewed_login_is_kept(self) -> None:
        with self.run_(self.cli):
            self.fill(self.home(self.cli), b'{"token": "two"}')
        self.assertEqual(self.next_run(), (b'{"token": "two"}', b"\xff\x00 any bytes"))

    def test_damage_is_not_kept(self) -> None:
        for data in (b"", b"{}", b"{", b"x" * 1_000_001):
            with self.run_(self.cli):
                self.fill(self.home(self.cli), data)
            self.assertEqual(self.next_run()[0], b'{"token": "one"}')
        with self.run_(self.cli):
            shutil.rmtree((self.home(self.cli) / self.token).parent)
        self.assertEqual(self.next_run(), (b'{"token": "one"}', b"\xff\x00 any bytes"))

    def test_a_login_that_is_not_json(self) -> None:
        self.log_in(b"sealed \xfe", b"")
        self.assertEqual(self.next_run(), (b"sealed \xfe", b""))

    def test_an_empty_or_odd_login(self) -> None:
        with self.assertRaisesRegex(clis.LoginError, "saved no login"):
            self.log_in(b"", b"flag")
        odd: tuple = ({}, [], {self.flag: "x"}, {self.token: 1}, {self.token: "x", "../../elsewhere": "x"})
        for files in odd:
            self.file("agy").write_text(json.dumps({"files": files}))
            self.assertIn("no login in it", self.cli.login_problem(self.secrets))


class OwnServer(Others):
    """OpenCode with the owner's own model server: no login, and its settings in /cfg."""

    OWN = {"url": "http://192.0.2.10:11434/v1", "context": 65536, "output": 4096}
    AWAY = 'ERROR level=ERROR message="stream error" small=false error.error="AI_APICallError: Cannot connect to API"'

    def setUp(self) -> None:
        super().setUp()
        self.cli = clis.get("opencode")
        shutil.rmtree(self.secrets)
        self.connect = mock.Mock()
        patch = mock.patch.object(clis.server.socket, "create_connection", self.connect)
        patch.start()
        self.addCleanup(patch.stop)
        clis.server._known.clear()
        self.addCleanup(clis.server._known.clear)
        self.settings(self.cli)
        clis.server.write(self.cfg, self.OWN, "ollama/some/model:latest", 21600)

    def test_all_requests_go_there(self) -> None:
        with self.cli.ready(self.secrets, self.cfg):
            self.assertFalse((self.home(self.cli) / self.cli.login_at).exists())
            (self.home(self.cli) / self.cli.login_at).parent.mkdir(parents=True, exist_ok=True)
            (self.home(self.cli) / self.cli.login_at).write_text(json.dumps(LOGINS["opencode"]))
            got = json.loads((self.cfg / "opencode.json").read_text())
        self.assertFalse(self.file("opencode").exists())  # what the agent writes there is no login
        self.assertFalse(self.home(self.cli).exists())
        self.assertEqual((got["enabled_providers"], got["small_model"]), (["ollama"], "ollama/some/model:latest"))
        provider = got["provider"]["ollama"]
        self.assertEqual(provider["models"]["some/model:latest"]["limit"], {"context": 65536, "output": 4096})
        options = provider["options"]
        self.assertEqual((options["baseURL"], options["timeout"]), (self.OWN["url"], 21_600_000))
        self.assertEqual(options["timeout"], options["chunkTimeout"])

    def test_a_login_from_before_stays(self) -> None:
        self.file("opencode").parent.mkdir(parents=True)
        self.file("opencode").write_text(json.dumps(LOGINS["opencode"]))
        clis.server.write(self.cfg, {}, "", 0)
        with self.cli.ready(self.secrets, self.cfg):
            pass
        clis.server.write(self.cfg, self.OWN, "ollama/m", 60)
        with self.cli.ready(self.secrets, self.cfg):
            at = self.home(self.cli) / self.cli.login_at
            at.parent.mkdir(parents=True, exist_ok=True)
            at.write_text(json.dumps(RENEWED["opencode"]))
        self.assertEqual(self.login(self.cli), LOGINS["opencode"])

    def test_it_is_away(self) -> None:
        setup = clis.routing.Setup("opencode", server=self.OWN)
        self.assertIsNone(self.cli.problem(self.secrets, setup))
        self.connect.side_effect = OSError(61, "Connection refused")
        self.assertIsNone(self.cli.problem(self.secrets, setup))  # asked a moment ago
        with self.assertRaisesRegex(clis.ServerDown, "192.0.2.10:11434/v1 doesn't answer: Connection refused"):
            with self.cli.ready(self.secrets, self.cfg):
                self.fail("it ran")
        problem = self.cli.problem(self.secrets, setup)
        self.assertIn("Local Network", problem[1] if problem else "")
        self.connect.assert_called_with(("192.0.2.10", 11434), clis.server.ANSWERS_S)

    def test_it_goes_away_during_a_run(self) -> None:
        said = {
            "type": "error",
            "sessionID": "s",
            "error": {"data": {"message": "Cannot connect to API: ECONNREFUSED"}},
        }
        for message, away in (("Cannot connect to API: ECONNREFUSED", True), ('model "x" not found', False)):
            said["error"] = {"name": "APIError", "data": {"message": message}}
            (self.cfg / "stream").write_text(json.dumps(said) + "\n")
            out, _ = self.cli.last_result(self.cfg / "stream", "m")
            self.assertEqual(self.cli.no_server(1, out, ""), away, message)
        self.assertTrue(self.cli.no_server(137, "", self.AWAY))
        self.assertFalse(self.cli.no_server(0, "", self.AWAY))
        self.assertFalse(self.cli.no_server(1, "", f"{self.AWAY}\nERROR level=ERROR something else"))


class Watching(unittest.TestCase):
    """LocalExecutor.watch_container, with a program in the place of podman."""

    def watch(self, code: str, timeout_s: float = 20, stdin: str = "") -> tuple:
        with tempfile.TemporaryDirectory() as tmp:
            bin_, stream = Path(tmp, "bin"), Path(tmp, "stream")
            bin_.mkdir()
            podman = bin_ / "podman"  # `podman rm -f <name>` ends the "container", whose process id is in a file
            podman.write_text(f'#!/bin/sh\nkill -9 "$(cat {tmp}/pid)"\n')
            podman.chmod(0o755)
            start = f"import os, sys, time; open({str(Path(tmp, 'pid'))!r}, 'w').write(str(os.getpid()))\n"
            with mock.patch.dict(os.environ, {"PATH": f"{bin_}:{os.environ['PATH']}"}):
                got = X.LocalExecutor(bin_, bin_, "a=b", R.run, R.clean_env, mock.Mock()).watch_container(
                    [sys.executable, "-c", start + code], "x", timeout_s, stdin, stream, lambda li: "usage limit" in li
                )
            return (*got, stream.read_text())

    def test_a_normal_run(self) -> None:
        big = "x" * 300_000
        code, err, late, out = self.watch(
            "d = sys.stdin.read(); print(len(d)); print('note', file=sys.stderr)", stdin=big
        )
        self.assertEqual((code, err, late, out), (0, "note\n", False, "300000\n"))

    def test_input_that_nobody_reads(self) -> None:
        self.assertEqual(self.watch("sys.exit(3)", stdin="x" * 300_000)[0], 3)

    def test_it_stops_at_the_limit(self) -> None:
        code, err, late, _ = self.watch("print('usage limit', file=sys.stderr, flush=True); time.sleep(60)")
        self.assertNotEqual(code, 0)
        self.assertEqual((err, late), ("usage limit\n", False))

    def test_a_timeout(self) -> None:
        code, _, late, out = self.watch("print('so far', flush=True); time.sleep(60)", timeout_s=1.5)
        self.assertEqual((code, late, out), (None, True, "so far\n"))


if __name__ == "__main__":
    unittest.main()
