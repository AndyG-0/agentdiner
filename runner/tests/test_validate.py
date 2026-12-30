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
        for rule in ["Bash", "Bash(*)", "Bash(gh *)", "Bash(gh)", "Bash(git push origin x)", "Bash(curl*)",
                     "Bash(wget https://x)", "Bash(git config *)", "Bash(sudo apt *)", "Bash(ssh host)"]:
            with self.subTest(rule=rule):
                self.assertEqual(len(self.problems([rule])), 1)

    def test_malformed_rules_fail(self):
        self.assertEqual(len(self.problems(["npm ci"])), 1)
        self.assertEqual(len(self.problems("Bash(npm ci)")), 1)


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


class PriorityTests(unittest.TestCase):
    def problems(self, value):
        toml = (validate.INSTANCE / "repos.toml").read_text() + f'\n[repo."o/x"]\npriority = {value}\n'
        with tempfile.TemporaryDirectory() as d:
            for name in ("MAINTENANCE.md", "STANDARDS.md"):
                (Path(d) / name).write_text((validate.ROOT / name).read_text())
            (Path(d) / "repos.toml").write_text(toml)
            validate.errors.clear()
            with mock.patch.multiple(validate, ROOT=Path(d), INSTANCE=Path(d)):
                validate.check_repos({})
        return [e for e in validate.errors if "priority" in e]

    def test_range_and_type(self):
        for ok in ("1", "50", "99"):
            self.assertEqual(self.problems(ok), [])
        for bad in ("0", "100", "true", '"high"', "1.5"):
            self.assertEqual(len(self.problems(bad)), 1, bad)


class AutoMergeLevelTests(unittest.TestCase):
    ITEMS = [validate.runner.MaintItem("deps-audit", 7, "pr", ""), validate.runner.MaintItem("code-smells", 30, "report", "")]

    def problems(self, levels):
        validate.errors.clear()
        validate.check_levels("t", "auto_merge", levels, self.ITEMS)
        return list(validate.errors)

    def test_levels(self):
        self.assertEqual(self.problems({"features": "off", "bugs": "trivial", "proposals": "med", "maintenance": "high",
                                        "deps-audit": "medium"}), [])
        for bad, why in (({"feature": "low"}, "unknown key"), ({"features": "lowish"}, "must be one of"),
                         ({"features": True}, "must be one of"), ({"features": ["low"]}, "must be one of"),
                         ({"code-smells": "low"}, "only reports")):
            with self.subTest(bad=bad):
                found = self.problems(bad)
                self.assertEqual(len(found), 1)
                self.assertIn(why, found[0])


class ModelTests(unittest.TestCase):
    def test_models(self):
        items = AutoMergeLevelTests.ITEMS
        for models, why in (({}, None), ({"proposal": "sonnet", "deps-audit": "claude-sonnet-5-5"}, None),
                            ({"code": "opus[1m]"}, None), ({"deps-adit": "sonnet"}, "unknown key"),
                            ({"code": ""}, "must be a model"), ({"code": 5}, "must be a model"),
                            ({"code": "--verbose"}, "must be a model"), ("sonnet", "must be a table")):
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
