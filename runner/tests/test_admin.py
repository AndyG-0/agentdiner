"""`agentdiner` (runner/bin/admin.py): setup, doctor, update and rollback, with real checkouts and stand-ins for GitHub,
systemd and podman."""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import test_instance
from test_instance import ROOT, git

import admin as A  # noqa: E402  (test_instance puts runner/bin on the path)
import mcp_servers  # noqa: E402
import tasks  # noqa: E402

EXAMPLE = ROOT / "examples/instance"
TOKEN = "t0ken"


class Files(unittest.TestCase):
    def test_fill_keeps_the_comments_and_the_rest(self) -> None:
        text = (EXAMPLE / "config.toml").read_text()
        new = A.fill(text, {"github": {"owner": "me"}, "container": {"extras": ["browser"]}})
        changed = [(a, b) for a, b in zip(text.splitlines(), new.splitlines(), strict=True) if a != b]
        self.assertEqual(len(changed), 2)
        self.assertIn("# your GitHub login", changed[0][1])
        cfg = tomllib.loads(new)
        self.assertEqual((cfg["github"]["owner"], cfg["container"]["extras"]), ("me", ["browser"]))

    def test_fill_needs_the_key(self) -> None:
        with self.assertRaises(A.Stop):
            A.fill("[a]\nb = 1\n", {"a": {"c": "x"}})

    def test_repos(self) -> None:
        repos = {
            "me/web": {"setup_cmd": "npm ci", "test_cmd": 'npm test -- "a b"'},
            "me/other": {"setup_cmd": "", "test_cmd": "make check"},
        }
        text = A.repos_toml((EXAMPLE / "repos.toml").read_text(), repos)
        got = tomllib.loads(text)["repo"]
        self.assertEqual(list(got), ["me/web", "me/other"])
        self.assertEqual(got["me/web"]["test_cmd"], 'npm test -- "a b"')
        self.assertIn("Bash(npm ci)", got["me/web"]["allowed_tools"])
        self.assertEqual(got["me/other"], {"test_cmd": "make check", "allowed_tools": []})
        self.assertIn("# Keys per repo", text)

    def test_reset(self) -> None:
        self.assertIsNone(A.bad_reset("Tue 23:00 Europe/Berlin"))
        for text in ("", "Tuesday", "Tue 25:00 UTC", "Tue 23:00 Nowhere/City", "Tue 23:00 ../x"):
            self.assertTrue(A.bad_reset(text), text)

    def test_a_secret_is_only_for_this_user(self) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "x.env").write_text("old")
        A.write_secret(folder / "x.env", "new")
        self.assertEqual((folder / "x.env").stat().st_mode & 0o777, 0o600)


class ExtrasTests(unittest.TestCase):
    def test_settings(self) -> None:
        extras = A.clis.routing.extras
        self.assertEqual(extras({}), ["browser", "blender"])
        self.assertEqual(extras({"container": {"extras": []}}), [])
        self.assertEqual(extras({"container": {"extras": ["blender", "nope"]}}), ["blender"])

    def test_the_containerfile_knows_them(self) -> None:
        text = (ROOT / "runner/container/Containerfile").read_text()
        for extra in A.clis.routing.EXTRAS:
            self.assertIn(f'*" {extra} "*)', text)

    def test_the_browser_server_needs_the_browser(self) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertIn("playwright", mcp_servers.names(folder, None, False))
        self.assertIn("playwright", mcp_servers.names(folder, None, False, ["browser"]))
        self.assertEqual(mcp_servers.names(folder, None, False, []), ["context7"])
        self.assertEqual(list(mcp_servers.run_config(folder, folder, None, extras=[]).servers), ["context7"])


class ImageTests(test_instance.Folders):
    """build-image.sh with a podman that only writes down what it is asked."""

    def build(self, *args: str) -> int:
        stub = self.home / "bin/podman"
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(f'#!/bin/sh\necho "$*" >> {self.home}/podman.log\n')
        stub.chmod(0o755)
        env = {**os.environ, "CLAUDE_RUNNER_HOME": str(self.home), "PATH": f"{stub.parent}:{os.environ['PATH']}"}
        script = ROOT / "runner/bin/build-image.sh"
        return subprocess.run(["bash", script, *args], env=env, capture_output=True, check=False).returncode

    @unittest.skipUnless(shutil.which("sha256sum"), "needs sha256sum")
    def test_extras_are_part_of_the_image(self) -> None:
        config = self.queue / "config.toml"
        config.write_text('[cli.claude]\nversion = "1.2.3"\n[container]\nextras = ["browser"]\n')
        self.assertEqual(self.build("--check"), 3)
        self.assertEqual(self.build("--if-changed"), 0)
        log = (self.home / "podman.log").read_text()
        self.assertIn("--build-arg CLAUDE_CODE_VERSION=1.2.3 --build-arg EXTRAS=browser -t localhost/", log)
        self.assertEqual(self.build("--check"), 0)
        config.write_text('[cli.claude]\nversion = "1.2.3"\n')
        self.assertEqual(self.build("--check"), 3)
        self.assertEqual(self.build(), 0)
        self.assertIn("EXTRAS=browser blender -t", (self.home / "podman.log").read_text())


class Versions(test_instance.Checkouts):
    """An app with real history, whose run-queue.sh is the real one."""

    def setUp(self) -> None:
        super().setUp()
        source = self.sources["app"]
        shutil.copy(ROOT / "runner/bin/run-queue.sh", source / "runner/bin/run-queue.sh")
        shutil.copytree(ROOT / "runner/systemd", source / "runner/systemd")
        self.commit("app", "two")
        git(self.app, "pull", "--quiet")
        self.s = A.Server(self.home)
        self.s.units = self.home / "units"
        self.s.units.mkdir()
        self.calls: list[str] = []
        self.enabled: set[str] = set()
        self.enterContext(mock.patch.object(A.Server, "systemctl", self.systemctl))
        self.doctor = self.enterContext(mock.patch.object(A, "doctor", return_value=0))

    def systemctl(self, *args: str) -> str:
        self.calls.append(" ".join(args))
        if args[0] == "is-enabled":
            return "enabled" if args[1] in self.enabled else "disabled"
        if args[0] in ("enable", "disable"):
            units = {a for a in args[1:] if not a.startswith("--")}
            self.enabled = self.enabled | units if args[0] == "enable" else self.enabled - units
        return ""

    def do(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        env = {"CLAUDE_RUNNER_HOME": str(self.home)}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            with mock.patch.object(A, "Server", return_value=self.s):
                code = A.main(list(args))
        return code, out.getvalue()

    def version(self) -> str:
        return (self.app / "version").read_text()


class RollbackTests(Versions):
    def test_back_and_forth(self) -> None:
        self.commit("app", "three")
        self.assertEqual(self.do("update")[0], 0)
        self.assertEqual(self.version(), "three")
        code, text = self.do("rollback")
        self.assertEqual((code, self.version()), (0, "two"), text)
        self.commit("app", "four")
        self.start()  # the next run stays there
        self.assertEqual(self.version(), "two")
        self.assertIn("already held", self.do("rollback")[1])
        self.assertEqual(self.do("update")[0], 0)
        self.assertEqual((self.version(), self.s.pinned()), ("four", ""))
        self.start()
        self.assertEqual(git(self.app, "symbolic-ref", "--short", "HEAD"), "main")

    def test_a_run_does_not_pull_a_held_app(self) -> None:
        self.do("rollback", "HEAD")
        r: Any = self.runner()
        r.git_auth = mock.Mock(return_value=mock.Mock(returncode=0))
        r.pull_queue()
        self.assertEqual([c.args[1] for c in r.git_auth.call_args_list], [self.queue])

    def test_update_then_hold(self) -> None:
        self.commit("app", "three")
        self.assertEqual(self.do("update", "--then-hold")[0], 0)
        self.commit("app", "four")
        self.start()
        self.assertEqual(self.version(), "three")

    def test_a_failed_update_keeps_the_hold(self) -> None:
        self.do("rollback", "HEAD")
        held = self.s.pinned()
        shutil.rmtree(self.sources["app"])
        code, text = self.do("update")
        self.assertEqual((code, self.s.pinned()), (1, held), text)

    def test_what_can_not_be_rolled_back_to(self) -> None:
        for ref, why in (("nope", "there is no version"), ("--force", ""), ("stable", "can't be held")):
            with self.subTest(ref), contextlib.suppress(SystemExit):  # argparse refuses an unknown option
                code, text = self.do("rollback", ref)
                self.assertEqual(code, 1)
                self.assertIn(why, text)
        self.assertEqual((self.version(), self.s.pinned()), ("two", ""))

    def test_not_to_code_that_can_not_read_the_data(self) -> None:
        source = self.sources["app"]
        (source / "runner/bin/tasks.py").write_text("SCHEMA_VERSION = 4\n")
        self.commit("app", "three")
        tasks.LocalTasks(self.s.state / "tasks.db", owner="o", bot="b", actor="b", create=True)
        self.do("update")
        code, text = self.do("rollback", "HEAD")
        self.assertEqual(code, 1)
        self.assertIn("tasks.db was already changed for newer code", text)

    def test_not_during_a_run(self) -> None:
        with self.s.idle():
            for args in (["update"], ["rollback", "HEAD"], ["rollback", "--old-install"]):
                (self.s.units / "claude-queue.timer").write_text("")
                code, text = self.do(*args)
                self.assertEqual(code, 1)
                self.assertIn("a run is in progress", text)

    def test_the_units_follow_the_code(self) -> None:
        for unit in ("agentdiner.service", "agent-dashboard.service"):
            (self.s.units / unit).write_text(self.s.unit_text(unit))
        self.assertIn(str(self.home), self.s.unit_text("agentdiner.service"))
        self.enabled = {"agent-dashboard.service"}
        with open(self.sources["app"] / "runner/systemd/agentdiner.service", "a") as f:
            f.write("# new\n")
        self.commit("app", "three")
        self.do("update")
        self.assertEqual(self.s.stale_units(), [])
        self.assertTrue((self.s.units / "agentdiner.service").read_text().endswith("# new\n"))
        self.assertFalse((self.s.units / "agentdiner.timer").exists())  # it wasn't installed
        self.assertIn("daemon-reload", self.calls)
        self.assertIn("restart agent-dashboard.service", self.calls)

    def test_back_to_a_version_from_before_a_rename(self) -> None:
        """Its units have other names. The installed ones stay, and still start the code in <home>/app."""
        (self.s.units / "agentdiner.service").write_text("installed\n")
        (self.s.app / "runner/systemd/agentdiner.service").unlink()
        self.assertEqual(self.s.stale_units(), [])

    def test_the_old_install(self) -> None:
        self.assertIn("no claude-queue.timer", self.do("rollback", "--old-install")[1])
        for unit in ("agentdiner.timer", "agent-dashboard.service", *A.OLD_UNITS):
            (self.s.units / unit).write_text("")
        self.enabled = {"agentdiner.timer", "agent-dashboard.service"}
        code, text = self.do("rollback", "--old-install")
        self.assertEqual((code, self.enabled), (0, set(A.OLD_UNITS)), text)


class GitHub:
    """What the bot sees of GitHub: `repos` maps a name to (private, may push); `invited` are the ones to accept."""

    def __init__(self) -> None:
        self.repos: dict[str, tuple[bool, bool]] = {}
        self.invited: dict[str, int] = {}
        self.scopes: list[str] | None = ["repo"]
        self.issues: list[dict] = []

    def bot_account(self, token: str) -> tuple[dict, list[str] | None, str]:
        return ({"login": "my-bot", "id": 7}, self.scopes, "") if token == TOKEN else ({}, None, "Bad credentials")

    def api(self, *args: str, token: str = "") -> tuple[Any, str]:
        path = args[-1].partition("?")[0]
        if path == "user/repository_invitations":
            return [{"id": n, "repository": {"full_name": r}} for r, n in self.invited.items()], ""
        if args[0] == "--method":
            repo = next(r for r, n in self.invited.items() if path.endswith(f"/{n}"))
            del self.invited[repo]
            self.repos[repo.lower()] = (True, True)
            return {}, ""
        if path.endswith("/issues"):
            return self.issues, ""
        private, push = self.repos.get(path.removeprefix("repos/").lower(), (True, None))
        return (None, "HTTP 404") if push is None else ({"private": private, "permissions": {"push": push}}, "")


class SetupTests(test_instance.Folders):
    ANSWERS = ("me", "", "me/web", "npm ci", "npm test", "", "Tue 23:00 Nowhere", "Tue 23:00 Europe/Berlin", "y", "n")

    def setUp(self) -> None:
        super().setUp()
        for name in ("state", "secrets", "queue"):
            (self.home / name).rmdir()
        self.app.rmdir()
        self.app.symlink_to(ROOT)
        self.origin = self.home / "origin.git"
        git(self.home, "init", "--quiet", "--bare", "-b", "main", str(self.origin))
        self.s = A.Server(self.home)
        self.s.units = self.home / "units"
        self.github = GitHub()
        self.github.invited = {"Me/My-Queue": 1, "me/web": 2}
        self.scripts: list[str] = []
        self.failing = ""
        real = A.Server.git

        def with_origin(s: Any, folder: Path, *args: str) -> Any:
            url = "https://github.com/me/my-queue.git"
            return real(s, folder, *(str(self.origin) if a == url else a for a in args))

        for name, value in (
            ("git", with_origin),
            ("api", lambda _, *a, **k: self.github.api(*a, **k)),
            ("bot_account", lambda _, token: self.github.bot_account(token)),
            ("script", self.script),
            ("systemctl", lambda *_: ""),
        ):
            self.enterContext(mock.patch.object(A.Server, name, value))
        # app/ is this checkout, which may itself be at a release
        self.cloned = self.enterContext(mock.patch.object(A.Server, "cloned_channel", return_value="main"))
        self.enterContext(mock.patch.object(A, "system_checks", return_value=[]))
        self.enterContext(mock.patch.object(A.Path, "home", return_value=self.home / "user"))
        self.doctor = self.enterContext(mock.patch.object(A, "doctor", return_value=0))

    def script(self, name: str, *args: str) -> int:
        self.scripts.append(" ".join([name, *args]))
        if name == "install.sh":
            self.s.units.mkdir(exist_ok=True)
            (self.s.units / "agentdiner.timer").write_text("")
        return int(name == self.failing)

    def setup_(self, *answers: str) -> tuple[int, str]:
        """Run setup. The login file appears when it waits for it, as the owner writes it in another shell."""
        left, out = list(answers), io.StringIO()

        def answer(question: str = "") -> str:
            out.write(question)
            if question.startswith("Press Enter"):
                if "claude setup-token" in out.getvalue():
                    (self.s.secrets / "claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n")
                    return ""
                raise KeyboardInterrupt
            return left.pop(0)

        env = {"CLAUDE_RUNNER_HOME": str(self.home)}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            with (
                mock.patch("builtins.input", answer),
                mock.patch.object(A.getpass, "getpass", side_effect=["wrong", TOKEN]),
                mock.patch.object(A, "Server", return_value=self.s),
                mock.patch.object(A, "own_address", return_value="192.168.1.10"),
            ):
                code = A.main(["setup"])
        self.assertEqual(left, [], out.getvalue())
        return code, out.getvalue()

    def files(self) -> list[str]:
        return git(self.origin, "ls-tree", "-r", "--name-only", "main").splitlines()

    def test_a_new_server(self) -> None:
        code, text = self.setup_(*self.ANSWERS, "")
        self.assertEqual(code, 0, text)
        self.assertNotIn(TOKEN, text)
        self.assertEqual(self.github.invited, {})
        cfg = tomllib.loads(git(self.origin, "show", "main:config.toml"))
        self.assertEqual(cfg["github"]["owner"], "me")
        self.assertEqual((cfg["github"]["bot"], cfg["github"]["queue_repo"]), ("my-bot", "me/my-queue"))
        self.assertEqual(cfg["cli"]["claude"]["window"]["reset"], "Tue 23:00 Europe/Berlin")
        self.assertEqual(cfg["container"]["extras"], ["browser"])
        self.assertEqual(set(cfg["automerge"]["levels"].values()), {"off"})
        self.assertIn("memory/PREFERENCES.md", self.files())
        self.assertIn(".github/ISSUE_TEMPLATE/code.yml", self.files())
        who = git(self.origin, "log", "-1", "--format=%an <%ae>", "main")
        self.assertEqual(who, "my-bot <7+my-bot@users.noreply.github.com>")
        self.assertEqual(self.s.config()["preview"]["host"], "192.168.1.10")
        self.assertEqual(self.s.config()["self"]["channel"], "main")
        self.assertIn("follows agentdiner's channel main", text)
        self.assertEqual((self.s.secrets.stat().st_mode & 0o777, self.s.token()), (0o700, TOKEN))
        self.assertIsNone(tasks.store_problem(cfg, self.s.state))
        self.assertTrue(A.R.pause_reason((self.home / "PAUSE").read_text(), A.dt.date(2099, 1, 1)))
        self.assertEqual(self.scripts[-1], "install.sh me/my-queue --enable-timer")
        self.assertIn("The queue is paused", text)
        self.assertTrue((self.home / "user/.local/bin/agentdiner").is_symlink())

    def test_a_clone_of_a_release(self) -> None:
        for channel in ("test", "stable"):
            with self.subTest(channel):
                self.cloned.return_value = channel
                (self.home / "local.toml").unlink(missing_ok=True)
                code, text = self.setup_(*(self.ANSWERS if channel == "test" else ()), "")
                self.assertEqual(code, 0, text)
                self.assertEqual(self.s.config()["self"]["channel"], channel)

    def test_again(self) -> None:
        self.setup_(*self.ANSWERS, "")
        (self.home / "PAUSE").unlink()
        head = git(self.origin, "rev-parse", "main")
        code, text = self.setup_()  # asks nothing
        self.assertEqual(code, 0, text)
        self.assertFalse((self.home / "PAUSE").exists())
        self.assertEqual(git(self.origin, "rev-parse", "main"), head)

    def test_it_goes_on_where_it_stopped(self) -> None:
        invited, self.github.invited = self.github.invited, {}
        code, text = self.setup_("me", "")
        self.assertEqual(code, 1)
        self.assertIn("Not yet: the bot can't reach me/my-queue", text)
        self.github.invited = invited
        self.failing = "install.sh"
        self.assertEqual(self.setup_(*self.ANSWERS, "")[0], 1)
        self.failing = ""
        self.assertEqual(self.setup_()[0], 0)
        self.assertTrue((self.home / "PAUSE").exists())

    def test_a_public_queue_repo_is_refused(self) -> None:
        self.github.invited = {}
        self.github.repos["me/my-queue"] = (False, True)
        self.assertIn("make it private", self.setup_("me", "")[1])
        self.assertFalse((self.home / "queue").exists())

    def test_the_owner_is_not_the_bot(self) -> None:
        self.github.invited = {}
        self.assertIn("That is the bot", self.setup_("My-Bot", "me", "")[1])

    def test_a_repo_that_has_settings_is_only_cloned(self) -> None:
        self.setup_(*self.ANSWERS, "")
        head = git(self.origin, "rev-parse", "main")
        shutil.rmtree(self.home / "queue")
        self.assertEqual(self.setup_("me", "")[0], 0)
        self.assertEqual(git(self.origin, "rev-parse", "main"), head)

    def test_tasks_on_github_are_not_left_behind(self) -> None:
        self.github.issues = [{"number": 1}]
        text = self.setup_(*self.ANSWERS, "")[1]
        self.assertIn("migrate-to-local.sh", text)
        self.assertFalse((self.s.state / tasks.DB_FILE).exists())


class ChannelTests(test_instance.Folders):
    """Setup follows the channel that app/ was cloned from, so that the first run doesn't change the code under it."""

    def setUp(self) -> None:
        super().setUp()
        self.app.rmdir()
        self.origin = self.home / "origin"
        git(self.home, "init", "--quiet", "-b", "main", str(self.origin))
        git(self.origin, "commit", "--quiet", "--allow-empty", "-m", "one")

    def channel(self, *args: str) -> str:
        git(self.home, "clone", "--quiet", *args, str(self.origin), str(self.app))
        return A.Server(self.home).cloned_channel()

    def test_before_the_first_release(self) -> None:
        self.assertEqual(self.channel(), "main")

    def test_a_clone_of_main(self) -> None:
        git(self.origin, "tag", "stable")  # the same commit: main still moves on from here
        self.assertEqual(self.channel(), "main")

    def test_a_clone_of_stable(self) -> None:
        git(self.origin, "tag", "stable")
        git(self.origin, "commit", "--quiet", "--allow-empty", "-m", "two")
        self.assertEqual(self.channel("--branch", "stable"), "stable")

    def test_a_clone_of_test(self) -> None:
        git(self.origin, "tag", "stable")
        git(self.origin, "commit", "--quiet", "--allow-empty", "-m", "two")
        git(self.origin, "tag", "test")
        git(self.origin, "commit", "--quiet", "--allow-empty", "-m", "three")
        self.assertEqual(self.channel("--branch", "test"), "test")

    def test_a_clone_of_another_tag(self) -> None:
        git(self.origin, "tag", "stable")
        git(self.origin, "commit", "--quiet", "--allow-empty", "-m", "two")
        git(self.origin, "tag", "edge")
        self.assertEqual(self.channel("--branch", "edge"), "main")


class DoctorTests(test_instance.Folders):
    def setUp(self) -> None:
        super().setUp()
        self.s = A.Server(self.home)
        self.s.units = self.home / "units"
        self.s.units.mkdir()
        self.s.secrets.chmod(0o700)
        A.write_secret(self.s.secrets / "gh-bot.env", f"GH_TOKEN={TOKEN}\n")
        self.github = GitHub()
        self.github.repos = {"me/queue": (True, True), "me/web": (False, True)}
        self.cfg = {"github": {"owner": "me", "bot": "my-bot", "queue_repo": "me/queue"}}
        (self.queue / "repos.toml").write_text('[repo."me/web"]\n[repo."me/off"]\nenabled = false\n')
        self.enterContext(mock.patch.object(A.Server, "api", lambda _, *a, **k: self.github.api(*a, **k)))
        self.enterContext(mock.patch.object(A.Server, "bot_account", lambda _, token: self.github.bot_account(token)))

    def levels(self, checks: list[A.Check]) -> list[str]:
        return [c.level for c in checks]

    def test_github(self) -> None:
        self.assertEqual(self.levels(A.github_checks(self.s, self.cfg)), ["ok", "ok"])
        self.github.repos["me/web"] = (False, False)
        self.github.scopes = ["repo", "delete_repo"]
        self.assertEqual(self.levels(A.github_checks(self.s, self.cfg)), ["warn", "fail"])
        self.github.invited = {"Me/Web": 3}
        self.assertIn("hasn't accepted", A.github_checks(self.s, self.cfg)[-1].text)
        self.cfg["github"]["bot"] = "other"
        self.assertIn("belongs to my-bot", A.github_checks(self.s, self.cfg)[1].text)

    def test_scopes(self) -> None:
        self.assertEqual([A.scope_check(s).level for s in (None, [], ["repo"])], ["warn", "fail", "ok"])

    def test_logins(self) -> None:
        file = self.s.secrets / "claude.env"
        for text, level in (
            ("CLAUDE_CODE_OAUTH_TOKEN=\n", "fail"),
            ("CLAUDE_CODE_OAUTH_TOKEN=x\n", "ok"),
            ("CLAUDE_CODE_OAUTH_TOKEN=x\nANTHROPIC_API_KEY=y\n", "fail"),
        ):
            file.write_text(text)
            self.assertEqual(self.levels(A.login_checks(self.s, {})), [level], text)
        cfg = {"cli": {"claude": {"auth": "api_key"}, "nope": {}}}
        self.assertEqual(self.levels(A.login_checks(self.s, cfg)), ["fail", "fail"])

    def test_log_in_to_another_cli(self) -> None:
        cfg = {"cli": {"claude": {}, "codex": {"version": "1.0", "model": "m"}}, "container": {"image": "img"}}
        login = {"tokens": {"access_token": "a", "refresh_token": "r"}}
        wait = self.s.state / "cooldown-codex.json"
        ran: list[list[str]] = []

        def podman(cmd: list[str], **_: Any) -> Any:
            ran.append(cmd)
            home = Path(next(a for a in cmd if a.endswith(":Z")).split(":")[0])
            if saves:
                (home / "auth.json").write_text(json.dumps(login))
            return subprocess.CompletedProcess(cmd, code)

        out = io.StringIO()
        with (
            mock.patch.object(A.Server, "config", lambda _: cfg),
            mock.patch.object(A.Server, "script", return_value=0),
            mock.patch.object(A.subprocess, "run", podman),
            mock.patch.object(A, "system_checks", return_value=[]),  # for the report at the end
            contextlib.redirect_stdout(out),
        ):
            for name, why in (
                ("nope", "isn't supported"),
                ("claude", "claude setup-token"),
                ("agy", "needs its section"),
            ):
                with self.assertRaisesRegex(A.Stop, why):
                    A.login(self.s, name)
            self.assertEqual(ran, [])
            for saves, code, why in ((False, 1, "ended with an error"), (False, 0, "saved no login")):
                with self.assertRaisesRegex(A.Stop, why):
                    A.login(self.s, "codex")
            saves, code = True, 0
            for reason, stays in (("session usage limit", True), (A.clis.routing.LOGIN_ENDED, False)):
                wait.write_text(json.dumps({"until": "2030-01-01T00:00:00+00:00", "reason": reason}))
                self.assertEqual(A.login(self.s, "codex"), 0)
                self.assertIs(wait.exists(), stays)
        self.assertEqual(ran[-1][-4:], ["img", "codex", "login", "--device-auth"])
        kept = json.loads((self.s.state / "health.json").read_text())  # the dashboard knows of it at once
        self.assertGreater(kept["logins"]["codex"]["changed"], 0)
        self.assertNotIn("codex", [p["cli"] for p in kept["problems"]])
        folder = self.s.secrets / "codex"
        self.assertEqual([p.name for p in folder.iterdir()], ["login.json"])
        self.assertEqual(json.loads((folder / "login.json").read_text()), login)

    def test_secrets_others_can_read(self) -> None:
        self.assertEqual(self.levels(A.secret_checks(self.s)), ["ok"])
        (self.s.secrets / "gh-bot.env").chmod(0o644)
        self.assertIn("chmod 600", A.secret_checks(self.s)[0].hint)

    def test_a_damaged_database(self) -> None:
        self.assertEqual(self.levels(A.store_checks(self.s, {})), ["ok"])
        with contextlib.closing(sqlite3.connect(self.s.state / "metrics.db")) as db:
            db.execute("CREATE TABLE x (y)")
        self.assertEqual(self.levels(A.store_checks(self.s, {})), ["ok"])
        (self.s.state / "metrics.db").write_text("not a database " * 100)
        self.assertEqual(self.levels(A.store_checks(self.s, {})), ["fail"])

    def test_both_timers_on(self) -> None:
        on = {"agentdiner.timer", "claude-queue.timer"}
        with mock.patch.object(A.Server, "on", lambda _, unit: unit in on), mock.patch.object(A.Server, "systemctl"):
            A.Server.systemctl.return_value = "success"  # type: ignore[attr-defined]
            (self.home / "PAUSE").write_text("")
            checks = A.service_checks(self.s)
        self.assertIn("claude-queue.timer", next(c.text for c in checks if c.level == "fail"))
        self.assertTrue(any("paused" in c.text for c in checks))

    def report(self, public: bool) -> str:
        out = io.StringIO()
        with mock.patch.object(A, "system_checks", return_value=[]), contextlib.redirect_stdout(out):
            self.assertEqual(A.doctor(self.s, public), 1)
        return out.getvalue()

    def test_one_broken_check_does_not_hide_the_others(self) -> None:
        (self.queue / "config.toml").write_text(test_instance.CONFIG)
        with mock.patch.object(A, "code_checks", side_effect=ValueError("boom")):
            text = self.report(False)
        self.assertIn("a check broke: ValueError: boom", text)
        self.assertIn("the tasks can", text)

    def test_public_hides_names(self) -> None:
        cfg = '[github]\nowner = "me"\nbot = "my-bot"\nqueue_repo = "me/queue-x"\n'
        (self.queue / "config.toml").write_text(cfg)
        (self.home / "local.toml").write_text('[preview]\nhost = "192.168.1.10"\n')
        self.github.repos = {}
        text = self.report(True)
        self.assertIn("the bot can't reach <repo 1>", text)
        self.assertIn("the bot can't reach <queue repo>", text)
        for name in ("me/", "queue-x", "my-bot"):
            self.assertNotIn(name, text)
        self.assertIn("me/queue-x", self.report(False))
        hide = A.hider(self.s, self.s.config())
        self.assertEqual(hide("http://192.168.1.10:1 by Me, some"), "http://<address>:1 by <owner>, some")

    def test_public_warns_when_it_can_not_hide(self) -> None:
        (self.queue / "config.toml").write_text(test_instance.CONFIG)
        (self.queue / "repos.toml").write_text("broken")
        self.assertIn("names aren't hidden", self.report(True))


class SystemTests(unittest.TestCase):
    def test_podman(self) -> None:
        def info(version: str, rootless: str) -> Any:
            text = f'{{"version": {{"Version": "{version}"}}, "host": {{"security": {{"rootless": {rootless}}}}}}}'
            return mock.patch.object(A, "sh", return_value=subprocess.CompletedProcess([], 0, text, ""))

        for version, rootless, need, level in (
            ("5.4.0", "true", 0, "ok"),
            ("5.4.0", "true", 10**6, "fail"),
            ("4.2.1", "true", 0, "fail"),
            ("5.4.0", "false", 0, "fail"),
        ):
            with info(version, rootless):
                self.assertEqual(A._podman_checks(need)[-1].level, level, (version, rootless, need))

    @unittest.skipUnless(sys.platform == "linux", "asks Linux")
    def test_a_check_never_breaks(self) -> None:
        self.assertTrue(A.system_checks(0))

    def test_a_missing_dbus_session_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as run:
            missing = A._bus_check(Path(run), "me")
            self.assertEqual(missing.level, "fail")
            self.assertIn("dbus-user-session", missing.hint)
            (Path(run) / "bus").touch()
            self.assertEqual(A._bus_check(Path(run), "me").level, "ok")

    def test_windows_within_reach_is_named(self) -> None:
        off = "[boot]\nsystemd=true\n[automount]\nenabled=false\n[interop]\nenabled=false # no .exe\n"
        for text, level, reach in (
            (off, "ok", ""),
            (off.replace("enabled=false\n", "enabled = true\n"), "warn", "Windows' drives"),
            ("[automount]\nenabled=False\n", "warn", "Windows' programs"),
            ("no section", "warn", "Windows' drives and programs"),
            (None, "warn", "Windows' drives and programs"),
        ):
            with self.subTest(text), tempfile.TemporaryDirectory() as d:
                conf = Path(d) / "wsl.conf"
                if text is not None:
                    conf.write_text(text)
                got = A._wsl_check(conf)
                self.assertEqual(got.level, level)
                self.assertTrue(got.text.endswith(reach), got.text)

    def test_the_bots_account(self) -> None:
        head = "HTTP/2.0 200 OK\r\nX-Oauth-Scopes: repo, workflow\r\n\r\n"
        answer = subprocess.CompletedProcess([], 0, head + '{"login": "b", "id": 1}', "")
        with mock.patch.object(A, "sh", return_value=answer):
            account, scopes, problem = A.Server(Path("/x")).bot_account("t")
        self.assertEqual((account["login"], scopes, problem), ("b", ["repo", "workflow"], ""))


if __name__ == "__main__":
    unittest.main()
