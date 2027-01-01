"""The code (<home>/app) and an owner's settings (<home>/queue, the instance) are two checkouts."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "runner" / "bin"))
import runner  # noqa: E402

APP, INSTANCE = "someone/agentdiner", "octo-owner/queue"
OWNER_FILES = (
    "prompts/system.md",
    "prompts/task-code.md",
    "runner/bin/runner.py",
    "runner/container/settings.json",
    "runner/systemd/agentdiner.service",
    "scripts/validate.py",
    ".github/workflows/ci.yml",
    "MAINTENANCE.md",
    "config.toml",
    "repos.toml",
)
CONFIG = f"""
[github]
owner = "octo-owner"
bot = "octo-bot"
queue_repo = "{INSTANCE}"
"""


def git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    p = subprocess.run(["git", "-C", folder, *who, *args], capture_output=True, text=True, check=True)
    return p.stdout.strip()


class Folders(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.home, True)
        for name in ("app", "queue", "state", "secrets"):
            (self.home / name).mkdir()
        self.app, self.queue = self.home / "app", self.home / "queue"

    def runner(self, config: str = CONFIG, origin: str = f"https://github.com/{APP}.git") -> Any:
        for name in ("MAINTENANCE.md", "STANDARDS.md"):
            shutil.copy(ROOT / name, self.app / name)
        (self.queue / "config.toml").write_text(config)
        (self.queue / "repos.toml").write_text("")
        r: Any = runner.Runner.__new__(runner.Runner)
        r.home, r.queue, r.app, r.state, r.readonly = self.home, self.queue, self.app, self.home / "state", False
        with mock.patch.object(runner, "run", return_value=argparse.Namespace(stdout=origin + "\n")):
            r.load_config()
        return r


class SettingsTests(Folders):
    def test_code_comes_from_the_checkout_that_runs(self) -> None:
        self.assertEqual(runner.Runner.app, ROOT)

    def test_the_dashboards_switches_go_before_config_toml(self) -> None:
        (self.home / "state/cli-switches.json").write_text('{"claude": false}')
        r = self.runner()
        r.lane = runner.LOCAL_LANE
        self.assertEqual(r.blocked("claude", runner.utcnow()), "Claude is off")
        self.assertIsNotNone(r.cooling_down(runner.utcnow()))  # no CLI is on, so nothing runs
        (self.home / "state/cli-switches.json").unlink()
        self.assertTrue(self.runner().setup("claude").enabled)

    def test_the_instance_may_have_its_own_lists(self) -> None:
        r = self.runner()
        self.assertGreater(len(r.items), 3)
        self.assertGreater(len(r.standards), 3)
        (self.queue / "MAINTENANCE.md").write_text("## mine\ncadence: 7d\nmode: pr\n\nDo it.\n")
        r = self.runner()
        self.assertEqual([i.id for i in r.items], ["mine"])
        self.assertGreater(len(r.standards), 3)  # one file of its own doesn't hide the other default

    def test_templates(self) -> None:
        r = self.runner()
        (self.app / "both.sh").write_text("from the app\n")
        (self.queue / "both.sh").write_text("an old copy\n")
        (self.queue / "own.sh").write_text("from the instance\n")
        (self.home / "secret.sh").write_text("secret\n")
        gap = mock.Mock(templates=["both.sh", "own.sh", "../secret.sh", "missing.sh"])
        text = r.std_template(gap)
        self.assertIn("from the app", text)
        self.assertIn("from the instance", text)
        self.assertNotIn("an old copy", text)
        self.assertNotIn("secret", text)


class GuardrailTests(Folders):
    def test_github_repo(self) -> None:
        for url in (
            "https://github.com/Someone/AgentDiner.git",
            "https://github.com/someone/agentdiner",
            "https://token@github.com/someone/agentdiner.git/",
            "git@github.com:someone/agentdiner.git",
            "ssh://git@github.com/someone/agentdiner.git",
        ):
            self.assertEqual(runner.github_repo(url + "\n"), APP, url)
        for url in (
            "",
            "/srv/git/agentdiner.git",
            "https://example.com/github.com/a/b",
            "https://github.com.evil.io/a/b",
        ):
            self.assertEqual(runner.github_repo(url), "", url)

    def test_both_repos_are_protected(self) -> None:
        r = self.runner()
        for path in OWNER_FILES:
            for repo in (APP, "Someone/AgentDiner", INSTANCE, "Octo-Owner/Queue"):
                self.assertTrue(r.owner_only(repo, path), (repo, path))
            self.assertFalse(r.owner_only("octo-owner/webapp", path), path)
        for repo in (APP, INSTANCE):
            self.assertFalse(r.owner_only(repo, "docs/manual.md"), repo)

    def test_a_wrong_setting_does_not_unprotect_the_deployed_repo(self) -> None:
        r = self.runner(CONFIG + '[self]\nrepo = "octo-owner/Fork"\n')
        self.assertEqual(r.app_repos, {APP, "octo-owner/fork"})

    def test_the_setting_counts_when_the_origin_is_not_on_github(self) -> None:
        r = self.runner(CONFIG + f'[self]\nrepo = "{APP}"\n', origin="/srv/git/agentdiner.git")
        self.assertTrue(r.owner_only(APP, "runner/bin/runner.py"))

    def test_an_unknown_origin_is_said(self) -> None:
        with self.assertLogs(runner.log, "WARNING") as logs:
            r = self.runner(origin="")
        self.assertIn("[self] repo", logs.output[0])
        self.assertTrue(r.owner_only(INSTANCE, "config.toml"))

    def test_memory_is_the_instances(self) -> None:
        r = self.runner()
        self.assertTrue(r.is_memory(INSTANCE, "memory/LESSONS.md"))
        self.assertFalse(r.is_memory(APP, "memory/LESSONS.md"))
        self.assertTrue(r.is_memory_pr(INSTANCE, "agent/memory-1"))
        self.assertFalse(r.is_memory_pr(APP, "agent/memory-1"))

    def test_the_warning_on_a_pr(self) -> None:
        r = self.runner()
        self.assertIn("own settings", r.own_pr_warning(INSTANCE))
        self.assertIn("own code", r.own_pr_warning(APP))
        self.assertIn("pulls `main`", r.own_pr_warning(APP))
        r.cfg["self"] = {"channel": "stable"}
        self.assertIn("`stable` channel", r.own_pr_warning(APP))


class PullTests(Folders):
    def pulled(self, r: Any, code: int = 0) -> list[Path]:
        r.git_auth = mock.Mock(return_value=argparse.Namespace(returncode=code))
        r.pull_queue()
        return [call.args[1] for call in r.git_auth.call_args_list]

    def test_between_tasks(self) -> None:
        r = self.runner()
        self.assertEqual(self.pulled(r), [self.queue, self.app])
        self.assertTrue((r.state / runner.LAST_PULL_FILE).exists())
        r.cfg["self"] = {"channel": "stable"}  # a tag is checked out by run-queue.sh
        self.assertEqual(self.pulled(r), [self.queue])

    def test_a_failed_pull_is_not_recorded(self) -> None:
        r = self.runner()
        self.pulled(r, code=1)
        self.assertFalse((r.state / runner.LAST_PULL_FILE).exists())

    def test_a_working_copy_somewhere_else_is_left_alone(self) -> None:
        r = self.runner()
        r.app = ROOT
        self.assertEqual(self.pulled(r), [self.queue])


class Checkouts(Folders):
    """run-queue.sh with real checkouts, and stand-ins for what it starts."""

    def setUp(self) -> None:
        super().setUp()
        (self.home / "secrets/gh-bot.env").write_text("GH_TOKEN=t\n")
        self.sources = {name: self.home / "src" / name for name in ("app", "queue")}
        for name, source in self.sources.items():
            (source / "runner/bin").mkdir(parents=True)
            git(source, "init", "--quiet", "-b", "main")
            for script in ("build-image.sh", "runner.py"):
                # The instance's old copies, which must never run
                (source / "runner/bin" / script).write_text(f'print("{name}")\n' if script == "runner.py" else "")
                (source / "runner/bin" / script).chmod(0o755)
            self.commit(name, "one")
            shutil.rmtree(self.home / name)
            git(self.home, "clone", "--quiet", str(source), name)
        git(self.sources["app"], "tag", "stable")

    def commit(self, name: str, text: str) -> None:
        (self.sources[name] / "version").write_text(text)
        git(self.sources[name], "add", ".")
        git(self.sources[name], "commit", "--quiet", "-m", text)

    def start(self) -> subprocess.CompletedProcess:
        env = {**os.environ, "CLAUDE_RUNNER_HOME": str(self.home)}
        script = ROOT / "runner/bin/run-queue.sh"
        p = subprocess.run(["bash", script, "--dry-run"], capture_output=True, text=True, env=env)
        self.assertEqual((p.returncode, p.stdout), (0, "app\n"), p.stderr)
        return p

    def versions(self) -> tuple[str, str]:
        return (self.app / "version").read_text(), (self.queue / "version").read_text()


class RunQueueTests(Checkouts):
    def test_both_follow_main(self) -> None:
        self.commit("app", "two")
        self.commit("queue", "three")
        self.assertNotIn("warning: updating", self.start().stderr)
        self.assertEqual(self.versions(), ("two", "three"))
        self.assertTrue((self.home / "state/last-pull").exists())

    def test_a_channel_is_only_for_the_code(self) -> None:
        self.commit("app", "two")
        self.commit("queue", "three")
        (self.home / "local.toml").write_text('[self]\nchannel = "stable"\n')
        self.start()
        self.assertEqual(self.versions(), ("one", "three"))
        (self.home / "local.toml").unlink()  # and back
        self.start()
        self.assertEqual(self.versions(), ("two", "three"))

    def test_each_channel_follows_its_tag(self) -> None:
        for channel in ("test", "edge"):  # `stable` is at "one"
            self.commit("app", channel)
            git(self.sources["app"], "tag", channel)
        self.commit("app", "newest")
        versions = {"main": "newest", "edge": "edge", "test": "test", "stable": "one"}
        self.assertEqual(tuple(versions), runner.SELF_CHANNELS)  # the settings check allows the same ones
        for channel, version in versions.items():
            (self.home / "local.toml").write_text(f'[self]\nchannel = "{channel}"\n')
            self.start()
            self.assertEqual(self.versions()[0], version)

    def test_an_update_that_fails_does_not_stop_the_run(self) -> None:
        self.commit("queue", "three")
        shutil.rmtree(self.sources["app"])
        self.assertIn(f"warning: updating {self.app}", self.start().stderr)
        self.assertEqual(self.versions(), ("one", "three"))
        self.assertFalse((self.home / "state/last-pull").exists())


if __name__ == "__main__":
    unittest.main()
