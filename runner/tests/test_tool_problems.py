"""Tests for runner/bin/tool_problems.py: which commands a run couldn't use, from its transcript."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import clis
import tool_problems as T

TRANSCRIPTS = Path(__file__).with_name("transcripts")
DEFAULTS = Path(__file__).resolve().parents[1] / "container/settings.json"
RULES = {
    "allow": ["Read", "Bash(git status *)", "Bash(git show *)", "Bash(make *)", "Bash(npm run test:*)"],
    "deny": ["Bash(git push *)", "Bash(gh *)", "Bash(curl *)", "Read(//cfg/**)"],
}
DENIED = "Permission to use Bash has been denied because Claude Code is running in don't ask mode. Try another way."


def run(command: str, text: object, error: bool = True, name: str = "Bash") -> list[dict]:
    call = {"type": "tool_use", "id": "t1", "name": name, "input": {"command": command}}
    result = {"type": "tool_result", "tool_use_id": "t1", "is_error": error, "content": text}
    return [
        {"type": "assistant", "message": {"content": [call]}},
        {"type": "user", "message": {"content": [result]}},
    ]


class Refused(unittest.TestCase):
    def names(self, command: str, rules: dict | None = None) -> set[str]:
        got = T.find(run(command, DENIED), RULES if rules is None else rules)
        self.assertEqual({problem for problem, _ in got} - {T.REFUSED}, set())
        return {tool for _, tool in got}

    def test_names(self) -> None:
        for command, name in {
            "docker compose up -d": "docker compose",
            "uvx --from actionlint-py actionlint .github/workflows/ci.yml": "uvx actionlint",
            "uvx ruff@0.14.10 check .": "uvx ruff",
            "npx --yes prettier --check .": "npx prettier",
            "npx @scope/tool": "npx @scope/tool",
            "chmod +x secret-name.sh": "chmod",
            "python3 -m http.server 80": "python3 -m http.server",
            "python3 -c 'print(1)'": "python3",
            "/usr/bin/psql -c 'select 1'": "psql",
            "TOKEN=abc timeout -k 5 30 psql": "psql",
            "git -C /work show HEAD": "git -C",
        }.items():
            with self.subTest(command):
                self.assertEqual(self.names(command), {name})

    def test_only_what_no_rule_covers(self) -> None:
        for command, names in {
            "make lint && docker compose up": {"docker compose"},
            "git status; git fetch origin | tail -3": {"git fetch"},
            "npm run test -- -u && psql": {"psql"},
            "for f in *.sh; do shellcheck $f; done": {"shellcheck"},
            "if make x; then psql; else mysql; fi": {"psql", "mysql"},
            "psql 2>&1 >/dev/null </dev/null | grep -c 'a\\|b; c'": {"psql"},
            'echo $(psql -l) "$((1 + 2))"': {"psql"},
            "diff <(git show a:b | head) /dev/null; psql": {"psql"},
            "cat > x.py <<'EOF'\nimport os; os.system('mysql')\nEOF\npsql": {"psql"},
            "cat <<EOF | psql\nmysql\nEOF": {"psql"},
            "awk '{print $(NF-1)}' x | psql": {"awk", "psql"},
            "make x \\\n  y && psql # mysql; redis": {"psql"},
        }.items():
            with self.subTest(command):
                self.assertEqual(self.names(command), names)

    def test_nothing_to_blame(self) -> None:
        for command in (
            "make x",
            "ls /root",
            "git status",
            "cat <<'E' > /etc/x\npsql\nE",
            "psql 'no end",
            "x" * 60_000,
        ):
            with self.subTest(command[:30]):
                self.assertEqual(self.names(command), {""})

    def test_deny_rules_are_meant_to_refuse(self) -> None:
        for command in ("git push origin x", "psql && gh pr list", "git -C /work push", "x=$(curl https://a.test)"):
            with self.subTest(command):
                self.assertEqual(self.names(command), set())

    def test_an_odd_name_is_not_kept(self) -> None:
        self.assertEqual(self.names("$HOME/<b>x"), {""})
        self.assertEqual(self.names("a" * 61), {""})
        self.assertEqual(self.names("$(which make) x && psql"), {"psql"})

    def test_odd_rules(self) -> None:
        self.assertEqual(self.names("psql", {}), {"psql"})
        self.assertEqual(self.names("psql", {"allow": ["Bash"], "deny": None}), {""})

    def test_other_errors_and_tools(self) -> None:
        self.assertEqual(T.find(run("psql", "Exit code 1\n" + DENIED), RULES), {})
        self.assertEqual(T.find(run("psql", DENIED, error=False), RULES), {})
        self.assertEqual(T.find(run("psql", DENIED, name="Edit"), RULES), {})

    def test_other_clis(self) -> None:
        for name in ("codex", "opencode", "agy"):  # git push, which a deny rule is about
            with self.subTest(name):
                messages = list(clis.get(name).read(TRANSCRIPTS / f"{name}-denied.jsonl", T.WORDS))
                rules = json.loads(DEFAULTS.read_text())["permissions"]
                self.assertEqual(T.find(messages, rules), {})
        for name in ("opencode", "agy"):  # and without that rule it is found
            with self.subTest(name):
                messages = list(clis.get(name).read(TRANSCRIPTS / f"{name}-denied.jsonl", T.WORDS))
                self.assertIn((T.REFUSED, "git push"), T.find(messages, {}))


class Missing(unittest.TestCase):
    def test_messages(self) -> None:
        for text in (
            "Exit code 127\n/bin/bash: line 1: psql: command not found",
            "bash: psql: command not found",
            "sh: 1: psql: not found",
            "/usr/bin/env: ‘psql’: No such file or directory",
            [{"type": "text", "text": "x.sh: line 12: psql: command not found\n"}],
        ):
            with self.subTest(text):
                self.assertEqual(T.find(run("make db", text), RULES), {(T.MISSING, "psql"): 1})

    def test_a_call_that_went_well(self) -> None:
        text = "bash: line 1: psql: command not found\n"
        for command in ("psql -l | tail -3", "/bin/bash -lc 'psql -l | tail -3'"):  # the second is how Codex does it
            self.assertEqual(T.find(run(command, text, error=False), RULES), {(T.MISSING, "psql"): 1})
        self.assertEqual(T.find(run("cat psql.log", text, error=False), RULES), {})

    def test_not_the_image(self) -> None:
        for text in (
            "bash: line 1: .venv/bin/pytest: No such file or directory",
            "bash: line 1: .venv/bin/pytest: command not found",
            "error: package foo: not found",
            f"bash: {'a' * 61}: command not found",
        ):
            with self.subTest(text):
                self.assertEqual(T.find(run("x", text), RULES), {})

    def test_odd_messages(self) -> None:
        odd: list[dict] = [{}, {"message": None}, {"message": {"content": "x"}}, {"message": {"content": [1, {}]}}]
        self.assertEqual(T.find(odd, RULES), {})
        messages = run("psql", "sh: 1: psql: not found")
        self.assertEqual(T.find([messages[1], *messages, messages[1]], RULES), {(T.MISSING, "psql"): 1})


if __name__ == "__main__":
    unittest.main()
