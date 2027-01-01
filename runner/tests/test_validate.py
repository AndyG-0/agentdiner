"""Tests for scripts/validate.py: run with python3 -m unittest discover -s runner/tests"""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("validate", Path(__file__).parents[2] / "scripts" / "validate.py")
assert spec and spec.loader
validate = importlib.util.module_from_spec(spec)
sys.modules["validate"] = validate
spec.loader.exec_module(validate)


class RuleTests(unittest.TestCase):
    def problems(self, rules):
        validate.errors.clear()
        validate.check_rules("t", rules)
        return list(validate.errors)

    def test_normal_rules_pass(self):
        self.assertEqual(self.problems(["Bash(npm ci)", "Bash(uv *)", "Bash(ghost *)", "Read", "Bash(python3 *)"]), [])

    def test_dangerous_rules_fail(self):
        for rule in [
            "Bash",
            "Bash(*)",
            "Bash(gh *)",
            "Bash(gh)",
            "Bash(git push origin x)",
            "Bash(curl*)",
            "Bash(wget https://x)",
            "Bash(git config *)",
            "Bash(sudo apt *)",
            "Bash(ssh host)",
        ]:
            with self.subTest(rule=rule):
                self.assertEqual(len(self.problems([rule])), 1)

    def test_malformed_rules_fail(self):
        self.assertEqual(len(self.problems(["npm ci"])), 1)
        self.assertEqual(len(self.problems("Bash(npm ci)")), 1)


class EgressTests(unittest.TestCase):
    def problems(self, rules):
        validate.errors.clear()
        validate.check_egress("t", "allow", rules)
        return list(validate.errors)

    def test_rules(self):
        good = ["api.example.com", ".example.com", "example.com:8443", r"re:cdn\d+\.example\.com"]
        good += ["example.com/path", "read:.example.com", "github:octo-owner/webapp", "read:github:octo-owner"]
        self.assertEqual(self.problems(good), [])
        for rule in [
            "10.0.0.1",
            "Example.com",
            "https://example.com",
            "example.com/../a",
            "read:",
            "github:a/b/c",
            "*",
            "re:",
            "re:(",
            7,
        ]:
            with self.subTest(rule=rule):
                self.assertEqual(len(self.problems([rule])), 1)
        self.assertEqual(len(self.problems("example.com")), 1)


class SecretTests(unittest.TestCase):
    def test_paths(self):
        for p in ["secrets/gh-bot.env", ".env", "a/.env.local", "key.pem", "id_ed25519"]:
            self.assertRegex(p, validate.SECRET_PATH)
        for p in ["PAUSE.example", "runner/bin/runner.py", "environment.md"]:
            self.assertNotRegex(p, validate.SECRET_PATH)

    def test_text(self):
        self.assertRegex("token=ghp_" + "a" * 36, validate.SECRET_TEXT)
        self.assertRegex("sk-ant-oat01-" + "b" * 30, validate.SECRET_TEXT)
        self.assertNotRegex("GH_TOKEN=$GH_TOKEN", validate.SECRET_TEXT)


class ConfigTests(unittest.TestCase):
    NEW = (validate.INSTANCE / "config.toml").read_text()
    OLD = """[github]
owner = "octo-owner"
bot = "octo-bot"
queue_repo = "octo-owner/my-queue"
data_branch = "runner-data"
[window]
reset = "Tue 23:00 UTC"
hours = 48
[limits]
max_turns = 150
task_timeout_min = 90
[claude]
model = "opus"
claude_code_version = "2.1.348"
image = "localhost/agent:latest"
[claude.models]
lint-fix = "sonnet"
[container]
cpus = "2"
memory = "4g"
pids_limit = 1024
"""

    def problems(self, toml, repos=""):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "config.toml").write_text(toml)
            (Path(d) / "repos.toml").write_text(repos)
            validate.errors.clear()
            with mock.patch.object(validate, "INSTANCE", Path(d)):
                validate.check_repos(validate.check_config())
        return list(validate.errors)

    def test_both_forms_pass(self):
        self.assertEqual(self.problems(self.OLD), [])
        self.assertEqual(self.problems(self.NEW), [])

    def test_mistakes(self):
        for toml, old, new, says in (
            (self.OLD, 'reset = "Tue 23:00 UTC"\n', "", "[window] reset is missing"),
            (self.OLD, "hours = 48", "hours = 200", "[window] hours must be between"),
            (self.OLD, "2.1.348", "latest", "[claude] claude_code_version must be pinned"),
            (self.OLD, 'lint-fix = "sonnet"', 'cooking = "sonnet"', "[claude.models]: unknown key"),
            (self.NEW, 'version = "2.1.348"', 'version = "latest"', "[cli.claude] version must be pinned"),
            (self.NEW, "Tue 23:00 UTC", "Someday", "[cli.claude] window: reset"),
            (self.NEW, "hours = 48", "hours = 200", "[cli.claude] window: hours must be between"),
            (self.NEW, 'lint-fix = "sonnet"', 'cooking = "sonnet"', "[cli.claude] models: unknown key"),
            (self.NEW, 'order = ["claude"]', 'order = ["nope"]', "nope has no [cli.nope]"),
        ):
            with self.subTest(says):
                self.assertIn(old, toml)
                found = self.problems(toml.replace(old, new, 1))
                self.assertTrue(any(says in p for p in found), found)

    def test_runners(self):
        good = """[runners]
order = ["big-pc", "local"]
kinds = { research = "local", lint-fix = ["big-pc"] }
[runners.big-pc]
cpus = "8"
memory = "16g"
task_timeout_min = 120
"""
        self.assertEqual(self.problems(self.NEW + good), [])
        for old, new, says in (
            ('"local"]', '"big-pc"]', "has a name twice"),
            ('"local"]', '"My PC"]', "'My PC' is no name of a runner"),
            ("research", "cooking", "unknown kind or maintenance item cooking"),
            ("research", "chat", "chat always runs on the server"),
            ("[runners.big-pc]", "[runners.Big]", "[runners.Big] is no name"),
            ('"8"', "8", "cpus must be a number in quotes"),
            ('"16g"', '"lots"', "memory must be like"),
            ("= 120", "= 0", "task_timeout_min must be"),
            ("task_timeout_min", "timeout", "unknown key 'timeout'"),
        ):
            with self.subTest(says):
                found = self.problems(self.NEW + good.replace(old, new, 1))
                self.assertTrue(any(says in p for p in found), found)

    def test_a_model_server_of_your_own(self):
        good = """[cli.opencode]
auth = "none"
version = "1.19.6"
model = "ollama/some-model:latest"
server = { url = "http://192.0.2.10:11434/v1", context = 65536, output = 8192 }
task_timeout_min = 360
"""
        self.assertEqual(self.problems(self.NEW + good), [])
        for old, new, says in (
            ('"none"', '"subscription"', 'server is only for auth = "none"'),
            ('"none"', '"no"', "auth must be subscription, api_key or none"),
            ("[cli.opencode]", "[cli.codex]", "can't use a model server of your own"),
            ("server = {", "servers = {", "needs server = {"),
            ("http://192.0.2.10:11434/v1", "192.0.2.10:11434", "url must be like"),
            ("192.0.2.10:11434", "192.0.2.10:port", "url must be like"),
            ("192.0.2.10", "localhost", "the agent's container itself"),
            ("192.0.2.10", "127.0.0.1", "the agent's container itself"),
            ("//192", "//me:pw@192", "can't have a login"),
            ("context = 65536, ", "", "context can't be left out"),
            ("65536", "8192", "output must be less than context"),
            ("output", "outputs", "unknown key outputs"),
            ("ollama/", "", "each model must be like"),
            ("= 360", "= 1000", "task_timeout_min must be a number of minutes, at most 600"),
        ):
            with self.subTest(says):
                found = self.problems(self.NEW + good.replace(old, new, 1))
                self.assertTrue(any(says in p for p in found), found)

    def test_a_repo(self):
        entry = '[repo."o/x"]\ncli = ["claude"]\nreview = { cli = "claude", model = "opus" }\n'
        self.assertEqual(self.problems(self.NEW, entry), [])
        self.assertEqual(len(self.problems(self.NEW, entry.replace("claude", "nope", 1))), 1)


class PriorityTests(unittest.TestCase):
    def problems(self, value, key="priority"):
        toml = (validate.INSTANCE / "repos.toml").read_text() + f'\n[repo."o/x"]\n{key} = {value}\n'
        with tempfile.TemporaryDirectory() as d:
            for name in ("MAINTENANCE.md", "STANDARDS.md"):
                (Path(d) / name).write_text((validate.ROOT / name).read_text())
            (Path(d) / "repos.toml").write_text(toml)
            validate.errors.clear()
            with mock.patch.multiple(validate, ROOT=Path(d), INSTANCE=Path(d)):
                validate.check_repos({})
        return [e for e in validate.errors if key in e]

    def test_runners(self):
        for ok in ('"big-pc"', '["big-pc", "local"]'):
            self.assertEqual(self.problems(ok, "runner"), [])
        for bad in ("1", '"Big PC"', '["big-pc", 2]'):
            self.assertEqual(len(self.problems(bad, "runner")), 1, bad)

    def test_range_and_type(self):
        for ok in ("1", "50", "99"):
            self.assertEqual(self.problems(ok), [])
        for bad in ("0", "100", "true", '"high"', "1.5"):
            self.assertEqual(len(self.problems(bad)), 1, bad)


class AutoMergeLevelTests(unittest.TestCase):
    ITEMS = [
        validate.runner.MaintItem("deps-audit", 7, "pr", ""),
        validate.runner.MaintItem("code-smells", 30, "report", ""),
    ]

    def problems(self, levels):
        validate.errors.clear()
        validate.check_levels("t", "auto_merge", levels, self.ITEMS)
        return list(validate.errors)

    def test_levels(self):
        self.assertEqual(
            self.problems(
                {
                    "features": "off",
                    "bugs": "trivial",
                    "proposals": "med",
                    "maintenance": "high",
                    "deps-audit": "medium",
                }
            ),
            [],
        )
        for bad, why in (
            ({"feature": "low"}, "unknown key"),
            ({"features": "lowish"}, "must be one of"),
            ({"features": True}, "must be one of"),
            ({"features": ["low"]}, "must be one of"),
            ({"code-smells": "low"}, "only reports"),
        ):
            with self.subTest(bad=bad):
                found = self.problems(bad)
                self.assertEqual(len(found), 1)
                self.assertIn(why, found[0])


class ModelTests(unittest.TestCase):
    def test_models(self):
        items = AutoMergeLevelTests.ITEMS
        for models, why in (
            ({}, None),
            ({"proposal": "sonnet", "deps-audit": "claude-sonnet-5-5"}, None),
            ({"code": "opus[1m]"}, None),
            ({"deps-adit": "sonnet"}, "unknown key"),
            ({"code": ""}, "must be a model"),
            ({"code": 5}, "must be a model"),
            ({"code": "--verbose"}, "must be a model"),
            ("sonnet", "must be a table"),
        ):
            with self.subTest(models=models):
                validate.errors.clear()
                validate.check_models(models, items)
                self.assertEqual(len(validate.errors), 1 if why else 0)
                self.assertIn(why or "", "".join(validate.errors))


class RepoValidatesTest(unittest.TestCase):
    def test_this_repo_is_clean(self):
        validate.errors.clear()
        cfg = validate.check_config()
        validate.check_repos(cfg)
        validate.check_settings()
        validate.check_prompts()
        self.assertEqual(validate.errors, [])


if __name__ == "__main__":
    unittest.main()
