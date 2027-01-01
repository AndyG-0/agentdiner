#!/usr/bin/env python3
"""agentdiner previewer: starts per-PR preview stacks on the server.

Runs as the `claude-preview` user, which has no GitHub credential. The runner (`claude-runner`, which holds the bot
token) talks to it only through files in the spool directory:

    <spool>/code/       cq_contract.py, previewer.py, previewer.json   written by the runner, run from here
    <spool>/requests/   <id>.json (+ <id>.bundle, a git bundle)   written by the runner
    <spool>/results/    <id>.json                                 written by the previewer, read by the runner

The previewer never executes anything it reads from a result, and the runner never executes anything the previewer
writes. Every preview is checked with lint_preview() before it is built, and gets an override file that publishes
only the contract's ports on the configured LAN IP and caps CPU, memory and pids.

Woken by a systemd path unit when a request appears, and by a timer for TTL expiry, deferred builds and pruning.
Needs PyYAML (python3-yaml) and a compose command (`podman compose` on the server).
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import cq_contract as C  # noqa: E402  (shipped next to this file in <spool>/code/)
except ModuleNotFoundError as e:
    # A runner from before cq_contract.py, still running after it pulled this version, ships this file without it.
    # Its next run ships both. Requests stay in the spool, and the timer starts the previewer again.
    if __name__ != "__main__" or e.name != "cq_contract":
        raise
    print("no cq_contract.py yet: the runner writes it on its next run")
    sys.exit(0)

log = logging.getLogger("claude-preview")

ID_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}")
SHA_RE = re.compile(r"[0-9a-f]{40}")
ACTIVE = ("building", "up")
BUILD_TIMEOUT_S = 45 * 60
HEALTH_POLL_S = 3


# ---- pure helpers (unit-tested) ---------------------------------------------------------------------------------
def check_request(req) -> str | None:
    """Why a request file must be ignored, or None if it is well-formed."""
    if not isinstance(req, dict) or req.get("v") != 1:
        return "not a v1 request"
    if not ID_RE.fullmatch(str(req.get("id", ""))):
        return "bad id"
    if req.get("action") not in ("up", "down", "pin"):
        return "bad action"
    if req["action"] == "pin" and (str(req["id"]).startswith("edge-") or not isinstance(req.get("pinned"), bool)):
        return "bad pin"
    if not isinstance(req.get("requested_at"), str):
        return "missing requested_at"
    if str(req["id"]).startswith("edge-"):
        if req["action"] == "up":
            if not re.fullmatch(C.REPO_PATTERN, str(req.get("repo", ""))) or req["id"] != C.edge_id(req["repo"]):
                return "bad repo"
            ports = req.get("ports")
            if (
                not isinstance(ports, dict)
                or not ports
                or not all(
                    isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in ports.items()
                )
            ):
                return "bad ports"
    if req["action"] == "up":
        if not re.fullmatch(C.REPO_PATTERN, str(req.get("repo", ""))):
            return "bad repo"
        if not SHA_RE.fullmatch(str(req.get("sha", ""))):
            return "bad sha"
        if req.get("bundle") != f"{req['id']}.bundle":
            return "bad bundle name"
        if req.get("profile", "demo") not in C.PREVIEW_PROFILES:
            return "bad profile"
        if not isinstance(req.get("pin", False), bool):
            return "bad pin"
    return None


def parse_port_range(spec: str) -> range:
    a, _, b = str(spec).partition("-")
    lo, hi = int(a), int(b or a)
    if not 1024 <= lo <= hi <= 65535:
        raise ValueError(f"bad port range {spec!r}")
    return range(lo, hi + 1)


def allocate_ports(pid: str, services: list[str], previews: dict, ports: range) -> dict[str, int] | None:
    """Host ports for a preview's exposed services. A preview keeps its ports for its whole life (so the PR's link
    never changes); new ones take the lowest free ports. None if the range is full."""
    mine = dict((previews.get(pid) or {}).get("ports") or {})
    taken = {
        p
        for k, v in previews.items()
        if k != pid and v.get("status") in ACTIVE
        for p in (v.get("ports") or {}).values()
    }
    out = {}
    for s in services:
        if s in mine and mine[s] in ports and mine[s] not in taken:
            out[s] = mine[s]
    used = taken | set(out.values())
    for s in services:
        if s in out:
            continue
        free = next((p for p in ports if p not in used), None)
        if free is None:
            return None
        out[s] = free
        used.add(free)
    return out


def pick_evictions(pid: str, previews: dict, max_previews: int) -> list[str]:
    """Active previews to stop so that `pid` fits under max_previews: the oldest unpinned ones first. A pinned one
    (the owner's `preview` label) goes only when pins fill every slot, so a new PR's e2e run never waits forever."""
    others = sorted(
        (k for k, v in previews.items() if k != pid and v.get("status") in ACTIVE),
        key=lambda k: (bool(previews[k].get("pinned")), previews[k].get("deployed_at") or ""),
    )
    excess = len(others) + 1 - max_previews
    return others[: max(0, excess)]


def order_requests(reqs: list[dict]) -> list[dict]:
    """Teardowns and pins first (they free or keep room and take no time), then the owner's pinned previews, then
    the rest oldest first."""
    return sorted(reqs, key=lambda r: (r["action"] == "up", not r.get("pin"), r["requested_at"]))


def stored_e2e(entry: dict | None) -> dict | None:
    """A finished e2e result kept on a preview's state entry, carried into the result that tears it down (evicted,
    expired), so the runner still sees it when it reads the results file after the stack is gone."""
    e2e = (entry or {}).get("e2e")
    return e2e if isinstance(e2e, dict) and e2e.get("status") not in (None, "running") else None


GATE = "cq-gate"  # the egress gate's service name (reserved: lint_preview refuses it in a repo's compose)
GATE_FIRST_PORT = 20001  # inside the gate: one listening port per exposed service
GATE_PROXY_PORT = 3128


def build_override(
    pid: str,
    compose: dict,
    contract: dict,
    ports: dict[str, int],
    cfg: dict,
    secret_files: dict[str, dict[str, str]] | None = None,
    egress: list[str] | None = None,
    gate_script: str = "",
) -> dict:
    """The runner-side compose override: published ports on the LAN IP only, resource caps, no-new-privileges, and
    each service's secrets (live keys and generated ones) as read-only files at /run/secrets/<NAME>. Never as
    environment variables: podman-compose passes those as `-e NAME=value` on podman's command line, which any user on
    the host can read and which compose prints into the preview log.

    With `egress` (the repo's `preview_egress` in repos.toml, a list that may be empty), the services move to an
    internal network with no route out, and the gate (cq-gate.py) publishes their ports and proxies only the listed
    hosts. The e2e service stays outside: it has no secrets, and it must reach the preview's published URLs."""
    services, declared = {}, {}
    e2e_svc = (contract.get("e2e") or "").partition(":")[0].strip()
    for name in compose["services"]:
        svc = {
            "mem_limit": cfg["service_memory"],
            "cpus": float(cfg["service_cpus"]),
            "pids_limit": int(cfg["pids_limit"]),
            "security_opt": ["no-new-privileges:true"],
            "labels": {"cq.preview": pid},
        }
        if name in ports and egress is None:
            svc["ports"] = [f"{cfg['host']}:{ports[name]}:{contract['expose'][name]['port']}"]
        mine = (secret_files or {}).get(name) or {}
        if mine:
            svc["secrets"] = sorted(mine)
            declared.update({n: {"file": path} for n, path in mine.items()})
        if egress is not None:
            if name == e2e_svc:
                svc["networks"] = ["cq_external"]
            else:
                svc["networks"] = ["cq_internal"]
                svc["environment"] = proxy_env(compose)
        services[name] = svc
    out: dict = {"services": services}
    if declared:
        out["secrets"] = declared
    if egress is not None:
        forwards, published = [], []
        for i, name in enumerate(sorted(ports)):
            listen = GATE_FIRST_PORT + i
            forwards += ["--forward", f"{listen}:{name}:{contract['expose'][name]['port']}"]
            published.append(f"{cfg['host']}:{ports[name]}:{listen}")
        services[GATE] = {
            "image": cfg["gate_image"],
            "command": [
                "python3",
                "-u",
                "/cq-gate.py",
                "--proxy-port",
                str(GATE_PROXY_PORT),
                *forwards,
                *[a for h in egress for a in ("--allow", h)],
            ],
            "volumes": [f"{gate_script}:/cq-gate.py:ro"],
            "networks": ["cq_internal", "cq_external"],
            "ports": published,
            "mem_limit": "128m",
            "cpus": 0.5,
            "pids_limit": 64,
            "security_opt": ["no-new-privileges:true"],
            "read_only": True,
            "labels": {"cq.preview": pid},
        }
        out["networks"] = {"cq_internal": {"internal": True}, "cq_external": {}}
    return out


def proxy_env(compose: dict) -> dict[str, str]:
    """What sends a service's outbound HTTP through the gate. NODE_USE_ENV_PROXY makes Node's built-in fetch (22.21+)
    read the variables. Other services and localhost are reached directly on the internal network."""
    direct = ",".join(["localhost", "127.0.0.1", "::1", *sorted(compose["services"])])
    url = f"http://{GATE}:{GATE_PROXY_PORT}"
    return {
        "HTTP_PROXY": url,
        "HTTPS_PROXY": url,
        "http_proxy": url,
        "https_proxy": url,
        "NO_PROXY": direct,
        "no_proxy": direct,
        "NODE_USE_ENV_PROXY": "1",
    }


def parse_secrets_env(text: str) -> dict[str, str]:
    """NAME=value lines (blank lines and # comments skipped; one layer of matching quotes removed)."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip().removeprefix("export ").strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        if C.SECRET_NAME.fullmatch(k):
            out[k] = v
    return out


def secrets_digest(secret_files: dict[str, dict[str, str]]) -> str:
    """A fingerprint of which secrets each service gets and their values ("" for none), to notice a change."""
    if not secret_files:
        return ""
    h = hashlib.sha256()
    for svc in sorted(secret_files):
        for name, path in sorted(secret_files[svc].items()):
            h.update(f"{svc}\0{name}\0".encode() + Path(path).read_bytes() + b"\0")
    return h.hexdigest()


def redact(text: str, values) -> str:
    for v in sorted({v for v in values if len(v) >= 4}, key=len, reverse=True):
        text = text.replace(v, "***")
    return text


def preview_env(pid: str, ports: dict[str, int], host: str, profile: str = "demo") -> dict[str, str]:
    env = {"PREVIEW_ID": pid, "PREVIEW_PROFILE": profile}
    for name, port in ports.items():
        env[C.preview_url_var(name)] = f"http://{host}:{port}"
    return env


def expired(entry: dict, now: dt.datetime, ttl_days: float) -> bool:
    at = entry.get("deployed_at")
    if not at:
        return False
    return entry.get("status") in ACTIVE and now - dt.datetime.fromisoformat(at) > dt.timedelta(days=ttl_days)


# ---- the service -----------------------------------------------------------------------------------------------
class Previewer:
    def __init__(self, home: Path, spool: Path, cfg: dict | None = None):
        self.home, self.spool = home, spool
        self.cfg = cfg or json.loads((spool / "code" / "previewer.json").read_text())
        self.ports = parse_port_range(self.cfg["ports"])
        self.state_file = home / "state" / "previews.json"
        for d in (home / "state", home / "work", spool / "results"):
            d.mkdir(parents=True, exist_ok=True)
        (home / "secrets").mkdir(mode=0o700, exist_ok=True)  # live-profile keys, <owner>__<name>.env
        self._secret_values: list[str] = []
        self.state = self._load()

    def _load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {"previews": {}, "handled": {}}

    def save(self) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(self.state_file)

    def result(self, pid: str, status: str, **fields) -> None:
        entry = self.state["previews"].get(pid, {})
        if fields.get("log_tail") and self._secret_values:
            fields["log_tail"] = redact(fields["log_tail"], self._secret_values)
        data = {
            "v": 1,
            "id": pid,
            "status": status,
            "repo": entry.get("repo"),
            "pr": entry.get("pr"),
            "sha": entry.get("sha"),
            "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            **fields,
        }
        p = self.spool / "results" / f"{pid}.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.chmod(tmp, 0o640)  # spool dirs are setgid: the runner reads results through the shared group
        tmp.replace(p)
        log.info("result %s: %s", pid, status)

    def env(self, extra: dict | None = None) -> dict[str, str]:
        """Only what podman needs, plus the PREVIEW_* variables: nothing else from this user's environment leaks
        into compose interpolation."""
        keep = {
            k: os.environ[k]
            for k in ("PATH", "HOME", "USER", "LANG", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
            if k in os.environ
        }
        auth = self.home / "registry-auth.json"  # `podman login ghcr.io --authfile <this>`, for private images
        if auth.is_file():
            keep["REGISTRY_AUTH_FILE"] = str(auth)
        return {**keep, **(extra or {})}

    def compose(
        self,
        pid: str,
        *args: str,
        env: dict | None = None,
        timeout: float = 600,
        logf: Path | None = None,
        detach: bool = False,
        e2e: bool = False,
    ) -> subprocess.CompletedProcess:
        wd = self.home / "work" / pid
        edge = pid.startswith("edge-")
        entry = self.state["edges" if edge else "previews"].get(pid) or {}
        compose_file = wd / "edge-compose.json" if edge else wd / "src" / C.PREVIEW_DIR / "compose.yaml"
        # a service limited to one profile only exists for compose under that --profile; `down` names them all, so a
        # switch from one profile to the other leaves nothing behind. The e2e service is added only to build it and
        # to `run` it, never to `up`.
        profiles = (
            [*C.PREVIEW_PROFILES, C.PREVIEW_E2E_PROFILE]
            if args[:1] == ("down",)
            else [entry.get("profile") or "demo", *([C.PREVIEW_E2E_PROFILE] if e2e else [])]
        )
        cmd = [
            *self.cfg["compose_cmd"],
            "-p",
            pid,
            "-f",
            str(compose_file),
            "-f",
            str(wd / "override.json"),
            *(x for pr in profiles for x in ("--profile", pr)),
            *args,
        ]
        # This service is a oneshot: when it exits, systemd kills every process left in its cgroup. The containers
        # survive (conmon moves to its own scope) but rootless podman's port forwarders don't, so the ports go dead
        # and connections are refused. Starting the stack inside its own transient scope keeps them alive.
        scope = []
        if detach and self.cfg.get("detach_cmd"):
            scope = [*self.cfg["detach_cmd"], f"--unit=cq-{pid}-{int(time.time())}"]
        try:
            p = subprocess.run(
                [*scope, "nice", "-n", "15", *cmd],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self.env(env),
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as e:
            if logf:  # keep what it printed before the timeout: that's where it hung
                out = [x.decode(errors="replace") if isinstance(x, bytes) else (x or "") for x in (e.stdout, e.stderr)]
                with logf.open("a") as f:
                    f.write(f"$ {' '.join(cmd)}\n{out[0]}{out[1]}\n[timed out after {timeout:g} s]\n")
            raise
        if logf:
            with logf.open("a") as f:
                f.write(f"$ {' '.join(cmd)}\n{p.stdout}{p.stderr}\n[exit {p.returncode}]\n")
        return p

    def agent_busy(self) -> bool:
        flag = self.spool / "requests" / ".agent-running"
        try:
            age = time.time() - flag.stat().st_mtime
        except FileNotFoundError:
            return False
        return age < float(self.cfg.get("agent_flag_max_age_h", 3)) * 3600

    def must_wait(self, req: dict) -> bool:
        """A build waits while the agent runs, but only for `max_defer_min`: in a long run the gaps between tasks last
        seconds, so builds (and the e2e results that PRs need to merge) would otherwise wait for hours."""
        if not self.agent_busy():
            return False
        try:
            asked = dt.datetime.fromisoformat(req["requested_at"])
            waited = dt.datetime.now(dt.UTC) - asked
        except (TypeError, ValueError):
            return True
        return waited < dt.timedelta(minutes=float(self.cfg.get("max_defer_min", 20)))

    # ---- actions ----
    def run(self) -> int:
        with open(self.home / "state" / "lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                log.info("another previewer run holds the lock")
                return 0
            return self._run()

    def _run(self) -> int:
        reqs = []
        for f in sorted((self.spool / "requests").glob("*.json")):
            try:
                req = json.loads(f.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            why = check_request(req)
            if why or f.stem != req["id"]:
                log.warning("ignoring %s: %s", f.name, why or "file name != id")
                continue
            if self.state["handled"].get(req["id"]) != req["requested_at"]:
                reqs.append(req)
        reqs = order_requests(reqs)
        self.recover_interrupted({r["id"] for r in reqs})
        started = time.monotonic()
        budget = float(self.cfg.get("run_budget_min", 30)) * 60
        for i, req in enumerate(reqs):
            edge = req["id"].startswith("edge-")
            if req["action"] == "up" and not edge and not self.must_wait(req):
                if time.monotonic() - started > budget:
                    # systemd stops this oneshot after TimeoutStartSec: leave the rest for the next run (the timer)
                    # instead of being killed halfway through a build
                    log.info(
                        "run budget used up: %d build(s) left for the next run",
                        sum(1 for r in reqs[i:] if r["action"] == "up"),
                    )
                    break
                self.report_queue(reqs[i + 1 :])
            try:
                if edge:
                    done = self.edge_down(req["id"]) if req["action"] == "down" else self.edge_up(req)
                elif req["action"] == "pin":
                    done = self.pin(req["id"], req["pinned"])
                else:
                    done = self.down(req["id"], "down") if req["action"] == "down" else self.up(req)
            except Exception as e:  # noqa: BLE001
                log.exception("request %s failed", req["id"])
                if edge:
                    self.edge_result(req["id"], "failed", problems=[f"previewer error: {e}"[:500]])
                else:
                    self.mark(req["id"], "failed")
                    self.result(req["id"], "failed", problems=[f"previewer error: {e}"[:500]])
                done = True
            if done:
                self.state["handled"][req["id"]] = req["requested_at"]
                self.save()
        now = dt.datetime.now(dt.UTC)
        for pid, entry in list(self.state["previews"].items()):
            if expired(entry, now, float(self.cfg.get("ttl_days", 5))):
                self.down(pid, "expired")
        try:
            self.edge_checks(now)
        except Exception:  # noqa: BLE001  (an update check must never stop previews)
            log.exception("edge update check failed")
        self.prune(now)
        self.save()
        return 0

    def report_queue(self, waiting: list[dict]) -> None:
        """Tell the runner where each waiting build stands, so the PR says "queued, N ahead" and not nothing."""
        ups = [r for r in waiting if r["action"] == "up" and not r["id"].startswith("edge-")]
        for n, r in enumerate(ups):
            self.result(r["id"], "queued", repo=r["repo"], pr=r.get("pr"), sha=r["sha"], ahead=n + 1)

    def recover_interrupted(self, pending: set[str]) -> None:
        """A preview still `building` when a run starts was cut off (systemd's timeout, a reboot): this run holds the
        lock, so nothing else is building it. Mark it failed so it stops holding a slot and its ports; if its request
        is still pending it is rebuilt now, otherwise the runner gets a server-side failure (and retries e2e once)."""
        for pid, entry in self.state["previews"].items():
            if entry.get("status") != "building":
                continue
            log.warning("%s was interrupted while building", pid)
            entry.update(status="failed")
            self.save()
            if pid not in pending:
                self.result(pid, "failed", problems=["the previewer was interrupted while building it"], cause="server")

    def pin(self, pid: str, pinned: bool) -> bool:
        entry = self.state["previews"].get(pid)
        if entry is not None:
            entry["pinned"] = pinned
            self.save()
            log.info("%s %s", pid, "pinned" if pinned else "unpinned")
        return True

    def mark(self, pid: str, status: str, **fields) -> None:
        self.state["previews"].setdefault(pid, {}).update(status=status, **fields)
        self.save()

    def up(self, req: dict) -> bool:
        pid = req["id"]
        if self.must_wait(req):
            log.info("agent is running; deferring build of %s", pid)
            self.result(pid, "deferred", repo=req["repo"], pr=req.get("pr"), sha=req["sha"])
            return False  # not handled: the timer retries
        wd = self.home / "work" / pid
        logf = wd / "log.txt"
        prev = self.state["previews"].get(pid, {})
        profile = req.get("profile") or "demo"
        same_data = (prev.get("profile") or "demo") == profile
        if prev.get("status") in ACTIVE and (wd / "override.json").exists():
            # same PR, new commit: keep the data. A profile switch starts from fresh data: demo seed data must never
            # meet live keys, and the reverse.
            self.compose(pid, "down", "--remove-orphans", *(() if same_data else ("-v",)), timeout=300)
        shutil.rmtree(wd / "src", ignore_errors=True)
        shutil.rmtree(wd / "secrets", ignore_errors=True)
        if not same_data:  # generated secrets live exactly as long as the data they protect
            shutil.rmtree(wd / "generated", ignore_errors=True)
        wd.mkdir(parents=True, exist_ok=True)
        logf.write_text("")
        self.mark(
            pid,
            "building",
            repo=req["repo"],
            pr=req.get("pr"),
            sha=req["sha"],
            profile=profile,
            ports=prev.get("ports") or {},
            seeded=prev.get("seeded", False) and same_data,
            pinned=bool(req.get("pin")),
            e2e=None,
        )
        self.result(pid, "building", profile=profile)
        problems = self.checkout(req, wd / "src", logf)
        contract: dict = {}
        compose: dict = {}
        if not problems:
            contract, compose, problems = self.load_contract(wd / "src")
        if problems:
            self.mark(pid, "failed")
            self.result(
                pid,
                "failed",
                problems=problems,
                log_tail=C.log_tail(logf.read_text(), 60, 4000),
                cause="repo" if contract or compose else "server",
            )
            return True
        for old in pick_evictions(pid, self.state["previews"], int(self.cfg["max_previews"])):
            self.down(old, "evicted")
        ports = allocate_ports(pid, list(contract["expose"]), self.state["previews"], self.ports)
        if ports is None:
            self.mark(pid, "failed")
            self.result(pid, "failed", problems=["no free ports in the preview range"])
            return True
        self.mark(pid, "building", ports=ports)
        self._secret_values = []
        secret_files, missing, why = (
            ({}, [], None) if profile == "demo" else self.materialize_secrets(req["repo"], contract, wd)
        )
        if why:
            self.mark(pid, "failed")
            self.result(pid, "failed", problems=[why], profile=profile)
            return True
        for svc, files in self.materialize_generated(contract, wd).items():
            secret_files.setdefault(svc, {}).update(files)
        # The seed runs once per fresh data volume, and again when the live keys change (added, removed or rotated
        # on the server), so a key added after the first build reaches the app. Seeds must be safe to re-run.
        digest = secrets_digest(secret_files)
        if self.state["previews"][pid].get("secrets_digest", "") != digest:
            self.mark(pid, "building", seeded=False)
        egress = req.get("egress")
        if egress is not None:
            egress = [str(h) for h in egress if C.EGRESS_HOST.fullmatch(str(h))]
            if not self.cfg.get("gate_image"):
                self.mark(pid, "failed")
                self.result(
                    pid,
                    "failed",
                    problems=["preview_egress is set, but the previewer has no gate_image"],
                    cause="server",
                )
                return True
            shutil.copyfile(Path(__file__).with_name("cq-gate.py"), wd / "cq-gate.py")
            os.chmod(wd / "cq-gate.py", 0o444)
        (wd / "override.json").write_text(
            json.dumps(
                build_override(pid, compose, contract, ports, self.cfg, secret_files, egress, str(wd / "cq-gate.py")),
                indent=2,
            )
        )
        link = self.cfg.get("link_host") or self.cfg["host"]  # what the browser uses; health checks use host
        env = preview_env(pid, ports, link, profile)
        e2e = contract.get("e2e")
        for step, args, timeout in (("build", ("build",), BUILD_TIMEOUT_S), ("start", ("up", "-d", "--no-build"), 600)):
            p = self.compose(
                pid,
                *args,
                env=env,
                timeout=timeout,
                logf=logf,
                detach=step == "start",
                e2e=bool(e2e) and step == "build" and profile == "demo",
            )
            if p.returncode != 0:
                self.mark(pid, "failed")
                self.result(
                    pid,
                    "failed",
                    problems=[f"{step} failed"],
                    ports=ports,
                    log_tail=C.log_tail(logf.read_text(), 80, 6000),
                    cause="repo",
                )
                return True
        urls = {s: f"http://{link}:{port}/" for s, port in ports.items()}
        bad = self.wait_healthy(contract, ports, int(contract.get("startup_timeout_s", 180)))
        if bad:
            self.compose(pid, "logs", "--tail", "80", env=env, timeout=60, logf=logf)
            self.mark(pid, "failed")
            self.result(
                pid,
                "failed",
                problems=[f"not healthy in time: {', '.join(bad)}"],
                ports=ports,
                urls=urls,
                log_tail=C.log_tail(logf.read_text(), 80, 6000),
                cause="repo",
            )
            return True
        if contract.get("seed") and not self.state["previews"][pid].get("seeded"):
            svc, _, cmd = contract["seed"].partition(":")
            p = self.compose(pid, "exec", "-T", svc.strip(), "sh", "-c", cmd.strip(), env=env, timeout=600, logf=logf)
            if p.returncode != 0:
                self.mark(pid, "failed")
                self.result(
                    pid,
                    "failed",
                    problems=["seed failed"],
                    ports=ports,
                    urls=urls,
                    log_tail=C.log_tail(logf.read_text(), 80, 6000),
                    cause="repo",
                )
                return True
            self.mark(pid, "building", seeded=True, secrets_digest=digest)
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        self.mark(pid, "up", deployed_at=now)
        up = dict(
            ports=ports,
            urls=urls,
            entry=contract["entry"],
            entry_url=urls[contract["entry"]],
            deployed_at=now,
            profile=profile,
            login=contract.get("login"),
            secrets_missing=missing,
        )
        if not e2e:
            self.result(pid, "up", **up)
        elif profile != "demo":
            self.result(
                pid,
                "up",
                **up,
                e2e={
                    "status": "skipped",
                    "detail": "automated tests only run on the demo profile (label the PR `preview:demo` to run them)",
                },
            )
        else:
            self.result(pid, "up", **up, e2e={"status": "running"})
            res = self.run_e2e(pid, contract, env, wd)
            self.mark(pid, "up", e2e=res)  # kept, so a later teardown result still carries it
            self.result(pid, "up", **up, e2e=res)
        return True

    def run_e2e(self, pid: str, contract: dict, env: dict, wd: Path) -> dict:
        """Run the contract's e2e command in its own one-off container (the `e2e` compose profile) against the running
        demo preview, which it reaches at $PREVIEW_URL_<SERVICE> like a browser would. Returns the result's `e2e`."""
        svc, _, cmd = contract["e2e"].partition(":")
        name = f"{pid}-e2e"
        logf = wd / "e2e-log.txt"
        logf.write_text("")
        timeout = int(contract.get("e2e_timeout_s", 600))
        started = time.monotonic()
        try:
            p = self.compose(
                pid,
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "--name",
                name,
                svc.strip(),
                "sh",
                "-c",
                cmd.strip(),
                env=env,
                timeout=timeout,
                logf=logf,
                e2e=True,
            )
        except subprocess.TimeoutExpired:
            subprocess.run(
                [self.cfg["compose_cmd"][0], "rm", "-f", name],
                capture_output=True,
                env=self.env(),
                timeout=120,
                check=False,
            )
            return {
                "status": "timeout",
                "detail": f"still running after {timeout} s (e2e_timeout_s)",
                "log_tail": redact(C.log_tail(logf.read_text(), 80, 6000), self._secret_values),
            }
        took = f"{time.monotonic() - started:.0f} s"
        tail = redact(C.log_tail(logf.read_text(), 80, 6000), self._secret_values)
        if p.returncode == 0:
            return {"status": "passed", "detail": took, "log_tail": tail}
        return {"status": "failed", "detail": f"exit {p.returncode} after {took}", "log_tail": tail}

    def checkout(self, req: dict, dest: Path, logf: Path) -> list[str]:
        bundle = self.spool / "requests" / req["bundle"]
        if not bundle.is_file():
            return [f"bundle {req['bundle']} missing"]
        git = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=always"]
        genv = self.env({"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
        # Not `git clone`: a clone only takes branches and tags, and the runner bundles its own ref names
        # (refs/runner/<task>). Fetch every ref in the bundle, then check out the exact commit.
        for cmd in (
            [*git, "init", "--quiet", "--initial-branch=preview", str(dest)],
            [*git, "-C", str(dest), "fetch", "--quiet", "--no-tags", str(bundle), "+refs/*:refs/bundle/*"],
            [*git, "-C", str(dest), "checkout", "--quiet", "--detach", req["sha"]],
        ):
            p = subprocess.run(cmd, capture_output=True, text=True, env=genv, timeout=300, check=False)
            with logf.open("a") as f:
                f.write(f"$ {' '.join(cmd)}\n{p.stdout}{p.stderr}")
            if p.returncode != 0:
                return [f"checkout of {req['sha'][:12]} failed"]
        return []

    def secrets_file(self, repo: str, edge: bool = False) -> Path:
        return self.home / "secrets" / f"{repo.replace('/', '__')}{'.edge' if edge else ''}.env"

    def materialize_secrets(
        self, repo: str, contract: dict, wd: Path, edge: bool = False
    ) -> tuple[dict, list[str], str | None]:
        """Live profile: write each secret the contract asks for, and the server's file for this repo holds, into
        <work>/<id>/secrets/ (a 0700 directory, so only this user reaches it; the files themselves are 0444 so a
        non-root user inside the container can read its bind mount). Returns ({service: {NAME: path}}, names the
        server's file lacks, a reason to refuse)."""
        wanted = contract.get("secrets") or {}
        if not wanted:
            return {}, [], None
        src = self.secrets_file(repo, edge)
        try:
            st = src.stat()
        except FileNotFoundError:
            return {}, sorted({n for names in wanted.values() for n in names}), None
        if st.st_mode & 0o077:
            return {}, [], f"{src} must be readable by claude-preview only (chmod 600 {src})"
        values = parse_secrets_env(src.read_text())
        self._secret_values += list(values.values())
        d = wd / "secrets"
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        out: dict[str, dict[str, str]] = {}
        missing: set[str] = set()
        for svc, names in wanted.items():
            for n in names:
                if n not in values:
                    missing.add(n)
                    continue
                f = d / n
                f.write_text(values[n])
                os.chmod(f, 0o444)
                out.setdefault(svc, {})[n] = str(f)
        return out, sorted(missing), None

    def materialize_generated(self, contract: dict, wd: Path) -> dict[str, dict[str, str]]:
        """Both profiles: a random value for each name in [generated] (a database password, a SECRET_KEY), made once
        and kept in <work>/<id>/generated/ for as long as the preview's data: a new commit keeps it, a profile switch
        or teardown deletes it. A name used by several services gets the same value, so they agree. Mounted like the
        live keys, as files at /run/secrets/<NAME>."""
        wanted = contract.get("generated") or {}
        if not wanted:
            return {}
        d = wd / "generated"
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        out: dict[str, dict[str, str]] = {}
        for svc, names in wanted.items():
            for n in names:
                f = d / n
                if not f.is_file():
                    f.write_text(secrets.token_urlsafe(32))
                    os.chmod(f, 0o444)
                self._secret_values.append(f.read_text())
                out.setdefault(svc, {})[n] = str(f)
        return out

    def load_contract(self, src: Path) -> tuple[dict, dict, list[str]]:
        import yaml  # PyYAML (python3-yaml); only the previewer needs it

        d = src / C.PREVIEW_DIR
        if not (d / "preview.toml").is_file() or not (d / "compose.yaml").is_file():
            return {}, {}, ["no .preview/preview.toml and .preview/compose.yaml in this commit"]
        contract, problems = C.parse_preview_contract((d / "preview.toml").read_text())
        try:
            compose = yaml.safe_load((d / "compose.yaml").read_text())
        except yaml.YAMLError as e:
            return contract, {}, problems + [f"compose.yaml: {e}"[:500]]
        return contract, compose, problems + C.lint_preview(compose, contract)

    def wait_healthy(self, contract: dict, ports: dict[str, int], timeout_s: int) -> list[str]:
        """Exposed services that never answered 2xx on their health_path before the timeout."""
        pending = {
            s: f"http://{self.cfg['host']}:{ports[s]}{v.get('health_path', '/')}" for s, v in contract["expose"].items()
        }
        deadline = time.monotonic() + timeout_s
        while pending and time.monotonic() < deadline:
            for s, url in list(pending.items()):
                try:
                    with urllib.request.urlopen(url, timeout=5) as r:  # noqa: S310  (our own LAN URL)
                        if 200 <= r.status < 300:
                            del pending[s]
                except (urllib.error.URLError, OSError, ValueError):
                    pass
            if pending:
                time.sleep(HEALTH_POLL_S)
        return sorted(pending)

    def down(self, pid: str, why: str) -> bool:
        wd = self.home / "work" / pid
        entry = self.state["previews"].get(pid)
        if (wd / "override.json").exists() and (wd / "src" / C.PREVIEW_DIR / "compose.yaml").exists():
            self.compose(pid, "down", "-v", "--remove-orphans", timeout=300, logf=wd / "log.txt")
        shutil.rmtree(wd, ignore_errors=True)
        e2e = stored_e2e(entry)
        if entry is not None:
            entry.update(status=why, ports={}, seeded=False)
            self.save()
        self.result(pid, why, **({"e2e": e2e} if e2e else {}))
        return True

    # ---- edge copies ----------------------------------------------------------------------------------
    # One long-lived copy per repo, of its default branch, running the images its release workflow pushes to
    # ghcr.io/<owner>/<image>:edge. Every edge_check_min the previewer pulls those tags. When one moved, it restarts
    # the stack on the new images, and if an exposed service then fails its health check it goes back to the images
    # that last passed and remembers the bad ones, so they aren't tried again. The data (named volumes) is kept
    # through updates, rollbacks and teardown. Edge copies never count against max_previews and never expire.
    def edges(self) -> dict:
        return self.state.setdefault("edges", {})

    def edge_result(self, eid: str, status: str, **fields) -> None:
        entry = self.edges().get(eid, {})
        if fields.get("log_tail") and self._secret_values:
            fields["log_tail"] = redact(fields["log_tail"], self._secret_values)
        data = {
            "v": 1,
            "id": eid,
            "kind": "edge",
            "status": status,
            "repo": entry.get("repo"),
            "sha": entry.get("sha"),
            "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            **fields,
        }
        p = self.spool / "results" / f"{eid}.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.chmod(tmp, 0o640)
        tmp.replace(p)
        log.info("edge result %s: %s", eid, status)

    def engine(self, *args: str, timeout: float = 600, logf: Path | None = None) -> subprocess.CompletedProcess:
        cmd = [self.cfg["compose_cmd"][0], *args]
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, env=self.env(), check=False, stdin=subprocess.DEVNULL
        )
        if logf:
            with logf.open("a") as f:
                f.write(f"$ {' '.join(cmd)}\n{p.stdout[-4000:]}{p.stderr[-4000:]}\n[exit {p.returncode}]\n")
        return p

    def edge_cfg(self) -> dict:
        """The preview settings, with the edge copy's own per-service caps."""
        return {
            **self.cfg,
            "service_cpus": str(self.cfg.get("edge_service_cpus", "0.5")),
            "service_memory": self.cfg.get("edge_service_memory", "1g"),
        }

    def edge_up(self, req: dict) -> bool:
        """Deploy (or redeploy) the repo's default-branch commit. The running copy is only touched once the new
        commit's contract passes every check, so a bad merge leaves the last good edge copy running."""
        eid = req["id"]
        wd = self.home / "work" / eid
        wd.mkdir(parents=True, exist_ok=True)
        logf = wd / "log.txt"
        logf.write_text("")
        entry = self.edges().setdefault(eid, {})
        entry.update(repo=req["repo"])
        new_src = wd / "src-new"
        shutil.rmtree(new_src, ignore_errors=True)
        problems = self.checkout(req, new_src, logf)
        contract: dict = {}
        compose: dict = {}
        if not problems:
            contract, compose, problems = self.load_contract(new_src)
        if not problems:
            problems = C.edge_problems(compose, contract, self.cfg.get("ghcr_owner", ""))
        try:
            erange = parse_port_range(self.cfg.get("edge_ports", "18000-18049"))
        except ValueError as e:
            erange, problems = range(0), problems + [str(e)]
        ports = {str(k): int(v) for k, v in req["ports"].items()}
        taken = {
            p
            for k, v in self.edges().items()
            if k != eid and v.get("status") != "down"
            for p in (v.get("ports") or {}).values()
        }
        if not problems:
            if set(ports) != set(contract["expose"]):
                problems.append(
                    f"edge_ports must give a port to each exposed service: {', '.join(sorted(contract['expose']))}"
                )
            bad = [p for p in ports.values() if p not in erange or p in taken]
            if bad:
                problems.append(
                    f"edge ports {bad} are outside {self.cfg.get('edge_ports')} or used by another edge copy"
                )
        if problems:
            shutil.rmtree(new_src, ignore_errors=True)
            self.edge_result(
                eid,
                "failed",
                problems=problems,
                cause="repo" if contract else "server",
                log_tail=C.log_tail(logf.read_text(), 40, 3000),
                running=entry.get("status") == "up",
            )
            self.save()
            return True
        profile = req.get("profile") or "live"
        running = entry.get("status") == "up" and (wd / "edge-compose.json").exists()
        if entry.get("profile") and entry["profile"] != profile:
            if running:  # demo data must never meet live keys, and the reverse
                self.compose(eid, "down", "-v", "--remove-orphans", timeout=300, logf=logf)
            shutil.rmtree(wd / "generated", ignore_errors=True)
            entry.update(seeded=False, images={}, previous={}, bad={})
        shutil.rmtree(wd / "src", ignore_errors=True)
        new_src.rename(wd / "src")
        entry.update(sha=req["sha"], profile=profile, ports=ports, egress=req.get("egress"))
        self.save()
        return self.edge_deploy(eid, contract, compose, "commit")

    def edge_pull(self, contract: dict, logf: Path) -> tuple[dict[str, str], str | None]:
        """Pull each released image's :edge tag. Returns ({service: image id}, a problem)."""
        ids = {}
        for svc, ref in sorted(contract["edge"].items()):
            tag = f"{ref}:edge"
            p = self.engine("pull", "-q", tag, timeout=1800, logf=logf)
            if p.returncode != 0:
                return {}, f"pull of {tag} failed (is it published, and can this user read it?)"
            got = self.engine("image", "inspect", "--format", "{{.Id}}", tag, timeout=60)
            if got.returncode != 0 or not got.stdout.strip():
                return {}, f"can't read the image id of {tag}"
            ids[svc] = got.stdout.strip()
        return ids, None

    def edge_deploy(self, eid: str, contract: dict, compose: dict, reason: str) -> bool:
        wd = self.home / "work" / eid
        logf = wd / "log.txt"
        entry = self.edges()[eid]
        entry["last_check"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        new, why = self.edge_pull(contract, logf)
        if why:
            self.save()
            if reason == "commit" or entry.get("status") != "up":
                self.edge_result(
                    eid,
                    "failed",
                    problems=[why],
                    cause="registry",
                    running=entry.get("status") == "up",
                    log_tail=C.log_tail(logf.read_text(), 40, 3000),
                )
            return True
        cur = entry.get("images") or {}
        if reason == "check" and (new == cur or new == entry.get("bad")):
            self.save()
            return True  # nothing new, or only what already failed
        ok, why = self.edge_start(eid, contract, compose, new)
        urls = {s: f"http://{self.cfg.get('link_host') or self.cfg['host']}:{p}/" for s, p in entry["ports"].items()}
        short = lambda ids: {s: i.removeprefix("sha256:")[:12] for s, i in ids.items()}  # noqa: E731
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        if ok:
            for svc, iid in cur.items():  # keep the last good images, so a rollback never needs the registry
                self.engine("tag", iid, f"localhost/cq-edge/{eid}-{svc}:previous", timeout=60)
            entry.update(status="up", images=new, previous=cur, bad={}, deployed_at=now)
            self.save()
            self.edge_result(
                eid,
                "up",
                reason=reason,
                images=short(new),
                urls=urls,
                entry=contract["entry"],
                entry_url=urls[contract["entry"]],
                login=contract.get("login"),
                deployed_at=now,
            )
            return True
        tail = C.log_tail(logf.read_text(), 80, 6000)
        if cur and cur != new:
            back, why2 = self.edge_start(eid, contract, compose, cur)
            entry.update(status="up" if back else "failed", bad=new)
            self.save()
            self.edge_result(
                eid,
                "rolled_back" if back else "failed",
                reason=reason,
                problems=[why] + ([] if back else [f"the rollback failed too: {why2}"]),
                images=short(cur),
                bad_images=short(new),
                urls=urls,
                log_tail=tail,
                cause="repo",
            )
            return True
        entry.update(status="failed", bad=new)
        self.save()
        self.edge_result(
            eid, "failed", reason=reason, problems=[why], bad_images=short(new), urls=urls, log_tail=tail, cause="repo"
        )
        return True

    def edge_start(self, eid: str, contract: dict, compose: dict, ids: dict[str, str]) -> tuple[bool, str]:
        """(Re)start the stack on these image ids, keeping its data. Returns (healthy, why not)."""
        wd = self.home / "work" / eid
        logf = wd / "log.txt"
        entry = self.edges()[eid]
        local = {svc: f"localhost/cq-edge/{eid}-{svc}:current" for svc in ids}
        for svc, iid in ids.items():
            if self.engine("tag", iid, local[svc], timeout=60, logf=logf).returncode != 0:
                return False, f"can't tag the image for {svc}"
        ecompose = C.edge_compose(compose, contract, local)
        self._secret_values = []
        secret_files, missing, why = (
            ({}, [], None)
            if entry.get("profile") == "demo"
            else self.materialize_secrets(entry["repo"], contract, wd, edge=True)
        )
        if why:
            return False, why
        for svc, files in self.materialize_generated(contract, wd).items():
            secret_files.setdefault(svc, {}).update(files)
        egress = entry.get("egress")
        if egress is not None:
            egress = [str(h) for h in egress if C.EGRESS_HOST.fullmatch(str(h))]
            if not self.cfg.get("gate_image"):
                return False, "preview_egress is set, but the previewer has no gate_image"
            shutil.copyfile(Path(__file__).with_name("cq-gate.py"), wd / "cq-gate.py")
            os.chmod(wd / "cq-gate.py", 0o444)
        if (wd / "edge-compose.json").exists() and (wd / "override.json").exists():
            self.compose(eid, "down", "--remove-orphans", timeout=300, logf=logf)  # no -v: the data stays
        (wd / "edge-compose.json").write_text(json.dumps(ecompose, indent=2))
        (wd / "override.json").write_text(
            json.dumps(
                build_override(
                    eid,
                    ecompose,
                    contract,
                    entry["ports"],
                    self.edge_cfg(),
                    secret_files,
                    egress,
                    str(wd / "cq-gate.py"),
                ),
                indent=2,
            )
        )
        env = preview_env(eid, entry["ports"], self.cfg.get("link_host") or self.cfg["host"], entry.get("profile"))
        p = self.compose(eid, "up", "-d", "--no-build", env=env, timeout=600, logf=logf, detach=True)
        if p.returncode != 0:
            return False, "start failed"
        bad = self.wait_healthy(contract, entry["ports"], int(contract.get("startup_timeout_s", 180)))
        if bad:
            self.compose(eid, "logs", "--tail", "80", env=env, timeout=60, logf=logf)
            return False, f"not healthy in time: {', '.join(bad)}"
        digest = secrets_digest(secret_files)
        if contract.get("seed") and (not entry.get("seeded") or entry.get("secrets_digest", "") != digest):
            svc, _, cmd = contract["seed"].partition(":")
            if (
                self.compose(
                    eid, "exec", "-T", svc.strip(), "sh", "-c", cmd.strip(), env=env, timeout=600, logf=logf
                ).returncode
                != 0
            ):
                return False, "seed failed"
            entry.update(seeded=True, secrets_digest=digest)
        entry["secrets_missing"] = missing
        return True, ""

    def edge_checks(self, now: dt.datetime) -> None:
        every = dt.timedelta(minutes=float(self.cfg.get("edge_check_min", 10)))
        for eid, entry in list(self.edges().items()):
            if entry.get("status") not in ("up", "failed") or not entry.get("images") and entry.get("status") != "up":
                continue
            last = entry.get("last_check")
            if last and now - dt.datetime.fromisoformat(last) < every:
                continue
            src = self.home / "work" / eid / "src"
            if not src.is_dir():
                continue
            contract, compose, problems = self.load_contract(src)
            if problems:
                continue
            self.edge_deploy(eid, contract, compose, "check")

    def edge_down(self, eid: str) -> bool:
        """Stop the edge copy (repos.toml no longer gives it ports). The data volumes and generated secrets stay, so
        bringing it back continues where it left off; `podman volume rm` removes them for good."""
        wd = self.home / "work" / eid
        entry = self.edges().get(eid)
        if (wd / "edge-compose.json").exists() and (wd / "override.json").exists():
            self.compose(eid, "down", "--remove-orphans", timeout=300, logf=wd / "log.txt")
        for rel in ("src", "src-new", "secrets", "edge-compose.json", "override.json"):
            path = wd / rel
            shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)
        if entry is not None:
            entry.update(status="down", ports={})
            self.save()
        self.edge_result(eid, "down")
        return True

    def prune(self, now: dt.datetime) -> None:
        last = self.state.get("last_prune")
        if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(days=7):
            return
        engine = self.cfg["compose_cmd"][0]
        subprocess.run([engine, "image", "prune", "-f"], capture_output=True, env=self.env(), timeout=600, check=False)
        self.state["last_prune"] = now.isoformat(timespec="seconds")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    home = Path(os.environ.get("CQ_PREVIEW_HOME", "/srv/claude-preview"))
    spool = Path(os.environ.get("CQ_SPOOL", "/srv/cq-spool"))
    try:
        cfg = json.loads((spool / "code" / "previewer.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        log.info("no previewer.json yet: the runner writes it on its next run")
        return 0
    if not cfg.get("enabled", True) or not cfg.get("host"):
        log.info("previews are off ([preview] in config.toml): nothing to do")
        return 0
    return Previewer(home, spool, cfg).run()


if __name__ == "__main__":
    sys.exit(main())
