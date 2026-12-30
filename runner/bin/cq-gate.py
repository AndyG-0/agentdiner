#!/usr/bin/env python3
"""The egress gate of a preview. One sidecar container on two networks: the preview's internal one
(no route out) and an ordinary one. It does two things:

- **In:** forwards each published port to its service on the internal network (`--forward 20001:web:3000`), because
  ports published from an internal network don't reach the host.
- **Out:** an HTTP proxy (`--proxy-port 3128`) that opens connections only to the hosts on the allowlist
  (`--allow api.example.com`, `--allow .example.com` for a domain and its subdomains, `--allow host:port`).
  HTTPS goes through CONNECT, so the gate sees the host name but never the traffic. Plain HTTP requests with an
  absolute URL are forwarded too. Anything else gets a 403, logged with the host, so a blocked call is easy to spot in
  the preview log.

The services get HTTP(S)_PROXY pointing here. One that ignores the proxy has no way out at all: the internal network
has no route. Standard library only; it runs on the stock Python image.
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import sys

BUF = 64 * 1024
HEAD_MAX = 16 * 1024


def log(msg: str) -> None:
    print(f"cq-gate: {msg}", flush=True)


def parse_allow(entries: list[str]) -> list[tuple[str, int | None]]:
    out = []
    for e in entries:
        e = e.strip().lower()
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
    a port matches only that port. IP literals match only a rule naming the same address."""
    host = host.lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    for rule, rport in rules:
        if rport is not None and rport != port:
            continue
        if rule.startswith("."):
            if host == rule[1:] or host.endswith(rule):
                return True
        elif host == rule:
            return True
    return False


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
    return method, host, port, f"{method} /{path if slash else ''} {version}\r\n".encode("latin-1") + rest


async def handle_proxy(reader, writer, rules) -> None:
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        writer.close()
        return
    req = parse_request(head)
    if req is None:
        return await refuse(writer, 403, "only proxy requests (CONNECT, or an absolute http:// URL) are served")
    method, host, port, rewritten = req
    if not allowed(host, port, rules):
        log(f"BLOCKED {method} {host}:{port} (not on this preview's egress allowlist)")
        return await refuse(writer, 403, f"{host}:{port} is not on this preview's egress allowlist")
    try:
        ur, uw = await asyncio.wait_for(asyncio.open_connection(host, port), 20)
    except (OSError, asyncio.TimeoutError) as e:
        log(f"allowed {method} {host}:{port}, but the connection failed: {e}")
        return await refuse(writer, 502, f"could not reach {host}:{port}")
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
    args = ap.parse_args(argv)
    rules = parse_allow(args.allow)
    servers = [await asyncio.start_server(lambda r, w: handle_proxy(r, w, rules), "0.0.0.0", args.proxy_port,
                                          limit=HEAD_MAX)]
    for f in args.forward:
        listen, host, port = f.split(":")
        servers.append(await asyncio.start_server(
            lambda r, w, h=host, p=int(port): handle_forward(r, w, h, p),  # type: ignore[misc]
            "0.0.0.0", int(listen)))
        log(f"forwarding :{listen} -> {host}:{port}")
    log(f"proxy on :{args.proxy_port}; allowed: {', '.join(args.allow) or '(nothing)'}")
    await asyncio.gather(*(s.serve_forever() for s in servers))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
