"""Tests for runner/bin/egress.py: the list of a run, and the gate's container and networks around it."""

import argparse
import contextlib
import json
import subprocess
import sys
import tempfile
import tomllib
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import clis
import egress as E
import executor as X
import metrics as M
import runner as R
import tasks as T

SEEN = {
    "hosts": [
        {"host": "pypi.org", "port": 443, "listed": True, "lan": False, "times": 3, "failed": 0},
        {"host": "nas.example.com", "port": 80, "listed": False, "lan": True, "times": 1, "failed": 0},
    ],
    "more": 0,
}


class Rules(unittest.TestCase):
    def test_the_list_of_a_run(self):
        servers: dict[str, dict] = {
            "docs": {"type": "http", "url": "https://mcp.example.com/mcp?key=x"},
            "home": {"type": "http", "url": "http://192.0.2.7:8123/mcp"},
            "local": {"command": "npx"},
            "odd": {"url": "http://[oops"},
        }
        got = E.rules({"allow": [".example.net", "10.0.0.1"]}, {"egress": ["re:a+"]}, ("api.example.org",))
        self.assertEqual(got[: len(E.DEFAULT)], list(E.DEFAULT))
        self.assertEqual(got[len(E.DEFAULT) :], ["api.example.org", ".example.net", "re:a+"])
        cfg = {"lan": ["nas.example.lan:8443", ".example.lan", "192.0.2.9", "re:a+", "nas.example.lan/x"]}
        with self.assertLogs("agentdiner", "WARNING") as logs:
            got = E.lan_rules(cfg, servers)
        self.assertEqual(got, ["mcp.example.com:443", "192.0.2.7:8123", "nas.example.lan:8443"])
        self.assertEqual(len(logs.output), 4)

    def test_a_part_of_github(self):
        cfg = {"builtin": ["packages"], "allow": ["github:Octo-Owner/webapp"]}
        got = E.rules(cfg, {"egress": ["read:github:octo-org"]}, (), "octo-owner/site")
        self.assertEqual([r for r in got if "/" not in r and not r.startswith("read:")], list(E.BUILTIN["packages"]))
        for rule in (
            "read:github.com/octo-owner/site.git",  # its own repo
            "github.com/Octo-Owner/webapp",
            "api.github.com/repos/Octo-Owner/webapp",
            "read:raw.githubusercontent.com/octo-org",
            "read:release-assets.githubusercontent.com",
        ):
            self.assertIn(rule, got)
        self.assertFalse(any(map(E.looks_inside, E.rules({}, {}, (), "octo-owner/site"))))

    def test_rules_for_a_part_of_a_host(self):
        for rule in (
            "example.com/a/b/",
            "example.com:8443/a",
            ".example.com/a",
            "read:example.com/@scope/x",
            "github:octo-owner/webapp",
            "read:github:octo-owner",
            r"re:cdn\d\.example\.com/v\d+/.*",
        ):
            self.assertIsNone(E.rule_problem(rule), rule)
        for rule in (
            "example.com/",
            "example.com//a",
            "example.com/../a",
            "example.com/a?b",
            "example.com/%61",
            "10.0.0.1/a",
            "github:a/b/c",
            "github:",
            "github:a/..",
            "read:",
            "read:read:a.com",
            "re:/a",
            "re:a/(",
        ):
            self.assertIsNotNone(E.rule_problem(rule), rule)

    def test_built_in_rules_are_valid(self):
        for rule in [*E.DEFAULT, *(h for cli in clis.CLIS.values() for h in cli.hosts)]:
            self.assertIsNone(E.rule_problem(rule))


CONFIG = """[claude]
image = "x"  # [egress]

[egress]
# What runs may reach.
mode = "log"
allow = []

[other]
allow = ["x"]
"""
REPOS = '''[repo."octo-owner/webapp"]
setup_cmd = """
[repo."octo-owner/site"]
echo a

egress = []
"""
priority = 1  # first
              # really

# The next one.
[repo."octo-owner/site"]
egress = [
    "a.example.com",  # needs ] this
    "b.example.com"
]
'''


class AddRule(unittest.TestCase):
    def added(self, text: str, repo: str, rule: str = "new.example.com") -> list[str]:
        """The lines that are new. All the others have to be there still."""
        got, old = E.add_rule(text, repo, rule).splitlines(), text.splitlines()
        self.assertEqual(E.add_rule("\n".join(got), repo, rule), "\n".join(got))  # again changes nothing
        new = [line for line in got if line not in old]
        self.assertLessEqual(len([line for line in old if line not in got]), 1)
        return new

    def test_config(self):
        self.assertEqual(self.added(CONFIG, ""), ['allow = ["new.example.com"]'])
        two = CONFIG.replace("allow = []", "allow = ['re:a[0-9]+',]  # why")
        self.assertEqual(self.added(two, ""), ["allow = ['re:a[0-9]+', \"new.example.com\"]  # why"])
        got = tomllib.loads(E.add_rule(CONFIG, "", r"re:cdn\d\.example\.com"))
        self.assertEqual(got["egress"]["allow"], [r"re:cdn\d\.example\.com"])

    def test_config_without_the_table_or_the_list(self):
        self.assertEqual(self.added("[a]\nb = 1\n", ""), ["", "[egress]", 'allow = ["new.example.com"]'])
        got = E.add_rule('[egress]\nmode = "log"\n\n[a]\n', "", "new.example.com")
        self.assertEqual(got, '[egress]\nmode = "log"\nallow = ["new.example.com"]\n\n[a]\n')
        self.assertEqual(E.add_rule("[egress]", "", "x.example.com"), '[egress]\nallow = ["x.example.com"]\n')

    def test_a_repo_without_the_list(self):
        got = E.add_rule(REPOS, "octo-owner/webapp", "new.example.com")
        want = tomllib.loads(REPOS)["repo"]
        want["octo-owner/webapp"]["egress"] = ["new.example.com"]
        self.assertEqual(tomllib.loads(got)["repo"], want)  # not in the text that looks like a table
        plain = '[repo."a/b"]\npriority = 1  # first\n              # really\n\n# The next one.\n[repo."a/c"]\n'
        got = E.add_rule(plain, "a/b", "new.example.com")
        self.assertIn('# really\negress = ["new.example.com"]\n\n# The next one.', got)

    def test_a_list_of_several_lines(self):
        got = tomllib.loads(E.add_rule(REPOS, "octo-owner/site", "new.example.com"))["repo"]
        want = ["a.example.com", "b.example.com", "new.example.com"]
        self.assertEqual(sorted(got["octo-owner/site"]["egress"]), want)
        self.assertNotIn("egress", got["octo-owner/webapp"])
        comma = REPOS.replace('"b.example.com"', '"b.example.com",')
        self.assertEqual(self.added(comma, "octo-owner/site"), ['    "new.example.com",'])

    def test_no_place(self):
        for text, repo in (
            (REPOS, "octo-owner/other"),
            ('[repo]\n"a/b" = {}\n', "a/b"),
            ('[egress]\nallow = "x"\n', ""),
            ("egress = 1\n", ""),
            ("[broken", ""),
        ):
            with self.assertRaises(ValueError, msg=text):
                E.add_rule(text, repo, "new.example.com")

    def test_suggestion(self):
        for host, port, lan, rule in (
            ("a.example.com", 443, False, "a.example.com"),
            ("a.example.com", 80, False, "a.example.com"),
            ("a.example.com", 8443, False, "a.example.com:8443"),
            ("a.example.com", 443, True, ""),
            ("203.0.113.7", 443, False, ""),
            ("(not a host name)", 443, False, ""),
            ("nas", 443, False, ""),
            ("a.example.com/docs/x", 8443, False, "a.example.com:8443/docs/x"),
            ("github.com/octo-owner/webapp.git", 443, False, "github:octo-owner/webapp"),
            ("api.github.com/repos/octo-owner/webapp", 443, False, "github:octo-owner/webapp"),
            ("github.com/login", 443, False, "github.com/login"),
        ):
            self.assertEqual(E.suggestion(host, port, lan), rule)


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.logs = self.home / "logs"
        self.logs.mkdir()
        self.podman: list[list[str]] = []
        self.fails = ""  # part of a podman command that doesn't work
        self.record: dict | None = SEEN
        patch = mock.patch.object(E.subprocess, "run", self.run_podman)
        patch.start()
        self.addCleanup(patch.stop)
        r: Any = R.Runner.__new__(R.Runner)
        r.cfg = {"claude": {"image": "img"}, "egress": {"mode": "log"}}
        r.readonly, r.state = False, self.home / "state"
        r.state.mkdir()
        r.repos, r.work, r.args = {"o/app": {}}, self.home / "work", argparse.Namespace(dry_run=False)
        r.secrets = self.home / "secrets"
        self.r = r

    def store(self, tasks: Any) -> None:
        patch = mock.patch.object(R.Runner, "tasks", tasks)
        patch.start()
        self.addCleanup(patch.stop)

    def run_podman(self, cmd: list[str], **_: Any) -> subprocess.CompletedProcess:
        self.podman.append(cmd[1:])
        text = " ".join(cmd)
        if "-d" in cmd and self.record is not None:
            folder = next(a for a in cmd if a.endswith(":/record:Z")).split(":")[0]
            (Path(folder) / E.RECORD).write_text(json.dumps(self.record))
        bad = bool(self.fails) and self.fails in text
        return subprocess.CompletedProcess(cmd, int(bad), "", "it broke" if bad else "")

    @contextlib.contextmanager
    def gate(self, servers: dict | None = None, web: bool = False, pages: Path | None = None, number: int = 0) -> Any:
        cli = clis.get("claude")
        rules = self.r.egress("o/app", cli, servers or {}, web=web, pages=pages is not None)
        with self.r.local.gate("cq-1", "img", rules, cli, self.r.task_owner(number), pages) as net:
            yield net.options
        self.r.note_egress(net, self.logs, "o/app")

    def use(self, servers: dict | None = None, web: bool = False, pages: Path | None = None) -> list[str]:
        with self.gate(servers=servers, web=web, pages=pages) as options:
            self.during = len(self.podman)
        self.assertFalse((self.r.work / "cq-1-gate").exists())
        return options

    def test_off_unless_the_settings_say_so(self):
        for section in ({}, {"egress": {}}, {"egress": {"mode": "off"}}):
            self.r.cfg = {"claude": {"image": "img"}, **section}
            self.assertEqual(self.use(), [])
        self.assertEqual(self.podman, [])

    def test_the_run_is_on_the_internal_network_only(self):
        options = self.use()
        self.assertEqual(options[:2], ["--network", "cq-1-in"])
        self.assertEqual(options.count("--network"), 1)
        self.assertIn("HTTPS_PROXY=http://cq-gate:3128", options)
        made = {c[-1]: c for c in self.podman if c[:2] == ["network", "create"]}
        self.assertIn("--internal", made["cq-1-in"])
        self.assertNotIn("--internal", made["cq-1-out"])
        gate = next(c for c in self.podman if "-d" in c)
        self.assertIn("--allow=api.anthropic.com", gate)
        self.assertIn("--log-only", gate)
        self.assertIn("--read-only", gate)
        self.assertEqual(json.loads((self.logs / E.RECORD).read_text()), SEEN)
        report = M.Metrics(self.r.state)
        with report.db() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM run_hosts ORDER BY host")]
        self.assertEqual([(r["host"], r["repo"], r["times"]) for r in rows],
                         [("nas.example.com", "o/app", 1), ("pypi.org", "o/app", 3)])  # fmt: skip
        after = self.podman[self.during :]
        self.assertEqual([c[:2] for c in after], [["stop", "--ignore"], ["network", "rm"]])

    def test_certificates_only_if_a_rule_needs_them(self):
        self.assertNotIn("NODE_EXTRA_CA_CERTS", " ".join(self.use()))
        self.assertNotIn("--certs", next(c for c in self.podman if "-d" in c))
        self.r.cfg["egress"]["allow"] = ["example.com/docs"]
        self.podman.clear()
        options = self.use()
        gate = next(c for c in self.podman if "-d" in c)
        self.assertIn("--certs", gate)
        mounts = [a for a in options if a.endswith(f":{E.CERTS}:ro,z")]
        self.assertEqual(len(mounts), 1)
        self.assertIn(f"NODE_EXTRA_CA_CERTS={E.CERTS}/ca.crt", options)
        folder = mounts[0].partition(":")[0]
        self.assertIn(f"{folder}:/certs:z", gate)
        self.assertFalse(Path(folder).exists())  # gone with the run

    def test_a_run_goes_on_without_a_gate_that_fails(self):
        for part in ("network create", "--log-only", "cq-1-check"):
            with self.subTest(part=part):
                self.podman, self.fails = [], part
                with self.assertLogs("agentdiner", "WARNING"):
                    self.assertEqual(self.use(), [])
                self.assertEqual(self.podman[-1][:2], ["network", "rm"])
        self.assertFalse((self.logs / E.RECORD).exists())

    def test_blocking(self):
        self.r.cfg["egress"] = {"mode": "block", "allow": ["example.com/docs"], "lan": ["nas.example.lan"]}
        self.use({"home": {"url": "http://192.0.2.7:8123/mcp"}})
        gate = next(c for c in self.podman if "-d" in c)
        self.assertIn("--public", gate)
        for wanted in (
            "--allow=example.com/docs",
            "--allow-lan=192.0.2.7:8123",
            "--allow-lan=nas.example.lan",
            "--certs",
        ):
            self.assertIn(wanted, gate)
        self.assertFalse({"--log-only", "--open-web"} & set(gate))
        self.podman.clear()
        self.assertNotIn("NODE_EXTRA_CA_CERTS", " ".join(self.use(web=True)))
        gate = next(c for c in self.podman if "-d" in c)
        self.assertLessEqual({"--public", "--open-web"}, set(gate))
        self.assertFalse({"--log-only", "--certs"} & set(gate))

    def test_open_web_changes_nothing_while_logging(self):
        self.use(web=True, pages=self.logs / "out")
        gate = next(c for c in self.podman if "-d" in c)
        self.assertIn("--log-only", gate)
        self.assertFalse({"--public", "--open-web", "--certs"} & set(gate))
        self.assertNotIn("--reader-file", " ".join(gate))

    def test_the_gate_hears_which_pages_the_reader_asks_for(self):
        def call(tool: str, url: str) -> str:
            part = {"type": "tool_use", "id": "t", "name": tool, "input": {"url": url}}
            return json.dumps({"type": "assistant", "message": {"content": [part]}}) + "\n"

        self.r.cfg["egress"] = {"mode": "block"}
        out, pages = self.logs / "out", self.r.work / "cq-1-gate" / E.PAGES
        out.write_text(call("WebFetch", "https://a.example.com/old"))  # of the attempt before

        def until(*want: str) -> None:
            end = time.monotonic() + 10
            while (got := [p["url"] for p in json.loads(pages.read_text())]) != list(want) and time.monotonic() < end:
                time.sleep(0.01)
            self.assertEqual(got, list(want))

        with (
            mock.patch.object(X, "PAGES_EVERY_S", 0.01),
            self.gate(pages=out) as options,
        ):
            gate = next(c for c in self.podman if "-d" in c)
            self.assertLessEqual({"--public", "--certs", f"--reader-file=/record/{E.PAGES}"}, set(gate))
            self.assertIn(f"NODE_EXTRA_CA_CERTS={E.CERTS}/ca.crt", options)
            until("https://a.example.com/old")
            out.unlink()
            text = call("Other", "https://a.example.com/no") + call("WebFetch", "https://a.example.com/1")
            with out.open("w") as f:
                f.write(text[:-9])
                f.flush()
                time.sleep(0.1)
                until("https://a.example.com/old")  # half a line
                f.write(text[-9:])
                f.flush()
                until("https://a.example.com/old", "https://a.example.com/1")

    def test_the_owner_allows_an_address_during_the_run(self):
        path = self.home / "state" / T.DB_FILE
        owner = T.LocalTasks(path, owner="Owner", bot="robot", actor="Owner", create=True)
        self.store(T.LocalTasks(path, owner="Owner", bot="robot", actor="robot"))
        n = owner.create("t", "")[0]
        self.r.cfg["egress"]["mode"] = "block"
        no = {"port": 443, "listed": False, "times": 1, "failed": 0, "refused": 1}
        self.record = {"hosts": [{**no, "host": "a.example.com", "lan": False}, {**no, "host": "nas", "lan": True}]}

        def until(what: Any) -> None:
            end = time.monotonic() + 10
            while not what() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue(what())

        def run() -> Any:
            return self.gate(number=n)

        allowed = self.r.work / "cq-1-gate" / E.ALLOWED
        with mock.patch.object(X, "EGRESS_ASKS_EVERY_S", 0.01):
            with run():
                self.assertIn(f"--allow-file=/record/{E.ALLOWED}", next(c for c in self.podman if "-d" in c))
                self.assertEqual(json.loads(allowed.read_text()), [])
                until(lambda: len(owner.egress_asks(n)) == 2)
                for ask in owner.egress_asks(n):
                    owner.decide_address(n, ask["id"], "allowed")
                until(lambda: json.loads(allowed.read_text()) == ["a.example.com"])
            with run():
                self.assertEqual(json.loads(allowed.read_text()), ["a.example.com"])  # the next run starts with it

    def test_which_task_a_run_is_for(self):
        store = mock.Mock(kind="local")
        self.store(store)
        for want, more in (
            (7, {"issue": {"number": 7}}),
            (8, {"origin": {"number": 8}, "pr": {"headRefName": "agent/9-x"}}),
            (9, {"pr": {"headRefName": "agent/9-x"}}),
            (0, {"pr": {"headRefName": "agent/maint-deps-20261220"}}),
            (0, {}),
        ):
            task = argparse.Namespace(**{"issue": None, "origin": None, "pr": None, **more})
            self.assertEqual(self.r.task_number(task), want, more)
        store.kind = "github"
        self.assertEqual(self.r.task_number(argparse.Namespace(issue={"number": 7})), 0)

    def test_what_the_owner_is_asked(self):
        def host(name: str, port: int = 443, **more: Any) -> dict:
            return {"host": name, "port": port, "listed": False, "lan": False, "refused": 1, **more}

        got = E.asks({"hosts": [
            host("a.example.com"), host("b.example.com", 8443), host("ok.example.com", refused=0),
            host("listed.example.com", listed=True), host("home.example.com", listed=True, lan=True),
        ]})  # fmt: skip
        self.assertEqual([(a.address, a.private) for a in got],
                         [("a.example.com", False), ("b.example.com:8443", False), ("home.example.com", True)])  # fmt: skip

    def test_the_full_addresses_of_what_was_refused(self):
        def host(name: str, url: str) -> dict:
            return {"host": name, "port": 443, "listed": False, "lan": False, "refused": 1,
                    "urls": [{"method": "GET", "url": url, "cut": False, "at": ""}]}  # fmt: skip

        (got,) = E.asks({"hosts": [host("a.example.com", "https://a.example.com/x?q=1")]})
        self.assertEqual(got.urls, (("GET", "https://a.example.com/x?q=1", False),))

    def test_the_rule_for_a_page(self):
        for method, url, want in (
            ("GET", "https://a.example.com/x/y/?q=1", "read:a.example.com/x/y"),
            ("POST", "https://a.example.com:8443/x", "a.example.com:8443/x"),
            ("GET", "https://a.example.com/?q=1", ""),
            ("GET", "https://192.0.2.7/x", ""),
            ("GET", "https://a.example.com:x/x", ""),
        ):
            self.assertEqual(E.page_rule(method, url), want, url)

    def test_what_was_passed_on_already(self):
        """The owner may have allowed only a page of it: the whole address must not come back at the end of the run."""
        no = {"port": 443, "listed": False, "lan": False}
        record = {
            "hosts": [{**no, "host": "a.example.com", "refused": 2}, {**no, "host": "b.example.com", "refused": 2}]
        }
        got = self.r.local.news(record, {"a.example.com": 2, "b.example.com": 1})
        self.assertEqual([a.address for a in got], ["b.example.com"])

    def test_what_the_gate_refused_goes_to_the_tasks_page(self):
        store = mock.Mock()
        self.store(store)
        owner = self.r.task_owner(1)
        ask = E.Ask("b.example.com", False, 1)
        self.assertTrue(owner.refused([ask]))
        store.note_refused.assert_called_once_with(1, [("b.example.com", False, ())])
        store.note_refused.side_effect = OSError("locked")
        with self.assertLogs("agentdiner", "WARNING"):
            self.assertFalse(owner.refused([ask]))  # so it comes again
        self.assertIsNone(self.r.task_owner(0))

    def test_what_a_cli_works_without_is_no_question(self):
        store = mock.Mock()
        self.store(store)
        cli = mock.Mock(unneeded=("extra.example.com",))
        asks = [E.Ask("extra.example.com", False, 1), E.Ask("b.example.com", False, 1)]
        self.assertTrue(self.r.task_owner(1, cli).refused(asks))
        store.note_refused.assert_called_once_with(1, [("b.example.com", False, ())])
        self.assertTrue(self.r.task_owner(1, cli).refused(asks[:1]))  # passed on, so it doesn't come again
        self.r.task_owner(1).refused(asks[:1])  # a test run, or another CLI, may need it
        store.note_refused.assert_called_with(1, [("extra.example.com", False, ())])

    def test_what_a_cli_works_without_is_only_in_the_runs_record(self):
        def host(name: str, **more: Any) -> dict:
            return {
                "host": name,
                "port": 443,
                "listed": False,
                "lan": False,
                "times": 1,
                "failed": 0,
                "refused": 1,
                **more,
            }

        seen = {"hosts": [host("extra.example.com"), host("b.example.com")], "more": 0}
        cli = mock.Mock(unneeded=("extra.example.com",))
        with mock.patch.object(self.r, "note_hosts") as note:
            self.r.note_egress(X.Net(seen=seen), self.logs, "o/app", cli=cli)
        self.assertEqual([h["host"] for h in note.call_args.args[3]["hosts"]], ["b.example.com"])
        self.assertEqual(json.loads((self.logs / "egress.json").read_text()), seen)
        for more in ({"listed": True}, {"lan": True}, {"port": 8443}):
            kept = {"hosts": [host("extra.example.com", **more)]}
            self.assertEqual(E.worth_showing(kept, cli.unneeded), kept, more)

    def test_blocking_needs_its_gate(self):
        self.r.cfg["egress"]["mode"], self.fails = "block", "cq-1-check"
        with self.assertLogs("agentdiner", "WARNING"), self.assertRaisesRegex(X.ExecutorError, "it broke"):
            self.use()
        self.assertEqual(sum("-d" in c for c in self.podman), 2)  # tried again once
        self.assertEqual(self.podman[-1][:2], ["network", "rm"])

    def test_what_the_agent_is_told(self):
        self.assertEqual(E.about({}, False) + E.about({"mode": "log"}, False), "")
        self.assertIn("403", E.about({"mode": "block"}, False))
        self.assertNotIn("WebFetch", E.about({"mode": "block"}, False))
        self.assertIn("WebFetch can read every public website", E.about({"mode": "block"}, True))
        self.assertIn("is not on the list", E.about({"mode": "block"}, True))
        self.assertNotIn("The owner", E.about({"mode": "block"}, False))
        self.assertIn("this task: a.example.com.", E.about({"mode": "block"}, False, ["a.example.com"], True))
        self.assertIn("{{network}}", (R.APP_DIR / "prompts/system.md").read_text())

    def test_what_was_refused(self):
        self.assertEqual(E.refused(None), [])
        hosts = [{**SEEN["hosts"][1], "refused": 1}, SEEN["hosts"][0]]
        self.assertEqual(E.refused({"hosts": hosts}), ["nas.example.com"])
        self.assertTrue(E.summary({"hosts": hosts}).startswith("2 addresses, refused: 1, not on"))

    def test_cleans_up_when_the_run_breaks(self):
        with self.assertRaises(KeyError), self.gate():
            self.podman.clear()
            raise KeyError
        self.assertEqual([c[0] for c in self.podman], ["stop", "network"])

    def test_no_record(self):
        self.record = None
        with self.assertLogs("agentdiner", "WARNING"):
            self.assertTrue(self.use())

    def test_options_go_before_the_image(self):
        self.assertEqual(X.with_options(["podman", "run", "img", "sh"], ["-x"]), ["podman", "run", "-x", "img", "sh"])

    def test_summary(self):
        self.assertEqual(E.summary(SEEN), "2 addresses, not on the list: nas.example.com:80 (private network)")
