"""Unit tests for the previewer and the runner's preview plumbing. No container engine needed: the compose command
is a fake that records its arguments, and health checks hit a local HTTP server.
Run: python3 -m unittest discover -s runner/tests"""

import ast
import datetime as dt
import http.server
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path

BIN = Path(__file__).parents[1] / "bin"
sys.path.insert(0, str(BIN))
spec = importlib.util.spec_from_file_location("runner", BIN / "runner.py")
assert spec and spec.loader
runner = importlib.util.module_from_spec(spec)
sys.modules["runner"] = runner
spec.loader.exec_module(runner)
pspec = importlib.util.spec_from_file_location("previewer", BIN / "previewer.py")
assert pspec and pspec.loader
previewer = importlib.util.module_from_spec(pspec)
pspec.loader.exec_module(previewer)

try:
    import yaml  # noqa: F401

    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False

SHA = "a" * 40


def short_health_wait(contract_s: int = 10):
    """Give up on an unhealthy service after 0.3 s instead of the contract's timeout, which must still be passed on."""
    real = previewer.Previewer.wait_healthy

    def wait(self, contract, ports, timeout_s):
        assert timeout_s == contract_s, timeout_s
        with mock.patch.object(previewer, "HEALTH_POLL_S", 0.05):
            return real(self, contract, ports, 0.3)

    return mock.patch.object(previewer.Previewer, "wait_healthy", wait)


class PureTests(unittest.TestCase):
    def test_preview_id(self):
        self.assertEqual(runner.preview_id("octo-owner/media-app", 140), "pv-octo-owner-media-app-140")
        self.assertEqual(runner.preview_id("o/a.b_c", 1), "pv-o-a-b-c-1")
        self.assertTrue(previewer.ID_RE.fullmatch(runner.preview_id("octo-owner/x", 9)))

    def test_check_request(self):
        good = {
            "v": 1,
            "id": "pv-o-a-1",
            "action": "up",
            "repo": "o/a",
            "sha": SHA,
            "bundle": "pv-o-a-1.bundle",
            "requested_at": "2026-12-17T00:00:00+00:00",
        }
        self.assertIsNone(previewer.check_request(good))
        self.assertIsNone(previewer.check_request({"v": 1, "id": "pv-o-a-1", "action": "down", "requested_at": "x"}))
        for bad in [
            dict(good, v=2),
            dict(good, id="../etc"),
            dict(good, id="Up"),
            dict(good, action="rm"),
            dict(good, sha="abc"),
            dict(good, repo="no-slash"),
            dict(good, bundle="../../x.bundle"),
            dict(good, bundle="other.bundle"),
            {k: v for k, v in good.items() if k != "requested_at"},
            [],
        ]:
            self.assertIsNotNone(previewer.check_request(bad), bad)

    def test_port_range(self):
        self.assertEqual(previewer.parse_port_range("18100-18102"), range(18100, 18103))
        for bad in ("80-90", "200-100", "x", "70000-70001"):
            with self.assertRaises(ValueError):
                previewer.parse_port_range(bad)

    def test_allocate_ports(self):
        rng = range(18100, 18104)
        prev = {"a": {"status": "up", "ports": {"web": 18100}}, "old": {"status": "down", "ports": {"web": 18101}}}
        self.assertEqual(previewer.allocate_ports("b", ["web", "api"], prev, rng), {"web": 18101, "api": 18102})
        # keeps its own ports on redeploy
        prev["b"] = {"status": "up", "ports": {"web": 18103, "api": 18102}}
        self.assertEqual(previewer.allocate_ports("b", ["web", "api"], prev, rng), {"web": 18103, "api": 18102})
        # full
        self.assertIsNone(previewer.allocate_ports("c", ["web", "api"], prev, rng))

    def test_evictions(self):
        prev = {
            "a": {"status": "up", "deployed_at": "2026-12-02"},
            "b": {"status": "up", "deployed_at": "2026-12-01"},
            "c": {"status": "down", "deployed_at": "2026-11-01"},
        }
        self.assertEqual(previewer.pick_evictions("new", prev, 2), ["b"])
        self.assertEqual(previewer.pick_evictions("a", prev, 2), [])  # a redeploy doesn't count twice
        self.assertEqual(previewer.pick_evictions("new", prev, 1), ["b", "a"])

    def test_pinned_previews_are_evicted_last(self):
        prev = {
            "a": {"status": "up", "deployed_at": "2026-12-01", "pinned": True},
            "b": {"status": "up", "deployed_at": "2026-12-03"},
            "c": {"status": "up", "deployed_at": "2026-12-02"},
        }
        self.assertEqual(previewer.pick_evictions("new", prev, 3), ["c"])  # older, but `a` is pinned
        self.assertEqual(previewer.pick_evictions("new", prev, 2), ["c", "b"])
        self.assertEqual(previewer.pick_evictions("new", prev, 1), ["c", "b", "a"])  # pins can't block e2e forever

    def test_request_order(self):
        reqs = [
            {"id": "u1", "action": "up", "requested_at": "t1"},
            {"id": "u2", "action": "up", "requested_at": "t2", "pin": True},
            {"id": "d", "action": "down", "requested_at": "t3"},
            {"id": "p", "action": "pin", "pinned": True, "requested_at": "t4"},
        ]
        self.assertEqual([r["id"] for r in previewer.order_requests(reqs)], ["d", "p", "u2", "u1"])

    def test_stored_e2e(self):
        self.assertEqual(previewer.stored_e2e({"e2e": {"status": "passed"}}), {"status": "passed"})
        for entry in (None, {}, {"e2e": None}, {"e2e": {"status": "running"}}):
            self.assertIsNone(previewer.stored_e2e(entry), entry)

    def test_check_pin_request(self):
        pin = {"v": 1, "id": "pv-o-a-1", "action": "pin", "pinned": True, "requested_at": "x"}
        self.assertIsNone(previewer.check_request(pin))
        for bad in (dict(pin, pinned="yes"), dict(pin, id="edge-o-a"), {k: v for k, v in pin.items() if k != "pinned"}):
            self.assertIsNotNone(previewer.check_request(bad), bad)
        up = {
            "v": 1,
            "id": "pv-o-a-1",
            "action": "up",
            "repo": "o/a",
            "sha": SHA,
            "bundle": "pv-o-a-1.bundle",
            "requested_at": "x",
        }
        self.assertIsNone(previewer.check_request(dict(up, pin=True)))
        self.assertIsNotNone(previewer.check_request(dict(up, pin=1)))

    def test_override_and_env(self):
        cfg = {"host": "192.168.1.5", "service_memory": "1g", "service_cpus": "1", "pids_limit": 256}
        compose = {"services": {"web": {}, "worker": {}}}
        contract = {"expose": {"web": {"port": 3000}}}
        o = previewer.build_override("pv-x-1", compose, contract, {"web": 18100}, cfg)
        self.assertEqual(o["services"]["web"]["ports"], ["192.168.1.5:18100:3000"])
        self.assertNotIn("ports", o["services"]["worker"])
        for svc in o["services"].values():
            self.assertEqual(svc["security_opt"], ["no-new-privileges:true"])
            self.assertEqual((svc["mem_limit"], svc["cpus"], svc["pids_limit"]), ("1g", 1.0, 256))
        self.assertNotIn("secrets", o)
        self.assertEqual(
            previewer.preview_env("pv-x-1", {"web": 18100, "my-api": 18101}, "10.0.0.2"),
            {
                "PREVIEW_ID": "pv-x-1",
                "PREVIEW_PROFILE": "demo",
                "PREVIEW_URL_WEB": "http://10.0.0.2:18100",
                "PREVIEW_URL_MY_API": "http://10.0.0.2:18101",
            },
        )
        o = previewer.build_override(
            "pv-x-1",
            compose,
            contract,
            {"web": 18100},
            cfg,
            {"worker": {"B_KEY": "/w/secrets/B_KEY", "A_KEY": "/w/secrets/A_KEY"}},
        )
        self.assertEqual(o["services"]["worker"]["secrets"], ["A_KEY", "B_KEY"])
        self.assertNotIn("secrets", o["services"]["web"])
        self.assertEqual(o["secrets"], {"A_KEY": {"file": "/w/secrets/A_KEY"}, "B_KEY": {"file": "/w/secrets/B_KEY"}})
        self.assertNotIn("environment", o["services"]["worker"])  # never as env: it would land on podman's argv

    def test_secrets_env_and_redact(self):
        text = "# c\n\nTMDB_API_KEY=abc123\nexport AI_API_KEY='sk-x y'\nlower=1\nBAD\nQQ=\"q\"\n"
        self.assertEqual(
            previewer.parse_secrets_env(text), {"TMDB_API_KEY": "abc123", "AI_API_KEY": "sk-x y", "QQ": "q"}
        )
        self.assertEqual(
            previewer.redact("key abc123 and sk-x y, q", ["abc123", "sk-x y", "q"]), "key *** and ***, q"
        )  # values under 4 characters aren't worth hiding (and match anything)
        self.assertIsNone(
            previewer.check_request(
                {
                    "v": 1,
                    "id": "pv-a",
                    "action": "up",
                    "requested_at": "t",
                    "repo": "o/a",
                    "sha": "a" * 40,
                    "bundle": "pv-a.bundle",
                    "profile": "live",
                }
            )
        )
        self.assertEqual(
            previewer.check_request(
                {
                    "v": 1,
                    "id": "pv-a",
                    "action": "up",
                    "requested_at": "t",
                    "repo": "o/a",
                    "sha": "a" * 40,
                    "bundle": "pv-a.bundle",
                    "profile": "prod",
                }
            ),
            "bad profile",
        )

    def test_expired(self):
        now = dt.datetime(2026, 12, 17, tzinfo=dt.UTC)
        self.assertTrue(previewer.expired({"status": "up", "deployed_at": "2026-12-10T00:00:00+00:00"}, now, 5))
        self.assertFalse(previewer.expired({"status": "up", "deployed_at": "2026-12-15T00:00:00+00:00"}, now, 5))
        self.assertFalse(previewer.expired({"status": "down", "deployed_at": "2026-01-01T00:00:00+00:00"}, now, 5))

    def test_comment(self):
        up = runner.preview_comment(
            {"sha": SHA},
            {
                "status": "up",
                "sha": SHA,
                "entry": "web",
                "entry_url": "http://h:18100/",
                "urls": {"web": "http://h:18100/", "api": "http://h:18101/"},
            },
            5,
        )
        self.assertTrue(up.startswith(runner.PREVIEW_MARKER))
        self.assertIn("**Open: http://h:18100/**", up)
        self.assertIn("api http://h:18101/", up)
        failed = runner.preview_comment({}, {"status": "failed", "problems": ["build failed"], "log_tail": "boom"}, 5)
        self.assertIn("- build failed", failed)
        self.assertIn("boom", failed)
        self.assertIn("queued", runner.preview_comment({"sha": SHA, "status": "requested"}, None, 5))


class HealthServer:
    """A local HTTP server answering 200 on every path, standing in for an exposed service."""

    def __enter__(self):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True).start()  # shutdown() waits a poll
        return self.srv.server_address[1]

    def __exit__(self, *a):
        self.srv.shutdown()


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class PreviewerFlowTests(unittest.TestCase):
    """The previewer end to end, with a fake compose command and a real git bundle."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.spool = t / "home", t / "spool"
        for d in ("requests", "results", "code"):
            (self.spool / d).mkdir(parents=True)
        self.calls = t / "calls.log"
        fake = t / "fake-compose"
        fake.write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\nexit 0\n')
        fake.chmod(0o755)
        self.fake = str(fake)
        repo = t / "repo"
        (repo / ".preview").mkdir(parents=True)
        (repo / ".preview" / "compose.yaml").write_text(
            'services:\n  web:\n    build: ..\n    environment: ["API=${PREVIEW_URL_WEB}"]\n'
        )
        self.repo = repo
        self.git = lambda *a: subprocess.run(
            ["git", "-C", str(repo), *a], check=True, capture_output=True, text=True
        ).stdout.strip()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, port: int, extra: str = "") -> str:
        (self.repo / ".preview" / "preview.toml").write_text(
            f"entry = 'web'\nstartup_timeout_s = 10\n{extra}\n[expose.web]\nport = 3000\n"
        )
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c", "--allow-empty")
        self.git("branch", "-f", "agent/1-x")
        self.port = port
        return self.git("rev-parse", "HEAD")

    def request(self, pid: str, sha: str, at: str, action: str = "up", profile: str | None = None) -> None:
        if action == "up":
            self.git(
                "bundle", "create", "--quiet", str(self.spool / "requests" / f"{pid}.bundle"), "refs/heads/agent/1-x"
            )
        req = {
            "v": 1,
            "id": pid,
            "action": action,
            "repo": "o/app",
            "pr": 1,
            "sha": sha,
            "bundle": f"{pid}.bundle",
            "requested_at": at,
        }
        if profile:
            req["profile"] = profile
        (self.spool / "requests" / f"{pid}.json").write_text(json.dumps(req))

    def previewer(self, port: int):
        cfg = {
            "host": "127.0.0.1",
            "ports": f"{port}-{port}",
            "max_previews": 2,
            "service_cpus": "1",
            "service_memory": "1g",
            "pids_limit": 64,
            "ttl_days": 5,
            "compose_cmd": [self.fake],
        }
        return previewer.Previewer(self.home, self.spool, cfg)

    def result(self, pid):
        return json.loads((self.spool / "results" / f"{pid}.json").read_text())

    def test_up_redeploy_and_down(self):
        with HealthServer() as port:
            sha = self.commit(port)
            self.request("pv-o-app-1", sha, "t1")
            # the fake compose "starts" nothing; the health server already listens on the only port in the range,
            # so the preview counts as healthy
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual(res["status"], "up", res)
            self.assertEqual(res["entry_url"], f"http://127.0.0.1:{port}/")
            self.assertEqual(self.previewer(port).cfg.get("link_host"), None)
            calls = self.calls.read_text()
            self.assertIn("-p pv-o-app-1", calls)
            self.assertIn(" build", calls)
            self.assertIn(" up -d", calls)
            override = json.loads((self.home / "work/pv-o-app-1/override.json").read_text())
            self.assertEqual(override["services"]["web"]["ports"], [f"127.0.0.1:{port}:3000"])
            # handled: a second run does nothing new
            n = len(calls.splitlines())
            self.previewer(port).run()
            self.assertEqual(len(self.calls.read_text().splitlines()), n)
            # teardown
            self.request("pv-o-app-1", sha, "t2", action="down")
            self.previewer(port).run()
            self.assertEqual(self.result("pv-o-app-1")["status"], "down")
            self.assertIn("down -v --remove-orphans", self.calls.read_text())
            self.assertFalse((self.home / "work/pv-o-app-1").exists())

    def test_start_runs_in_its_own_scope_build_does_not(self):
        """`up -d` goes through detach_cmd (systemd-run --scope on the server), so podman's port forwarders survive
        the oneshot unit's exit; the build stays in the unit's cgroup, under its CPU and memory caps."""
        scope_log = Path(self.tmp.name) / "scope.log"
        wrapper = Path(self.tmp.name) / "fake-systemd-run"
        wrapper.write_text(
            f'#!/bin/sh\necho "$@" >> {scope_log}\nwhile [ "${{1#--}}" != "$1" ]; do shift; done\nexec "$@"\n'
        )
        wrapper.chmod(0o755)
        with HealthServer() as port:
            sha = self.commit(port)
            self.request("pv-o-app-1", sha, "t1")
            p = self.previewer(port)
            p.cfg["detach_cmd"] = [str(wrapper), "--user", "--scope"]
            p.run()
            self.assertEqual(self.result("pv-o-app-1")["status"], "up")
            scoped = scope_log.read_text().splitlines()
            self.assertEqual(len(scoped), 1, scoped)
            self.assertRegex(scoped[0], r"^--user --scope --unit=cq-pv-o-app-1-\d+ nice -n 15 .* up -d --no-build$")
            self.assertIn(" build", self.calls.read_text())  # build still ran, outside the wrapper

    def test_live_profile_mounts_secrets_as_files(self):
        sec = self.home / "secrets"
        sec.mkdir(parents=True)
        (sec / "o__app.env").write_text("TMDB_API_KEY=tmdb-secret-value\nOTHER_KEY=not-asked-for\n")
        os.chmod(sec / "o__app.env", 0o600)
        with HealthServer() as port:
            sha = self.commit(port, "login = 'Admin, PIN 1234'\n[secrets]\nweb = ['TMDB_API_KEY', 'AI_API_KEY']")
            self.request("pv-o-app-1", sha, "t1", profile="live")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["profile"]), ("up", "live"), res)
            self.assertEqual(res["secrets_missing"], ["AI_API_KEY"])
            self.assertEqual(res["login"], "Admin, PIN 1234")
            wd = self.home / "work/pv-o-app-1"
            override = json.loads((wd / "override.json").read_text())
            f = wd / "secrets" / "TMDB_API_KEY"
            self.assertEqual(override["secrets"], {"TMDB_API_KEY": {"file": str(f)}})
            self.assertEqual(override["services"]["web"]["secrets"], ["TMDB_API_KEY"])
            self.assertEqual(f.read_text(), "tmdb-secret-value")
            self.assertEqual((f.stat().st_mode & 0o777, (wd / "secrets").stat().st_mode & 0o777), (0o444, 0o700))
            self.assertFalse((wd / "secrets" / "OTHER_KEY").exists())  # only what the contract asks for
            calls = self.calls.read_text()
            self.assertNotIn("tmdb-secret-value", calls)  # never on a command line
            self.assertIn("--profile live up -d --no-build", calls)
            # switching to demo: fresh data (down -v), no secrets left behind
            self.request("pv-o-app-1", sha, "t2", profile="demo")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["profile"]), ("up", "demo"), res)
            self.assertIn(
                "--profile demo --profile live --profile e2e down --remove-orphans -v", self.calls.read_text()
            )
            self.assertFalse((wd / "secrets").exists())
            self.assertNotIn("secrets", json.loads((wd / "override.json").read_text()))
            self.assertIn("--profile demo up -d --no-build", self.calls.read_text())

    def test_generated_secrets_are_shared_kept_and_reset_with_the_data(self):
        (self.repo / ".preview" / "compose.yaml").write_text(
            "services:\n  web:\n    build: ..\n  db:\n    image: postgres@sha256:" + "a" * 64 + "\n"
        )
        with HealthServer() as port:
            sha = self.commit(
                port, "seed = 'web: ./seed'\n[generated]\nweb = ['SECRET_KEY', 'DB_PASSWORD']\ndb = ['DB_PASSWORD']"
            )
            self.request("pv-o-app-1", sha, "t1")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual(res["status"], "up", res)
            wd = self.home / "work/pv-o-app-1"
            override = json.loads((wd / "override.json").read_text())
            self.assertEqual(override["services"]["web"]["secrets"], ["DB_PASSWORD", "SECRET_KEY"])
            self.assertEqual(override["services"]["db"]["secrets"], ["DB_PASSWORD"])
            pw = (wd / "generated" / "DB_PASSWORD").read_text()
            self.assertGreaterEqual(len(pw), 40)
            self.assertNotEqual(pw, (wd / "generated" / "SECRET_KEY").read_text())
            self.assertEqual((wd / "generated").stat().st_mode & 0o777, 0o700)
            self.assertNotIn(pw, self.calls.read_text())
            seeds = self.calls.read_text().count("exec -T web")
            # a new commit on the same PR keeps the data, so it keeps the values (and doesn't re-seed)
            sha2 = self.commit(
                port,
                "seed = 'web: ./seed'\n[generated]\nweb = ['SECRET_KEY', 'DB_PASSWORD']\ndb = ['DB_PASSWORD']\n# v2",
            )
            self.request("pv-o-app-1", sha2, "t2")
            self.previewer(port).run()
            self.assertEqual(self.result("pv-o-app-1")["status"], "up")
            self.assertEqual((wd / "generated" / "DB_PASSWORD").read_text(), pw)
            self.assertEqual(self.calls.read_text().count("exec -T web"), seeds)
            # a profile switch starts from fresh data: fresh values
            self.request("pv-o-app-1", sha2, "t3", profile="live")
            self.previewer(port).run()
            self.assertEqual(self.result("pv-o-app-1")["status"], "up")
            self.assertNotEqual((wd / "generated" / "DB_PASSWORD").read_text(), pw)
            # teardown deletes them
            self.request("pv-o-app-1", sha2, "t4", action="down")
            self.previewer(port).run()
            self.assertFalse(wd.exists())

    def test_generated_values_are_redacted_from_logs(self):
        Path(self.fake).write_text(
            f'#!/bin/sh\necho "$@" >> {self.calls}\n'
            f'case " $* " in *" build"*) cat {self.home}/work/pv-o-app-1/generated/SECRET_KEY; '
            "exit 1 ;; esac\nexit 0\n"
        )
        with HealthServer() as port:
            sha = self.commit(port, "[generated]\nweb = ['SECRET_KEY']")
            self.request("pv-o-app-1", sha, "t1")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual(res["status"], "failed")
            key = (self.home / "work/pv-o-app-1/generated/SECRET_KEY").read_text()
            self.assertNotIn(key, json.dumps(res))
            self.assertIn("***", res["log_tail"])

    def test_egress_gate_in_the_override(self):
        (self.repo / ".preview" / "compose.yaml").write_text(
            "services:\n  web:\n    build: ..\n  e2e:\n    build: ../e2e\n    profiles: [e2e]\n"
        )
        with HealthServer() as port:
            sha = self.commit(port, "e2e = 'e2e: true'")
            self.request("pv-o-app-1", sha, "t1")
            req = json.loads((self.spool / "requests" / "pv-o-app-1.json").read_text())
            req["egress"] = ["api.example.com", "10.0.0.1"]
            (self.spool / "requests" / "pv-o-app-1.json").write_text(json.dumps(req))
            p = self.previewer(port)
            p.run()  # no gate_image: refused, as the server's problem
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["cause"]), ("failed", "server"), res)
            self.request("pv-o-app-1", sha, "t2")
            req = json.loads((self.spool / "requests" / "pv-o-app-1.json").read_text())
            req["egress"] = ["api.example.com", "10.0.0.1"]
            (self.spool / "requests" / "pv-o-app-1.json").write_text(json.dumps(req))
            p = self.previewer(port)
            p.cfg["gate_image"] = "gate@sha256:" + "b" * 64
            p.run()
            self.assertEqual(self.result("pv-o-app-1")["status"], "up")
            wd = self.home / "work/pv-o-app-1"
            o = json.loads((wd / "override.json").read_text())
            self.assertEqual(o["networks"], {"cq_internal": {"internal": True}, "cq_external": {}})
            web, gate, e2e = o["services"]["web"], o["services"]["cq-gate"], o["services"]["e2e"]
            self.assertNotIn("ports", web)
            self.assertEqual(web["networks"], ["cq_internal"])
            self.assertEqual(web["environment"]["HTTPS_PROXY"], "http://cq-gate:3128")
            self.assertIn("web", web["environment"]["NO_PROXY"].split(","))
            self.assertEqual((e2e["networks"], "environment" in e2e), (["cq_external"], False))
            self.assertEqual(gate["ports"], [f"127.0.0.1:{port}:20001"])
            self.assertEqual(gate["networks"], ["cq_internal", "cq_external"])
            cmd = " ".join(gate["command"])
            self.assertIn("--forward 20001:web:3000", cmd)
            self.assertIn("--allow api.example.com", cmd)
            self.assertNotIn("10.0.0.1", cmd)  # IP addresses never pass
            self.assertEqual(gate["volumes"], [f"{wd / 'cq-gate.py'}:/cq-gate.py:ro"])
            self.assertTrue((wd / "cq-gate.py").read_text().startswith("#!/usr/bin/env python3"))

    def e2e_compose(self, run_script: str) -> None:
        """compose.yaml with an e2e service, and a fake compose whose `run` does `run_script`."""
        (self.repo / ".preview" / "compose.yaml").write_text(
            "services:\n  web:\n    build: ..\n  e2e:\n    build: ../e2e\n    profiles: [e2e]\n"
            '    environment: ["BASE_URL=${PREVIEW_URL_WEB}"]\n'
        )
        Path(self.fake).write_text(
            f'#!/bin/sh\necho "$@" >> {self.calls}\ncase " $* " in *" run "*) {run_script} ;; esac\nexit 0\n'
        )

    def test_e2e_runs_after_seed_on_demo(self):
        self.e2e_compose("echo '3 passed'; exit 0")
        with HealthServer() as port:
            sha = self.commit(port, "seed = 'web: ./seed'\ne2e = 'e2e: npx playwright test'")
            self.request("pv-o-app-1", sha, "t1")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["e2e"]["status"]), ("up", "passed"), res)
            self.assertIn("3 passed", res["e2e"]["log_tail"])
            calls = self.calls.read_text().splitlines()
            build = next(c for c in calls if c.endswith(" build"))
            self.assertIn("--profile demo --profile e2e build", build)  # built with everything else
            up = next(c for c in calls if " up -d" in c)
            self.assertNotIn("e2e", up)  # never started by `up`
            run = next(i for i, c in enumerate(calls) if " run " in c)
            seed = next(i for i, c in enumerate(calls) if "exec -T web" in c)
            self.assertGreater(run, seed)
            self.assertIn(
                "--profile demo --profile e2e run --rm --no-deps -T --name pv-o-app-1-e2e e2e sh -c "
                "npx playwright test",
                calls[run],
            )

    def test_e2e_failure_is_reported_and_preview_stays_up(self):
        self.e2e_compose("echo '1 failed: login.spec.ts'; exit 1")
        with HealthServer() as port:
            sha = self.commit(port, "e2e = 'e2e: npx playwright test'")
            self.request("pv-o-app-1", sha, "t1")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["e2e"]["status"]), ("up", "failed"), res)
            self.assertIn("exit 1", res["e2e"]["detail"])
            self.assertIn("login.spec.ts", res["e2e"]["log_tail"])

    def test_e2e_timeout(self):
        self.e2e_compose("echo started; sleep 60")
        with HealthServer() as port:
            sha = self.commit(port, "e2e = 'e2e: npx playwright test'\ne2e_timeout_s = 30")
            self.request("pv-o-app-1", sha, "t1")
            p = self.previewer(port)
            real = subprocess.run

            def short(cmd, *a, **k):  # the contract's minimum is 30 s; don't wait that long here
                if " run " in " ".join(map(str, cmd)) and k.get("timeout") == 30:
                    k["timeout"] = 1
                return real(cmd, *a, **k)

            with mock.patch.object(previewer.subprocess, "run", side_effect=short):
                p.run()
            res = self.result("pv-o-app-1")
            self.assertEqual(res["e2e"]["status"], "timeout", res)
            self.assertIn("started", res["e2e"]["log_tail"])
            self.assertIn("rm -f pv-o-app-1-e2e", self.calls.read_text())

    def test_e2e_skipped_on_live(self):
        self.e2e_compose("exit 1")
        with HealthServer() as port:
            sha = self.commit(port, "e2e = 'e2e: npx playwright test'")
            self.request("pv-o-app-1", sha, "t1", profile="live")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["e2e"]["status"]), ("up", "skipped"), res)
            calls = self.calls.read_text()
            self.assertNotIn(" run ", calls)
            self.assertNotIn("--profile e2e build", calls)  # not even built

    def test_build_failure_is_the_repos(self):
        Path(self.fake).write_text(
            f'#!/bin/sh\necho "$@" >> {self.calls}\ncase " $* " in *" build "*) exit 1 ;; esac\n'
        )
        with HealthServer() as port:
            sha = self.commit(port)
            self.request("pv-o-app-1", sha, "t1")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["cause"]), ("failed", "repo"), res)

    def test_seed_runs_again_when_live_keys_change(self):
        sec = self.home / "secrets"
        sec.mkdir(parents=True)
        env = sec / "o__app.env"
        with HealthServer() as port:
            sha = self.commit(port, "seed = 'web: ./seed'\n[secrets]\nweb = ['TMDB_API_KEY']")
            seeds = lambda: self.calls.read_text().count("exec -T web sh -c ./seed")  # noqa: E731
            n = 0
            for at, content, reseed in (
                ("t1", None, True),  # no file yet: first seed
                ("t2", None, False),  # new commit, nothing changed
                ("t3", "TMDB_API_KEY=k1\n", True),  # key added
                ("t4", "TMDB_API_KEY=k1\n", False),  # same key
                ("t5", "TMDB_API_KEY=k2\n", True),
            ):  # key rotated
                if content is not None:
                    env.write_text(content)
                    os.chmod(env, 0o600)
                self.request("pv-o-app-1", sha, at, profile="live")
                self.previewer(port).run()
                self.assertEqual(self.result("pv-o-app-1")["status"], "up", at)
                n += reseed
                self.assertEqual(seeds(), n, at)

    def test_live_refuses_a_secrets_file_others_can_read(self):
        sec = self.home / "secrets"
        sec.mkdir(parents=True)
        (sec / "o__app.env").write_text("TMDB_API_KEY=x1234\n")
        os.chmod(sec / "o__app.env", 0o640)
        with HealthServer() as port:
            sha = self.commit(port, "[secrets]\nweb = ['TMDB_API_KEY']")
            self.request("pv-o-app-1", sha, "t1", profile="live")
            self.previewer(port).run()
            res = self.result("pv-o-app-1")
            self.assertEqual(res["status"], "failed")
            self.assertIn("chmod 600", res["problems"][0])
            self.assertNotIn(" up -d", self.calls.read_text())

    def test_link_host_in_urls_health_on_host(self):
        with HealthServer() as port:
            sha = self.commit(port)
            self.request("pv-o-app-1", sha, "t1")
            p = self.previewer(port)
            p.cfg["link_host"] = "previews.home.arpa"
            p.run()
            res = self.result("pv-o-app-1")
            self.assertEqual(res["status"], "up", res)  # health went to 127.0.0.1
            self.assertEqual(res["entry_url"], f"http://previews.home.arpa:{port}/")

    def test_lint_failure_never_builds(self):
        (self.repo / ".preview" / "compose.yaml").write_text("services:\n  web:\n    build: ..\n    privileged: true\n")
        sha = self.commit(18100)
        self.request("pv-o-app-1", sha, "t1")
        self.previewer(18100).run()
        res = self.result("pv-o-app-1")
        self.assertEqual(res["status"], "failed")
        self.assertTrue(any("`privileged`" in p for p in res["problems"]), res["problems"])
        self.assertNotIn("build", self.calls.read_text() if self.calls.exists() else "")

    def test_e2e_result_survives_eviction(self):
        """The runner reads results every 15 minutes: a teardown result must still carry the finished e2e run."""
        self.e2e_compose("echo '3 passed'; exit 0")
        with HealthServer() as port:
            sha = self.commit(port, "e2e = 'e2e: npx playwright test'")
            self.request("pv-o-app-1", sha, "t1")
            pv = self.previewer(port)
            pv.run()
            pv.down("pv-o-app-1", "evicted")
            res = self.result("pv-o-app-1")
            self.assertEqual((res["status"], res["sha"], res["e2e"]["status"]), ("evicted", sha, "passed"), res)

    def test_pin_request_and_pinned_build(self):
        with HealthServer() as port:
            sha = self.commit(port)
            self.request("pv-o-app-1", sha, "t1")
            req = json.loads((self.spool / "requests/pv-o-app-1.json").read_text())
            (self.spool / "requests/pv-o-app-1.json").write_text(json.dumps(dict(req, pin=True)))
            self.previewer(port).run()
            self.assertTrue(self.previewer(port).state["previews"]["pv-o-app-1"]["pinned"])
            (self.spool / "requests/pv-o-app-1.json").write_text(
                json.dumps({"v": 1, "id": "pv-o-app-1", "action": "pin", "pinned": False, "requested_at": "t2"})
            )
            self.previewer(port).run()
            entry = self.previewer(port).state["previews"]["pv-o-app-1"]
            self.assertEqual((entry["pinned"], entry["status"]), (False, "up"))  # nothing rebuilt or stopped

    def test_interrupted_build_is_recovered(self):
        pv = self.previewer(18100)
        pv.state["previews"]["pv-o-app-1"] = {
            "status": "building",
            "repo": "o/app",
            "pr": 1,
            "sha": SHA,
            "ports": {"web": 18100},
        }
        pv.save()
        self.previewer(18100).run()
        self.assertEqual(self.previewer(18100).state["previews"]["pv-o-app-1"]["status"], "failed")
        res = self.result("pv-o-app-1")
        self.assertEqual((res["status"], res["cause"]), ("failed", "server"))

    def test_queue_positions_and_run_budget(self):
        sha = self.commit(18100)
        self.request("pv-o-app-1", sha, "t1")
        pv = self.previewer(18100)
        pv.report_queue(
            [
                {"id": "pv-o-app-1", "action": "up", "repo": "o/app", "pr": 1, "sha": sha},
                {"id": "pv-o-app-2", "action": "up", "repo": "o/app", "pr": 2, "sha": sha},
            ]
        )
        self.assertEqual((self.result("pv-o-app-2")["status"], self.result("pv-o-app-2")["ahead"]), ("queued", 2))
        pv.cfg["run_budget_min"] = -1  # already used up: nothing new starts, the request waits for the next run
        pv.run()
        self.assertNotIn("build", self.calls.read_text() if self.calls.exists() else "")
        self.assertNotIn("pv-o-app-1", pv.state["handled"])

    def test_agent_running_defers(self):
        sha = self.commit(18100)
        self.request("pv-o-app-1", sha, "t1")
        (self.spool / "requests" / ".agent-running").touch()
        self.previewer(18100).run()
        self.assertEqual(self.result("pv-o-app-1")["status"], "deferred")
        self.assertNotIn("build", self.calls.read_text() if self.calls.exists() else "")

    def test_a_build_does_not_wait_for_the_agent_forever(self):
        def ago(minutes):
            return (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes)).isoformat()

        (self.spool / "requests" / ".agent-running").touch()
        with HealthServer() as port:
            sha = self.commit(port)
            self.request("pv-o-app-1", sha, ago(5))
            self.previewer(port).run()
            self.assertEqual(self.result("pv-o-app-1")["status"], "deferred")
            self.request("pv-o-app-1", sha, ago(25))
            self.previewer(port).run()
            self.assertEqual(self.result("pv-o-app-1")["status"], "up")

    def test_bad_requests_ignored(self):
        (self.spool / "requests" / "pv-o-app-1.json").write_text(
            json.dumps({"v": 1, "id": "pv-o-app-2", "action": "down", "requested_at": "x"})
        )
        (self.spool / "requests" / "junk.json").write_text("{not json")
        self.previewer(18100).run()
        self.assertEqual(list((self.spool / "results").iterdir()), [])

    def test_unhealthy(self):
        sha = self.commit(1)
        self.request("pv-o-app-1", sha, "t1")
        p = self.previewer(18190)  # nothing listens there
        p.cfg["ports"] = "18190-18190"
        with short_health_wait():
            p.run()
        res = self.result("pv-o-app-1")
        self.assertEqual(res["status"], "failed")
        self.assertIn("not healthy in time: web", res["problems"][0])


class RunnerPreviewTests(unittest.TestCase):
    """request_preview / sync_previews with a temp spool, a real mirror and a fake GitHub."""

    def setUp(self):
        import argparse

        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.spool = t / "spool"
        for d in ("requests", "results", "code"):
            (self.spool / d).mkdir(parents=True)
        self.mirror = t / "mirror"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.mirror)], check=True)
        (self.mirror / ".preview").mkdir()
        (self.mirror / ".preview" / "preview.toml").write_text("entry='web'\n")
        g = lambda *a: subprocess.run(
            ["git", "-C", str(self.mirror), *a],
            check=True,
            capture_output=True,  # noqa: E731
            text=True,
        ).stdout.strip()
        g("add", "-A")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c")
        g("update-ref", "refs/runner/i1", "HEAD")
        self.sha = g("rev-parse", "HEAD")
        r = runner.Runner.__new__(runner.Runner)
        r.args = argparse.Namespace()
        r.readonly = False
        r.queue = Path(__file__).parents[2]
        r.home = t
        r.work, r.state = t / "work", t / "state"
        r.work.mkdir()
        r.state.mkdir()
        r.cfg = {
            "preview": {"enabled": True, "host": "192.168.1.5", "spool": str(self.spool), "ttl_days": 5},
            "limits": {"task_timeout_min": 90},
        }
        r.repos = {"o/app": {"preview": True}, "o/other": {}}
        r.writes = []
        r.pr_state = "open"

        def gh_write(desc, *a, input=None, **k):
            r.writes.append((desc, a, input))
            return json.dumps({"id": 555}) if a[:3] == ("api", "-X", "POST") else ""

        r.gh_write = gh_write
        r.private = True
        r.gh_json = lambda *a, **k: ({"private": r.private} if a[1].count("/") == 2 else {"state": r.pr_state})
        r.prs = []  # the bot's open PRs, for the `preview` label (sync_preview_pins)
        r.scan_prs = lambda repo: r.prs if repo == "o/app" else []
        self.r = r

    def tearDown(self):
        self.tmp.cleanup()

    def test_request_carries_the_owners_egress_list_only(self):
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        req = json.loads((self.spool / "requests" / "pv-o-app-7.json").read_text())
        self.assertNotIn("egress", req)  # not set: no gate
        self.r.repos["o/app"]["preview_egress"] = ["api.themoviedb.org", "192.168.7.9", ".stripe.com"]
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        req = json.loads((self.spool / "requests" / "pv-o-app-7.json").read_text())
        self.assertEqual(req["egress"], ["api.themoviedb.org", ".stripe.com"])
        self.r.repos["o/app"]["preview_egress"] = []
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        self.assertEqual(json.loads((self.spool / "requests" / "pv-o-app-7.json").read_text())["egress"], [])

    def test_request_writes_spool_and_comment(self):
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        req = json.loads((self.spool / "requests/pv-o-app-7.json").read_text())
        self.assertEqual((req["action"], req["sha"], req["pr"]), ("up", self.sha, 7))
        self.assertIsNone(previewer.check_request(req))
        self.assertTrue((self.spool / "requests/pv-o-app-7.bundle").stat().st_size > 0)
        self.assertEqual(oct((self.spool / "requests/pv-o-app-7.json").stat().st_mode & 0o777), "0o640")
        for name in (
            "cq_contract.py",
            "names.py",
            "runner.py",
            "previewer.py",
            "previewer.json",
            "install-previewer.sh",
            "claude-preview.path",
        ):
            self.assertTrue((self.spool / "code" / name).exists(), name)
        self.assertEqual(json.loads((self.spool / "code/previewer.json").read_text())["host"], "192.168.1.5")
        desc, args, body = self.r.writes[0]
        self.assertIn("repos/o/app/issues/7/comments", args)
        self.assertTrue(body.startswith(runner.PREVIEW_MARKER))
        self.assertEqual(json.loads((self.r.state / "previews.json").read_text())["pv-o-app-7"]["comment_id"], 555)

    def test_no_request_when_off_or_no_contract(self):
        self.r.request_preview("o/other", "https://github.com/o/other/pull/7", self.mirror, "refs/runner/i1")
        self.r.cfg["preview"]["enabled"] = False
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        self.assertEqual(list((self.spool / "requests").iterdir()), [])
        self.r.cfg["preview"]["enabled"] = True
        (self.mirror / ".preview" / "preview.toml").unlink()
        subprocess.run(
            ["git", "-C", str(self.mirror), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "rm"],
            check=True,
        )
        subprocess.run(["git", "-C", str(self.mirror), "update-ref", "refs/runner/i2", "HEAD"], check=True)
        self.r.request_preview("o/app", "https://github.com/o/app/pull/8", self.mirror, "refs/runner/i2")
        self.assertEqual(list((self.spool / "requests").iterdir()), [])

    def test_sync_updates_comment_then_tears_down(self):
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        res = {
            "v": 1,
            "id": "pv-o-app-7",
            "status": "up",
            "sha": self.sha,
            "at": "t1",
            "entry": "web",
            "entry_url": "http://192.168.1.5:18100/",
            "urls": {"web": "http://192.168.1.5:18100/"},
        }
        (self.spool / "results/pv-o-app-7.json").write_text(json.dumps(res))
        self.r.writes.clear()
        self.r.sync_previews()
        self.assertEqual(len(self.r.writes), 1)
        desc, args, body = self.r.writes[0]
        self.assertIn("repos/o/app/issues/comments/555", args)
        self.assertIn("**Open: http://192.168.1.5:18100/**", body)
        self.r.sync_previews()  # same result: no second update
        self.assertEqual(len(self.r.writes), 1)
        self.r.pr_state = "closed"
        self.r.sync_previews()
        req = json.loads((self.spool / "requests/pv-o-app-7.json").read_text())
        self.assertEqual(req["action"], "down")
        self.assertIsNone(previewer.check_request(req))
        self.assertFalse((self.spool / "requests/pv-o-app-7.bundle").exists())

    def e2e_commit(self):
        (self.mirror / ".preview" / "preview.toml").write_text("entry='web'\ne2e = 'e2e: npx playwright test'\n")
        g = lambda *a: subprocess.run(
            ["git", "-C", str(self.mirror), *a],
            check=True,
            capture_output=True,  # noqa: E731
            text=True,
        ).stdout.strip()
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "e2e")
        g("update-ref", "refs/runner/i2", "HEAD")
        self.sha = g("rev-parse", "HEAD")

    def statuses(self):
        return [
            dict(x.split("=", 1) for x in a if "=" in x and not x.startswith("body"))
            for _, a, _ in self.r.writes
            if any("/statuses/" in x for x in a)
        ]

    def test_e2e_status_follows_the_preview(self):
        self.e2e_commit()
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i2")
        st = self.statuses()
        self.assertEqual([(x["state"], x["context"]) for x in st], [("pending", runner.PREVIEW_E2E_CONTEXT)])
        self.assertTrue(st[0]["target_url"].endswith("/pull/7#issuecomment-555"))
        self.assertIn(f"repos/o/app/statuses/{self.sha}", self.r.writes[-1][1])
        base = {
            "v": 1,
            "id": "pv-o-app-7",
            "status": "up",
            "sha": self.sha,
            "entry": "web",
            "entry_url": "http://h:18100/",
            "urls": {"web": "http://h:18100/"},
        }
        for at, e2e, want in (
            ("t1", {"status": "running"}, "pending"),
            ("t2", {"status": "failed", "detail": "exit 1", "log_tail": "boom"}, "failure"),
            ("t3", {"status": "failed", "detail": "exit 1"}, None),  # unchanged: nothing posted
            ("t4", {"status": "passed"}, "success"),
        ):
            (self.spool / "results/pv-o-app-7.json").write_text(json.dumps({**base, "at": at, "e2e": e2e}))
            self.r.writes.clear()
            self.r.sync_previews()
            self.assertEqual([x["state"] for x in self.statuses()], [want] if want else [], at)

    def test_server_error_retries_e2e_once(self):
        self.e2e_commit()
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i2")
        asked = []
        self.r.preview_pr = lambda repo, number: asked.append((repo, number)) or 0
        for at, want, n in (("t1", [], 1), ("t2", ["error"], 1)):  # once per commit, then the error stands
            res = {"v": 1, "id": "pv-o-app-7", "status": "evicted", "sha": self.sha, "at": at}
            (self.spool / "results/pv-o-app-7.json").write_text(json.dumps(res))
            states = self.r.read_json("previews.json", {})
            states["pv-o-app-7"]["e2e_state"] = "pending"
            self.r.write_json("previews.json", states)
            self.r.writes.clear()
            self.r.sync_previews()
            self.assertEqual([x["state"] for x in self.statuses()], want, at)
            self.assertEqual(asked, [("o/app", 7)] * n, at)

    def test_owner_preview_label_brings_it_back_and_pins(self):
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        states = self.r.read_json("previews.json", {})
        states["pv-o-app-7"]["status"] = "evicted"
        self.r.write_json("previews.json", states)
        self.r.owner = "octo-owner"
        events = [{"event": "labeled", "label": {"name": "preview"}, "actor": {"login": "someone"}}]
        self.r.gh_json = lambda *a, **k: events if "/events" in a[1] else {"state": "open"}
        self.r.prs = [{"number": 7, "labels": [{"name": "preview"}]}]
        asked = []
        self.r.preview_pr = lambda repo, number: asked.append(number) or 0
        self.r.sync_preview_pins()
        self.assertEqual(asked, [])  # only the owner's label counts
        events[0]["actor"]["login"] = "octo-owner"
        self.r.sync_preview_pins()
        self.assertEqual(asked, [7])
        self.assertTrue(self.r.read_json("previews.json", {})["pv-o-app-7"]["pin"])
        # up again: label removed -> unpin request
        states = self.r.read_json("previews.json", {})
        states["pv-o-app-7"].update(status="up", pin_sent=True)
        self.r.write_json("previews.json", states)
        self.r.prs[0]["labels"] = []
        self.r.sync_preview_pins()
        req = json.loads((self.spool / "requests/pv-o-app-7.json").read_text())
        self.assertEqual((req["action"], req["pinned"]), ("pin", False))
        self.assertFalse(self.r.read_json("previews.json", {})["pv-o-app-7"]["pin"])

    def test_preview_failing_before_e2e(self):
        self.e2e_commit()
        self.r.preview_pr = lambda repo, number: 1  # the retry can't start: the error is posted after all
        for cause, want in (("repo", "failure"), ("server", "error"), (None, "error")):
            self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i2")
            res = {
                "v": 1,
                "id": "pv-o-app-7",
                "status": "failed",
                "sha": self.sha,
                "at": f"t-{cause}",
                "problems": ["build failed"],
                **({"cause": cause} if cause else {}),
            }
            (self.spool / "results/pv-o-app-7.json").write_text(json.dumps(res))
            self.r.writes.clear()
            self.r.sync_previews()
            self.assertEqual([x["state"] for x in self.statuses()], [want], cause)

    def test_no_e2e_status_on_live_or_without_tests(self):
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        self.assertEqual(self.statuses(), [])  # no `e2e` in the contract
        self.e2e_commit()
        self.r.repos["o/app"]["preview_profile"] = "live"
        self.r.writes.clear()
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i2")
        self.assertEqual(self.statuses(), [])

    def test_followup_gets_the_e2e_log(self):
        res = {
            "v": 1,
            "id": "pv-o-app-7",
            "status": "up",
            "sha": self.sha,
            "at": "t",
            "e2e": {"status": "failed", "detail": "exit 1 after 9 s", "log_tail": "login.spec.ts: expected 200"},
        }
        (self.spool / "results/pv-o-app-7.json").write_text(json.dumps(res))
        text = self.r.preview_failure_text("o/app", 7)
        self.assertIn("<untrusted>", text)
        self.assertIn("login.spec.ts: expected 200", text)
        self.assertIn("e2e: failed: exit 1 after 9 s", text)
        self.assertIn("result is gone", self.r.preview_failure_text("o/app", 8))

    def test_result_for_older_commit_ignored(self):
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        (self.spool / "results/pv-o-app-7.json").write_text(
            json.dumps({"v": 1, "id": "pv-o-app-7", "status": "up", "sha": "b" * 40, "at": "t0"})
        )
        self.r.writes.clear()
        self.r.sync_previews()
        self.assertEqual(self.r.writes, [])

    def test_preview_pr_refuses_forks_and_closed(self):
        self.r.mirror = lambda repo: self.mirror
        for pr in (
            {"state": "closed", "head": {"repo": {"full_name": "o/app"}}},
            {"state": "open", "head": {"repo": {"full_name": "evil/app"}, "ref": "x", "sha": self.sha}},
        ):
            self.r.gh_json = lambda *a, pr=pr, **k: pr
            self.assertEqual(self.r.preview_pr("o/app", 7), 1)
        self.assertEqual(list((self.spool / "requests").iterdir()), [])
        subprocess.run(["git", "-C", str(self.mirror), "branch", "feature"], check=True)
        self.r.gh_json = lambda *a, **k: {
            "state": "open",
            "html_url": "https://github.com/o/app/pull/7",
            "head": {"repo": {"full_name": "o/app"}, "ref": "feature", "sha": self.sha},
        }
        self.assertEqual(self.r.preview_pr("o/app", 7), 0)
        self.assertTrue((self.spool / "requests/pv-o-app-7.json").exists())

    def test_bundle_from_runner_ref_checks_out(self):
        """The runner bundles refs/runner/<task>; the previewer must get that exact commit out of it."""
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        req = json.loads((self.spool / "requests/pv-o-app-7.json").read_text())
        t = Path(self.tmp.name)
        p = previewer.Previewer(
            t / "phome",
            self.spool,
            {"host": "127.0.0.1", "ports": "18100-18101", "max_previews": 1, "compose_cmd": ["true"]},
        )
        dest, logf = t / "checkout", t / "log.txt"
        logf.write_text("")
        self.assertEqual(p.checkout(req, dest, logf), [], logf.read_text())
        head = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()
        self.assertEqual(head, self.sha)
        self.assertTrue((dest / ".preview/preview.toml").exists())

    def test_code_ships_while_disabled(self):
        self.r.cfg["preview"] = {"enabled": False, "host": "", "spool": str(self.spool)}
        self.r.sync_preview_code()
        self.assertTrue((self.spool / "code/install-previewer.sh").exists())
        cfg = json.loads((self.spool / "code/previewer.json").read_text())
        self.assertEqual((cfg["enabled"], cfg["host"]), (False, ""))
        self.r.sync_previews()  # off: no comments, no requests
        self.assertEqual(self.r.writes, [])
        self.assertEqual(list((self.spool / "requests").iterdir()), [])

    def previewer_from_spool(self) -> subprocess.CompletedProcess:
        """What the systemd unit runs, from the shipped files only. Previews are off, so it stops right away."""
        env = {"PATH": os.environ["PATH"], "CQ_SPOOL": str(self.spool), "CQ_PREVIEW_HOME": self.tmp.name}
        return subprocess.run(
            [sys.executable, "-I", str(self.spool / "code/previewer.py")],
            env=env,
            cwd="/",
            capture_output=True,
            text=True,
        )

    def test_shipped_previewer_has_its_imports(self):
        """Every module a shipped file imports is the standard library's, PyYAML or shipped before that file."""
        seen: set[str] = set()
        for rel in runner.PREVIEW_CODE:
            if not rel.endswith(".py"):
                continue
            tree = ast.parse((BIN.parent / rel).read_text())
            # runner.py loads its other modules when it needs them, which it never does for the previewer
            for node in tree.body if rel == "bin/runner.py" else ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    self.assertEqual(node.level, 0, rel)
                    names = [node.module or ""]
                else:
                    continue
                for name in {n.split(".")[0] for n in names} - sys.stdlib_module_names:
                    if rel == "bin/previewer.py":
                        self.assertIn(name, {"yaml", "cq_contract"})
                    self.assertIn(name, seen | {"yaml"}, f"{rel} imports {name}")
            seen.add(Path(rel).stem)
        self.assertIn("previewer", seen)
        self.assertIn("runner", seen)  # for one release: a previewer.py from before cq_contract.py imports it

    def test_shipped_previewer_runs(self):
        self.r.cfg["preview"] = {"enabled": False, "host": "", "spool": str(self.spool)}
        self.r.sync_preview_code()
        done = self.previewer_from_spool()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("previews are off", done.stderr)

    def test_previewer_waits_for_its_module(self):
        """A runner that started before cq_contract.py existed ships the new previewer.py without it."""
        self.r.sync_preview_code()
        (self.spool / "code/cq_contract.py").unlink()
        done = self.previewer_from_spool()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("on its next run", done.stdout)

    def test_off_reasons(self):
        self.assertIsNone(self.r.preview_off_reason("o/app"))
        self.assertIn("preview = true", self.r.preview_off_reason("o/other"))
        self.r.cfg["preview"]["host"] = ""
        self.assertIn("local.toml", self.r.preview_off_reason("o/app"))
        self.r.cfg["preview"]["enabled"] = False
        self.assertIn("enabled = true", self.r.preview_off_reason("o/app"))
        self.r.cfg["preview"]["enabled"] = True
        self.r.cfg["preview"]["host"] = "192.168.1.5"
        self.r.cfg["preview"]["spool"] = "/nonexistent"
        self.assertIn("cq-spool group", self.r.preview_off_reason("o/app"))

    def test_preview_pr_without_contract(self):
        self.r.mirror = lambda repo: self.mirror
        g = lambda *a: subprocess.run(
            ["git", "-C", str(self.mirror), *a],
            check=True,
            capture_output=True,  # noqa: E731
            text=True,
        ).stdout.strip()
        g("checkout", "-q", "-b", "old")
        g("rm", "-q", "-r", ".preview")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "old")
        self.r.gh_json = lambda *a, **k: {
            "state": "open",
            "html_url": "https://github.com/o/app/pull/9",
            "head": {"repo": {"full_name": "o/app"}, "ref": "old", "sha": g("rev-parse", "HEAD")},
        }
        self.assertEqual(self.r.preview_pr("o/app", 9), 1)
        self.assertEqual(list((self.spool / "requests").iterdir()), [])

    def test_public_repo_never_shows_the_address(self):
        self.r.private = False
        self.r.request_preview("o/app", "https://github.com/o/app/pull/7", self.mirror, "refs/runner/i1")
        res = {
            "v": 1,
            "id": "pv-o-app-7",
            "status": "failed",
            "sha": self.sha,
            "at": "t1",
            "problems": ["not healthy"],
            "log_tail": "bind 192.168.1.5:18100:3000 failed; 192.168.1.50 ok",
        }
        (self.spool / "results/pv-o-app-7.json").write_text(json.dumps(res))
        self.r.sync_previews()
        body = self.r.writes[-1][2]
        self.assertNotIn("192.168.1.5:", body)
        self.assertIn("preview-server:18100:3000", body)
        self.assertIn("192.168.1.50 ok", body)  # only the exact address is replaced

    def test_link_host_in_shipped_config(self):
        self.r.cfg["preview"]["link_host"] = "previews.home.arpa"
        self.r.sync_preview_code()
        cfg = json.loads((self.spool / "code/previewer.json").read_text())
        self.assertEqual((cfg["host"], cfg["link_host"]), ("192.168.1.5", "previews.home.arpa"))


class LocalConfigTests(unittest.TestCase):
    def test_merge(self):
        cfg = {"preview": {"enabled": True}}
        self.assertEqual(
            runner.merge_local_config(cfg, '[preview]\nhost = "10.1.2.3"\nlink_host = "pv.home.arpa"\n'), []
        )
        self.assertEqual(cfg["preview"], {"enabled": True, "host": "10.1.2.3", "link_host": "pv.home.arpa"})
        self.assertEqual(runner.merge_local_config(cfg, None), [])

    def test_only_addresses_allowed(self):
        cfg = {"preview": {"enabled": False}, "limits": {"max_turns": 150}}
        problems = runner.merge_local_config(
            cfg, '[preview]\nenabled = true\nhost = "nope; rm -rf /"\n[limits]\nmax_turns = 9999\n'
        )
        self.assertEqual(len(problems), 3, problems)
        self.assertEqual(cfg, {"preview": {"enabled": False}, "limits": {"max_turns": 150}})
        self.assertEqual(len(runner.merge_local_config({}, "not toml [")), 1)

    def test_self_channel(self):
        cfg = {}
        self.assertEqual(runner.merge_local_config(cfg, '[self]\nchannel = "stable"\n'), [])
        self.assertEqual(cfg["self"], {"channel": "stable"})
        problems = runner.merge_local_config(cfg, '[self]\nchannel = "test; sh"\nref = "x"\n')
        self.assertEqual(len(problems), 2, problems)
        self.assertEqual(cfg["self"], {"channel": "stable"})

    def test_redact(self):
        self.assertEqual(
            runner.redact_host("http://10.0.0.5:1/ and 10.0.0.50 and 110.0.0.5", "10.0.0.5"),
            "http://preview-server:1/ and 10.0.0.50 and 110.0.0.5",
        )
        self.assertEqual(runner.redact_host("x", ""), "x")


class PreviewerMainTests(unittest.TestCase):
    def test_idles_when_off_or_unconfigured(self):
        import os
        from unittest import mock

        with tempfile.TemporaryDirectory() as t:
            spool = Path(t) / "spool"
            (spool / "code").mkdir(parents=True)
            env = {"CQ_SPOOL": str(spool), "CQ_PREVIEW_HOME": str(Path(t) / "home")}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(previewer.main(), 0)  # no previewer.json yet
                (spool / "code/previewer.json").write_text(json.dumps({"enabled": False, "host": ""}))
                self.assertEqual(previewer.main(), 0)
            self.assertFalse((Path(t) / "home").exists())  # never started


if __name__ == "__main__":
    unittest.main()


class GateTests(unittest.TestCase):
    """cq-gate.py: the allowlist, request parsing, and the proxy and port forwarding over real sockets."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("cq_gate", Path(__file__).parents[1] / "bin" / "cq-gate.py")
        cls.g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.g)

    def test_allowed(self):
        rules = self.g.parse_allow(["api.example.com", ".stripe.com", "pay.example.org:8443", ""])
        a = self.g.allowed
        self.assertTrue(a("api.example.com", 443, rules))
        self.assertTrue(a("API.Example.com.", 80, rules))
        self.assertFalse(a("evil-api.example.com", 443, rules))
        self.assertFalse(a("example.com", 443, rules))
        self.assertTrue(a("stripe.com", 443, rules))
        self.assertTrue(a("files.stripe.com", 443, rules))
        self.assertFalse(a("notstripe.com", 443, rules))
        self.assertTrue(a("pay.example.org", 8443, rules))
        self.assertFalse(a("pay.example.org", 443, rules))
        self.assertFalse(a("10.0.0.1", 80, rules))

    def test_regular_expressions_match_the_whole_name(self):
        rules = self.g.parse_allow([r"re:cdn\d+\.example\.com", r"re:\S+\.internal"])
        self.assertTrue(self.g.allowed("CDN12.example.com", 8443, rules))
        self.assertTrue(self.g.allowed("db.internal", 443, rules))
        for host in ("cdn.example.com", "cdn1.example.com.evil.net", "xcdn1.example.com", "10.0.0.1"):
            self.assertFalse(self.g.allowed(host, 443, rules), host)
        self.assertFalse(self.g.allowed("10.0.0.1", 443, self.g.parse_allow(["re:.*"])))

    def test_one_request_per_connection(self):
        """The next one could be for another host, which nobody would check."""
        ask = b"GET http://a.x.com/ HTTP/1.1\r\nHost: a.x.com\r\n%s\r\n\r\n"
        self.assertEqual(
            self.g.parse_request(ask % b"Proxy-Connection: keep-alive\r\nConnection: keep-alive")[3],
            b"GET / HTTP/1.1\r\nHost: a.x.com\r\nConnection: close\r\n\r\n",
        )
        self.assertIn(
            b"\r\nConnection: Upgrade\r\n", self.g.parse_request(ask % b"Upgrade: websocket\r\nConnection: Upgrade")[3]
        )

    def test_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "egress.json"
            rec = self.g.Record(str(path))
            rec.add("Registry.npmjs.org.", 443, True, "93.184.216.34")
            rec.add("registry.npmjs.org", 443, True, failed=True)
            rec.add("nas.example.com", 80, False, "192.168.7.7")
            rec.add("<b>" + "x" * 500, 443, False)
            rec.save()
            hosts = {h["host"]: h for h in json.loads(path.read_text())["hosts"]}
            self.assertEqual(set(hosts), {"registry.npmjs.org", "nas.example.com", "(not a host name)"})
            npm = hosts["registry.npmjs.org"]
            self.assertEqual([npm[k] for k in ("times", "failed", "listed", "lan")], [2, 1, True, False])
            self.assertTrue(hosts["nas.example.com"]["lan"])
            for i in range(self.g.RECORD_MAX + 5):
                rec.add(f"h{i}.example.com", 443, False)
            self.assertEqual((len(rec.seen), rec.more), (self.g.RECORD_MAX, 8))

    def test_log_only_connects_and_records(self):
        import asyncio
        import socket

        async def scenario(record):
            async def origin(r, w):
                await r.readuntil(b"\r\n\r\n")
                w.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nhi")
                w.close()

            srv = await asyncio.start_server(origin, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                listen = s.getsockname()[1]
            gate = asyncio.ensure_future(
                asyncio.start_server(
                    lambda r, w: self.g.handle_proxy(r, w, self.g.parse_allow(["example.com"]), True, record),
                    "127.0.0.1",
                    listen,
                )
            )
            await gate
            out = []
            for target in (f"127.0.0.1:{port}", "127.0.0.1:99999", "127.0.0.1:x"):
                r, w = await asyncio.open_connection("127.0.0.1", listen)
                w.write(f"GET http://{target}/ HTTP/1.1\r\n\r\n".encode())
                out.append(await asyncio.wait_for(r.read(), 5))
                w.close()
            srv.close()
            gate.result().close()
            return port, out

        record = self.g.Record("unused")
        port, (ok, no_port, bad) = asyncio.run(scenario(record))
        self.assertTrue(ok.endswith(b"hi"), ok)
        self.assertIn(b"502", no_port)
        self.assertIn(b"403", bad)
        entry = record.seen["127.0.0.1", port]
        self.assertEqual((entry["listed"], entry["lan"], entry["times"]), (False, True, 1))

    def test_parse_request(self):
        pr = self.g.parse_request
        self.assertEqual(
            pr(b"CONNECT api.x.com:443 HTTP/1.1\r\nHost: api.x.com\r\n\r\n")[:3], ("CONNECT", "api.x.com", 443)
        )
        m, h, p, rw = pr(b"GET http://a.x.com:8080/v1/q?x=1 HTTP/1.1\r\nHost: a.x.com\r\n\r\n")
        self.assertEqual((m, h, p), ("GET", "a.x.com", 8080))
        self.assertTrue(rw.startswith(b"GET /v1/q?x=1 HTTP/1.1\r\nHost: a.x.com"))
        self.assertEqual(pr(b"GET http://a.x.com HTTP/1.1\r\n\r\n")[3][:16], b"GET / HTTP/1.1\r\n")
        self.assertEqual(pr(b"CONNECT [::1]:443 HTTP/1.1\r\n\r\n")[1:3], ("::1", 443))
        self.assertIsNone(pr(b"GET /local HTTP/1.1\r\n\r\n"))
        self.assertIsNone(pr(b"garbage\r\n\r\n"))

    def test_proxy_and_forward_over_sockets(self):
        import asyncio
        import socket

        def free_port():
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                return s.getsockname()[1]

        async def scenario():
            async def origin(r, w):
                await r.readuntil(b"\r\n\r\n")
                w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nhi")
                await w.drain()
                w.close()

            srv = await asyncio.start_server(origin, "127.0.0.1", 0)
            op = srv.sockets[0].getsockname()[1]
            pp, fp = free_port(), free_port()
            gate = asyncio.ensure_future(
                self.g.main(["--proxy-port", str(pp), "--allow", "localhost", "--forward", f"{fp}:127.0.0.1:{op}"])
            )
            await asyncio.sleep(0.2)

            async def ask(port, data):
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(data)
                await w.drain()
                out = await asyncio.wait_for(r.read(), 5)
                w.close()
                return out

            got = {
                "http": await ask(pp, f"GET http://localhost:{op}/x HTTP/1.1\r\nHost: localhost\r\n\r\n".encode()),
                "blocked": await ask(pp, f"GET http://127.0.0.1:{op}/x HTTP/1.1\r\n\r\n".encode()),
                "not_proxy": await ask(pp, b"GET /x HTTP/1.1\r\n\r\n"),
                "forward": await ask(fp, b"GET / HTTP/1.1\r\n\r\n"),
            }
            r, w = await asyncio.open_connection("127.0.0.1", pp)
            w.write(f"CONNECT localhost:{op} HTTP/1.1\r\n\r\n".encode())
            await w.drain()
            got["connect"] = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
            w.write(b"GET / HTTP/1.1\r\n\r\n")
            await w.drain()
            got["tunnel"] = await asyncio.wait_for(r.read(), 5)
            w.close()
            gate.cancel()
            srv.close()
            return got

        got = asyncio.run(scenario())
        self.assertTrue(got["http"].endswith(b"hi"), got["http"])
        self.assertIn(b"403 Forbidden", got["blocked"])
        self.assertIn(b"not on this preview's egress allowlist", got["blocked"])
        self.assertIn(b"403", got["not_proxy"])
        self.assertTrue(got["forward"].endswith(b"hi"))
        self.assertIn(b"200 Connection Established", got["connect"])
        self.assertTrue(got["tunnel"].endswith(b"hi"))


class EgressConfigTests(unittest.TestCase):
    def test_egress_host_pattern(self):
        ok = ["api.themoviedb.org", ".openai.com", "api.x.com:443", "x.y"]
        bad = ["192.168.7.50", "1.2.3.4:80", "localhost", "a..b", "*.x.com", "API.X.COM", "http://a.b", ""]
        self.assertTrue(all(runner.EGRESS_HOST.fullmatch(h) for h in ok))
        self.assertFalse(any(runner.EGRESS_HOST.fullmatch(h) for h in bad))

    def test_gate_name_is_reserved(self):
        c, _ = runner.parse_preview_contract("entry = 'web'\n[expose.web]\nport = 3000\n")
        lint = runner.lint_preview({"services": {"web": {"build": ".."}, "cq-gate": {"build": ".."}}}, c)
        self.assertIn("compose.yaml: service `cq-gate`: the name is reserved for the runner's egress gate", lint)


class EdgePureTests(unittest.TestCase):
    COMPOSE = {
        "services": {
            "web": {"build": "..", "environment": ["A=1"]},
            "db": {"image": "pg@sha256:" + "a" * 64},
            "e2e": {"build": "e2e", "profiles": ["e2e"]},
        }
    }

    def test_contract_edge_table(self):
        good = "entry='web'\n[expose.web]\nport=1\n[edge]\nweb = 'ghcr.io/octo-owner/web'\n"
        self.assertEqual(runner.parse_preview_contract(good)[1], [])
        for bad in (
            "web = 'ghcr.io/octo-owner/web:edge'",
            "web = 'docker.io/x/web'",
            "web = 'ghcr.io/x/web@sha256:1'",
            "web = 1",
        ):
            problems = runner.parse_preview_contract(good.replace("web = 'ghcr.io/octo-owner/web'", bad))[1]
            self.assertTrue(any("[edge]" in p for p in problems), bad)

    def test_edge_problems(self):
        c = {"edge": {"web": "ghcr.io/octo-owner/web"}}
        self.assertEqual(runner.edge_problems(self.COMPOSE, c, "octo-owner"), [])
        self.assertIn(
            "under ghcr.io/octo-owner/",
            runner.edge_problems(self.COMPOSE, {"edge": {"web": "ghcr.io/evil/web"}}, "octo-owner")[0],
        )
        self.assertIn("no [edge] table", runner.edge_problems(self.COMPOSE, {}, "octo-owner")[0])
        two = {"services": {**self.COMPOSE["services"], "api": {"build": "api"}}}
        self.assertEqual(
            runner.edge_problems(two, c, "octo-owner"),
            ["preview.toml: [edge] has no image for `api`, which the preview builds"],
        )
        self.assertIn(
            "with `build`",
            runner.edge_problems(
                self.COMPOSE,
                {
                    "edge": {"db": "ghcr.io/octo-owner/db"},
                },
                "octo-owner",
            )[0],
        )

    def test_edge_compose(self):
        out = runner.edge_compose(self.COMPOSE, {}, {"web": "localhost/cq-edge/x-web:current"})
        self.assertEqual(out["services"]["web"], {"environment": ["A=1"], "image": "localhost/cq-edge/x-web:current"})
        self.assertNotIn("e2e", out["services"])
        self.assertIn("build", self.COMPOSE["services"]["web"])  # the input is untouched
        self.assertEqual(runner.edge_id("octo-owner/media-app"), "edge-octo-owner-media-app")

    def test_check_request(self):
        base = {
            "v": 1,
            "id": "edge-o-app",
            "action": "up",
            "repo": "o/app",
            "sha": SHA,
            "bundle": "edge-o-app.bundle",
            "requested_at": "t",
            "ports": {"web": 18000},
        }
        self.assertIsNone(previewer.check_request(base))
        self.assertEqual(
            previewer.check_request({**base, "id": "edge-o-other", "bundle": "edge-o-other.bundle"}), "bad repo"
        )
        self.assertEqual(previewer.check_request({**base, "ports": {}}), "bad ports")
        self.assertEqual(previewer.check_request({**base, "ports": {"web": "18000"}}), "bad ports")
        self.assertIsNone(previewer.check_request({"v": 1, "id": "edge-o-app", "action": "down", "requested_at": "t"}))

    def test_release_template_and_packages_write(self):
        tpl = (Path(__file__).parents[2] / "docs/templates/edge-release.yml").read_text()
        self.assertEqual(runner.lint_workflow(tpl), [])
        self.assertIn("only allowed in a release workflow", " ".join(runner.lint_workflow(tpl, (), "develop")))
        cases = {
            "pr": tpl.replace("  push:\n", "  pull_request:\n  push:\n"),
            "all branches": tpl.replace("    branches: [main]\n", ""),
            "on: push": tpl.replace("on:\n  push:\n    branches: [main]\n", "on: push\n"),
            "two branches": tpl.replace("branches: [main]", "branches: [main, dev]"),
            "wildcard": tpl.replace("branches: [main]", "branches: ['**']"),
            "branches-ignore": tpl.replace("branches: [main]", "branches-ignore: [dev]"),
        }
        for name, text in cases.items():
            self.assertIn("are only allowed in a release workflow", " ".join(runner.lint_workflow(text)), name)
        # workflow_dispatch can run on any branch: every job must be kept to the default branch.
        dispatch = tpl.replace("  push:\n", "  workflow_dispatch:\n  push:\n")
        self.assertIn("can run on any branch", " ".join(runner.lint_workflow(dispatch)))
        ok = {
            "tags": tpl.replace("    branches: [main]\n", "    branches: [main]\n    tags: ['v*']\n"),
            "block list": tpl.replace("branches: [main]", "branches:\n      - main"),
            "tags only": tpl.replace("    branches: [main]\n", "    tags:\n      - 'v*'\n"),
        }
        for name, text in ok.items():
            self.assertEqual(runner.lint_workflow(text), [], name)
        self.assertIn(
            "`write` permissions",
            " ".join(runner.lint_workflow(tpl.replace("packages: write", "packages: write\n      actions: write"))),
        )
        self.assertIn(
            "`write` permissions",
            " ".join(runner.lint_workflow(tpl.replace("      packages: write", "      id-token: write"))),
        )


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class EdgeFlowTests(unittest.TestCase):
    """The previewer's edge copy with a fake engine: deploy, update, rollback, a bad merge, teardown."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.t = Path(self.tmp.name)
        self.home, self.spool = t / "home", t / "spool"
        for d in ("requests", "results", "code"):
            (self.spool / d).mkdir(parents=True)
        self.calls = t / "calls.log"
        (t / "ids").mkdir()
        self.set_id("sha256:" + "1" * 64)
        fake = t / "fake-podman"
        # `image inspect` answers the id in ids/edge; `tag <id> <name>:current` records what the stack now runs
        fake.write_text(f"""#!/bin/sh
echo "$@" >> {self.calls}
if [ "$1 $2" = "image inspect" ]; then cat {t}/ids/edge; exit 0; fi
if [ "$1" = "pull" ] && [ -e {t}/ids/pull-fails ]; then exit 1; fi
if [ "$1" = "tag" ]; then case "$3" in *:current) echo "$2" > {t}/current;; esac; fi
exit 0
""")
        fake.chmod(0o755)
        self.fake = str(fake)
        repo = self.repo = t / "repo"
        (repo / ".preview").mkdir(parents=True)
        (repo / ".preview" / "compose.yaml").write_text(
            'services:\n  web:\n    build: ..\n    volumes: ["data:/data"]\n'
            '  e2e:\n    build: ../e2e\n    profiles: ["e2e"]\nvolumes:\n  data: {}\n'
        )
        self.git = lambda *a: subprocess.run(
            ["git", "-C", str(repo), *a], check=True, capture_output=True, text=True
        ).stdout.strip()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def set_id(self, iid):
        (self.t / "ids" / "edge").write_text(iid + "\n")

    def commit(self, edge="web = 'ghcr.io/o/web'", extra="") -> str:
        (self.repo / ".preview" / "preview.toml").write_text(
            f"entry = 'web'\nstartup_timeout_s = 10\ne2e = 'e2e: true'\n{extra}\n[expose.web]\nport = 3000\n[generated]\nweb = ['KEY']\n"
            f"[edge]\n{edge}\n"
        )
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def request(self, sha, at, port, action="up"):
        eid = "edge-o-app"
        if action == "up":
            self.git("bundle", "create", "--quiet", str(self.spool / "requests" / f"{eid}.bundle"), "refs/heads/main")
        req = {
            "v": 1,
            "id": eid,
            "action": action,
            "kind": "edge",
            "repo": "o/app",
            "sha": sha,
            "bundle": f"{eid}.bundle",
            "requested_at": at,
            "ports": {"web": port},
            "profile": "demo",
        }
        (self.spool / "requests" / f"{eid}.json").write_text(json.dumps(req))

    def previewer(self, port):
        cfg = {
            "host": "127.0.0.1",
            "ports": "1024-1025",
            "max_previews": 2,
            "service_cpus": "1",
            "service_memory": "1g",
            "pids_limit": 64,
            "ttl_days": 5,
            "compose_cmd": [self.fake],
            "edge_ports": f"{port}-{port}",
            "edge_check_min": 0,
            "ghcr_owner": "o",
        }
        return previewer.Previewer(self.home, self.spool, cfg)

    def result(self):
        return json.loads((self.spool / "results" / "edge-o-app.json").read_text())

    def health(self):
        """200 unless the stack runs an image id containing 'bad'."""
        t = self.t

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                cur = (t / "current").read_text() if (t / "current").exists() else ""
                self.send_response(500 if "bad" in cur else 200)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def test_deploy_update_rollback_and_down(self):
        port = self.health()
        sha = self.commit()
        self.request(sha, "t1", port)
        self.previewer(port).run()
        res = self.result()
        self.assertEqual((res["status"], res["reason"], res["images"]), ("up", "commit", {"web": "1" * 12}), res)
        self.assertEqual(res["entry_url"], f"http://127.0.0.1:{port}/")
        wd = self.home / "work" / "edge-o-app"
        ec = json.loads((wd / "edge-compose.json").read_text())
        self.assertEqual(ec["services"]["web"]["image"], "localhost/cq-edge/edge-o-app-web:current")
        self.assertNotIn("build", ec["services"]["web"])
        self.assertNotIn("e2e", ec["services"])
        ov = json.loads((wd / "override.json").read_text())
        self.assertEqual(ov["services"]["web"]["ports"], [f"127.0.0.1:{port}:3000"])
        self.assertEqual((ov["services"]["web"]["cpus"], ov["services"]["web"]["mem_limit"]), (0.5, "1g"))
        calls = self.calls.read_text()
        self.assertIn("pull -q ghcr.io/o/web:edge", calls)
        self.assertIn(f"-f {wd}/edge-compose.json", calls)
        self.assertNotIn(" build", calls)
        key = (wd / "generated" / "KEY").read_text()

        # an update check with nothing new does nothing
        at = res["at"]
        n = len(self.calls.read_text().splitlines())
        self.previewer(port).run()
        self.assertEqual(self.result()["at"], at)
        self.assertNotIn(" up -d", "\n".join(self.calls.read_text().splitlines()[n:]))

        # a new :edge image: restarted on it, the old one kept as :previous, the data kept
        self.set_id("sha256:" + "2" * 64)
        self.previewer(port).run()
        res = self.result()
        self.assertEqual((res["status"], res["reason"], res["images"]), ("up", "check", {"web": "2" * 12}), res)
        calls = self.calls.read_text()
        self.assertIn(f"tag sha256:{'1' * 64} localhost/cq-edge/edge-o-app-web:previous", calls)
        self.assertNotIn("down -v", calls)
        self.assertEqual((wd / "generated" / "KEY").read_text(), key)

        # a bad image: unhealthy, so back to the last good one; it isn't tried again
        self.set_id("sha256:bad" + "3" * 61)
        with short_health_wait():
            self.previewer(port).run()
        res = self.result()
        self.assertEqual(
            (res["status"], res["images"], res["bad_images"]),
            ("rolled_back", {"web": "2" * 12}, {"web": "bad" + "3" * 9}),
            res,
        )
        self.assertIn("not healthy in time: web", res["problems"][0])
        self.assertEqual((self.t / "current").read_text().strip(), "sha256:" + "2" * 64)
        at, n = res["at"], len(self.calls.read_text().splitlines())
        self.previewer(port).run()
        self.assertEqual(self.result()["at"], at)
        self.assertNotIn(" up -d", "\n".join(self.calls.read_text().splitlines()[n:]))

        # teardown keeps the data
        self.request(sha, "t9", port, action="down")
        self.previewer(port).run()
        self.assertEqual(self.result()["status"], "down")
        self.assertIn("down --remove-orphans", self.calls.read_text())
        self.assertNotIn("down -v", self.calls.read_text())
        self.assertTrue((wd / "generated" / "KEY").exists())

    def test_bad_merge_leaves_the_running_copy(self):
        port = self.health()
        self.request(self.commit(), "t1", port)
        self.previewer(port).run()
        self.assertEqual(self.result()["status"], "up")
        n = len(self.calls.read_text().splitlines())
        self.request(self.commit(edge="web = 'ghcr.io/someone-else/web'"), "t2", port)
        self.previewer(port).run()
        res = self.result()
        self.assertEqual((res["status"], res["running"], res["cause"]), ("failed", True, "repo"), res)
        self.assertIn("under ghcr.io/o/", res["problems"][0])
        later = self.calls.read_text().splitlines()[n:]  # the update check may pull, but the stack wasn't touched
        self.assertEqual([c for c in later if " up " in c or " down " in c or c.startswith("tag")], [], later)
        state = json.loads((self.home / "state" / "previews.json").read_text())
        self.assertEqual(state["edges"]["edge-o-app"]["status"], "up")

    def test_pull_failure_and_port_checks(self):
        port = self.health()
        (self.t / "ids" / "pull-fails").write_text("")
        self.request(self.commit(), "t1", port)
        self.previewer(port).run()
        res = self.result()
        self.assertEqual((res["status"], res["cause"]), ("failed", "registry"), res)
        (self.t / "ids" / "pull-fails").unlink()
        self.request(self.commit(), "t2", port + 1 if port < 65535 else port - 1)
        self.previewer(port).run()
        self.assertIn("outside", self.result()["problems"][0])
        self.assertEqual(self.previewer(port).state["previews"], {})  # edge copies are not previews


class RunnerEdgeTests(unittest.TestCase):
    """sync_edges: deploy requests on a new default-branch commit, teardown, and issues for rollbacks."""

    def setUp(self):
        import argparse

        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.spool = t / "spool"
        for d in ("requests", "results", "code"):
            (self.spool / d).mkdir(parents=True)
        self.src = t / "src"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.src)], check=True)
        (self.src / ".preview").mkdir()
        self.g = lambda *a: subprocess.run(
            ["git", "-C", str(self.src), *a],
            check=True,
            capture_output=True,  # noqa: E731
            text=True,
        ).stdout.strip()
        self.commit("entry='web'\n[expose.web]\nport=1\n")
        r = runner.Runner.__new__(runner.Runner)
        r.args = argparse.Namespace()
        r.readonly, r.owner, r.queue_repo = False, "octo-owner", "octo-owner/agentdiner"
        r.queue = Path(__file__).parents[2]
        r.home = t
        r.work, r.state = t / "work", t / "state"
        r.work.mkdir()
        r.state.mkdir()
        r.cfg = {
            "preview": {"enabled": True, "host": "192.168.1.5", "spool": str(self.spool)},
            "edge": {"enabled": True},
            "limits": {"task_timeout_min": 90},
        }
        r.repos = {"o/app": {"edge_ports": {"web": 18000}}, "o/other": {}}
        r.mirror = lambda repo: self.src
        r.default_branch = lambda repo: "main"
        r.repo_cfg = lambda repo: r.repos.get(repo)
        self.writes = []

        def gh_write(desc, *a, input=None, check=True):
            self.writes.append((desc, a, input))
            return "https://github.com/octo-owner/agentdiner/issues/91" if a[:2] == ("issue", "create") else ""

        r.gh_write = gh_write
        r.comment = lambda n, body: self.writes.append(("comment", n, body))
        self.r = r

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, toml):
        (self.src / ".preview" / "preview.toml").write_text(toml)
        self.g("add", "-A")
        self.g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c", "--allow-empty")
        return self.g("rev-parse", "HEAD")

    def req(self):
        p = self.spool / "requests" / "edge-o-app.json"
        return json.loads(p.read_text()) if p.exists() else None

    def result(self, **res):
        (self.spool / "results" / "edge-o-app.json").write_text(
            json.dumps({"id": "edge-o-app", "at": str(len(self.writes)), **res})
        )

    def test_requests_follow_the_default_branch(self):
        self.r.sync_edges()
        self.assertIsNone(self.req())  # no [edge] table yet
        sha = self.commit("entry='web'\n[expose.web]\nport=1\n[edge]\nweb='ghcr.io/octo-owner/web'\n")
        self.r.sync_edges()
        req = self.req()
        self.assertEqual((req["action"], req["sha"], req["ports"], req["profile"]), ("up", sha, {"web": 18000}, "live"))
        self.assertIsNone(previewer.check_request(req))
        self.assertTrue((self.spool / "requests" / "edge-o-app.bundle").exists())
        at = req["requested_at"]
        self.r.sync_edges()
        self.assertEqual(self.req()["requested_at"], at)  # same commit: no new request
        self.r.repos["o/app"]["edge_ports"] = {"web": 18001}
        self.r.sync_edges()
        self.assertEqual(self.req()["ports"], {"web": 18001})
        shipped = json.loads((self.spool / "code" / "previewer.json").read_text())
        self.assertEqual((shipped["edge_ports"], shipped["ghcr_owner"]), ("18000-18049", "octo-owner"))
        del self.r.repos["o/app"]["edge_ports"]
        self.r.sync_edges()
        self.assertEqual(self.req()["action"], "down")
        self.assertFalse((self.spool / "requests" / "edge-o-app.bundle").exists())

    def test_rollback_opens_one_issue_and_recovery_closes_it(self):
        self.commit("entry='web'\n[expose.web]\nport=1\n[edge]\nweb='ghcr.io/octo-owner/web'\n")
        self.r.sync_edges()
        self.result(
            status="rolled_back",
            reason="check",
            images={"web": "222"},
            bad_images={"web": "333"},
            problems=["not healthy in time: web"],
            log_tail="GET http://192.168.1.5:18000/ 500",
        )
        self.r.sync_edges()
        desc, args, body = self.writes[-1]
        self.assertEqual(args[:2], ("issue", "create"))
        self.assertIn("Edge: app rolled back", args)
        self.assertIn("last good images (`web` 222)", body)
        self.assertNotIn("192.168.1.5", body)
        self.r.sync_edges()
        self.assertEqual(len(self.writes), 1)  # the same result isn't reported twice
        self.result(status="failed", problems=["pull of ghcr.io/octo-owner/web:edge failed"], running=True)
        self.r.sync_edges()
        self.assertEqual(self.writes[-1][:2], ("comment", 91))
        self.assertIn("still running", self.writes[-1][2])
        self.result(status="up", images={"web": "444"})
        self.r.sync_edges()
        self.assertIn("healthy again", self.writes[-2][2])
        self.assertEqual(self.writes[-1][1][:3], ("issue", "close", "91"))
        state = json.loads((self.r.state / "edges.json").read_text())
        self.assertNotIn("issue", state["o/app"])

    def test_off(self):
        self.commit("entry='web'\n[expose.web]\nport=1\n[edge]\nweb='ghcr.io/octo-owner/web'\n")
        self.r.cfg["edge"]["enabled"] = False
        self.r.sync_edges()
        self.assertIsNone(self.req())
