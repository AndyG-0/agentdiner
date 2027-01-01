"""A hub and a worker on this machine, with real TLS and git, and a small script in podman's place."""

import contextlib
import http.client
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import clis
import egress as E
import executor as X
import fake_creds
import hub as H
import macos
import mcp_servers
import remote
import runner as R
import wire as W
import worker as K

# What the agent "does" is a shell script in the prompt. It runs in the checkout, with $OUT and $AUTH for the mounts.
PODMAN = r"""#!/usr/bin/env python3
import os, subprocess, sys
a = sys.argv[1:]
log = os.environ["PODMAN_LOG"]
if a[0] == "ps":
    pids = [l.split()[1] for l in open(log) if l.startswith("pid")] if os.path.exists(log) else []
    print("\n".join(pids))
elif a[0] == "rm":
    for pid in a[2:]:
        try:
            os.killpg(int(pid), 9)
        except (ValueError, ProcessLookupError, PermissionError):
            pass
elif a[0] == "run":
    at = {m.split(":")[1]: m.split(":")[0] for k, m in zip(a, a[1:]) if k == "-v"}
    env = {**os.environ, "OUT": at.get("/out", ""), "CFG": at.get("/cfg", ""), "AUTH": at.get(os.environ["AUTH_DIR"], "")}
    script = a[-1] if a[-2] == "-c" else sys.stdin.read()
    p = subprocess.Popen(["sh", "-c", script], cwd=at["/work"], env=env, start_new_session=True)
    with open(log, "a") as f:
        f.write(f"pid {p.pid}\n")
    sys.exit(p.wait())
"""
WHO = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
LIMITS = X.Limits(1, "1g", 100)
COMMIT = f"git {' '.join(WHO)} commit -qam more"


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", *WHO, "-C", where, *args], check=True, capture_output=True, text=True).stdout.strip()


class Owner:
    def __init__(self) -> None:
        self.rules: list[str] = []
        self.asks: list[E.Ask] = []

    def allowed(self) -> list[str]:
        return list(self.rules)

    def refused(self, asks: list[E.Ask]) -> bool:
        self.asks += asks
        self.rules = [a.address for a in asks]
        return True


class HubTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        fake_creds.install(self)
        (self.home / "bin").mkdir()
        podman = self.home / "bin/podman"
        podman.write_text(PODMAN)
        podman.chmod(0o755)
        for patch in (
            mock.patch.dict(
                os.environ,
                {
                    "PATH": f"{podman.parent}:{os.environ['PATH']}",
                    "PODMAN_LOG": str(self.home / "podman.log"),
                    "AUTH_DIR": str(mcp_servers.AUTH_DIR),
                },
            ),
            mock.patch.object(macos, "here", return_value=False),  # these tests are about Linux, wherever they run
            mock.patch.object(remote, "LOOK_EVERY_S", 0.02),
            mock.patch.object(W, "BEAT_EVERY_S", 0.05),
            mock.patch.object(K.Worker, "ask_every", 0.05),
            mock.patch.object(K.Worker, "tick", 0.02),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.lane = self.home / "hub"
        for d in ("state", "work", "secrets", "logs"):
            (self.lane / d).mkdir(parents=True)
        self.hub = H.Hub(self.lane / "state")
        self.server = self.serve(0)
        self.port = self.server.server_address[1]
        self.ended: list[str] = []
        self.stream = self.lane / "logs/stream.jsonl"
        local = X.LocalExecutor(
            self.lane / "work", self.lane / "secrets", "lane", R.run, R.clean_env, self.ended.append
        )
        self.remote = remote.RemoteExecutor(self.hub, "big-pc", local, R.run)

    def test_workers_get_the_dashboards_switches(self) -> None:
        self.hub.config.parent.mkdir(exist_ok=True)
        self.hub.config.write_text('[cli.claude]\nversion = "1"\n[cli.agy]\nversion = "2"\nenabled = false\n')
        (self.hub.state / "cli-switches.json").write_text('{"claude": false, "agy": true}')
        found = H.clis.routing.setups(tomllib.loads(self.hub.settings()))
        self.assertEqual({n: s.enabled for n, s in found.items()}, {"claude": False, "agy": True})

    def serve(self, port: int) -> H.Server:
        server = H.Server(self.hub, "127.0.0.1", port)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()

        def stop() -> None:
            server.shutdown()
            server.server_close()
            thread.join()

        self.stop_server = stop
        self.addCleanup(lambda: self.stop_server())
        return server

    def join(self, name: str = "big-pc") -> Path:
        home = self.home / name
        self.assertEqual(K.join(home, self.hub.invite(name, "127.0.0.1", self.port)), name)
        (home / "secrets/claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=its-own\n")
        return home

    def worker(self, name: str = "big-pc") -> K.Worker:
        return K.Worker(self.join(name), R.run, R.clean_env, R.SAFE_UPLOAD_PACK, "v1")

    def start(self, worker: K.Worker) -> K.Worker:
        thread = threading.Thread(target=worker.loop, daemon=True)
        thread.start()

        def stop() -> None:
            worker.stop.set()
            thread.join(20)
            self.assertFalse(thread.is_alive())

        self.addCleanup(stop)
        return worker

    def checkout(self) -> Path:
        work = self.lane / "work/t1/repo"
        work.mkdir(parents=True)
        git(work, "init", "-q", "-b", "main")
        (work / "a.txt").write_text("one\n")
        (work / "away").symlink_to("/nowhere/else")
        git(work, "add", ".")
        git(work, "commit", "-qm", "one")
        git(work, "switch", "-qc", "claude/t1")
        return work

    def folders(self, work: Path) -> X.Folders:
        f = X.Folders(work, *(self.lane / "work/t1" / d for d in ("cfg", "out", "home")))
        f.cfg.mkdir(parents=True)
        f.out.mkdir()
        (f.cfg / "system.md").write_text("rules")
        return f

    def job(self, prompt: str, **more: Any) -> X.AgentJob:
        facts: dict[str, Any] = {
            "id": "t1", "cli": "claude", "api_key": False, "image": "agent", "limits": LIMITS, "timeout_s": 60,
            "launch": clis.Launch(model="m", max_turns=3), "read_only": False, "system": "rules", "prompt": prompt,
        }  # fmt: skip
        return X.AgentJob(**{**facts, **more})

    def agent(self, prompt: str, work: Path | None = None, owner: Any = None, **more: Any) -> X.AgentRun:
        self.at = self.folders(work or self.checkout())
        return self.remote.run_agent(self.job(prompt, **more), self.at, self.stream, owner)

    def until(self, what: Any) -> None:
        end = time.monotonic() + 15
        while not what():
            self.assertLess(time.monotonic(), end, "it never happened")
            time.sleep(0.01)


class Jobs(HubTest):
    def test_an_agents_run(self) -> None:
        worker = self.start(self.worker())
        work = self.checkout()
        done = self.agent(
            f"cat $CFG/system.md; readlink away; echo two > a.txt; {COMMIT}; git branch extra; "
            'echo \'{"status": "done"}\' > $OUT/result.json; echo x > $OUT/other; echo oops >&2; exit 3',
            work,
        )
        self.assertEqual((done.code, done.err, done.timed_out), (3, "oops\n", False))
        self.assertEqual(self.stream.read_text(), "rules/nowhere/else\n")
        self.assertEqual(json.loads((self.at.out / "result.json").read_text()), {"status": "done"})
        self.assertEqual([p.name for p in self.at.out.iterdir()], ["result.json"])
        self.assertEqual(git(work, "show", "claude/t1:a.txt"), "two")
        self.assertEqual(git(work, "rev-parse", "extra"), git(work, "rev-parse", "claude/t1"))
        self.assertEqual(git(work, "log", "--format=%s", "claude/t1"), "more\none")
        self.assertEqual(list(self.hub.jobs("big-pc").iterdir()), [])
        self.until(lambda: not any(worker.work.iterdir()))

    def test_a_runner_without_a_login(self) -> None:
        self.start(self.worker())
        (self.home / "big-pc/secrets/claude.env").unlink()
        with self.assertRaisesRegex(clis.LoginError, "On runner big-pc: .*claude.env is missing"):
            self.agent("true")

    def test_no_new_commits_and_moved_branches(self) -> None:
        self.start(self.worker())
        work = self.checkout()
        (work / "a.txt").write_text("two\n")
        git(work, "commit", "-qam", "two")
        self.agent("git reset -q --hard HEAD^; git branch -q -m claude/t1/b; git branch -D main", work)
        self.assertEqual(git(work, "for-each-ref", "--format=%(refname) %(subject)"), "refs/heads/claude/t1/b one")

    def test_a_read_only_run_brings_no_commits(self) -> None:
        self.start(self.worker())
        work = self.checkout()
        was = git(work, "rev-parse", "HEAD")
        self.agent(f"echo two > a.txt; {COMMIT}", work, read_only=True)
        self.assertEqual(git(work, "rev-parse", "HEAD"), was)

    def test_a_link_in_out_is_not_followed(self) -> None:
        worker = self.worker()
        secret = worker.work.parent / "secrets/hub.json"
        self.start(worker)
        self.agent(f"ln -s {secret} $OUT/result.json; ln {secret} $OUT/statusline.json")
        self.assertEqual(list(self.at.out.iterdir()), [])

    def test_the_checkouts_own_git_config_runs_nothing(self) -> None:
        self.start(self.worker())
        mark = self.home / "ran"
        self.agent(f"git config core.fsmonitor 'touch {mark}'; git config uploadpack.packObjectsHook 'touch {mark}'")
        self.assertFalse(mark.exists())

    def test_other_files_stay_here(self) -> None:
        folder = self.lane / "work/t1/mem"
        folder.mkdir(parents=True)
        (folder / "m.md").write_text("long")
        self.agent("echo short > m.md", folder)  # there is no worker at all
        self.assertEqual((folder / "m.md").read_text(), "short\n")

    def test_no_session(self) -> None:
        with self.assertRaisesRegex(X.ExecutorError, "session"):
            self.agent("true", launch=clis.Launch(model="m", max_turns=3, session="s"))

    def test_a_test_suite(self) -> None:
        self.start(self.worker())
        work = self.checkout()
        job = X.SuiteJob("t1", "verify", "agent", LIMITS, 60, "echo setup", "cat a.txt", False)
        done = self.remote.run_suite(job, work / ".git", "refs/heads/main")
        self.assertEqual((done.ok, done.text), (True, "setup\none\n"))
        self.assertEqual(git(work, "for-each-ref", "--format=%(refname)", "refs/runner"), "")
        job = X.SuiteJob("t1", "verify", "agent", LIMITS, 60, "", "echo no; exit 1", False)
        done = self.remote.run_suite(job, work / ".git", git(work, "rev-parse", "main"))
        self.assertFalse(done.ok)
        self.assertIn("no\n", done.text)

    def test_what_the_worker_cant_do(self) -> None:
        self.start(self.worker())
        for error, kind in (
            (clis.LoginError("expired"), clis.LoginError),
            (clis.ServerDown("off"), clis.ServerDown),
            (ValueError("bad"), X.ExecutorError),
        ):
            with (
                self.subTest(kind),
                mock.patch.object(X.LocalExecutor, "run_agent", side_effect=error),
                self.assertRaisesRegex(kind, "On runner big-pc: "),
            ):
                self.agent("true", self.home / "none" if kind is None else self.fresh())

    def fresh(self) -> Path:
        subprocess.run(["rm", "-rf", self.lane / "work/t1"], check=True)
        return self.checkout()

    def test_a_job_that_it_doesnt_know(self) -> None:
        self.start(self.worker())
        with (
            mock.patch.object(W, "unpack_job", side_effect=ValueError("not a job")),
            self.assertRaisesRegex(X.ExecutorError, "not a job"),
        ):
            self.agent("true")

    def test_addresses(self) -> None:
        """What the gate there refuses gets to the owner, and what they allow gets to the gate."""
        self.start(self.worker())
        gates: list[dict] = []
        host = {
            "host": "no.example.com",
            "port": 443,
            "listed": False,
            "lan": False,
            "times": 2,
            "failed": 0,
            "refused": 2,
        }

        @contextlib.contextmanager
        def gate(name: str, image: str, rules: list, folder: Path, *args: Any, **more: Any) -> Any:
            gates.append(more)
            folder.mkdir()
            (folder / E.RECORD).write_text(json.dumps({"hosts": [host], "more": 0}))
            self.allowed = folder / E.ALLOWED
            yield ["--network=x"]

        owner = Owner()
        with mock.patch.object(E, "gate", gate), mock.patch.object(X, "EGRESS_ASKS_EVERY_S", 0.02):
            wait = f"while ! grep -q no.example.com {self.home}/big-pc/work/cq-t1-gate/{E.ALLOWED}; do sleep 0.05; done"
            done = self.agent(wait, owner=owner, egress=X.Egress(["ok.example.com"], "ok.example.com", block=True))
        self.assertEqual(done.code, 0)
        self.assertEqual([(a.address, a.times) for a in owner.asks], [("no.example.com", 2)])
        self.assertEqual(done.egress.seen, {"hosts": [host], "more": 0})
        self.assertEqual(len(gates), 1)

    def test_secrets_of_mcp_servers(self) -> None:
        """They are never on the disk of the hub, and a new token reaches a run that goes on."""
        self.start(self.worker())
        conf = mcp_servers.RunConfig(servers={"x": {"type": "http"}}, files={"x.json": "s3cr3t-1"})
        found: list[str] = []

        def look() -> None:
            mine = mcp_servers.runs_folder()
            self.until(lambda: self.stream.exists() and "s3cr3t-1" in self.stream.read_text())
            for path in self.hub.folder.rglob("*"):
                if path.is_file() and b"s3cr3t-1" in path.read_bytes() and path.name != "stream":
                    found.append(path.name)
            K.put_secret(mine / "t1", "x.json", "s3cr3t-2")

        # Both use one folder here, as they run as one user: so the worker gets one of its own.
        real = mcp_servers.runs_folder()

        def runs_folder() -> Path:
            name = threading.current_thread().name
            return real.with_name("worker") if name in ("worker", "report") else real

        with mock.patch.object(mcp_servers, "runs_folder", runs_folder):
            threads = [t for t in threading.enumerate() if "loop" in t.name]
            self.assertEqual(len(threads), 1)
            threads[0].name = "worker"
            looker = threading.Thread(target=look)
            looker.start()
            self.agent("cat $AUTH/x.json; while ! grep -q 1 $AUTH/../seen; do "
                       "grep -q s3cr3t-2 $AUTH/x.json && echo 1 > $AUTH/../seen; sleep 0.05; done", mcp=conf)  # fmt: skip
            looker.join()
        self.assertEqual(found, [])
        self.assertFalse((real / "t1").exists())
        self.assertFalse((real.with_name("worker") / "t1").exists())


class GoingAway(HubTest):
    def test_the_hub_restarts(self) -> None:
        self.start(self.worker())
        go = self.home / "go"

        def restart() -> None:
            self.until(lambda: self.stream.exists() and self.stream.read_text() == "a\n")
            self.stop_server()
            go.touch()
            time.sleep(0.2)
            self.serve(self.port)

        thread = threading.Thread(target=restart)
        thread.start()
        done = self.agent(f"echo a; while ! [ -e {go} ]; do sleep 0.02; done; echo b")
        thread.join()
        self.assertEqual((done.code, self.stream.read_text()), (0, "a\nb\n"))

    def test_a_machine_that_can_do_no_work_says_why(self) -> None:
        worker, ask = self.worker(), {"protocol": W.PROTOCOL, "boot": "b", "version": "v"}
        problem = {"id": "podman-machine", "text": "It is\x1b gone", "hint": "", "command": "make it"}
        worker.call("POST", "/health", {"system": "mac", "stuck": "Podman isn't ready\x1b[1m", "problems": [problem]})
        seen = self.hub.seen("big-pc")
        self.assertEqual(seen["health"]["problems"][0]["text"], "It is  gone")
        self.assertEqual(seen["health"]["system"], "mac")
        self.assertTrue(self.hub.away("big-pc").startswith("Podman isn't ready"))
        self.assertNotIn("\x1b", self.hub.away("big-pc"))
        with contextlib.suppress(W.Refused):
            worker.call("POST", "/next", {**ask, "health": {"problems": []}, "stuck": "no"})
        seen = self.hub.seen("big-pc")
        self.assertFalse(seen["stuck"])
        self.assertEqual(len(seen["health"]["problems"]), 1)  # only /health changes it

    def test_silence(self) -> None:
        worker = self.worker()
        with mock.patch.object(W, "LOST_S", 0.3):
            with self.assertRaisesRegex(remote.RunnerLost, "did not take"):
                self.agent("true")
            subprocess.run(["rm", "-rf", self.lane / "work/t1"], check=True)
            took: list = []
            taker = threading.Thread(target=lambda: took.append(self.take(worker)))
            taker.start()
            with self.assertRaisesRegex(remote.RunnerLost, "stopped answering"):
                self.agent("true")
            taker.join()
        for what in ("beat", "done"):  # too late
            with self.assertRaises(W.Refused) as e:
                worker.call("POST", f"/jobs/{took[0]['key']}/{what}", {})
            self.assertEqual(e.exception.status, 410)

    def take(self, worker: K.Worker) -> dict:
        got: list = []

        def ask() -> bool:
            got[:] = [worker.call("POST", "/next", {"protocol": W.PROTOCOL, "boot": worker.boot})]
            return bool(got[0])

        self.until(ask)
        return got[0]

    def test_the_worker_restarts(self) -> None:
        worker = self.worker()
        got: list = []

        def twice() -> None:
            got.append(self.take(worker))
            got.append(self.take(worker))  # the same start: the answer got lost
            worker.boot = "another"
            got.append(worker.call("POST", "/next", {"protocol": W.PROTOCOL, "boot": worker.boot}))

        thread = threading.Thread(target=twice)
        thread.start()
        with self.assertRaisesRegex(remote.RunnerLost, "restarted"):
            self.agent("true")
        thread.join()
        self.assertEqual(got[0], got[1])
        self.assertIsNone(got[2])

    def test_the_lane_ends(self) -> None:
        """Then the worker stops the containers and takes the next job."""
        worker = self.start(self.worker())
        with mock.patch.object(remote.RemoteExecutor, "wait", self.give_up), self.assertRaises(KeyboardInterrupt):
            self.agent("echo a; sleep 60")
        self.until(lambda: not any(worker.work.iterdir()))
        subprocess.run(["rm", "-rf", self.lane / "work/t1"], check=True)
        self.assertEqual(self.agent("echo b").code, 0)

    def give_up(self, job: Any, folder: Path, owner: Any) -> dict:
        W.write_json(folder / "allowed.json", [])
        W.write_json(folder / "job.json", W.pack_job(job))
        self.until(lambda: self.stream.read_text() == "a\n")
        raise KeyboardInterrupt

    def test_removed(self) -> None:
        worker = self.worker()
        self.assertTrue(self.hub.remove("big-pc"))
        self.assertFalse(self.hub.remove("big-pc"))
        with self.assertRaisesRegex(remote.RunnerLost, "removed"):
            self.agent("true")
        with self.assertRaises(W.Refused) as e:
            worker.once()
        self.assertEqual(e.exception.status, 401)


class Connecting(HubTest):
    def test_a_code_works_once_and_not_for_long(self) -> None:
        code = self.hub.invite("big-pc", "127.0.0.1", self.port)
        K.join(self.home / "a", code)
        with self.assertRaises(W.Refused):
            K.join(self.home / "b", code)
        code = self.hub.invite("other", "127.0.0.1", self.port)
        with mock.patch.object(time, "time", return_value=time.time() + H.JOIN_S + 1), self.assertRaises(W.Refused):
            K.join(self.home / "b", code)
        self.assertEqual(self.hub.names(), ["big-pc"])
        for bad in ("", "cqj_", code[:-9], "x" + code):
            with self.subTest(bad), self.assertRaises(ValueError):
                W.read_join_code(bad)
        for name in ("local", "Big", "../x", ""):
            with self.subTest(name), self.assertRaises(H.HubError):
                self.hub.invite(name, "127.0.0.1", self.port)

    def test_joining_again_ends_the_old_token(self) -> None:
        old = self.worker()
        new = self.worker()
        self.assertFalse(new.once())
        with self.assertRaises(W.Refused):
            old.once()

    def test_another_certificate(self) -> None:
        """Nothing is sent then, and above all not the token."""
        worker = self.worker()
        other = W.Address("127.0.0.1", self.port, "0" * 64)
        with mock.patch.object(ssl.SSLSocket, "sendall") as send:
            with self.assertRaisesRegex(W.Down, "another certificate"):
                W.call(other, worker.token, "POST", "/next", {})
            send.assert_not_called()

    def test_secrets_on_the_hub(self) -> None:
        worker = self.worker()
        for path in self.hub.folder.rglob("*"):
            if path.is_file():
                self.assertNotIn(worker.token.encode(), path.read_bytes())
                if path.name != "cert.pem":
                    self.assertEqual(path.stat().st_mode & 0o77, 0, path)
        self.assertEqual((worker.work.parent / "secrets/hub.json").stat().st_mode & 0o77, 0)

    def raw(
        self, method: str, path: str, token: str = "", body: bytes = b"", headers: dict[str, str] | None = None
    ) -> int:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        con = http.client.HTTPSConnection("127.0.0.1", self.port, context=context, timeout=10)
        con.request(method, path, body, {"Authorization": f"Bearer {token}", **(headers or {})})
        status = con.getresponse().status
        con.close()
        return status

    def test_only_its_own_job(self) -> None:
        mine, other = self.worker(), self.worker("other")
        statuses: dict[str, int] = {}

        def try_it(job: Any, folder: Path, owner: Any) -> dict:
            W.write_json(folder / "job.json", W.pack_job(job))
            at = f"/jobs/{folder.name}"
            statuses["none"] = self.raw("GET", f"{at}/input")
            statuses["other"] = self.raw("GET", f"{at}/input", other.token)
            statuses["mine"] = self.raw("GET", f"{at}/input", mine.token)
            statuses["path"] = self.raw("GET", f"/jobs/..%2f{folder.name}/input", mine.token)
            statuses["dots"] = self.raw("GET", "/jobs/../input", mine.token)
            statuses["what"] = self.raw("GET", f"{at}/job.json", mine.token)
            statuses["big"] = self.raw("POST", f"{at}/stream?at=0", mine.token, headers={"Content-Length": "1000001"})
            statuses["gap"] = self.raw("POST", f"{at}/stream?at=5", mine.token, b"x")
            statuses["text"] = self.raw("POST", f"{at}/done", mine.token, b"[1]")
            return {"heads": {}}

        self.assertIsNone(other.call("POST", "/next", {"protocol": W.PROTOCOL, "boot": "b"}))
        with mock.patch.object(remote.RemoteExecutor, "wait", lambda _, *args: try_it(*args)):
            self.agent("true")
        self.assertEqual(
            statuses,
            {"none": 401, "other": 410, "mine": 200, "path": 410, "dots": 410, "what": 404, "big": 413, "gap": 200,
             "text": 400},
        )  # fmt: skip
        self.assertEqual(self.stream.read_bytes(), b"")

    def test_another_version(self) -> None:
        worker = self.worker()
        with mock.patch.object(W, "PROTOCOL", 99), self.assertRaises(W.Refused):
            W.call(worker.address, worker.token, "POST", "/next", {"protocol": 1})

    def test_one_that_says_nothing_keeps_nobody_waiting(self) -> None:
        import socket

        worker = self.worker()
        with socket.create_connection(("127.0.0.1", self.port)):
            self.assertFalse(worker.once())


class Commits(HubTest):
    """What a worker says about commits isn't trusted."""

    def test_bad_answers(self) -> None:
        work = self.checkout()
        main = git(work, "rev-parse", "main")
        bundle = self.home / "bundle"
        bundle.write_bytes(b"# v2 git bundle\nnonsense")
        none = self.home / "none"
        for heads, file in (
            (None, none),
            ({"x": "--stdin"}, none),
            ({"../../config": main}, none),
            ({"x": "1" * 40}, none),
            ({f"b{n}": main for n in range(W.HEADS_MAX + 1)}, none),
            ({"claude/t1": main}, bundle),
        ):
            with self.subTest(str(heads)[:60]), self.assertRaises(X.ExecutorError):
                self.remote.take_commits(work, file, heads)


if __name__ == "__main__":
    unittest.main()
