"""Tests for runner/bin/egress.py: the list of a run, and the gate's container and networks around it."""

import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import clis
import egress as E
import runner as R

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
        got = E.rules({"allow": [".example.net", "10.0.0.1"]}, {"egress": ["re:a+"]}, ("api.example.org",), servers)
        self.assertEqual(got[: len(E.DEFAULT)], list(E.DEFAULT))
        own = ["api.example.org", "mcp.example.com:443", "192.0.2.7:8123", ".example.net", "re:a+"]
        self.assertEqual(got[len(E.DEFAULT) :], own)

    def test_built_in_rules_are_valid(self):
        for rule in [*E.DEFAULT, *(h for cli in clis.CLIS.values() for h in cli.hosts)]:
            self.assertIsNone(E.rule_problem(rule))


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
        r.repos, r.work, r.args = {"o/app": {}}, self.home / "work", argparse.Namespace(dry_run=False)
        self.r = r

    def run_podman(self, cmd: list[str], **_: Any) -> subprocess.CompletedProcess:
        self.podman.append(cmd[1:])
        text = " ".join(cmd)
        if "-d" in cmd and self.record is not None:
            folder = next(a for a in cmd if a.endswith(":/record:Z")).split(":")[0]
            (Path(folder) / E.RECORD).write_text(json.dumps(self.record))
        bad = bool(self.fails) and self.fails in text
        return subprocess.CompletedProcess(cmd, int(bad), "", "it broke" if bad else "")

    def use(self) -> list[str]:
        with self.r.egress("cq-1", "o/app", clis.get(), {}, self.logs) as options:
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
        after = self.podman[self.during :]
        self.assertEqual([c[:2] for c in after], [["stop", "--ignore"], ["network", "rm"]])

    def test_a_run_goes_on_without_a_gate_that_fails(self):
        for part in ("network create", "--log-only", "cq-1-check"):
            with self.subTest(part=part):
                self.podman, self.fails = [], part
                with self.assertLogs("agentdiner", "WARNING"):
                    self.assertEqual(self.use(), [])
                self.assertEqual(self.podman[-1][:2], ["network", "rm"])
        self.assertFalse((self.logs / E.RECORD).exists())

    def test_cleans_up_when_the_run_breaks(self):
        with self.assertRaises(KeyError), self.r.egress("cq-1", None, clis.get(), {}, self.logs):
            self.podman.clear()
            raise KeyError
        self.assertEqual([c[0] for c in self.podman], ["stop", "network"])

    def test_no_record(self):
        self.record = None
        with self.assertLogs("agentdiner", "WARNING"):
            self.assertTrue(self.use())

    def test_options_go_before_the_image(self):
        self.assertEqual(R.with_options(["podman", "run", "img", "sh"], ["-x"]), ["podman", "run", "-x", "img", "sh"])

    def test_summary(self):
        self.assertEqual(E.summary(SEEN), "2 addresses, not on the list: nas.example.com:80 (private network)")
