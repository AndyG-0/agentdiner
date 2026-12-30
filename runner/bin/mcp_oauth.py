"""Signing in to remote MCP servers in the browser (OAuth 2.1, as the MCP specification describes). Standard library
only.

The runner is the OAuth client. What a login consists of is in secrets/mcp-oauth.cred (encrypted, vault.py), and a
run's container only ever gets the current access token: refresh tokens and client secrets stay out of it.

The service sends the browser back to an address on `localhost` where nothing listens, because the dashboard has no
HTTPS and the specification allows nothing else. The owner copies that address into the dashboard.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import re
import secrets as random
import threading
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit

import vault as V

log = logging.getLogger("claude-queue")

FILE = "mcp-oauth.cred"  # in secrets/
REDIRECT = "http://localhost:18090/callback"  # nothing listens there
CLIENT_NAME = "claude-queue"
SIGN_IN_S = 600  # how long a started sign-in can be finished
REFRESH_S = 600  # refresh a token that ends sooner than this
RETRY_S = 60  # after a refresh that got no answer
TIMEOUT_S = 15
ANSWER_MAX = 256 * 1024
OLD_KEPT = 5  # replaced access tokens that are still hidden on the dashboard: they may still work
SCOPE = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]{1,200}")
TOKEN = re.compile(r"[\x21-\x7e]{1,16000}")
WORD = re.compile(r"[a-z_]{1,60}")


class Refused(Exception):
    """A sign-in that can't go on, with a message for the owner. It never has a token, a code or an answer in it."""


class NeedsClient(Refused):
    """The service doesn't register clients by itself."""


class Unusable(Exception):
    """No access token can be had now. `rejected`: the service ended the login. `first`: that wasn't known before."""

    def __init__(self, message: str, rejected: bool = False, first: bool = False):
        super().__init__(message)
        self.rejected, self.first = rejected, first


# ---- requests ---------------------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would take a code or token along to another address."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Answer(NamedTuple):
    status: int
    headers: Message
    data: dict  # empty if it isn't a JSON object


def _secure(url: Any) -> bool:
    if not isinstance(url, str) or not url.isprintable() or " " in url:
        return False
    try:
        parts = urlsplit(url)
        return bool(parts.scheme == "https" and parts.hostname and (parts.port or 1) and parts.username is None)
    except ValueError:
        return False


def _ask(url: str, body: bytes | None = None, headers: dict[str, str] | None = None, read: bool = True) -> Answer:
    if not _secure(url):
        raise Refused("The service named an address that isn't HTTPS, so signing in would not be safe.")
    # Not Python's own User-Agent: some services block it.
    sent = {"User-Agent": "mcp-client/1.0", "Accept": "application/json", **(headers or {})}
    request = urllib.request.Request(url, data=body, headers=sent)
    ends = time.monotonic() + TIMEOUT_S
    try:
        try:
            got = urllib.request.build_opener(_NoRedirect).open(request, timeout=TIMEOUT_S)
        except urllib.error.HTTPError as e:
            got = e
        with got:
            text = b""
            while read and (part := got.read1(65536)):
                text += part
                if len(text) > ANSWER_MAX or time.monotonic() > ends:
                    raise OSError("too long")
            status, head = got.status, got.headers
    except (OSError, ValueError, urllib.error.URLError) as e:
        raise ConnectionError(f"{urlsplit(url).hostname} gave no usable answer ({type(e).__name__})") from None
    except Exception as e:  # http.client's own errors
        raise ConnectionError(f"{urlsplit(url).hostname} gave no usable answer ({type(e).__name__})") from None
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    return Answer(status, head, data if isinstance(data, dict) else {})


def _error(answer: Answer) -> str:
    """The error's short name, if it is one."""
    said = answer.data.get("error")
    return said if isinstance(said, str) and WORD.fullmatch(said) else f"HTTP {answer.status}"


# ---- what the service offers ------------------------------------------------------------------------------------
class Service(NamedTuple):
    meta: dict  # the authorization server's
    resource: str
    scopes: list[str]


def _challenge(url: str) -> tuple[int, str]:
    """How the server answers without a login, and its WWW-Authenticate header."""
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": "1"},
        },
    }
    head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    got = _ask(url, json.dumps(hello).encode(), head, read=False)
    return got.status, ", ".join(got.headers.get_all("WWW-Authenticate") or [])


def _parameter(header: str, name: str) -> str:
    found = re.search(rf'(?:^|[\s,]){name}\s*=\s*(?:"([^"]*)"|([^\s,"]+))', header, re.I)
    return (found.group(1) or found.group(2) or "") if found else ""


def _scopes(value: Any) -> list[str]:
    words = value.split() if isinstance(value, str) else value if isinstance(value, list) else []
    return list(dict.fromkeys(w for w in words if isinstance(w, str) and SCOPE.fullmatch(w)))[:200]


def _document(urls: list[str]) -> dict:
    """The first of these that is a JSON object."""
    for url in dict.fromkeys(urls):
        got = _ask(url)
        if got.status == 200 and got.data:
            return got.data
    return {}


def _covers(resource: Any, url: str) -> bool:
    """The metadata is about this server: the same address, or one above it."""
    if not isinstance(resource, str):
        return False
    try:
        a, b = urlsplit(resource), urlsplit(url)
        same = (a.scheme, a.hostname, a.port or 443) == (b.scheme, b.hostname, b.port or 443)
    except ValueError:
        return False
    above = a.path.rstrip("/")
    return same and not a.query and (b.path.rstrip("/") == above or b.path.startswith(f"{above}/"))


def discover(url: str) -> Service:
    if not _secure(url):
        raise Refused("Signing in needs an address that starts with https://.")
    parts = urlsplit(url)
    origin, path = f"{parts.scheme}://{parts.netloc}", parts.path.rstrip("/")
    status, header = _challenge(url)
    named = _parameter(header, "resource_metadata")
    known = f"{origin}/.well-known/oauth-protected-resource"
    about = _document([named] if named else [f"{known}{path}", known])
    if about and not _covers(about.get("resource"), url):
        raise Refused("The server's sign-in information is about another address.")
    issuers = about.get("authorization_servers")
    issuer = issuers[0] if isinstance(issuers, list) and issuers and isinstance(issuers[0], str) else ""
    if not issuer and status < 400:
        raise Refused("This server answers without a sign-in.")
    # Servers from before the resource metadata are their own authorization server.
    meta = _server_metadata(issuer or origin)
    if "S256" not in (meta.get("code_challenge_methods_supported") or []):
        raise Refused("The service doesn't support PKCE (S256), so signing in would not be safe.")
    for field in ("authorization_endpoint", "token_endpoint"):
        if not _secure(meta.get(field)):
            raise Refused("The service named an address that isn't HTTPS, so signing in would not be safe.")
    scopes = _scopes(_parameter(header, "scope")) or _scopes(about.get("scopes_supported"))
    if scopes and "offline_access" in _scopes(meta.get("scopes_supported")):
        scopes = list(dict.fromkeys([*scopes, "offline_access"]))
    return Service(meta, about.get("resource") or f"{origin}{parts.path}", scopes)


def _server_metadata(issuer: str) -> dict:
    if not _secure(issuer):
        raise Refused("The service named an address that isn't HTTPS, so signing in would not be safe.")
    parts = urlsplit(issuer)
    origin, path = f"{parts.scheme}://{parts.netloc}", parts.path.rstrip("/")
    urls = [f"{origin}/.well-known/{kind}{path}" for kind in ("oauth-authorization-server", "openid-configuration")]
    meta = _document([*urls, f"{origin}{path}/.well-known/openid-configuration"])
    if not meta:
        raise Refused("The server doesn't say where to sign in. Use a key in a header, if the service has those.")
    if str(meta.get("issuer")).rstrip("/") != issuer.rstrip("/"):
        raise Refused("The sign-in service's information is about another service.")
    return meta


# ---- the client -------------------------------------------------------------------------------------------------
def _register(meta: dict, scopes: list[str]) -> dict:
    where = meta.get("registration_endpoint")
    if not where:
        raise NeedsClient(
            f"This service doesn't register apps by itself. Make an OAuth app there with the return address {REDIRECT}, "
            "and give its client ID here. A key in a header is often simpler."
        )
    methods = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    wanted = next((m for m in ("none", "client_secret_basic", "client_secret_post") if m in methods), "none")
    body = {
        "client_name": CLIENT_NAME,
        "redirect_uris": [REDIRECT],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": wanted,
        "application_type": "native",
        **({"scope": " ".join(scopes)} if scopes else {}),
    }
    got = _ask(where, json.dumps(body).encode(), {"Content-Type": "application/json"})
    ident, secret = got.data.get("client_id"), got.data.get("client_secret")
    if got.status not in (200, 201) or not isinstance(ident, str) or not ident:
        raise NeedsClient(
            f"The service didn't register this app ({_error(got)}). Make an OAuth app there with the return address "
            f"{REDIRECT}, and give its client ID here."
        )
    method = got.data.get("token_endpoint_auth_method") or wanted
    secret = secret if isinstance(secret, str) else ""
    return {"id": ident, "secret": secret, "method": method if secret else "none", "entered": False}


def _entered(meta: dict, ident: str, secret: str) -> dict:
    methods = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    method = "client_secret_basic" if "client_secret_basic" in methods else "client_secret_post"
    return {"id": ident, "secret": secret, "method": method if secret else "none", "entered": True}


def _post(url: str, client: dict, fields: dict[str, str]) -> Answer:
    head = {"Content-Type": "application/x-www-form-urlencoded"}
    if client["method"] == "client_secret_basic":
        pair = f"{quote_plus(client['id'])}:{quote_plus(client['secret'])}"
        head["Authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
    else:
        fields = {**fields, "client_id": client["id"]}
        if client["secret"]:
            fields["client_secret"] = client["secret"]
    return _ask(url, urlencode(fields).encode(), head)


def _tokens(answer: Answer) -> dict:
    """What to keep of a token answer. Raises ValueError if there is no usable token in it."""
    data = answer.data
    access, refresh = data.get("access_token"), data.get("refresh_token")
    if answer.status != 200 or not isinstance(access, str) or not TOKEN.fullmatch(access):
        raise ValueError(_error(answer))
    if str(data.get("token_type") or "bearer").lower() != "bearer":
        raise ValueError("another kind of token")
    try:
        life = max(0, int(data["expires_in"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        life = 0
    out: dict[str, Any] = {"access": access, "life": life, "expires": time.time() + life if life else None}
    if isinstance(refresh, str) and refresh:
        out["refresh"] = refresh
    if isinstance(data.get("scope"), str):
        out["scopes"] = _scopes(data["scope"])
    return out


# ---- the logins -------------------------------------------------------------------------------------------------
class Logins:
    """Every login, by the server's name. The runner, the chat and the dashboard each have one of these."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.file = V.File(folder / FILE)
        self.started: dict[str, dict] = {}  # sign-ins that wait for the pasted address; only in memory
        self.lock = threading.Lock()  # for `started`
        self._failed: dict[str, float] = {}  # when a refresh last got no answer

    def _changing(self) -> Any:
        return V.locked(self.folder / f".{FILE}.lock")

    def _refreshing(self, name: str) -> Any:
        return V.locked(self.folder / f".{FILE}.{name}.lock")

    def all(self) -> dict[str, dict]:
        return self.file.read()

    def shown(self, login: dict) -> dict:
        """What the page may know about a login."""
        return {
            "state": "again" if login.get("rejected") else "signed_in",
            "service": urlsplit(login["issuer"]).hostname or "",
            "scopes": login["scopes"],
        }

    def start(self, name: str, url: str, scopes: list[str] | None, ident: str, secret: str) -> dict:
        """Begin a sign-in: the link to open, and what it asks for. `scopes` None: what the service proposes."""
        try:
            service = discover(url)
            meta = service.meta
            wanted = service.scopes if scopes is None else scopes
            with self.lock:
                before = self.started.get(name)
            if not before or before["url"] != url:
                before = None
            # Without a client ID: the one of the link that is being replaced, or the one that was entered last time.
            known = before or self.all().get(name)
            if ident:
                client = _entered(meta, ident, secret)
            elif known and known["issuer"] == meta["issuer"] and (before or known["client"]["entered"]):
                client = known["client"]
            else:
                client = _register(meta, service.scopes)
        except ConnectionError as e:
            raise Refused(f"{e}. Try again later.") from None
        verifier, state = random.token_urlsafe(48), random.token_urlsafe(32)
        query = {
            "response_type": "code",
            "client_id": client["id"],
            "redirect_uri": REDIRECT,
            "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": state,
            "resource": service.resource,
            **({"scope": " ".join(wanted)} if wanted else {}),
        }
        with self.lock:
            self.started[name] = {
                "url": url,
                "issuer": meta["issuer"],
                "iss": meta.get("authorization_response_iss_parameter_supported") is True,
                "token_endpoint": meta["token_endpoint"],
                "revocation_endpoint": meta.get("revocation_endpoint"),
                "resource": service.resource,
                "client": client,
                "scopes": wanted,
                "verifier": verifier,
                "state": state,
                "ends": time.monotonic() + SIGN_IN_S,
            }
        where = meta["authorization_endpoint"].partition("#")[0]
        return {
            "link": f"{where}{'&' if '?' in where else '?'}{urlencode(query)}",
            "service": urlsplit(where).hostname or "",
            "scopes": wanted,
            "offered": list(dict.fromkeys([*service.scopes, *wanted])),
        }

    def _claim(self, name: str, url: str, pasted: str) -> tuple[dict, str]:
        """The sign-in that this address belongs to, which can't be used again, and the code in it."""
        pasted = pasted.strip()
        if not pasted.startswith(f"{REDIRECT}?"):
            raise Refused(f"Paste the whole address of the page that didn't load. It starts with {REDIRECT}?")
        try:
            got = {k: v[0] for k, v in parse_qs(urlsplit(pasted).query, max_num_fields=50).items() if len(v) == 1}
        except ValueError:
            got = {}
        with self.lock:
            begun = self.started.get(name)
            if not begun or begun["url"] != url or begun["ends"] < time.monotonic():
                self.started.pop(name, None)
                raise Refused("This sign-in has expired. Press Sign in again.")
            if not hmac.compare_digest(got.get("state", "").encode(), begun["state"].encode()):
                raise Refused("This address belongs to another sign-in. Use the newest link.")
            del self.started[name]
        # Before anything else in the answer is believed: it must come from the service that was asked.
        if (begun["iss"] or "iss" in got) and got.get("iss") != begun["issuer"]:
            raise Refused("The answer came from another service. Press Sign in again.")
        if "error" in got or not got.get("code"):
            said = got.get("error", "")
            raise Refused(f"The service refused: {said if WORD.fullmatch(said) else 'no reason given'}.")
        return begun, got["code"]

    def finish(self, name: str, url: str, pasted: str, now: dt.datetime) -> None:
        begun, code = self._claim(name, url, pasted)
        fields = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "code_verifier": begun["verifier"],
            "resource": begun["resource"],
        }
        try:
            tokens = _tokens(_post(begun["token_endpoint"], begun["client"], fields))
        except ConnectionError as e:
            raise Refused(f"{e}. Press Sign in again.") from None
        except ValueError as e:
            raise Refused(f"The service gave no access ({e}). Press Sign in again.") from None
        kept = ("url", "issuer", "token_endpoint", "revocation_endpoint", "resource", "client", "scopes")
        with self._changing():
            logins = self.all()
            logins[name] = {**{k: begun[k] for k in kept}, "refresh": "", **tokens, "at": now.isoformat(), "old": []}
            self.file.write(logins)

    def drop(self, name: str, revoke: bool = True) -> bool:
        """Forget a login, and tell the service if it can be told."""
        with self.lock:
            self.started.pop(name, None)
        with self._changing():
            logins = self.all()
            login = logins.pop(name, None)
            if login is None:
                return False
            self.file.write(logins)
        where = login.get("revocation_endpoint")
        if revoke and where:
            kind = "refresh" if login["refresh"] else "access"
            try:
                _post(where, login["client"], {"token": login[kind], "token_type_hint": f"{kind}_token"})
            except (ConnectionError, Refused) as e:
                log.warning("the login for %s was not revoked: %s", name, e)
        return True

    # ---- for a run --------------------------------------------------------------------------------------------
    @staticmethod
    def _fresh(login: dict) -> bool:
        """A service whose tokens last only minutes would otherwise be asked all the time."""
        return login["expires"] is None or login["expires"] - time.time() > min(REFRESH_S, login["life"] / 3)

    @staticmethod
    def _alive(login: dict) -> bool:
        return login["expires"] is None or login["expires"] > time.time()

    def _login(self, name: str, url: str) -> dict:
        login = self.all().get(name)
        if not login or login["url"] != url:  # a token never goes to another address
            raise Unusable("not signed in")
        if login.get("rejected"):
            raise Unusable("the service ended the login: sign in again", rejected=True)
        return login

    def token(self, name: str, url: str) -> str:
        """An access token for this server, refreshed if it ends soon. Raises Unusable."""
        login = self._login(name, url)
        if self._fresh(login) or (self._alive(login) and self._waits(name)):
            return login["access"]
        with self._refreshing(name):
            login = self._login(name, url)  # another process may have done it by now
            return login["access"] if self._fresh(login) else self._refresh(name, url, login)

    def _waits(self, name: str) -> bool:
        return time.monotonic() - self._failed.get(name, float("-inf")) < RETRY_S

    def _refresh(self, name: str, url: str, login: dict) -> str:
        if not login["refresh"]:
            if self._alive(login):
                return login["access"]
            return self._reject(name, login)
        fields = {"grant_type": "refresh_token", "refresh_token": login["refresh"], "resource": login["resource"]}
        try:
            answer = _post(login["token_endpoint"], login["client"], fields)
            if answer.status in (400, 401) and _error(answer) in (
                "invalid_grant",
                "invalid_client",
                "unauthorized_client",
            ):
                return self._reject(name, login)
            tokens = _tokens(answer)
        except (ConnectionError, Refused, ValueError) as e:
            self._failed[name] = time.monotonic()
            log.warning("the login for %s was not refreshed: %s", name, e)
            if self._alive(login):
                return login["access"]
            raise Unusable(f"no new access token: {e}") from None
        self._failed.pop(name, None)
        new = {**login, **tokens, "old": [login["access"], *login["old"]][:OLD_KEPT]}
        try:
            self._replace(name, login, new)
        except (V.Problem, OSError) as e:  # this run can still use it, but the next refresh may be refused
            log.error("the new login for %s was not saved: %s", name, e)
        return tokens["access"]

    def _reject(self, name: str, login: dict) -> str:
        first = self._replace(name, login, {**login, "rejected": True})
        raise Unusable("the service ended the login: sign in again", rejected=True, first=first)

    def _replace(self, name: str, old: dict, new: dict) -> bool:
        """Save `new`, unless the owner signed out or in again meanwhile."""
        with self._changing():
            logins = self.all()
            if logins.get(name) != old:
                return False
            self.file.write({**logins, name: new})
            return True


def texts(logins: dict[str, dict]) -> list[str]:
    """Everything secret in the logins."""
    out = []
    for login in logins.values():
        out += [login["access"], login["refresh"], login["client"]["secret"], *login["old"]]
    return [t for t in out if t]
