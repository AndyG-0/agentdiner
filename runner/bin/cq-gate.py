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
- **Part of a host** (agent runs only): `--allow github.com/octo-owner/webapp` allows that path and what is under it,
  `--allow read:pypi.org` only reading. For HTTPS that takes a look inside, so the gate decrypts the traffic of a host
  whose rules are all like this, and of no other. It makes a certificate authority when it starts; `--certs DIR` gets the
  public part, for the container that is to trust it. The key stays in this container and ends with it.

For an agent run (egress.py) there is more: `--record FILE` writes down which hosts were asked for, whether the list has
them, and whether they are on a private network. `--log-only` refuses nothing. `--public` connects only to addresses on
the internet, whatever a name on the list points to; `--allow-lan HOST` is for a host that may be at home. `--open-web`
(with `--public`) allows every host on the internet, on the list or not. `--allow-file FILE` has more rules, as a JSON
list, and is read again all the time: what the owner allows while the run goes on.

`--reader-file FILE` (with `--public` and `--certs`) is for a research task: the web pages that the agent's own reader is
about to fetch. The runner takes them from the agent's output, which the programs in the container can't write to. The
gate then looks into every request to a host that isn't on the list as a whole, and lets one through if it asks for such
a page. The request it sends is its own: nothing of the program's goes along, so a script that is quicker than the reader
only gets the same page. What is refused is recorded with its full address, for the owner to judge.

The services get HTTP(S)_PROXY pointing here. One that ignores the proxy has no way out at all: the internal network
has no route. Standard library only; it runs on the stock Python image.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import functools
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

BUF = 64 * 1024
HEAD_MAX = 16 * 1024
IDLE = 120  # seconds without a request
PRIVATE = "{} is on a private network, which this run may not reach"
CERTS_MAX = 1000  # different hosts under a rule such as `read:.example.com`
NAME = re.compile(r"[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})*")
SYSTEM_CERTS = "/etc/ssl/certs/ca-certificates.crt"
TRANSLATED = ipaddress.ip_network("64:ff9b::/96")  # NAT64
RECORD_MAX = 1000  # different addresses in a record; what comes after that is only counted
URLS_MAX, URL_MAX, URLS_SIZE_MAX = 5, 2000, 200_000  # full addresses in a record: per entry, the length of one, of all
PAGE_FOR_S, PAGE_TIMES = 300, 3  # how long and how often the reader may ask for a page
READER = "claude-user"  # how its User-Agent starts. A script can say that too: it only waits longer
READER_WAIT_S, OTHERS_WAIT_S = 10, 2  # for the runner to name the page
READER_HEAD = (
    "Accept: text/markdown, text/html, */*",
    "User-Agent: Claude-User (claude-code; +https://support.anthropic.com/)",
    "Accept-Encoding: gzip, deflate, br",
    "Connection: close",
)


def log(msg: str) -> None:
    print(f"cq-gate: {msg}", flush=True)


class Rule(NamedTuple):
    host: str  # a host, `.domain`, or `re:...`
    port: int | None = None
    path: str = ""  # `/a/b`, or after a `re:` host a regular expression; empty: the whole host
    read: bool = False
    lan: bool = False  # it may be on a private network


def parse_allow(entries: list[str]) -> list[Rule]:
    out = []
    for e in entries:
        e = e.strip()
        read = e.startswith("read:")
        host, slash, path = e.removeprefix("read:").partition("/")
        path = f"/{path}" if slash else ""
        if host.startswith("re:"):  # as it is: `\S` is not `\s`
            out.append(Rule(host, None, path, read))
            continue
        host, port = host.lower(), None
        if not host:
            continue
        if host.count(":") == 1:
            host, _, p = host.partition(":")
            port = int(p)
        out.append(Rule(host, port, path.rstrip("/"), read))
    return out


class MoreRules:
    """The rules in a file that may change while the gate runs. `rules` is the list that every new request is checked
    with: it is changed in place. A connection that is already open keeps what it had."""

    def __init__(self, path: str, rules: list[Rule], inside: bool):
        self.path, self.rules, self.own, self.inside = path, rules, list(rules), inside
        self.last: str | None = None
        self.look()

    def look(self) -> None:
        try:
            text = Path(self.path).read_text(encoding="utf-8")
            if text == self.last:
                return
            self.last = text
            more = parse_allow([rule for rule in json.loads(text) if isinstance(rule, str)])
        except (OSError, ValueError, TypeError) as e:  # the rules stay as they are
            return log(f"can't read {self.path}: {e}")
        # Without certificates in the guarded container, a part of a host can't be told from the rest of it.
        usable = [rule for rule in more if self.inside or not (rule.path or rule.read)]
        self.rules[:] = self.own + usable
        log(f"allowed by the owner: {', '.join(rule.host + rule.path for rule in usable) or '(nothing)'}")

    async def keep_looking(self) -> None:
        while True:
            await asyncio.sleep(1)
            self.look()


class Page(NamedTuple):
    """What the reader may fetch."""

    host: str
    port: int
    target: str  # as the gate asks for it

    @property
    def key(self) -> tuple[str, int, str]:
        """Two ways to write the same address have the same one."""
        return self.host, self.port, urllib.parse.unquote(self.target, errors="replace")


def without_dots(path: str) -> str:
    """`/a/../b` is `/b`: a browser resolves it before it asks."""
    out: list[str] = []
    parts = path.split("/")[1:]
    for n, part in enumerate(parts, 1):
        if part == "..":
            out = out[:-1]
        if part not in (".", ".."):
            out.append(part)
        elif n == len(parts):
            out.append("")
    return "/" + "/".join(out)


def pages(url: str) -> list[Page]:
    """The requests that a program may make for this address. The reader asks for `http://` pages over HTTPS."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        host = (parts.hostname or "").rstrip(".").encode("idna").decode().lower()
        port = parts.port
        if (
            parts.scheme not in ("http", "https")
            or parts.username is not None
            or is_ip(host)
            or not NAME.fullmatch(host[:254])
        ):
            return []
        target = without_dots(parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        target = urllib.parse.quote(target, safe="/?%:@!$&'()*+,;=[]|~-._")
    except ValueError:
        return []
    ports = [port] if port else [443] if parts.scheme == "https" else [443, 80]
    return [Page(host, p, target) for p in ports]


class Reader:
    """The pages that the agent's reader is about to fetch, from a file that the runner writes: a JSON list of
    `{"id": 1, "url": "https://..."}`, with ids that only go up."""

    def __init__(self, path: str):
        self.path, self.last, self.looked = path, 0, 0.0
        self.open: dict[tuple[str, int, str], tuple[Page, float, int]] = {}  # until when, and how often still

    def add(self, url: str) -> None:
        for page in pages(url):
            self.open[page.key] = (page, time.monotonic() + PAGE_FOR_S, PAGE_TIMES)

    def look(self) -> None:
        if time.monotonic() < self.looked + 0.1:  # many requests can wait at the same time
            return
        self.looked = time.monotonic()
        try:
            for new in json.loads(Path(self.path).read_text(encoding="utf-8")):
                if new["id"] > self.last:
                    self.last = new["id"]
                    self.add(new["url"])
        except (OSError, ValueError, TypeError, KeyError) as e:
            log(f"can't read {self.path}: {type(e).__name__}")

    def take(self, asked: Page) -> Page | None:
        page, until, times = self.open.get(asked.key, (asked, 0.0, 0))
        if time.monotonic() > until or not times:
            self.open.pop(asked.key, None)
            return None
        self.open[asked.key] = (page, until, times - 1)
        return page

    async def page(self, host: str, port: int, target: str, wait: float) -> Page | None:
        """The page that this request is for, if the reader may have it. The request can be here before the runner's word
        that it is coming."""
        end = time.monotonic() + wait
        while True:
            self.look()
            if page := self.take(Page(host, port, target)):
                return page
            if time.monotonic() > end:
                return None
            await asyncio.sleep(0.1)

    def sent_on(self, page: Page, answer: Answer) -> None:
        """The reader follows a redirect by itself if it stays on the site. For another site, the agent asks again."""
        if not 300 <= answer.status < 400:
            return
        for line in answer.head.decode("latin-1").split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "location":
                try:
                    url = urllib.parse.urljoin(f"https://{page.host}:{page.port}{page.target}", value.strip())
                    there = (urllib.parse.urlsplit(url).hostname or "").lower()
                except ValueError:
                    return
                if there.removeprefix("www.") == page.host.removeprefix("www."):
                    self.add(url)


def for_host(host: str, port: int, rules: list[Rule]) -> list[Rule]:
    """The rules about a host. `api.example.com` is that host only; `.example.com` is example.com and its subdomains. A
    rule with a port is about that port only. `re:...` has to match the whole host name, on any port. IP literals match
    only a rule naming the same address, never a regular expression."""
    host = host.lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    out = []
    for r in rules:
        if r.port is not None and r.port != port:
            continue
        if r.host.startswith("re:"):
            ok = not is_ip(host) and bool(re.fullmatch(r.host[3:], host))
        elif r.host.startswith("."):
            ok = host == r.host[1:] or host.endswith(r.host)
        else:
            ok = host == r.host
        if ok:
            out.append(r)
    return out


def allowed(host: str, port: int, rules: list[Rule]) -> bool:
    """The whole host, whatever is asked of it."""
    return any(not r.path and not r.read for r in for_host(host, port, rules))


def on_github(host: str) -> bool:
    """Its names of owners and repos have no upper and lower case."""
    return host == "github.com" or host.endswith((".github.com", ".githubusercontent.com"))


def allowed_request(host: str, method: str, target: str, rules: list[Rule]) -> bool:
    """`rules`: those about this host. A path is compared as the server will read it, so one that could mean something
    else there (`..`, an escaped slash inside an escape) is never allowed."""
    path = clean_path(target)
    if path is None:
        return False
    same = str.lower if on_github(host) else str
    path = same(path)
    reads = method in ("GET", "HEAD", "OPTIONS") or (
        method == "POST" and path.endswith("/git-upload-pack")
    )  # git fetch
    for r in rules:
        if r.read and not reads:
            continue
        if r.host.startswith("re:"):
            ok = not r.path or bool(re.fullmatch(r.path, path, re.I if same is str.lower else 0))
        else:
            ok = path == same(r.path) or path.startswith(f"{same(r.path)}/")
        if ok:
            return True
    return False


def clean_path(target: str) -> str | None:
    """The path of a request, decoded. None if servers could disagree about what it means."""
    path = urllib.parse.unquote(target.partition("?")[0], errors="replace")
    odd = "\\" in path or re.search(r"[\x00-\x1f\x7f]|%(2e|2f|5c)", path, re.I)
    dots = any(part.partition(";")[0] in (".", "..") for part in path.split("/"))
    return None if odd or dots or not path.startswith("/") else path


def place(host: str, target: str) -> str:
    """The start of a path, for the record: enough to say whose it is, without what a request may have after that."""
    path = clean_path(target) or "/"
    parts = (path.lower() if on_github(host) else path).split("/")[1:]
    keep = []
    for part in parts[: 3 if host == "api.github.com" and parts[0] == "repos" else 2]:
        if not re.fullmatch(r"[A-Za-z0-9._@~+-]{1,100}", part):
            break
        keep.append(part)
    return "".join(f"/{part}" for part in keep)


def on_internet(address: str) -> bool:
    """Not for an IPv6 address that stands for an IPv4 one: a router could turn it into one at home."""
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in TRANSLATED):
        return False
    return ip.is_global and not ip.is_multicast


class NotPublic(Exception):
    """The name points to a private network only."""


async def connect(host: str, port: int, public: bool, **more) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """`public`: only to an address on the internet. It is looked up once and then used, so that the name can't point
    somewhere else in between."""
    if not public:
        return await asyncio.open_connection(host, port, **more)
    name = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    found = await asyncio.get_running_loop().getaddrinfo(name, port, type=socket.SOCK_STREAM)
    places = list(dict.fromkeys(str(at[4][0]) for at in found))
    good = [place for place in places if on_internet(place)]
    if not good:
        raise NotPublic(places[0] if places else "")
    for n, place in enumerate(good):
        try:
            return await asyncio.open_connection(place, port, **more)
        except OSError:
            if n == len(good) - 1:
                raise
    raise AssertionError


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class Record:
    """Which addresses were asked for, as JSON in a file that the runner reads. What is guarded chooses the names, so
    their form and number are limited. `lan`: it has an address that isn't on the internet."""

    def __init__(self, path: str):
        self.path, self.more, self.changed, self.room = path, 0, True, URLS_SIZE_MAX
        self.seen: dict[tuple[str, int], dict] = {}

    def add(
        self,
        host: str,
        port: int,
        listed: bool,
        peer: str = "",
        failed: bool = False,
        path: str = "",
        refused: bool = False,
        url: tuple[str, str] | None = None,
    ) -> None:
        """`url`: the method and the full address, if the owner should see them."""
        self.changed = True
        host = host.lower().rstrip(".")
        if not is_ip(host) and not NAME.fullmatch(host[:254]):
            host = "(not a host name)"
        host += path
        entry = self.seen.get((host, port))
        if entry is None:
            if len(self.seen) >= RECORD_MAX:
                self.more += 1
                return
            entry = self.seen[host, port] = {
                "host": host,
                "port": port,
                "listed": listed,
                "lan": False,
                "times": 0,
                "failed": 0,
                "refused": 0,
                "first": now(),
            }
        entry["times"] += 1
        entry["failed"] += failed
        entry["refused"] += refused
        entry["last"] = now()
        if url:
            self.keep_url(entry.setdefault("urls", []), *url)
        try:
            entry["lan"] |= bool(peer) and not ipaddress.ip_address(peer.partition("%")[0]).is_global
        except ValueError:
            pass

    def keep_url(self, urls: list[dict], method: str, url: str) -> None:
        """The newest ones, each once. The runner doesn't read a record that is too large, so there is a limit for all."""
        method, short = method[:10], url[:URL_MAX]
        for old in [u for u in urls if (u["method"], u["url"]) == (method, short)]:
            urls.remove(old)
            self.room += len(old["url"])
        if len(short) > self.room:
            return
        urls.append({"method": method, "url": short, "cut": len(url) > URL_MAX, "at": now()})
        self.room -= len(short)
        while len(urls) > URLS_MAX:
            self.room += len(urls.pop(0)["url"])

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


class Certificates:
    """A certificate authority for one run, and a certificate for each host that the gate looks into."""

    def __init__(self, public: str):
        self.keys, self.made = Path(tempfile.mkdtemp()), {}  # type: ignore[var-annotated]
        (self.keys / "ca.cnf").write_text(
            "[req]\nprompt = no\ndistinguished_name = dn\nx509_extensions = ext\n[dn]\nCN = agentdiner run\n[ext]\n"
            "basicConstraints = critical,CA:TRUE\nkeyUsage = critical,keyCertSign,cRLSign\nsubjectKeyIdentifier = hash\n"
        )
        (self.keys / "host.cnf").write_text("[req]\nprompt = no\ndistinguished_name = dn\n[dn]\nCN = cq-gate\n")
        self.openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "ca.key")
        self.openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "host.key")
        self.openssl(
            "req", "-new", "-x509", "-sha256", "-key", "ca.key", "-config", "ca.cnf", "-days", "3", "-out", "ca.crt"
        )
        self.openssl("req", "-new", "-sha256", "-key", "host.key", "-config", "host.cnf", "-out", "host.csr")
        ca = (self.keys / "ca.crt").read_text()
        usual = Path(SYSTEM_CERTS).read_text() if Path(SYSTEM_CERTS).exists() else ""
        (Path(public) / "bundle.crt").write_text(f"{usual}\n{ca}")
        (Path(public) / "ca.crt").write_text(ca)
        self.upstream = ssl.create_default_context()
        self.upstream.set_alpn_protocols(["http/1.1"])

    def openssl(self, *args: str) -> None:
        p = subprocess.run(["openssl", *args], cwd=self.keys, capture_output=True, text=True, timeout=30)
        if p.returncode:
            raise OSError(f"openssl {args[0]}: {p.stderr.strip()[-300:]}")

    def make(self, host: str, n: int) -> ssl.SSLContext:
        (self.keys / f"{n}.ext").write_text(
            f"subjectAltName = DNS:{host}\nextendedKeyUsage = serverAuth\nbasicConstraints = critical,CA:FALSE\n"
            "keyUsage = critical,digitalSignature\nsubjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid\n"
        )
        self.openssl(
            "x509",
            "-req",
            "-sha256",
            "-in",
            "host.csr",
            "-CA",
            "ca.crt",
            "-CAkey",
            "ca.key",
            "-set_serial",
            str(n + 2),
            "-days",
            "3",
            "-extfile",
            f"{n}.ext",
            "-out",
            f"{n}.crt",
        )
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.keys / f"{n}.crt", self.keys / "host.key")
        ctx.set_alpn_protocols(["http/1.1"])
        return ctx

    async def context(self, host: str) -> ssl.SSLContext:
        host = host.lower().rstrip(".")
        if host not in self.made:
            if len(self.made) >= CERTS_MAX or not NAME.fullmatch(host[:254]):
                raise OSError("no certificate for this name")
            self.made[host] = asyncio.ensure_future(asyncio.to_thread(self.make, host, len(self.made)))
        return await asyncio.shield(self.made[host])


class Request(NamedTuple):
    method: str
    target: str
    head: bytes  # for the server
    length: int  # of the body; -1: in chunks
    more: bool  # the program may ask something else on the same connection
    agent: str = ""  # the start of its User-Agent, in lower case


def one_guarded_request(head: bytes, host: str) -> Request | None:
    """A request to a host of which only a part is allowed. Whatever two programs could read in two ways is None: a
    second request could hide in it."""
    first, *lines = head.decode("latin-1").removesuffix("\r\n\r\n").split("\r\n")
    found = re.fullmatch(r"([A-Z]+) (/[!-~]*) (HTTP/1\.[01])", first)
    if not found:
        return None
    method, target, version = found.groups()
    kept, sizes, chunked = [f"{method} {target} HTTP/1.1", f"Host: {host}"], set(), False
    more, agent = version == "HTTP/1.1", ""
    for line in lines:
        name, colon, value = line.partition(":")
        if not colon or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name) or re.search(r"[\r\n\0]", value):
            return None
        name, value = name.lower(), value.strip(" \t")
        if name == "content-length":
            if not re.fullmatch(r"[0-9]{1,18}", value):
                return None
            sizes.add(int(value))
        elif name == "transfer-encoding":
            if chunked or value.lower() != "chunked":
                return None
            chunked = True
        elif name == "connection" and "close" in value.lower():
            more = False
        elif name == "user-agent":
            agent = value.lower()[:50]
        if name not in ("host", "connection", "proxy-connection", "keep-alive", "upgrade", "content-length"):
            kept.append(line)
    if len(sizes) > 1 or (sizes and chunked):
        return None
    kept += [f"Content-Length: {n}" for n in sizes]
    return Request(
        method,
        target,
        "\r\n".join([*kept, "", ""]).encode("latin-1"),
        -1 if chunked else max(sizes, default=0),
        more,
        agent,
    )


class Answer(NamedTuple):
    status: int
    head: bytes  # for the program
    length: int | None  # of the body; -1: in chunks; None: until the server closes the connection


def one_answer(head: bytes, method: str, more: bool) -> Answer:
    """`more`: whether the connection stays open after it, if the server keeps it open too."""
    first, *lines = head.decode("latin-1").removesuffix("\r\n\r\n").split("\r\n")
    found = re.match(r"HTTP/1\.([01]) ([1-5][0-9][0-9])\b", first)
    if not found:
        raise ConnectionError("not an HTTP answer")
    status, kept, length, more = int(found[2]), [first], None, more and found[1] == "1"
    if 100 <= status < 200:
        return Answer(status, head, 0)
    sizes, chunked = set(), False
    for line in lines:
        name, _, value = line.partition(":")
        name, value = name.strip().lower(), value.strip().lower()
        if name == "content-length":
            sizes.add(value)
        elif name == "transfer-encoding":
            chunked = value.endswith("chunked")
        elif name == "connection":
            more = more and "close" not in value
        if name not in ("connection", "keep-alive"):
            kept.append(line)
    if method == "HEAD" or status in (204, 304):
        length = 0
    elif chunked:
        length = -1
    elif len(sizes) == 1 and re.fullmatch(r"[0-9]{1,18}", size := sizes.pop()):
        length = int(size)
    more = more and length is not None
    kept.append(f"Connection: {'keep-alive' if more else 'close'}")
    return Answer(status, "\r\n".join([*kept, "", ""]).encode("latin-1"), length if more or length == 0 else None)


async def send_body(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, length: int) -> None:
    """Exactly the body, so that nothing that follows it goes along."""

    async def copy(n: int) -> None:
        while n:
            data = await reader.read(min(n, BUF))
            if not data:
                raise ConnectionError("the body ended early")
            n -= len(data)
            writer.write(data)
            await writer.drain()

    if length >= 0:
        return await copy(length)
    while True:
        size = (await reader.readuntil(b"\r\n"))[:-2].partition(b";")[0].strip()
        if not re.fullmatch(rb"[0-9A-Fa-f]{1,15}", size):
            raise ConnectionError("bad chunk")
        n = int(size, 16)
        if not n:
            break
        writer.write(b"%x\r\n" % n)
        await copy(n)
        if await reader.readexactly(2) != b"\r\n":
            raise ConnectionError("bad chunk")
        writer.write(b"\r\n")
    while await reader.readuntil(b"\r\n") != b"\r\n":
        pass  # what may follow the last chunk isn't passed on
    writer.write(b"0\r\n\r\n")
    await writer.drain()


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
    writer.write(
        f"HTTP/1.1 {code} {'Forbidden' if code == 403 else 'Bad Gateway'}\r\nContent-Type: text/plain\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )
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


async def handle_guarded(
    reader,
    writer,
    host: str,
    port: int,
    head: bytes,
    rules: list[Rule],
    log_only: bool,
    record: Record | None,
    certs: Certificates | None,
    public: bool = False,
    reader_pages: Reader | None = None,
) -> None:
    """The requests to a host of which only a part is allowed, one after the other. `head`: of a plain HTTP request, the
    only one on its connection; empty after a CONNECT. `rules`: those about this host; there may be none if there are
    `reader_pages`."""
    tls = not head
    name = host.lower().rstrip(".")

    def note(listed: bool, target: str = "", **more) -> None:
        if record:
            record.add(host, port, listed, path="" if listed or not rules else place(name, target), **more)

    if tls:
        try:
            assert certs
            context = await certs.context(host)
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await writer.start_tls(context, ssl_handshake_timeout=30)
        except (OSError, subprocess.SubprocessError) as e:
            if not rules or not isinstance(e, ConnectionResetError):  # a program that ended, or opened one too many
                note(bool(rules), failed=True, refused=not rules)
            log(
                f"{host}:{port} can't be looked into, so nothing was sent. The program may not use the run's "
                f"certificates (SSL_CERT_FILE), or not speak HTTPS: {type(e).__name__} {e}"
            )
            return writer.close()
    ur: asyncio.StreamReader | None = None
    uw: asyncio.StreamWriter | None = None
    try:
        while head := head or await next_head(reader, ur):
            ask = one_guarded_request(head, host if port == (443 if tls else 80) else f"{host}:{port}")
            head = b""
            if ask is None:
                note(bool(rules), failed=True, refused=True)
                return await refuse(writer, 403, f"this request to {host} can't be checked")
            listed = allowed_request(name, ask.method, ask.target, rules)
            what = f"{ask.method} {name}{place(name, ask.target)}"
            page = None
            if not listed and reader_pages and ask.method in ("GET", "HEAD") and not ask.length:
                wait = READER_WAIT_S if ask.agent.startswith(READER) else OTHERS_WAIT_S
                if page := await reader_pages.page(name, port, ask.target, wait):
                    at = name if port == (443 if tls else 80) else f"{name}:{port}"
                    ask = ask._replace(
                        more=False,
                        head="\r\n".join(
                            [f"{ask.method} {page.target} HTTP/1.1", f"Host: {at}", *READER_HEAD, "", ""]
                        ).encode("latin-1"),
                    )
            if not listed and not page and not log_only:
                note(
                    listed,
                    ask.target,
                    refused=True,
                    url=(ask.method, address(tls, name, port, ask.target)) if reader_pages else None,
                )
                log(f"BLOCKED {what}")
                return await refuse(writer, 403, f"{what} is not on the list of what this run may reach")
            if ur is None or uw is None:
                try:
                    ur, uw = await asyncio.wait_for(
                        connect(
                            host,
                            port,
                            public and not any(r.lan for r in rules),
                            ssl=certs.upstream if tls and certs else None,
                            server_hostname=host if tls else None,
                            limit=4 * BUF,
                        ),
                        20,
                    )
                except NotPublic as e:
                    note(listed, ask.target, peer=str(e), refused=True)
                    log(f"BLOCKED {what} (on a private network)")
                    return await refuse(writer, 403, PRIVATE.format(host))
                except (OSError, asyncio.TimeoutError, ValueError) as e:
                    note(listed, ask.target, failed=True)
                    log(f"{what}: the connection failed: {type(e).__name__} {e}")
                    return await refuse(writer, 502, f"could not reach {host}:{port}: {type(e).__name__}")
            assert ur and uw
            note(listed, ask.target, peer=(uw.get_extra_info("peername") or ("",))[0])
            sent_on = functools.partial(reader_pages.sent_on, page) if reader_pages and page else None
            if not await exchange(reader, writer, ur, uw, ask, ask.more and tls, sent_on):
                return
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
        log(f"{host}:{port}: the connection broke: {type(e).__name__} {e}")
    finally:
        for w in (uw, writer):
            if w:
                w.close()


def address(tls: bool, host: str, port: int, target: str) -> str:
    return f"http{'s' if tls else ''}://{host}{'' if port == (443 if tls else 80) else f':{port}'}{target}"


async def next_head(reader: asyncio.StreamReader, upstream: asyncio.StreamReader | None) -> bytes:
    """The next request. Empty if the program or the server is done with the connection."""
    asked = asyncio.ensure_future(reader.readuntil(b"\r\n\r\n"))
    waiting = {asked} | ({asyncio.ensure_future(upstream.read(1))} if upstream else set())
    try:
        done, _ = await asyncio.wait(waiting, timeout=IDLE, return_when=asyncio.FIRST_COMPLETED)
        return asked.result() if done == {asked} else b""
    except asyncio.IncompleteReadError:
        return b""
    finally:
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)


async def exchange(
    reader, writer, ur, uw, ask: Request, more: bool, seen: Callable[[Answer], None] | None = None
) -> bool:
    """One request and its answer. Whether the connection can be used again. `seen` gets the answer before the program."""

    async def up() -> None:
        try:
            uw.write(ask.head)
            await send_body(reader, uw, ask.length)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            uw.close()  # half a request: the server would wait for the rest

    sending = asyncio.ensure_future(up())
    try:
        while True:
            answer = one_answer(await ur.readuntil(b"\r\n\r\n"), ask.method, more)
            if seen:
                seen(answer)
            writer.write(answer.head)
            if answer.status >= 200:
                break
            await writer.drain()
        if answer.length is None:
            while data := await ur.read(BUF):
                writer.write(data)
                await writer.drain()
        else:
            await send_body(ur, writer, answer.length)
            await writer.drain()
        return more and answer.head.endswith(b"Connection: keep-alive\r\n\r\n") and sending.done()
    finally:
        sending.cancel()
        await asyncio.gather(sending, return_exceptions=True)


async def handle_proxy(
    reader,
    writer,
    rules,
    log_only: bool = False,
    record: Record | None = None,
    certs: Certificates | None = None,
    public: bool = False,
    open_web: bool = False,
    reader_pages: Reader | None = None,
) -> None:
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
    listed, some = allowed(host, port, rules), for_host(host, port, rules)
    if (
        not listed
        and not open_web
        and (some or reader_pages and NAME.fullmatch(host.lower()[:254]) and not is_ip(host))
    ):
        return await handle_guarded(
            reader, writer, host, port, rewritten, some, log_only, record, certs, public, reader_pages
        )
    if not listed and not log_only and not open_web:
        if record:
            record.add(host, port, listed, refused=True)
        what = "the list of what this run may reach" if record else "this preview's egress allowlist"
        log(f"BLOCKED {method} {host}:{port} (not on {what})")
        return await refuse(writer, 403, f"{host}:{port} is not on {what}")
    listed = listed or bool(some)  # with open_web, a part of it is on the list
    try:
        ur, uw = await asyncio.wait_for(connect(host, port, public and not any(r.lan for r in some)), 20)
    except NotPublic as e:
        if record:
            record.add(host, port, listed, str(e), refused=True)
        log(f"BLOCKED {method} {host}:{port} (on a private network)")
        return await refuse(writer, 403, PRIVATE.format(host))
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
    ap.add_argument("--allow-lan", action="append", default=[], help="as --allow, and it may be on a private network")
    ap.add_argument("--public", action="store_true", help="connect only to addresses on the internet")
    ap.add_argument("--open-web", action="store_true", help="allow every host on the internet; needs --public")
    ap.add_argument("--allow-file", default="", help="a JSON list of more rules, read again when it changes")
    ap.add_argument(
        "--reader-file",
        default="",
        help="a JSON list of the pages that the agent's reader is about to fetch; needs --public and --certs",
    )
    ap.add_argument("--record", default="", help="a file for the addresses that were asked for")
    ap.add_argument("--certs", default="", help="a folder for the certificates that the guarded container is to trust")
    args = ap.parse_args(argv)
    rules = parse_allow(args.allow) + [r._replace(lan=True) for r in parse_allow(args.allow_lan)]
    if args.open_web and not args.public:
        ap.error("--open-web needs --public")
    if args.reader_file and not (args.public and args.certs):
        ap.error("--reader-file needs --public and --certs")
    if not args.certs and not args.open_web and any(r.path or r.read for r in rules):
        ap.error("a rule with a path or read: needs --certs")
    certs = Certificates(args.certs) if args.certs else None
    record = Record(args.record) if args.record else None
    more = MoreRules(args.allow_file, rules, bool(certs)) if args.allow_file else None
    reader_pages = Reader(args.reader_file) if args.reader_file else None
    servers = [
        await asyncio.start_server(
            lambda r, w: handle_proxy(
                r, w, rules, args.log_only, record, certs, args.public, args.open_web, reader_pages
            ),
            "0.0.0.0",
            args.proxy_port,
            limit=HEAD_MAX,
        )
    ]
    for f in args.forward:
        listen, host, port = f.split(":")
        servers.append(
            await asyncio.start_server(
                lambda r, w, h=host, p=int(port): handle_forward(r, w, h, p),  # type: ignore[misc]
                "0.0.0.0",
                int(listen),
            )
        )
        log(f"forwarding :{listen} -> {host}:{port}")
    names = "every host on the internet" if args.open_web else ", ".join(args.allow + args.allow_lan) or "(nothing)"
    log(f"proxy on :{args.proxy_port}; allowed: {names}")
    work = asyncio.gather(
        *(s.serve_forever() for s in servers),
        *([record.keep_saving()] if record else []),
        *([more.keep_looking()] if more else []),
    )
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
