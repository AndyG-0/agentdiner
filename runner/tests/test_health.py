"""health.py: what is wrong on a runner, and the command that fixes it."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import admin as A
import clis
import health as H


class Hints(unittest.TestCase):
    def test_the_command_in_a_hint(self) -> None:
        for hint, want in (
            ("Run: chmod 600 x", ("Run this there:", "chmod 600 x")),
            ("See: tail -n 5 x", ("This shows why:", "tail -n 5 x")),
            ("As root: loginctl x", ("Run this there as root:", "loginctl x")),
            ("Make it anew:\n  a\n  b", ("Make it anew:", "a\nb")),
            (
                "Log in with `agentdiner login codex`.",
                ("Log in with `agentdiner login codex`.", "agentdiner login codex"),
            ),
            ("Free some space", ("Free some space", "")),
            ("", ("", "")),
        ):
            with self.subTest(hint):
                self.assertEqual(H.split(hint), want)

    def test_every_cli_has_a_command_for_its_login(self) -> None:
        for name, cli in clis.CLIS.items():
            with self.subTest(name):
                self.assertTrue(H.split(cli.login_help(Path("/x/secrets")))[1])


class Clean(unittest.TestCase):
    def test_whatever_a_worker_sends(self) -> None:
        said: object
        for said in (None, [], {"problems": 3, "logins": []}, {"problems": [1], "logins": {"claude": 1}}):
            with self.subTest(said):
                got = H.clean(said, 50)
                self.assertEqual((got["problems"], got["logins"]), ([], {}))
        problem = {"id": "../x", "cli": ["a"], "text": "a\x1b[31m\nb", "hint": None, "more": 1}
        got = H.clean({"problems": [problem] * 99, "logins": {"claude": {"age": 20}, "codex": {"age": None}}}, 50)
        self.assertEqual(len(got["problems"]), H.PROBLEMS_MAX)
        self.assertEqual(
            got["problems"][0], {"id": "machine", "cli": "", "text": "a [31m\nb", "hint": "", "command": ""}
        )
        self.assertEqual({c: r["changed"] for c, r in got["logins"].items()}, {"claude": 30, "codex": 0})
        self.assertLessEqual(len(H.plain("x" * 9999)), H.TEXT_MAX)


class Report(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        for d in ("secrets", "state", "queue"):
            (self.home / d).mkdir(mode=0o700)
        (self.home / "queue/config.toml").write_text("[cli.codex]\nenabled = true\n")
        self.enterContext(mock.patch.object(A, "system_checks", return_value=[A.ok("fine"), A.warn("so so")]))

    def test_a_login_that_is_missing(self) -> None:
        server = A.Server(self.home)
        report = A.health_report(server)
        found = {p["cli"]: p for p in report["problems"]}
        self.assertEqual(found["codex"]["id"], "login")
        self.assertEqual(found["codex"]["command"], f"{server.app}/agentdiner login codex")
        self.assertIsNone(report["logins"]["codex"]["age"])
        login = clis.CLIS["codex"].login_file(server.secrets)
        login.parent.mkdir(exist_ok=True)
        login.write_text('{"secret": "hush"}')
        report = A.health_report(server)
        self.assertLess(report["logins"]["codex"]["age"], 60)
        self.assertNotIn("hush", str(report))

    def test_a_check_that_breaks_hides_no_other(self) -> None:
        with mock.patch.object(A, "system_checks", side_effect=ValueError("odd")):
            found = A.health_report(A.Server(self.home))["problems"]
        self.assertIn("odd", found[0]["text"])
        self.assertIn("codex", [p["cli"] for p in found])


if __name__ == "__main__":
    unittest.main()
