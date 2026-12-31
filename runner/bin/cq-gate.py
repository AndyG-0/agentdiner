#!/usr/bin/env python3
"""The egress gate of a preview or an agent run. One sidecar container on two networks: an internal one
(no route out), which it shares with what it guards, and an ordinary one. It does two things:

- **In:** forwards each published port to its service on the internal network (`--forward 20001:web:3000`), because
  ports published from an internal network don't reach the host.
- **Out:** an HTTP proxy (`--proxy-port 3128`) that opens connections only to the hosts on the allowlist
  (`--allow api.example.com`, `--allow .example.com` for a domain and its subdomains, `--allow host:port`,
  `--allow 're:cdn[0-9]+\\.example\\.com'` for a regular expression that the whole host name has to match).
  HTTPS goes through CONNECT, so the gate sees the host name but never the traffic. Plain HTTP requests with an
  absolute URL are forwarded too. Anything else gets a 403, logged with the host, so a blocked call is easy to spot in
  the preview log.

For an agent run (egress.py) it doesn't refuse anything yet: with `--log-only` it connects to every host, and with
`--record FILE` it writes down which ones, whether the list has them, and whether they are on a private network.

The services get HTTP(S)_PROXY pointing here. One that ignores the proxy has no way out at all: the internal network
has no route. Standard library only; it runs on the stock Python image.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import ipaddress
import json
import os
import re
import signal
import sys

BUF = 64 * 1024
HEAD_MAX = 16 * 1024
RECORD_MAX = 1000  # different addresses in a record; what comes after that is only counted


def log(msg: str) -> None:
    print(f"cq-gate: {msg}", flush=True)


def parse_allow(entries: list[str]) -> list[tuple[str, int | None]]:
    out: list[tuple[str, int | None]] = []
    for e in entries:
        e = e.strip()
        if e.startswith("re:"):  # as it is: `\S` is not `\s`
            out.append((e, None))
            continue
        e = e.lower()
        if not e:
            continue
        host, port = e, None
        if e.count(":") == 1:
            host, _, p = e.partition(":")
            port = int(p)
        out.append((host, port))
    return out


def allowed(host: str, port: int, rules: list[tuple[str, int | None]]) -> bool:
    """`api.example.com` matches that host only; `.example.com` matches example.com and its subdomains. A rule with
    a port matches only that port. `re:...` has to match the whole host name, on any port. IP literals match only a
    rule naming the same address, never a regular expression."""
    host = host.lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    for rule, rport in rules:
        if rport is not None and rport != port:
            continue
        if rule.startswith("re:"):
            if not is_ip(host) and re.fullmatch(rule[3:], host):
                return True
        elif rule.startswith("."):
            if host == rule[1:] or host.endswith(rule):
                return True
        elif host == rule:
            return True
    return False


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class Record:
    """Which addresses were asked for, as JSON in a file that the runner reads. What is guarded chooses the names, so
    their form and number are limited. `lan`: the connection went to an address that isn't on the internet."""

    def __init__(self, path: str):
        self.path, self.more, self.changed = path, 0, True
        self.seen: dict[tuple[str, int], dict] = {}

    def add(self, host: str, port: int, listed: bool, peer: str = "", failed: bool = False) -> None:
        self.changed = True
        host = host.lower().rstrip(".")
        if not is_ip(host) and not re.fullmatch(r"[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})*", host[:254]):
            host = "(not a host name)"
        entry = self.seen.get((host, port))
        if entry is None:
            if len(self.seen) >= RECORD_MAX:
                self.more += 1
                return
            entry = self.seen[host, port] = {"host": host, "port": port, "listed": listed, "lan": False, "times": 0,
                                             "failed": 0, "first": now()}
        entry["times"] += 1
        entry["failed"] += failed
        entry["last"] = now()
        try:
            entry["lan"] |= bool(peer) and not ipaddress.ip_address(peer.partition("%")[0]).is_global
        except ValueError:
            pass

    def save(self) -> None:
        if not self.changed:
            return
        self.changed = False
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"hosts": list(self.seen.values()), "more": self.more}, f)
        os.replace(tmp, self.path)

    async def keep_saving(self) -> None:
        while True:
            try:
                self.save()
            except OSError as e:
                log(f"can't write the record: {e}")
            await asyncio.sleep(1)


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def split_host_port(hostport: str, default: int) -> tuple[str, int]:
    if hostport.startswith("["):  # [v6]:port
        h, _, rest = hostport[1:].partition("]")
        return h, int(rest[1:]) if rest.startswith(":") else default
    if hostport.count(":") == 1:
        h, _, p = hostport.partition(":")
        return h, int(p)
    try:
        ipaddress.IPv6Address(hostport)
        return hostport, default
    except ValueError:
        return hostport, default


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(BUF):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001
            pass


async def splice(r1, w1, r2, w2) -> None:
    await asyncio.gather(pipe(r1, w2), pipe(r2, w1))


async def refuse(writer: asyncio.StreamWriter, code: int, why: str) -> None:
    body = f"cq-gate: {why}\n".encode()
    writer.write(f"HTTP/1.1 {code} {'Forbidden' if code == 403 else 'Bad Gateway'}\r\nContent-Type: text/plain\r\n"
                 f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
    try:
        await writer.drain()
    finally:
        writer.close()


def parse_request(head: bytes) -> tuple[str, str, int, bytes] | None:
    """(method, host, port, the request head rewritten for the origin server) or None if it is not a proxy request."""
    try:
        first, _, rest = head.partition(b"\r\n")
        method, target, version = first.decode("latin-1").split(" ")
    except ValueError:
        return None
    if method == "CONNECT":
        host, port = split_host_port(target, 443)
        return method, host, port, b""
    if not target.lower().startswith("http://"):
        return None
    hostport, slash, path = target[7:].partition("/")
    host, port = split_host_port(hostport, 80)
    return method, host, port, f"{method} /{path if slash else ''} {version}\r\n".encode("latin-1") + one_request(rest)


def one_request(headers: bytes) -> bytes:
    """The headers, asking the server to close the connection after its answer. A client may send its next request, to
    another host, over the same connection to a proxy; that one would go unchecked to this host. An upgrade
    (a WebSocket) stays as it is: no other request follows it."""
    lines = headers.split(b"\r\n")
    names = [line.partition(b":")[0].strip().lower() for line in lines]
    if b"upgrade" in names:
        return headers
    kept = [line for line, name in zip(lines, names) if name not in (b"connection", b"proxy-connection", b"keep-alive")]
    return b"\r\n".join([*kept[:-2], b"Connection: close", *kept[-2:]])  # the last two are the empty line at the end


async def handle_proxy(reader, writer, rules, log_only: bool = False, record: Record | None = None) -> None:
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        writer.close()
        return
    try:
        req = parse_request(head)
    except ValueError:  # a port that isn't a number
        req = None
    if req is None:
        return await refuse(writer, 403, "only proxy requests (CONNECT, or an absolute http:// URL) are served")
    method, host, port, rewritten = req
    listed = allowed(host, port, rules)
    if not listed and not log_only:
        if record:
            record.add(host, port, listed)
        log(f"BLOCKED {method} {host}:{port} (not on this preview's egress allowlist)")
        return await refuse(writer, 403, f"{host}:{port} is not on this preview's egress allowlist")
    try:
        ur, uw = await asyncio.wait_for(asyncio.open_connection(host, port), 20)
    except (OSError, asyncio.TimeoutError, ValueError, OverflowError) as e:
        if record:
            record.add(host, port, listed, failed=True)
        log(f"allowed {method} {host}:{port}, but the connection failed: {e}")
        return await refuse(writer, 502, f"could not reach {host}:{port}")
    if record:
        record.add(host, port, listed, (uw.get_extra_info("peername") or ("",))[0])
    else:
        log(f"allowed {method} {host}:{port}")
    if method == "CONNECT":
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
    else:
        uw.write(rewritten)
        await uw.drain()
    await splice(reader, writer, ur, uw)


async def handle_forward(reader, writer, host: str, port: int) -> None:
    try:
        ur, uw = await asyncio.wait_for(asyncio.open_connection(host, port), 10)
    except (OSError, asyncio.TimeoutError):
        writer.close()
        return
    await splice(reader, writer, ur, uw)


async def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy-port", type=int, default=3128)
    ap.add_argument("--allow", action="append", default=[])
    ap.add_argument("--forward", action="append", default=[], help="listen_port:service:port")
    ap.add_argument("--log-only", action="store_true", help="refuse nothing")
    ap.add_argument("--record", default="", help="a file for the addresses that were asked for")
    args = ap.parse_args(argv)
    rules = parse_allow(args.allow)
    record = Record(args.record) if args.record else None
    servers = [await asyncio.start_server(lambda r, w: handle_proxy(r, w, rules, args.log_only, record), "0.0.0.0",
                                          args.proxy_port, limit=HEAD_MAX)]
    for f in args.forward:
        listen, host, port = f.split(":")
        servers.append(await asyncio.start_server(
            lambda r, w, h=host, p=int(port): handle_forward(r, w, h, p),  # type: ignore[misc]
            "0.0.0.0", int(listen)))
        log(f"forwarding :{listen} -> {host}:{port}")
    log(f"proxy on :{args.proxy_port}; allowed: {', '.join(args.allow) or '(nothing)'}")
    work = asyncio.gather(*(s.serve_forever() for s in servers), *([record.keep_saving()] if record else []))
    if record:  # podman stop: write down the last second too
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, work.cancel)
    try:
        await work
    except asyncio.CancelledError:
        if not record:
            raise
        record.save()
        os._exit(0)  # without waiting for the connections that are still open
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
