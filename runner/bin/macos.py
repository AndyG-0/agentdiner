"""What a worker on a Mac needs instead of what Linux has: a Podman machine, launchd, and a RAM disk for secrets.

Containers run in a small Linux VM, the Podman machine. agentdiner has one of its own, which sees only agentdiner's folder:
the usual one sees all of /Users. Only a worker runs on a Mac, never the hub.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import platform
import plistlib
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

log = logging.getLogger("agentdiner")

MACHINE = "agentdiner"
LABEL = "agentdiner-worker"  # launchd's name for the service
LOOK_EVERY_S = 60.0
LOG_MAX = 10_000_000
RAM_SECTORS = 16384  # of 512 bytes: 8 MB
SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
# The VM reaches the Mac itself at 192.168.127.254, also what listens on the Mac's localhost only, and at .1 the program
# that forwards its ports. Nothing in a container needs more there than names. SSH is how podman talks to the VM.
FIREWALL = """\
table inet agentdiner
delete table inet agentdiner
table inet agentdiner {
  chain mac {
    type filter hook output priority filter; policy accept;
    ip daddr 192.168.127.0/24 tcp sport 22 accept
    ip daddr 192.168.127.1 udp dport { 53, 67 } accept
    ip daddr 192.168.127.1 tcp dport 53 accept
    ip daddr 192.168.127.0/24 counter drop
  }
}
"""


class MacError(RuntimeError):
    """The text says what is wrong, and what to do."""


def here() -> bool:
    return platform.system() == "Darwin"


def _run(*cmd: object, text: str | None = None, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    args = [str(c) for c in cmd]
    try:
        return subprocess.run(args, capture_output=True, text=True, input=text or "", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 127, "", f"{args[0]}: {type(e).__name__}")


def _must(*cmd: object, text: str | None = None, timeout: float = 60) -> str:
    p = _run(*cmd, text=text, timeout=timeout)
    if p.returncode:
        raise MacError(f"{' '.join(map(str, cmd[:3]))}: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout


# ---- the Podman machine ---------------------------------------------------------------------------------------------
def use_machine(home: Path) -> None:
    """From now on, podman means agentdiner's own machine, and the registries get none of this user's logins."""
    empty = home / "state/registries.json"
    if home.is_dir() and not empty.exists():
        empty.parent.mkdir(mode=0o700, exist_ok=True)
        empty.write_text("{}\n")
    os.environ.update(CLAUDE_RUNNER_HOME=str(home), CONTAINER_CONNECTION=MACHINE, REGISTRY_AUTH_FILE=str(empty))


def machine_state() -> str:
    """`running`, `stopped` or the like. Empty: there is none."""
    p = _run("podman", "machine", "inspect", MACHINE)
    try:
        return str(json.loads(p.stdout)[0]["State"]) if p.returncode == 0 else ""
    except (ValueError, LookupError, TypeError):
        return ""


def make_command(home: Path) -> str:
    """For the owner, who knows how much of the Mac it may have."""
    return f'podman machine init --cpus 6 --memory 12288 --disk-size 100 --volume "{home}:{home}" {MACHINE}'


def start_machine() -> None:
    """Start it if it is off, and keep its containers away from the Mac itself."""
    state = machine_state()
    if not state:
        raise MacError(f"there is no Podman machine with the name {MACHINE}")
    if state != "running":
        log.info("starting the Podman machine %s", MACHINE)
        _must("podman", "machine", "start", MACHINE, timeout=300)
    _must("podman", "machine", "ssh", MACHINE, "sudo nft -f -", text=FIREWALL)


def shared_folders() -> list[str]:
    """The Mac's folders that the machine sees."""
    script = "findmnt --noheadings --list --types virtiofs --output TARGET"
    return _must("podman", "machine", "ssh", MACHINE, script).split("\n")[:-1]


# ---- secrets in memory ----------------------------------------------------------------------------------------------
def memory() -> Path:
    """The RAM disk for the MCP servers' secrets. In secrets/, which only this user can open."""
    return Path(os.environ.get("CLAUDE_RUNNER_HOME", "")) / "secrets/memory"


def mount_memory() -> None:
    """It is gone after a restart of the Mac. mcp_servers.runs_folder() refuses to work without it."""
    os.environ.pop("XDG_RUNTIME_DIR", None)
    folder = memory()
    if not folder.is_mount():
        _make_disk(folder)
    os.environ["XDG_RUNTIME_DIR"] = str(folder)


def _make_disk(folder: Path) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    disk = _must("hdiutil", "attach", "-nomount", f"ram://{RAM_SECTORS}").split()[0]
    try:
        _must("newfs_hfs", "-v", "agentdiner", disk)
        _must("mount", "-t", "hfs", "-o", "nobrowse,nosuid,nodev,noexec", disk, folder)
    except MacError:
        _run("hdiutil", "detach", disk)
        raise


# ---- the service ----------------------------------------------------------------------------------------------------
def service_file() -> Path:
    return Path.home() / f"Library/LaunchAgents/{LABEL}.plist"


def log_file(home: Path) -> Path:
    return home / "state/worker.log"


def service_text(home: Path) -> str:
    """launchd starts it when this user signs in, and again whenever it ends: it ends to start a new version."""
    found = [os.path.dirname(p) for p in map(shutil.which, ("python3", "podman", "git")) if p]
    path = list(dict.fromkeys([*found, *SYSTEM_PATH]))
    log_to = str(log_file(home))
    what = {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/env", "python3", str(home / "app/runner/bin/worker_service.py")],
        "EnvironmentVariables": {"CLAUDE_RUNNER_HOME": str(home), "PATH": ":".join(path)},
        "RunAtLoad": True,
        "KeepAlive": True,
        "AbandonProcessGroup": True,  # the Podman machine goes on while the worker starts anew
        "ExitTimeOut": 60,
        "StandardOutPath": log_to,
        "StandardErrorPath": log_to,
    }
    return plistlib.dumps(what).decode()


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install_service(home: Path) -> None:
    service_file().parent.mkdir(parents=True, exist_ok=True)
    service_file().write_text(service_text(home))


def service_runs() -> bool:
    p = _run("launchctl", "print", f"{_domain()}/{LABEL}")
    return p.returncode == 0 and "state = running" in p.stdout


def restart_service() -> None:
    """With the current file, which launchd only reads when it is loaded."""
    _run("launchctl", "bootout", f"{_domain()}/{LABEL}", timeout=90)
    for again in (True, True, True, True, False):  # the old one may still be on its way out
        p = _run("launchctl", "bootstrap", _domain(), service_file())
        if p.returncode == 0:
            return
        if again:
            time.sleep(2)
    raise MacError(f"launchd doesn't start it: {p.stderr.strip()[-300:]}. Is this user signed in on the Mac's screen?")


def trim_log(home: Path) -> None:
    """launchd only ever adds to it."""
    with contextlib.suppress(FileNotFoundError):
        if log_file(home).stat().st_size > LOG_MAX:
            os.truncate(log_file(home), 0)


@contextlib.contextmanager
def awake() -> Iterator[None]:
    """Keeps the Mac from going to sleep by itself during a job, unless it is on battery. A closed lid still counts."""
    try:
        p = subprocess.Popen(["caffeinate", "-s", "-w", str(os.getpid())])
    except OSError:
        yield
        return
    try:
        yield
    finally:
        p.terminate()
        p.wait()
