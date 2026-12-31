"""Tests for runner/bin/cq-gate.py: the rules for a part of a host, and looking into the traffic for them."""

import asyncio
import importlib.util
import json
import shutil
import ssl
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

SPEC = importlib.util.spec_from_file_location("cq_gate_paths", Path(__file__).parents[1] / "bin" / "cq-gate.py")
assert SPEC and SPEC.loader
G: Any = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(G)


class PathRules(unittest.TestCase):
    def ok(self, host: str, method: str, target: str, *allow: str) -> bool:
        rules = G.parse_allow(list(allow))
        return G.allowed(host, 443, rules) or G.allowed_request(host, method, target, G.for_host(host, 443, rules))

    def test_a_path_and_what_is_under_it(self):
        rule = "example.com/docs/api"
        for target in ("/docs/api", "/docs/api/", "/docs/api/x?y=/../z", "/docs%2Fapi", "/docs/%61pi/x"):
            self.assertTrue(self.ok("example.com", "GET", target, rule), target)
        for target in (
            "/",
            "/docs",
            "/docs/apis",
            "/Docs/api",
            "//docs/api",
            "/docs/api/../secret",
            "/docs/api/%2e%2e/secret",
            "/docs/api/%252e%252e/secret",
            "/docs/api/..;x/secret",
            "/docs/api/..\\secret",
            "/docs/api/..%5csecret",
            "/docs/api/%00",
            "*",
        ):
            self.assertFalse(self.ok("example.com", "GET", target, rule), target)
        self.assertFalse(self.ok("a.example.com", "GET", "/docs/api", rule))
        self.assertTrue(self.ok("a.example.com", "GET", "/x", ".example.com/x"))

    def test_github_has_no_upper_and_lower_case(self):
        self.assertTrue(self.ok("github.com", "GET", "/Octo-Owner/WebApp", "github.com/octo-owner/webapp"))
        self.assertFalse(self.ok("github.com", "GET", "/octo-owner/webapp2", "github.com/octo-owner/webapp"))

    def test_only_reading(self):
        rule = "read:github.com/octo-owner"
        self.assertTrue(self.ok("github.com", "GET", "/octo-owner/webapp/info/refs?service=x", rule))
        self.assertTrue(self.ok("github.com", "POST", "/octo-owner/webapp/git-upload-pack", rule))
        self.assertFalse(self.ok("github.com", "POST", "/octo-owner/webapp/git-receive-pack", rule))
        self.assertFalse(self.ok("github.com", "DELETE", "/octo-owner/webapp", rule))
        self.assertTrue(self.ok("a.example.com", "HEAD", "/", "read:.example.com"))

    def test_regular_expressions(self):
        rule = r"re:cdn\d\.example\.com/v\d+/.*"
        self.assertTrue(self.ok("cdn1.example.com", "GET", "/v2/a", rule))
        self.assertFalse(self.ok("cdn1.example.com", "GET", "/x/v2/a", rule))
        self.assertFalse(self.ok("cdn.example.com", "GET", "/v2/a", rule))

    def test_a_rule_for_the_whole_host_wins(self):
        """Then nothing is decrypted."""
        rules = G.parse_allow(["api.example.com/a", "read:api.example.com", "api.example.com"])
        self.assertTrue(G.allowed("api.example.com", 443, rules))
        self.assertFalse(G.allowed("api.example.com", 443, rules[:2]))

    def test_place(self):
        for host, target, want in (
            ("example.com", "/a/b/c?token=x", "/a/b"),
            ("example.com", "/", ""),
            ("example.com", "/a/<b>", "/a"),
            ("api.github.com", "/repos/Octo/webapp/pulls", "/repos/octo/webapp"),
        ):
            self.assertEqual(G.place(host, target), want)


class Requests(unittest.TestCase):
    def ask(self, *lines: str) -> Any:
        return G.one_guarded_request("\r\n".join([*lines, "", ""]).encode("latin-1"), "example.com")

    def test_what_is_sent_on(self):
        got = self.ask(
            "POST /a HTTP/1.1", "Host: evil.example.net", "Connection: keep-alive", "X-A: 1", "content-length: 3"
        )
        want = b"POST /a HTTP/1.1\r\nHost: example.com\r\nX-A: 1\r\nContent-Length: 3\r\n\r\n"
        self.assertEqual((got.head, got.length, got.more), (want, 3, True))
        for lines in (("GET / HTTP/1.0",), ("GET / HTTP/1.1", "Connection: Close")):
            self.assertFalse(self.ask(*lines).more)
        self.assertEqual(self.ask("POST /a HTTP/1.1", "Transfer-Encoding: chunked").length, -1)

    def test_what_could_be_read_in_two_ways(self):
        for lines in (
            ("GET http://other.example.com/ HTTP/1.1",),
            ("GET /a b HTTP/1.1",),
            ("GET / HTTP/2",),
            ("POST / HTTP/1.1", "Content-Length: 3", "Content-Length: 4"),
            ("POST / HTTP/1.1", "Content-Length: 3", "Transfer-Encoding: chunked"),
            ("POST / HTTP/1.1", "Content-Length: +3"),
            ("POST / HTTP/1.1", "Transfer-Encoding: gzip, chunked"),
            ("POST / HTTP/1.1", "Transfer-Encoding : chunked"),
            ("GET / HTTP/1.1", "X: a", " folded"),
            ("GET / HTTP/1.1", "X: a\nTransfer-Encoding: chunked"),
        ):
            self.assertIsNone(self.ask(*lines), lines)


class Answers(unittest.TestCase):
    def test_where_an_answer_ends(self):
        for head, method, length, more in (
            ("HTTP/1.1 200 OK\r\nContent-Length: 5", "GET", 5, True),
            ("HTTP/1.1 200 OK\r\nContent-Length: 5", "HEAD", 0, True),
            ("HTTP/1.1 304 Not Modified\r\nContent-Length: 5", "GET", 0, True),
            ("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked", "GET", -1, True),
            ("HTTP/1.1 200 OK", "GET", None, False),
            ("HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close", "GET", None, False),
            ("HTTP/1.0 200 OK\r\nContent-Length: 5", "GET", None, False),
            ("HTTP/1.1 200 OK\r\nContent-Length: 5\r\nContent-Length: 6", "GET", None, False),
        ):
            got = G.one_answer(f"{head}\r\n\r\n".encode(), method, True)
            self.assertEqual((got.length, b"keep-alive" in got.head), (length, more), head)
        with self.assertRaises(ConnectionError):
            G.one_answer(b"SSH-2.0\r\n\r\n", "GET", True)


class AllowFile(unittest.TestCase):
    """`--allow-file`: what the owner allows while the gate runs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "allowed.json"
        self.rules = G.parse_allow(["example.com"])

    def hosts(self) -> list[str]:
        return [r.host + r.path for r in self.rules]

    def test_it_is_read_again(self):
        self.file.write_text('["a.example.com"]')
        more = G.MoreRules(str(self.file), self.rules, True)
        self.assertTrue(G.allowed("a.example.com", 443, self.rules))
        self.assertFalse(any(r.lan for r in self.rules))
        self.file.write_text('["b.example.com/x", 5]')
        more.look()
        self.assertEqual(self.hosts(), ["example.com", "b.example.com/x"])
        for bad in ("[", "5", '["re:("]'):
            self.file.write_text(bad)
            more.look()
            self.assertEqual(len(self.rules), 2, bad)  # as before
        self.file.write_text("[]")
        more.look()
        self.assertEqual(self.hosts(), ["example.com"])

    def test_a_part_of_a_host_needs_the_certificates(self):
        self.file.write_text('["a.example.com/x", "read:b.example.com", "c.example.com"]')
        G.MoreRules(str(self.file), self.rules, False)
        self.assertEqual(self.hosts(), ["example.com", "c.example.com"])

    def test_no_file(self):
        G.MoreRules(str(self.file), self.rules, True)
        self.assertEqual(self.hosts(), ["example.com"])


class Public(unittest.TestCase):
    """`--public`: only addresses on the internet, whatever the list says."""

    def test_addresses(self):
        for address in ("93.184.216.34", "2606:2800:220:1::1"):
            self.assertTrue(G.on_internet(address), address)
        for address in (
            "127.0.0.1",
            "10.1.2.3",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "0.0.0.0",
            "224.0.0.1",
            "::1",
            "::",
            "fe80::1%eth0",
            "fd00::1",
            "::ffff:192.168.1.1",
            "64:ff9b::c0a8:101",
            "2002:c0a8:101::1",
            "nas",
            "",
        ):
            self.assertFalse(G.on_internet(address), address)

    def ask(
        self, allow: list[str], host: str, open_web: bool = False, public: bool = True, reader: Any = None
    ) -> tuple[bytes, dict]:
        """`home.example.com` points to this computer; so does 127.0.0.1."""

        async def scenario() -> bytes:
            async def origin(r, w):
                await r.readuntil(b"\r\n\r\n")
                w.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nhi")
                await w.drain()
                w.close()

            loop = asyncio.get_running_loop()
            usual = loop.getaddrinfo

            async def lookup(name, port, **more):
                return await usual("127.0.0.1" if name == "home.example.com" else name, port, **more)

            server = await asyncio.start_server(origin, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            rules = []
            for rule in allow:
                mine = G.parse_allow([rule.removeprefix("lan ")])
                rules += [r._replace(lan=rule.startswith("lan ")) for r in mine]
            gate = await asyncio.start_server(
                lambda r, w: G.handle_proxy(r, w, rules, False, record, None, public, open_web, reader), "127.0.0.1", 0
            )
            with mock.patch.object(loop, "getaddrinfo", lookup):
                r, w = await asyncio.open_connection("127.0.0.1", gate.sockets[0].getsockname()[1])
                w.write(f"GET http://{host}:{port}/ HTTP/1.1\r\n\r\n".encode())
                answer = await asyncio.wait_for(r.read(), 10)
                w.close()
            gate.close()
            server.close()
            return answer

        record = G.Record("unused")
        answer = asyncio.run(scenario())
        return answer, next(iter(record.seen.values()))

    def test_a_listed_name_that_points_home(self):
        for allow, open_web in ((["home.example.com"], False), ([".example.com"], True), ([], True)):
            answer, seen = self.ask(allow, "home.example.com", open_web)
            self.assertIn(b"private network", answer)
            self.assertEqual((seen["lan"], seen["refused"], seen["listed"]), (True, 1, bool(allow)))
        self.assertTrue(self.ask(["home.example.com"], "home.example.com", public=False)[0].endswith(b"hi"))

    def test_an_address_at_home(self):
        self.assertIn(b"private network", self.ask([], "127.0.0.1", True)[0])
        reader = mock.Mock(page=mock.AsyncMock(return_value=G.Page("home.example.com", 80, "/")))
        self.assertIn(b"private network", self.ask([], "home.example.com", reader=reader)[0])
        self.assertIn(b"not on the list", self.ask([], "127.0.0.1", reader=reader)[0])
        self.assertTrue(self.ask(["lan 127.0.0.1"], "127.0.0.1")[0].endswith(b"hi"))

    def test_not_on_the_list(self):
        answer, seen = self.ask(["lan nas.example.com"], "home.example.com")
        self.assertIn(b"not on the list of what this run may reach", answer)
        self.assertEqual((seen["lan"], seen["refused"]), (False, 1))  # its name was not even looked up

    def test_part_of_a_host_that_points_home(self):
        answer, seen = self.ask(["home.example.com/docs"], "home.example.com")
        self.assertIn(b"is not on the list", answer)
        answer, seen = self.ask(["read:home.example.com"], "home.example.com")
        self.assertIn(b"private network", answer)
        self.assertEqual((seen["lan"], seen["refused"]), (True, 1))

    def test_a_public_address_among_others(self):
        async def scenario() -> list:
            tried: list = []

            async def lookup(*_: Any, **__: Any) -> list:
                return [(0, 0, 0, "", (ip, 443)) for ip in ("192.168.1.1", "93.184.216.34", "93.184.216.34", "1.1.1.1")]

            async def opened(host, port, **_: Any):
                tried.append(host)
                if host != "1.1.1.1":
                    raise ConnectionRefusedError
                return "r", "w"

            with (
                mock.patch.object(asyncio.get_running_loop(), "getaddrinfo", lookup),
                mock.patch.object(G.asyncio, "open_connection", opened),
            ):
                self.assertEqual(await G.connect("example.com", 443, True), ("r", "w"))
            return tried

        self.assertEqual(asyncio.run(scenario()), ["93.184.216.34", "1.1.1.1"])


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class Pages(unittest.TestCase):
    """What the agent's reader may fetch."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "pages.json"

    def reader(self, *urls: str) -> Any:
        self.file.write_text(json.dumps([{"id": n, "url": url} for n, url in enumerate(urls, 1)]))
        return G.Reader(str(self.file))

    def ask(self, reader: Any, target: str, host: str = "a.example.com", port: int = 443) -> str:
        reader.looked = 0.0
        page = asyncio.run(reader.page(host, port, target, 0))
        return page.target if page else ""

    def test_addresses(self):
        for url, want in (
            ("https://A.example.com", [("a.example.com", 443, "/")]),
            ("https://a.example.com:8443/x?q=a b#part", [("a.example.com", 8443, "/x?q=a%20b")]),
            ("http://a.example.com/x", [("a.example.com", 443, "/x"), ("a.example.com", 80, "/x")]),
            ("https://a.example.com/ü/%2e/a/../b/", [("a.example.com", 443, "/%C3%BC/%2e/b/")]),
            ("https://a.example.com//b/x", [("a.example.com", 443, "//b/x")]),
            ("https://a.example.com/a\r\nHost: b", [("a.example.com", 443, "/aHost:%20b")]),
        ):
            self.assertEqual([tuple(p) for p in G.pages(url)], want, url)
        for url in ("", "ftp://a.example.com/", "https://192.0.2.7/", "https://[::1]/", "https://me:x@a.example.com/",
                    "https://a.example.com:99999/", "https://[/", "https:///x", "https://a b/"):  # fmt: skip
            self.assertEqual(G.pages(url), [], url)

    def test_only_what_was_named(self):
        reader = self.reader("https://a.example.com/x?q=ü b")
        self.assertEqual(self.ask(reader, "/x?q=%c3%bc%20b"), "/x?q=%C3%BC%20b")  # the gate's own way to write it
        for target, host, port in (
            ("/x", "a.example.com", 443),
            ("/x?q=secret", "a.example.com", 443),
            ("/x?q=%C3%BC%20b", "b.example.com", 443),
            ("/x?q=%C3%BC%20b", "a.example.com", 80),
        ):
            self.assertEqual(self.ask(reader, target, host, port), "")

    def test_a_few_times_and_not_for_long(self):
        reader = self.reader("https://a.example.com/x")
        self.assertEqual([self.ask(reader, "/x") for _ in range(G.PAGE_TIMES + 1)], ["/x"] * G.PAGE_TIMES + [""])
        self.reader("https://a.example.com/x", "https://a.example.com/x")  # the agent asks for it again
        self.assertEqual(self.ask(reader, "/x"), "/x")
        with mock.patch.object(G, "PAGE_FOR_S", -1):
            self.assertEqual(self.ask(self.reader("https://a.example.com/x"), "/x"), "")

    def test_waits_for_the_runner(self):
        async def scenario() -> Any:
            reader = self.reader()
            asked = asyncio.ensure_future(reader.page("a.example.com", 443, "/x", 5))
            await asyncio.sleep(0.05)
            self.assertFalse(asked.done())
            self.reader("https://a.example.com/x")
            return await asked

        self.assertEqual(asyncio.run(scenario()).target, "/x")

    def test_a_file_that_is_broken(self):
        for text in ("", "{", "[1]", '[{"id": 1}]', '[{"id": 1, "url": "https://["}]'):
            reader = self.reader()
            self.file.write_text(text)
            self.assertEqual(self.ask(reader, "/x"), "", text)

    def test_redirects_on_the_same_site(self):
        for status, to, host, target in (
            (301, "/y", "a.example.com", "/y"),
            (302, "https://www.a.example.com/y", "www.a.example.com", "/y"),
            (302, "https://b.example.com/y", "b.example.com", ""),
            (200, "/y", "a.example.com", ""),
        ):
            reader = self.reader("https://a.example.com/x")
            head = f"HTTP/1.1 {status} X\r\nLocation: {to}\r\n\r\n".encode()
            reader.sent_on(G.Page("a.example.com", 443, "/x"), G.Answer(status, head, 0))
            self.assertEqual(self.ask(reader, "/y", host), target, to)

    def test_full_addresses_in_the_record(self):
        record = G.Record("unused")
        for n in (0, 1, 2, 3, 4, 5, 6, 3):
            record.add("a.example.com", 443, False, refused=True, url=("GET", f"https://a.example.com/{n}"))
        record.add("b.example.com", 443, False, refused=True, url=("GET", "https://b.example.com/" + "x" * G.URL_MAX))
        a, b = record.seen.values()
        self.assertEqual([u["url"][-1] for u in a["urls"]], ["2", "4", "5", "6", "3"])
        self.assertEqual([(len(u["url"]), u["cut"]) for u in b["urls"]], [(G.URL_MAX, True)])
        for n in range(500):
            record.add(f"h{n}.example.com", 443, False, refused=True, url=("GET", "y" * G.URL_MAX))
        kept = sum(len(u["url"]) for h in record.seen.values() for u in h.get("urls", []))
        self.assertLessEqual(kept, G.URLS_SIZE_MAX)
        self.assertEqual(kept + record.room, G.URLS_SIZE_MAX)


class Inside(unittest.TestCase):
    """A program, the gate and an HTTPS server, over real sockets."""

    def run_all(
        self, allow: str, asks: list[bytes], log_only: bool = False, trust: bool = True, pages: list[str] | None = None
    ) -> tuple[list, list, Any]:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            certs, other = G.Certificates(a), G.Certificates(b)
            self.addCleanup(shutil.rmtree, certs.keys)
            self.addCleanup(shutil.rmtree, other.keys)
            self.assertEqual({p.name for p in Path(a).iterdir()}, {"ca.crt", "bundle.crt"})
            if trust:
                certs.upstream.load_verify_locations(Path(b) / "ca.crt")
            mine = ssl.create_default_context(cafile=str(Path(a) / "ca.crt"))
            record = G.Record("unused")
            self.pages = None if pages is None else Path(a) / "pages.json"
            with mock.patch.multiple(G, READER_WAIT_S=0.3, OTHERS_WAIT_S=0):
                return *asyncio.run(
                    self.scenario(certs, other, mine, record, allow, asks, log_only, pages or [])
                ), record

    async def scenario(self, certs, other, mine, record, allow, asks, log_only, pages):
        arrived, answers = [], []

        async def origin(r, w):
            data = b""
            try:
                while not data.endswith(b"END"):
                    if not (more := await asyncio.wait_for(r.read(4096), 0.5)):
                        break
                    data += more
            except (TimeoutError, asyncio.TimeoutError):
                pass
            arrived.append(data)
            w.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nhi")
            await w.drain()
            w.close()

        server = await asyncio.start_server(origin, "127.0.0.1", 0, ssl=await other.context("localhost"))
        port = server.sockets[0].getsockname()[1]
        rules = G.parse_allow([allow.replace("PORT", str(port))] if allow else [])
        reader = None
        if self.pages:
            named = [{"id": n, "url": url.replace("PORT", str(port))} for n, url in enumerate(pages, 1)]
            self.pages.write_text(json.dumps(named))
            reader = G.Reader(str(self.pages))
        gate = await asyncio.start_server(
            lambda r, w: G.handle_proxy(r, w, rules, log_only, record, certs, reader_pages=reader), "127.0.0.1", 0
        )
        for ask in asks:
            r, w = await asyncio.open_connection("127.0.0.1", gate.sockets[0].getsockname()[1])
            w.write(f"CONNECT localhost:{port} HTTP/1.1\r\n\r\n".encode())
            self.assertIn(b"200", await r.readuntil(b"\r\n\r\n"))
            await w.start_tls(mine, server_hostname="localhost")
            w.write(ask)
            answers.append(await asyncio.wait_for(r.read(), 10))
            w.close()
        gate.close()
        server.close()
        return arrived, answers

    def test_only_the_allowed_path_arrives(self):
        good = b"POST /docs/x HTTP/1.1\r\nHost: other\r\nContent-Length: 3\r\n\r\nEND"
        hidden = good + b"GET /secret HTTP/1.1\r\n\r\n"
        chunks = (
            b"POST /docs HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n3;x=y\r\nabc\r\n0\r\nT: r\r\n\r\nGET /secret"
        )
        bad = b"GET /secret/key?token=1 HTTP/1.1\r\n\r\n"
        arrived, answers, record = self.run_all("localhost:PORT/docs", [good, hidden, chunks, bad])
        self.assertEqual(len(arrived), 3)
        self.assertTrue(arrived[0].endswith(b"\r\n\r\nEND"))
        self.assertIn(b"Host: localhost:", arrived[0])
        self.assertNotIn(b"secret", b"".join(arrived))
        self.assertTrue(arrived[2].endswith(b"\r\n\r\n3\r\nabc\r\n0\r\n\r\n"), arrived[2])
        self.assertTrue(all(a.endswith(b"hi") for a in answers[:3]), answers)
        self.assertIn(b"403", answers[3])
        self.assertEqual({(h["host"], h["listed"]) for h in record.seen.values()},
                         {("localhost", True), ("localhost/secret/key", False)})  # fmt: skip

    def test_several_requests_on_one_connection(self):
        """Each is checked, and they share the connection to the server."""
        connections, got = [], b""

        async def scenario(certs, other, mine):
            async def origin(r, w):
                connections.append(1)
                try:
                    while head := await r.readuntil(b"\r\n\r\n"):
                        if b"POST" in head:
                            w.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                            await r.readexactly(3)
                        if b"/chunks" in head:
                            w.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nhi\r\n0\r\n\r\n")
                        else:
                            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")
                except asyncio.IncompleteReadError:
                    w.close()

            server = await asyncio.start_server(origin, "127.0.0.1", 0, ssl=await other.context("localhost"))
            port = server.sockets[0].getsockname()[1]
            rules = G.parse_allow([f"localhost:{port}/docs"])
            gate = await asyncio.start_server(
                lambda r, w: G.handle_proxy(r, w, rules, False, None, certs), "127.0.0.1", 0
            )
            r, w = await asyncio.open_connection("127.0.0.1", gate.sockets[0].getsockname()[1])
            w.write(f"CONNECT localhost:{port} HTTP/1.1\r\n\r\n".encode())
            await r.readuntil(b"\r\n\r\n")
            await w.start_tls(mine, server_hostname="localhost")
            w.write(b"GET /docs/a HTTP/1.1\r\n\r\nPOST /docs/b HTTP/1.1\r\nContent-Length: 3\r\n\r\nabc")
            w.write(b"GET /docs/chunks HTTP/1.1\r\n\r\nGET /secret HTTP/1.1\r\n\r\nGET /docs HTTP/1.1\r\n\r\n")
            out = await asyncio.wait_for(r.read(), 10)
            w.close()
            gate.close()
            server.close()
            return out

        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            certs, other = G.Certificates(a), G.Certificates(b)
            self.addCleanup(shutil.rmtree, certs.keys)
            self.addCleanup(shutil.rmtree, other.keys)
            certs.upstream.load_verify_locations(Path(b) / "ca.crt")
            got = asyncio.run(scenario(certs, other, ssl.create_default_context(cafile=str(Path(a) / "ca.crt"))))
        self.assertEqual(len(connections), 1)
        self.assertEqual((got.count(b"200 OK"), got.count(b"100 Continue"), got.count(b"403")), (3, 1, 1), got)

    def test_log_only_refuses_no_path(self):
        ask = b"GET /secret HTTP/1.1\r\n\r\n"
        arrived, answers, record = self.run_all("read:localhost:PORT/docs", [ask], log_only=True)
        self.assertEqual((len(arrived), answers[0][-2:]), (1, b"hi"))
        self.assertEqual([(h["host"], h["listed"]) for h in record.seen.values()], [("localhost/secret", False)])

    def test_the_reader_gets_its_page_and_a_script_gets_nothing_else(self):
        page = b"GET /docs?q=1 HTTP/1.1\r\nUser-Agent: Claude-User (x)\r\nCookie: secret\r\nX-Data: secret\r\n\r\n"
        asks = [
            page,
            page.replace(b"q=1", b"q=secret"),
            page.replace(b"GET", b"POST"),
            page.replace(b"Cookie: secret", b"Content-Length: 6") + b"secret",
            page.replace(b"\r\n\r\n", b"\r\nConnection: keep-alive\r\n\r\n") + b"GET /secret HTTP/1.1\r\n\r\n",
        ]
        arrived, answers, record = self.run_all("", asks, pages=["https://localhost:PORT/docs?q=1"])
        self.assertEqual(len(arrived), 2)
        self.assertNotIn(b"secret", b"".join(arrived))
        self.assertTrue(arrived[0].startswith(b"GET /docs?q=1 HTTP/1.1\r\nHost: localhost:"), arrived[0])
        self.assertEqual([a[-2:] == b"hi" for a in answers], [True, False, False, False, True], answers)
        (seen,) = record.seen.values()
        self.assertEqual((seen["host"], seen["listed"], seen["refused"]), ("localhost", False, 3))
        self.assertEqual([(u["method"], u["url"].split("/", 3)[3]) for u in seen["urls"]],
                         [("GET", "docs?q=secret"), ("POST", "docs?q=1"), ("GET", "docs?q=1")])  # fmt: skip

    def test_a_rule_and_the_reader_on_one_site(self):
        ask = b"GET /%s HTTP/1.1\r\nCookie: mine\r\n\r\n"
        arrived, answers, record = self.run_all(
            "read:localhost:PORT/docs",
            [ask % b"docs", ask % b"page", ask % b"other"],
            pages=["https://localhost:PORT/page"],
        )
        self.assertEqual([b"mine" in a for a in arrived], [True, False])
        self.assertIn(b"403", answers[2])
        self.assertEqual([h["host"] for h in record.seen.values() if h["refused"]], ["localhost/other"])

    def test_the_server_has_to_prove_who_it_is(self):
        ask = b"GET /docs HTTP/1.1\r\nCookie: x\r\n\r\n"
        arrived, answers, record = self.run_all("localhost:PORT/docs", [ask], trust=False)
        self.assertEqual(arrived, [])
        self.assertIn(b"502", answers[0])
        self.assertEqual([h["failed"] for h in record.seen.values()], [1])


if __name__ == "__main__":
    unittest.main()
