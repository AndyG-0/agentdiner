"""Tests for signing in to MCP servers: runner/bin/mcp_oauth.py against a fake service, and what a run gets of it."""

import base64
import datetime as dt
import hashlib
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from test_dashboard import D
from test_mcp_servers import NOW, WEB, Containers, Folders, Page

M, OA, R = D.M, D.M.O, D.R
WELL = "/.well-known/"


class Service:
    """An MCP server at /mcp and its authorization server. Tests change what it says and look at what it was asked."""

    def __init__(self) -> None:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                fake.answer(self, "")

            def do_POST(self) -> None:
                fake.answer(self, self.rfile.read(int(self.headers["Content-Length"])).decode())

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        self.asked: list[tuple[str, dict, str]] = []  # path, form, Authorization header
        self.hello = (401, {"WWW-Authenticate": f'Bearer resource_metadata="{self.url}/about", scope="read write"'})
        self.about: dict = {"resource": f"{self.url}/mcp", "authorization_servers": [self.url]}
        self.meta: dict = {
            "issuer": self.url,
            "authorization_endpoint": f"{self.url}/authorize?tenant=1",
            "token_endpoint": f"{self.url}/token",
            "registration_endpoint": f"{self.url}/register",
            "revocation_endpoint": f"{self.url}/revoke",
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_basic"],
            "scopes_supported": ["read", "write", "offline_access"],
        }
        self.pages: dict[str, Any] = {"/about": self.about, f"{WELL}oauth-authorization-server": self.meta}
        self.client: dict = {"client_id": "app-1"}
        self.life: int | None = 3600
        self.refusal: tuple[int, dict] | None = None
        self.count = 0  # of tokens given
        self.slow = 0.0
        self.challenge = ""
        self.refresh = ""  # the only one that is valid

    def answer(self, h: BaseHTTPRequestHandler, body: str) -> None:
        path, status = urlsplit(h.path).path, 200
        head: dict = {}
        data: dict = {}
        form = {k: v[0] for k, v in parse_qs(body).items()}
        self.asked.append((path, json.loads(body) if path == "/register" else form, h.headers.get("Authorization", "")))
        if path == "/mcp":
            status, head = self.hello
        elif path == "/register":
            status, data = 201, self.client
        elif path == "/token":
            status, data = self.token(form)
        elif path in self.pages:
            data = self.pages[path]
        elif path != "/revoke":
            status = 404
        text = json.dumps(data).encode()
        h.send_response(status)
        for k, v in {**head, "Content-Length": str(len(text))}.items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(text)

    def token(self, form: dict) -> tuple[int, dict]:
        time.sleep(self.slow)
        if self.refusal:
            return self.refusal
        if form["grant_type"] == "authorization_code":
            made = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).decode()
            if form["code"] != "the-code" or made.rstrip("=") != self.challenge:
                return 400, {"error": "invalid_grant"}
        elif form["refresh_token"] != self.refresh:
            return 400, {"error": "invalid_grant"}
        self.count += 1
        self.refresh = f"refresh-secret-{self.count}"
        life = {} if self.life is None else {"expires_in": self.life}
        return 200, {
            "access_token": f"access-secret-{self.count}",
            "token_type": "Bearer",
            "refresh_token": self.refresh,
            **life,
        }

    def forms(self, path: str) -> list[dict]:
        return [form for asked, form, _ in self.asked if asked == path]


def local_too(url: Any) -> bool:
    return SECURE(url) or str(url).startswith("http://127.0.0.1:")


SECURE = OA._secure


class SignedIn(Folders):
    """With a server that wants a sign-in."""

    def setUp(self) -> None:
        super().setUp()
        start_service(self)
        self.add("docs", {"type": "http", "url": f"{self.service.url}/mcp"})  # type: ignore[attr-defined]


def start_service(test: Any) -> None:
    test.service = Service()
    threading.Thread(target=test.service.http.serve_forever, args=(0.01,), daemon=True).start()
    test.addCleanup(test.service.http.server_close)
    test.addCleanup(test.service.http.shutdown)
    patch = mock.patch.object(OA, "_secure", local_too)
    patch.start()
    test.addCleanup(patch.stop)


def approve(service: Service, link: str, **more: str) -> str:
    """What the browser's address bar shows after the owner said yes."""
    query = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
    service.challenge = query["code_challenge"]
    extra = "".join(f"&{k}={v}" for k, v in more.items())
    return f"{OA.REDIRECT}?code=the-code&state={query['state']}{extra}"


class Base(SignedIn):
    service: Service

    def sign_in(self, **data: Any) -> dict:
        got = self.store.sign_in("docs", data)
        return self.store.finish_sign_in("docs", {"address": approve(self.service, got["link"])}, NOW)

    def refused(self, says: str, work: Any) -> None:
        with self.assertRaises(M.Refused) as e:
            work()
        self.assertIn(says, str(e.exception))

    def expire(self, left: float = -1) -> None:
        """The access token ends in `left` seconds."""
        logins = self.store.logins.all()
        logins["docs"]["expires"] = time.time() + left
        self.store.logins.file.write(logins)


class SigningIn(Base):
    def test_the_whole_way(self) -> None:
        self.assertEqual(self.store.listing()[0]["sign_in"], {"state": "possible", "service": None, "scopes": []})
        got = self.store.sign_in("docs", {})
        query = {k: v[0] for k, v in parse_qs(urlsplit(got["link"]).query).items()}
        self.assertEqual(got["scopes"], ["read", "write", "offline_access"])
        self.assertEqual(
            (query["tenant"], query["client_id"], query["scope"], query["resource"], query["code_challenge_method"]),
            ("1", "app-1", "read write offline_access", f"{self.service.url}/mcp", "S256"),
        )
        self.assertEqual(self.service.forms("/register")[0]["application_type"], "native")
        address = approve(self.service, got["link"])
        done = self.store.finish_sign_in("docs", {"address": f" {address}\n"}, NOW)
        self.assertEqual((done["sign_in"]["state"], done["sign_in"]["service"]), ("signed_in", "127.0.0.1"))
        self.assertEqual(self.service.forms("/token")[0]["resource"], f"{self.service.url}/mcp")
        self.refused("expired", lambda: self.store.finish_sign_in("docs", {"address": address}, NOW))  # only once
        for shown in (json.dumps(self.store.listing()), self.store.logins.file.path.read_text()):
            self.assertNotIn("secret", shown)

        out = self.store.sign_out("docs")
        self.assertEqual(out["sign_in"]["state"], "possible")
        self.assertEqual(self.service.forms("/revoke")[0]["token"], "refresh-secret-1")
        self.assertEqual(self.store.logins.all(), {})

    def test_fewer_permissions(self) -> None:
        self.store.sign_in("docs", {})
        got = self.store.sign_in("docs", {"scopes": ["read"]})
        self.assertEqual((got["scopes"], got["offered"]), (["read"], ["read", "write", "offline_access"]))
        self.assertIn("scope=read&", got["link"] + "&")
        self.assertEqual(len(self.service.forms("/register")), 1)

    def test_where_the_service_is_found(self) -> None:
        s = self.service
        about, meta = f"{WELL}oauth-protected-resource", f"{WELL}oauth-authorization-server"
        there = {**s.meta, "issuer": f"{s.url}/team"}
        bare = (401, {"WWW-Authenticate": "Bearer"})
        for name, hello, pages in (
            ("next to the path", bare, {f"{about}/mcp": s.about, meta: s.meta}),
            ("at the root", bare, {about: {**s.about, "resource": s.url}, meta: s.meta}),
            ("the server itself", bare, {meta: s.meta}),
            ("OpenID", bare, {f"{WELL}openid-configuration": s.meta}),
            ("a path", bare, {about: {**s.about, "authorization_servers": [f"{s.url}/team"]}, f"{meta}/team": there}),
            ("not required", (200, {}), {about: s.about, meta: s.meta}),
        ):
            with self.subTest(name):
                s.hello, s.pages = hello, pages
                self.assertTrue(self.store.sign_in("docs", {})["link"])

    def test_what_is_not_safe(self) -> None:
        s = self.service
        start = lambda: self.store.sign_in("docs", {})  # noqa: E731
        for change, says in (
            ({"code_challenge_methods_supported": ["plain"]}, "PKCE"),
            ({"issuer": "https://else.example"}, "another service"),
            ({"token_endpoint": "http://else.example/token"}, "isn't HTTPS"),
            ({"authorization_endpoint": "javascript:alert(1)"}, "isn't HTTPS"),
        ):
            with mock.patch.dict(s.meta, change):
                self.refused(says, start)
        with mock.patch.dict(s.about, {"resource": f"{s.url}/mc"}):
            self.refused("another address", start)
        s.pages = {}
        self.refused("doesn't say where", start)
        s.hello = (200, {})
        self.refused("without a sign-in", start)
        with mock.patch.object(OA, "_secure", SECURE):
            self.refused("https://", start)
        self.assertEqual(self.store.logins.started, {})

    def test_answers_that_dont_belong_to_it(self) -> None:
        self.service.meta["authorization_response_iss_parameter_supported"] = True
        link = self.store.sign_in("docs", {})["link"]
        good = approve(self.service, link)

        def finish(address: Any) -> Any:
            return lambda: self.store.finish_sign_in("docs", {"address": address}, NOW)

        self.refused("Paste", finish(None))
        self.refused("whole address", finish("https://else.example/?code=the-code"))
        self.refused("another sign-in", finish(f"{OA.REDIRECT}?code=the-code&state=x"))
        self.refused("another service", finish(good))  # `iss` is missing
        link = self.store.sign_in("docs", {})["link"]
        self.refused("another service", finish(approve(self.service, link, iss="https://else.example")))
        link = self.store.sign_in("docs", {})["link"]
        no = approve(self.service, link, iss=self.service.url).replace("code=the-code", "error=access_denied")
        self.refused("access_denied", finish(no))
        link = self.store.sign_in("docs", {})["link"]
        with mock.patch.object(OA.time, "monotonic", return_value=time.monotonic() + OA.SIGN_IN_S + 1):
            self.refused("expired", finish(approve(self.service, link, iss=self.service.url)))
        self.assertEqual(self.service.forms("/token"), [])
        link = self.store.sign_in("docs", {})["link"]
        address = approve(self.service, link, iss=self.service.url).replace("the-code", "a-wrong-code")
        with self.assertRaises(M.Refused) as e:
            finish(address)()
        self.assertIn("invalid_grant", str(e.exception))
        self.assertNotIn("a-wrong-code", str(e.exception))

    def test_a_service_without_registration(self) -> None:
        del self.service.meta["registration_endpoint"]
        got = self.store.sign_in("docs", {})
        self.assertEqual((got["link"], OA.REDIRECT in got["needs_client"]), (None, True))
        self.refused("client ID", lambda: self.store.sign_in("docs", {"client_secret": "x"}))
        self.sign_in(client_id="mine", client_secret="client+secret")
        basic = base64.b64encode(b"mine:client%2Bsecret").decode()
        self.assertEqual([a for p, _, a in self.service.asked if p == "/token"], [f"Basic {basic}"])
        self.assertIn("client+secret", OA.texts(self.store.logins.all()))
        self.assertIn("client_id=mine&", self.store.sign_in("docs", {})["link"])  # asked only once

    def test_a_login_is_for_one_address(self) -> None:
        self.sign_in()
        self.refused("Sign out", lambda: self.store.change("docs", {"values": {"authorization": "x"}}, NOW))
        self.store.change("docs", {"chat": True, "values": {"X-Team": "blue"}}, NOW)
        self.assertEqual(self.store.listing()[0]["sign_in"]["state"], "signed_in")
        got = self.store.change("docs", {"url": f"{self.service.url}/other"}, NOW)
        self.assertEqual((got["sign_in"]["state"], self.store.logins.all()), ("possible", {}))
        self.add("keyed", WEB)
        self.assertIsNone(self.store.listing()[1]["sign_in"])
        self.refused("Authorization", lambda: self.store.sign_in("keyed", {}))
        self.refused("no such", lambda: self.store.sign_in("none", {}))

    def test_removing_a_server_ends_its_login(self) -> None:
        self.sign_in()
        self.store.remove("docs")
        self.assertEqual((self.store.logins.all(), len(self.service.forms("/revoke"))), ({}, 1))

    def test_the_last_run_says_that_it_is_needed(self) -> None:
        said = {"docs": {"status": "needs-auth", "at": (NOW + dt.timedelta(minutes=1)).isoformat()}}
        (self.state / M.STATUS_FILE).write_text(json.dumps(said))
        self.assertEqual(self.store.listing()[0]["sign_in"]["state"], "needed")

    def test_a_redirect_is_not_followed(self) -> None:
        self.sign_in()
        self.expire()
        with mock.patch.object(self.service, "token", return_value=(307, {})), self.assertLogs("claude-queue"):
            with self.assertRaises(OA.Unusable) as e:
                self.store.logins.token("docs", f"{self.service.url}/mcp")
        self.assertFalse(e.exception.rejected)


class Refreshing(Base):
    def setUp(self) -> None:
        super().setUp()
        self.sign_in()
        self.url = f"{self.service.url}/mcp"

    def token(self) -> str:
        return OA.Logins(self.secrets).token("docs", self.url)

    def test_only_when_it_ends_soon(self) -> None:
        self.assertEqual(self.token(), "access-secret-1")
        self.expire(OA.REFRESH_S - 5)
        self.assertEqual((self.token(), self.token()), ("access-secret-2", "access-secret-2"))
        login = self.store.logins.all()["docs"]
        self.assertEqual((login["refresh"], login["old"]), ("refresh-secret-2", ["access-secret-1"]))
        hidden = M.Hidden(self.secrets).pattern()
        for text in ("access-secret-1", "access-secret-2", "refresh-secret-2"):
            self.assertTrue(hidden and hidden.fullmatch(text), text)

    def test_short_and_endless_tokens(self) -> None:
        self.service.life = 300
        self.sign_in()
        self.assertEqual(self.token(), "access-secret-2")
        self.service.life = None
        self.sign_in()
        self.assertEqual(self.token(), "access-secret-3")

    def test_never_for_another_address(self) -> None:
        with self.assertRaises(OA.Unusable):
            OA.Logins(self.secrets).token("docs", "https://else.example/mcp")

    def test_two_at_once_refresh_once(self) -> None:
        """A second use of the same refresh token would end the login at many services."""
        self.expire()
        self.service.slow = 0.2
        got: list[str] = []
        both = [threading.Thread(target=lambda: got.append(self.token())) for _ in range(2)]
        for t in both:
            t.start()
        for t in both:
            t.join()
        self.assertEqual(got, ["access-secret-2"] * 2)

    def test_a_service_that_is_down(self) -> None:
        self.service.refusal = (503, {})
        self.expire(60)
        logins = OA.Logins(self.secrets)
        with self.assertLogs("claude-queue", "WARNING"):
            self.assertEqual(logins.token("docs", self.url), "access-secret-1")
        asked = len(self.service.asked)
        self.assertEqual(logins.token("docs", self.url), "access-secret-1")
        self.assertEqual(len(self.service.asked), asked)  # not again at once
        self.expire()
        with self.assertLogs("claude-queue", "WARNING"), self.assertRaises(OA.Unusable) as e:
            self.token()
        self.assertFalse(e.exception.rejected)
        self.service.refusal = None
        self.assertEqual(self.token(), "access-secret-2")

    def test_a_login_that_the_service_ended(self) -> None:
        self.service.refresh = "another"
        self.expire()
        for first in (True, False):
            with self.assertRaises(OA.Unusable) as e:
                self.token()
            self.assertEqual((e.exception.rejected, e.exception.first), (True, first))
        self.assertEqual(self.store.listing()[0]["sign_in"]["state"], "again")
        self.sign_in()
        self.assertEqual(self.store.listing()[0]["sign_in"]["state"], "signed_in")

    def test_signed_out_during_a_refresh(self) -> None:
        self.expire()
        self.service.slow = 0.3
        refresh = threading.Thread(target=self.token)
        refresh.start()
        time.sleep(0.1)
        self.store.sign_out("docs")
        refresh.join()
        self.assertEqual(self.store.logins.all(), {})


class Runs(Containers):
    service: Service

    def setUp(self) -> None:
        super().setUp()
        start_service(self)
        self.add("docs", {"type": "http", "url": f"{self.service.url}/mcp", "values": {"X-Team": "blue"}})
        got = self.store.sign_in("docs", {})
        self.store.finish_sign_in("docs", {"address": approve(self.service, got["link"])}, NOW)
        self.r.ntfy = mock.Mock()

    def test_a_run_gets_the_access_token_only(self) -> None:
        cmd = self.start()
        self.assertEqual(
            json.loads(self.auth["docs.json"]), {"X-Team": "blue", "Authorization": "Bearer access-secret-1"}
        )
        self.assertNotIn("refresh-secret", json.dumps([self.auth, self.cfg, cmd]))
        self.assertNotIn("access-secret", json.dumps([self.cfg, cmd]))

    def test_a_long_run_gets_a_new_one(self) -> None:
        conf = self.run_config()
        folder = M.runs_folder() / "t-long"
        with mock.patch.object(M, "REFRESH_EVERY_S", 0.02), M.Folder(folder, conf, self.secrets):
            logins = self.store.logins.all()
            logins["docs"]["expires"] = time.time() + 5
            self.store.logins.file.write(logins)
            ends = time.monotonic() + 10
            while "access-secret-2" not in (folder / "docs.json").read_text() and time.monotonic() < ends:
                time.sleep(0.02)
            self.assertIn("Bearer access-secret-2", (folder / "docs.json").read_text())
        self.assertFalse(folder.exists())

    def test_an_ended_login_leaves_the_server_out(self) -> None:
        self.service.refresh = "another"
        logins = self.store.logins.all()
        logins["docs"]["expires"] = 1
        self.store.logins.file.write(logins)
        for _ in range(2):
            with self.assertLogs(R.log, "WARNING"):
                self.assertNotIn("--mcp-config", self.start())
        self.r.ntfy.assert_called_once_with({"kind": "needs_you"})


class Api(Page):
    service: Service

    def test_signing_in_and_out(self) -> None:
        start_service(self)
        self.ask("POST", "/mcp-servers", {"name": "docs", "type": "http", "url": f"{self.service.url}/mcp"})
        status, got = self.ask("POST", "/mcp-servers/docs/sign-in", {})
        self.assertEqual(status, 200)
        address = approve(self.service, got["link"])
        status, done = self.ask("POST", "/mcp-servers/docs/sign-in/finish", {"address": address})
        self.assertEqual((status, done["sign_in"]["state"]), (200, "signed_in"))
        listed = self.ask("GET", "/mcp-servers")[1]
        self.assertNotIn("secret", json.dumps([got, done, listed]))
        self.assertEqual(D.mask("it is access-secret-1"), "it is [hidden]")
        self.assertEqual(self.ask("DELETE", "/mcp-servers/docs/sign-in")[1]["sign_in"]["state"], "possible")
        self.assertEqual(self.ask("DELETE", "/mcp-servers/docs/sign-in")[0], 409)
        self.assertEqual(self.ask("POST", "/mcp-servers/clear-secrets", {})[0], 409)


# The imported test classes run in their own file.
del Containers, Folders, Page, SignedIn, Base


def load_tests(loader: unittest.TestLoader, tests: Any, pattern: Any) -> unittest.TestSuite:
    """Only the tests written here, not the ones that Runs and Api inherit."""
    out = unittest.TestSuite()
    for case in (SigningIn, Refreshing, Runs, Api):
        out.addTests(case(name) for name in vars(case) if name.startswith("test_"))
    return out


if __name__ == "__main__":
    unittest.main()
