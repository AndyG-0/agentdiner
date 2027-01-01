"""A model server of the owner's own, such as Ollama: `auth = "none"` and `server` in a CLI's section of config.toml.

  server = { url = "http://192.0.2.10:11434/v1", context = 65536, output = 8192 }

There is no login then. The address is in the settings, so it is the same on every runner, and each of them has to reach it.
The runner writes it into /cfg of a run, from where the CLI's adapter makes the CLI's own settings.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

FILE = "server.json"  # in /cfg
KEYS = {"url", "context", "output"}
OUTPUT = 8192  # tokens of one answer, if the settings don't say
ANSWERS_S = 3  # it is in the same network: a connection takes no longer, however slow the model is
KNOWN_FOR_S = 30  # the runner asks for every task in the queue
HELP = (
    "Is that computer on, and its model server running? It has to listen on the network and not only for itself (Ollama: "
    "OLLAMA_HOST=0.0.0.0), and the firewalls have to let this runner through. On a Mac, also look at System Settings, "
    "Privacy & Security, Local Network."
)

_known: dict[tuple[str, int], tuple[float, str]] = {}


def address(url: str) -> tuple[str, int]:
    """(host, port). ValueError if it has none."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("no http address")
    return parts.hostname, parts.port or (80 if parts.scheme == "http" else 443)


def problem(url: str, now: bool = False) -> tuple[str, str] | None:
    """Why this machine can't reach the server, and what to look at. `now`: what was found a moment ago doesn't count."""
    try:
        at = address(url)
    except ValueError as e:
        return f"its model server's address {url} can't be used: {e}", "Correct `server` in config.toml."
    until, why = _known.get(at, (0.0, ""))
    if now or time.monotonic() > until:
        try:
            socket.create_connection(at, ANSWERS_S).close()
            why = ""
        except OSError as e:
            why = e.strerror or str(e) or type(e).__name__
        _known[at] = (time.monotonic() + KNOWN_FOR_S, why)
    return (f"its model server at {url} doesn't answer: {why}", HELP) if why else None


def write(cfgdir: Path, server: Mapping[str, Any], model: str, timeout_s: float) -> None:
    """For a run on this model. `timeout_s`: how long the run may take, and so a single answer too. Without a server, only
    what an earlier run of the same task left there goes away: that can have been on another CLI."""
    if not server:
        (cfgdir / FILE).unlink(missing_ok=True)
        return
    found = {"output": OUTPUT, **server, "model": model, "timeout_ms": int(timeout_s * 1000)}
    (cfgdir / FILE).write_text(json.dumps(found, indent=2))


def read(cfgdir: Path) -> dict[str, Any]:
    """What write() wrote, or {}: then the run uses a login."""
    try:
        return json.loads((cfgdir / FILE).read_text())
    except FileNotFoundError:
        return {}


def check(at: str, server: object, models: list[object]) -> list[str]:
    """What is wrong with `server` in config.toml, and with the models that are to run on it."""
    if not isinstance(server, dict):
        return [f'{at} auth = "none" needs server = {{ url = "http://…/v1", context = … }}']
    out = [f"{at} server: unknown key {k}" for k in server if k not in KEYS]
    try:
        url = server.get("url")
        host, _ = address(url if isinstance(url, str) else "")
        parts = urllib.parse.urlsplit(str(url))
        if parts.username or parts.password or parts.query or parts.fragment:
            out.append(f"{at} server: url can't have a login, a ? or a # in it")
        if _own(host):
            out.append(
                f"{at} server: {host} is the agent's container itself: use the computer's address in your network"
            )
    except ValueError:
        out.append(f"{at} server: url must be like http://192.0.2.10:11434/v1")
    context, output = server.get("context"), server.get("output", OUTPUT)
    if not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in (context, output)):
        out.append(f"{at} server: context and output must be numbers of tokens, and context can't be left out")
    elif output >= context:  # type: ignore[operator]
        out.append(f"{at} server: output must be less than context")
    names = [m for m in models if isinstance(m, str)]
    if not all("/" in m.strip("/") for m in names) or len({m.partition("/")[0] for m in names}) > 1:
        out.append(f'{at}: with a server, each model must be like "ollama/<model>", with the same name before the /')
    return out


def _own(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")
    return ip.is_loopback or ip.is_unspecified
