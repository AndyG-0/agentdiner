"""Tests for the CLI adapters (runner/bin/clis/): what each has to do, and Claude Code's exact commands."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_dashboard import D

R = D.R
clis = R.load_clis()
BIN = Path(__file__).resolve().parents[1] / "bin"
DEFAULTS = Path(__file__).resolve().parents[2] / R.SETTINGS_DEFAULTS
CAN = {"resume", "mcp", "no_tools", "turn_cap", "limit_report", "permission_rules", "cost", "server"}


class EveryCli(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def each(self):
        for name, cli in clis.CLIS.items():
            with self.subTest(cli=name):
                yield cli

    def test_it_says_what_it_is(self) -> None:
        for cli in self.each():
            self.assertRegex(cli.name, r"^[a-z]+$")
            self.assertTrue(cli.label)
            self.assertLessEqual(cli.can, CAN)
            self.assertIs(clis.get(cli.name), cli)
        self.assertEqual(clis.get().name, "claude")
        with self.assertRaises(KeyError):
            clis.get("nope")

    def test_its_login_is_never_passed_on(self) -> None:
        for cli in self.each():
            self.assertTrue(cli.secret_env)
            self.assertLessEqual(set(cli.secret_env), set(R.SECRET_ENV))

    def test_a_missing_or_cut_off_transcript(self) -> None:
        for cli in self.each():
            self.assertEqual(cli.last_result(self.tmp / "none"), ("", {}))
            self.assertEqual(list(cli.read(self.tmp / "none")), [])
            self.assertFalse(cli.worked(self.tmp / "none"))
            for line in ("", "not json", '{"type": "resu', "[1]", "null", b"\xff\xfe"):
                self.assertEqual(cli.messages(line), [])

    def test_only_result_json_makes_a_success(self) -> None:
        for cli in self.each():
            out = json.dumps({"type": "result", "subtype": "success", "result": "All done!"})
            self.assertEqual(cli.classify(0, False, out, "", None)[0], "failed")
            self.assertIn(cli.name, cli.classify(0, False, out, "", None)[1])
            self.assertEqual(cli.classify(0, False, out, "", {"status": "done"}), ("done", None))
            self.assertEqual(cli.classify(None, True, "", "", None), ("timeout", None))

    def test_the_session_file_stays_in_the_home(self) -> None:
        for cli in self.each():
            if "resume" not in cli.can:
                continue
            path = cli.session_file("abc")
            self.assertFalse(path.is_absolute())
            self.assertNotIn("..", path.parts)


class Claude(unittest.TestCase):
    cli = clis.get("claude")

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_the_command_of_a_run(self) -> None:
        end = "--settings /cfg/settings.json --append-system-prompt-file /cfg/system.md"
        middle = "--output-format stream-json --verbose --permission-mode dontAsk --max-turns 9 --model opus"
        middle += " --setting-sources  --add-dir /work --plugin-dir /cfg/repo"
        for run, want in (
            (clis.Launch("opus", 9), f"claude -p {middle} --strict-mcp-config {end}"),
            (
                clis.Launch("opus", 9, session="s1", mcp=True),
                f"claude -p --session-id s1 {middle} --strict-mcp-config --mcp-config /cfg/mcp.json {end}",
            ),
            (
                clis.Launch("opus", 9, session="s1", resume=True),
                f"claude -p --resume s1 {middle} --strict-mcp-config {end}",
            ),
        ):
            self.assertEqual(" ".join(self.cli.command(run)), want)
            cmd = self.cli.command(run)
            self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "")  # none of the files that a script could write

    def test_the_repos_own_skills_come_as_links(self) -> None:
        for _ in range(2):  # a task's folder is used again
            self.cli.settings_files(self.tmp, DEFAULTS, [], [])
        plugin = self.tmp / "repo"
        self.assertEqual(json.loads((plugin / ".claude-plugin/plugin.json").read_text())["name"], "repo")
        links = {p.name: str(p.readlink()) for p in plugin.iterdir() if p.is_symlink()}
        self.assertEqual(links, {p: f"/work/.claude/{p}" for p in ("skills", "agents", "commands")})

    def test_the_pages_it_is_about_to_fetch(self) -> None:
        def line(kind: str, *parts: object) -> bytes:
            return json.dumps({"type": kind, "message": {"content": list(parts)}}).encode()

        def call(name: str, url: object) -> dict:
            return {"type": "tool_use", "id": "t", "name": name, "input": {"url": url}}

        a, b = call("WebFetch", "https://a.example.com/"), call("WebFetch", "https://b.example.com/")
        self.assertEqual(self.cli.pages(line("assistant", a, b)), ["https://a.example.com/", "https://b.example.com/"])
        said = json.dumps(a)
        for other in (
            line("user", a),
            line("user", {"type": "tool_result", "tool_use_id": "t", "content": said}),
            line("assistant", {"type": "text", "text": said}, call("Bash", "WebFetch"), call("WebFetch", 5)),
            b'{"WebFetch"',
        ):
            self.assertEqual(self.cli.pages(other), [], other)

    def test_a_question_gets_no_tools(self) -> None:
        for ask in (clis.Ask("haiku"), clis.Ask("haiku", system="Say OK.", stream=True)):
            cmd = self.cli.ask_command(ask)
            self.assertEqual(cmd[cmd.index("--tools") + 1], "")
            self.assertIn("--strict-mcp-config", cmd)
            self.assertIn("--no-session-persistence", cmd)

    def test_permission_rules(self) -> None:
        base = json.loads(DEFAULTS.read_text())["permissions"]

        def rules(only: bool) -> dict:
            self.cli.settings_files(self.tmp, DEFAULTS, ["Bash(make *)"], ["Read(./.env.x)"], only=only)
            return json.loads((self.tmp / "settings.json").read_text())["permissions"]

        self.assertEqual(rules(False)["allow"], [*base["allow"], "Bash(make *)"])
        self.assertEqual(rules(True)["allow"], ["Bash(make *)"])
        for only in (False, True):
            self.assertEqual(rules(only)["deny"], [*base["deny"], "Read(./.env.x)"])
            self.assertEqual(rules(only)["defaultMode"], "dontAsk")

    def test_whether_it_worked(self) -> None:
        stream = self.tmp / "stream.jsonl"
        for text, want in (('{"type":"system"}\n', False), ('{"type": "assistant", "mess', True)):
            stream.write_text(text)
            self.assertIs(self.cli.worked(stream), want)


class Loading(unittest.TestCase):
    def test_runner_py_loads_without_the_adapters(self) -> None:
        """A previewer.py from before cq_contract.py imports runner.py, from a folder without the adapters."""
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("runner.py", "names.py", "cq_contract.py"):
                (Path(tmp) / name).write_bytes((BIN / name).read_bytes())
            code = "import sys; sys.path.insert(0, sys.argv[1]); import runner; runner.clean_env()"
            subprocess.run([sys.executable, "-I", "-c", code, tmp], check=True, capture_output=True)

    def test_a_changed_adapter_is_new_code(self) -> None:
        r = R.Runner.__new__(R.Runner)
        self.assertFalse(r.code_changed())
        self.assertIn(BIN / "clis" / "claude.py", R.CLI_PARTS)
        with mock.patch.object(R, "LOADED_CLIS_SHA", ["old"] * len(R.CLI_PARTS)):
            self.assertTrue(r.code_changed())
