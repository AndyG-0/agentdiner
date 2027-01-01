"""What every agent CLI has to meet, so that one which is configured works on every runner. It goes over all adapters:
a new one that leaves something out fails here, and not on somebody's machine."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from test_burn import R

clis = R.load_clis()
routing = clis.routing
CONTAINER = Path(__file__).resolve().parents[1] / "container/Containerfile"
# A model for a CLI whose hosts depend on it. Any will do for the others.
MODELS = {"opencode": "zai-coding-plan/some-model"}


def setup(name: str, **more: object) -> Any:
    section = {"enabled": True, "version": "1.2.3", "model": MODELS.get(name, "m"), **more}
    return routing.setups({"cli": {name: section}})[name]


class Contract(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.secrets = Path(tmp.name)

    def test_it_says_what_it_reaches(self) -> None:
        import egress

        for name, cli in clis.CLIS.items():
            with self.subTest(name):
                hosts = cli.reaches(setup(name))
                self.assertTrue(hosts, "without its hosts, a run fails where [egress] mode is block")
                self.assertEqual([p for h in hosts if (p := egress.rule_problem(h))], [])

    def test_it_says_what_is_missing_and_how_to_fix_it(self) -> None:
        for name, cli in clis.CLIS.items():
            with self.subTest(name):
                problem = cli.problem(self.secrets, setup(name))
                if problem is None:
                    self.fail("nothing is set up here, and it says it is ready")
                text, hint = problem
                self.assertTrue(text and hint)
                self.assertNotIn("this server", hint)  # the problem can be on any runner
                if isinstance(cli, clis.HomeCli):
                    self.assertIn(f"agentdiner login {name}", hint)

    def test_the_image_has_it_on_x86_and_arm(self) -> None:
        text = CONTAINER.read_text()
        for name in clis.CLIS:
            with self.subTest(name):
                arg = "CLAUDE_CODE_VERSION" if name == clis.DEFAULT else f"{name.upper()}_VERSION"
                self.assertRegex(text, rf"(?m)^ARG .*\b{arg}\b")
                block = next(
                    (b for b in re.split(r"(?m)^(?=RUN )", text) if f"@${{{arg}}}" in b or f"/${{{arg}}}/" in b), ""
                )
                self.assertTrue(block, "nothing installs it")
                # npm chooses the right package by itself. Anything else has to name both.
                self.assertTrue("npm install" in block or ("x64" in block and "arm64" in block), block)

    def test_what_it_works_without(self) -> None:
        import egress

        for name, cli in clis.CLIS.items():
            with self.subTest(name):
                self.assertFalse(set(cli.unneeded) & set(cli.reaches(setup(name))), "needed or not?")
                for host in cli.unneeded:
                    self.assertRegex(host, r"^[a-z0-9.-]+$")  # one host, no rule
                    self.assertFalse(egress.rule_problem(host))

    def test_another_machine_runs_the_same(self) -> None:
        import wire

        X = R.load_executor()
        local = X.LocalExecutor.__new__(X.LocalExecutor)
        local.secrets, local.label = self.secrets, "agentdiner"
        folders = X.Folders(*(self.secrets / d for d in ("work", "cfg", "out", "home")))
        for name, cli in clis.CLIS.items():
            with self.subTest(name):
                job = X.AgentJob(
                    id="t-1",
                    cli=name,
                    api_key=False,
                    image="agent",
                    limits=X.Limits(2, "4g", 100),
                    timeout_s=60,
                    launch=clis.Launch(model="m", max_turns=5),
                    read_only=False,
                    system="Be brief.",
                    prompt="Do it",
                    egress=X.Egress(list(cli.reaches(setup(name))), check="example.com", block=True),
                )
                there = wire.unpack_job(json.loads(json.dumps(wire.pack_job(job))), {})
                self.assertEqual(there, job)
                self.assertEqual(local.agent_command(there, folders), local.agent_command(job, folders))


class OwnModelServer(unittest.TestCase):
    """Every CLI that can use one gets it on every runner, without anything to set up there."""

    OWN = {"url": "http://192.0.2.10:11434/v1", "context": 65536}

    def each(self) -> Any:
        for name, cli in clis.CLIS.items():
            if "server" in cli.can:
                with self.subTest(name):
                    yield cli, setup(name, auth="none", model="ollama/m", server=self.OWN)

    def test_a_worker_is_told_where_it_is(self) -> None:
        import tomllib

        import hub

        for cli, own in self.each():
            section = {"enabled": True, "auth": "none", "version": "1.2.3", "model": "ollama/m", "server": self.OWN}
            there = tomllib.loads(hub.image_settings({"cli": {cli.name: section}}))
            self.assertEqual(routing.setups(there)[cli.name].server, own.server)

    def test_no_login_is_asked_for(self) -> None:
        for cli, own in self.each():
            with (
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(clis.server.socket, "create_connection"),
                mock.patch.dict(clis.server._known, clear=True),
            ):
                self.assertIsNone(cli.problem(Path(tmp), own))

    def test_login_says_it_needs_none(self) -> None:
        import admin

        s = mock.Mock()
        for cli, _ in self.each():
            section = {"auth": "none", "version": "1.2.3", "model": "ollama/m", "server": self.OWN}
            s.config.return_value = {"cli": {cli.name: section}}
            with self.assertRaisesRegex(admin.Stop, "needs no login"):
                admin.login(s, cli.name)


class OpenCodeHosts(unittest.TestCase):
    def test_they_follow_the_models(self) -> None:
        cli = clis.get("opencode")
        both = setup("opencode", model="opencode/a", models={"research": "zai-coding-plan/b", "code": "opencode-go/c"})
        self.assertEqual(cli.reaches(both), ("opencode.ai", "api.z.ai"))
        self.assertEqual(cli.reaches(setup("opencode", model="unknown/a")), ())


class LoginOnAMac(unittest.TestCase):
    """`agentdiner login` on a worker: podman has to mean the machine of agentdiner there, not the user's own."""

    def login(self, worker: bool, error: str = "") -> list[str]:
        import admin

        did: list[str] = []
        s = mock.Mock(home=Path("/h"), secrets=Path("/h/secrets"))
        s.is_worker.return_value = worker
        s.config.return_value = {"cli": {"agy": {"enabled": True, "version": "1.2.3", "model": "m"}}}
        s.script.side_effect = lambda *a: did.append("build") or 1  # type: ignore[func-returns-value]
        start = mock.Mock(side_effect=admin.macos.MacError(error) if error else lambda: did.append("start"))
        with (
            mock.patch.object(admin.macos, "here", return_value=True),
            mock.patch.object(admin.macos, "use_machine", side_effect=lambda home: did.append(f"use {home}")),
            mock.patch.object(admin.macos, "start_machine", start),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(admin.Stop) as stop,
        ):
            admin.login(s, "agy")
        return [*did, str(stop.exception)]

    def test_the_machine_comes_first(self) -> None:
        self.assertEqual(self.login(worker=True)[:3], ["use /h", "start", "build"])
        self.assertEqual(self.login(worker=False)[0], "build")

    def test_without_the_machine(self) -> None:
        did = self.login(worker=True, error="there is no Podman machine")
        self.assertEqual(did[0], "use /h")
        self.assertIn("there is no Podman machine", did[1])
        self.assertIn("agentdiner doctor", did[1])


if __name__ == "__main__":
    unittest.main()
