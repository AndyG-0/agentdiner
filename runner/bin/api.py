"""The dashboard's HTTP API, version 1: /api/v1. Standard library only.

One table (ROUTES) names every endpoint and the scope it needs; openapi.json describes them, and a test compares the
two. Two kinds of caller:
  * The owner, signed in with the password: may do everything.
  * A read-only token made by the owner, for a script or a widget: may use only the routes whose scope it has. A route
    that isn't given a read scope needs the owner, so a new one is closed until somebody opens it.

dashboard.py keeps the web server, the Host check and the sign-in. Everything a route returns goes through mask(),
except the answers that have to carry a token or a join code, and the MCP servers' settings and sign-in links: they never include a
secret value, a hidden part of a setting would be saved back, and a link would not work with one.
"""

from __future__ import annotations

import datetime as dt
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import dashboard_metrics
import dashboard_tasks as T
import mcp_servers as M

if TYPE_CHECKING:
    import dashboard as D

log = logging.getLogger("agent-dashboard")

PREFIX = "/api/v1"
SPEC_FILE = Path(__file__).resolve().with_name("openapi.json")
TOKENS_FILE = "api-tokens.json"
TOKENS_MAX = 50
BODY_MAX = 256 * 1024  # bytes: a task or message of 60,000 characters fits
SMALL_BODY_MAX = 9999  # for a request without a sign-in

PUBLIC, OWNER = "public", "owner"
SCOPES = {
    "status:read": "What the runner is doing, its limits, and recent results.",
    "tasks:read": "Tasks and their messages.",
    "prs:read": "The bot's open PRs.",
    "logs:read": "The activity of a run.",
}
# What GET /status leaves out for a token without this scope.
STATUS_PARTS = {"tasks:read": ("queue", "queue_at", "tasks", "blocked"), "prs:read": ("prs",)}

ERROR_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "too_large",
    421: "wrong_host",
    429: "rate_limited",
    500: "failed",
}
TOKEN = re.compile(r"cqt_([0-9a-f]{8})_[0-9a-f]{64}")
PARAMS = {
    "n": r"[0-9]{1,15}",
    "date": r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
    "run": r"[A-Za-z0-9][A-Za-z0-9._-]{0,150}",
    "owner": r"[A-Za-z0-9._-]{1,100}",
    "repo": r"[A-Za-z0-9._-]{1,100}",
    "action": r"[a-z-]{1,30}",
    "id": r"[0-9a-f]{8}",
    "name": r"[a-z0-9-]{1,40}",
}


def error(status: int, message: str) -> dict:
    return {"error": {"code": ERROR_CODES.get(status, "failed"), "message": message}}


# ---- tokens -----------------------------------------------------------------------------------------------------
class Tokens:
    """Read-only tokens for scripts. Only a keyed hash of each is stored. The key comes from the password, so changing
    the password ends them all, as it does the sign-ins."""

    def __init__(self, path: Path, sign: Callable[[str], str]):
        self.path, self.sign = path, sign
        self.key = sign("api-tokens")[:16]
        self.lock = threading.Lock()

    def _load(self) -> dict[str, dict]:
        try:
            got = json.loads(self.path.read_text())
            return dict(got["tokens"]) if got["key"] == self.key else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise RuntimeError(f"state/{self.path.name} can't be read ({type(e).__name__})") from None

    def _save(self, tokens: dict[str, dict]) -> None:
        tmp = self.path.with_name(f"{self.path.name}.tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump({"key": self.key, "tokens": tokens}, f, indent=1)
        tmp.replace(self.path)

    @staticmethod
    def _shown(ident: str, rec: dict) -> dict:
        return {"id": ident, **{k: rec[k] for k in ("name", "scopes", "created", "last_used")}}

    def listing(self) -> list[dict]:
        with self.lock:
            return [self._shown(i, r) for i, r in sorted(self._load().items(), key=lambda t: t[1]["created"])]

    def create(self, name: Any, scopes: Any, now: dt.datetime) -> dict:
        """A new token with its text, which is never shown again."""
        name = " ".join(name.split()) if isinstance(name, str) else ""
        if not 0 < len(name) <= 60:
            raise T.Refused("Give the token a name of up to 60 characters.", 400)
        if not isinstance(scopes, list) or not scopes or not all(isinstance(s, str) and s in SCOPES for s in scopes):
            raise T.Refused(f"Choose at least one scope: {', '.join(SCOPES)}.", 400)
        with self.lock:
            tokens = self._load()
            if len(tokens) >= TOKENS_MAX:
                raise T.Refused(f"There are {TOKENS_MAX} tokens already. Revoke one first.")
            ident = secrets.token_hex(4)
            while ident in tokens:
                ident = secrets.token_hex(4)
            text = f"cqt_{ident}_{secrets.token_hex(32)}"
            tokens[ident] = {
                "name": name,
                "scopes": [s for s in SCOPES if s in scopes],
                "hash": self.sign(f"api-token {text}"),
                "created": now.isoformat(timespec="seconds"),
                "last_used": None,
            }
            self._save(tokens)
            return {**self._shown(ident, tokens[ident]), "token": text}

    def revoke(self, ident: str) -> None:
        with self.lock:
            tokens = self._load()
            if not tokens.pop(ident, None):
                raise T.Refused("There is no such token.", 404)
            self._save(tokens)

    def scopes(self, token: str, now: dt.datetime) -> frozenset[str] | None:
        """What this token may read, or None if it isn't valid."""
        found = TOKEN.fullmatch(token)
        if not found:
            return None
        with self.lock:
            tokens = self._load()
            rec = tokens.get(found.group(1))
            if not rec or not hmac.compare_digest(rec["hash"], self.sign(f"api-token {token}")):
                return None
            if rec["last_used"] != f"{now:%Y-%m-%d}":  # to the day, so that reading doesn't mean writing
                rec["last_used"] = f"{now:%Y-%m-%d}"
                try:
                    self._save(tokens)
                except OSError as e:
                    log.warning("use of token %s not recorded: %s", found.group(1), e)
            return frozenset(rec["scopes"]) & SCOPES.keys()


# ---- requests ---------------------------------------------------------------------------------------------------
@dataclass
class Call:
    """One request, after its checks."""

    api: API
    dash: D.Dashboard
    params: dict[str, str]
    query: dict[str, str]
    address: str
    now: dt.datetime
    scopes: frozenset[str] = frozenset()
    data: dict = field(default_factory=dict)

    @property
    def number(self) -> int:
        return int(self.params["n"])

    @property
    def pr(self) -> tuple[str, int]:
        return f"{self.params['owner']}/{self.params['repo']}", self.number


@dataclass
class Reply:
    status: int
    data: dict
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Route:
    method: str
    path: str  # below PREFIX, with {names} from PARAMS
    scope: str
    work: Callable[[Call], dict]
    status: int = 200
    raw: bool = False  # not masked: a fixed file, or an answer that masking would break

    def match(self, path: str) -> dict[str, str] | None:
        pattern = re.sub(r"\{(\w+)\}", lambda m: f"(?P<{m.group(1)}>{PARAMS[m.group(1)]})", self.path)
        found = re.fullmatch(pattern, path)
        return found.groupdict() if found else None


class API:
    def __init__(self, auth: D.Auth, tokens: Tokens, mcp: M.Store, mask: Callable[[Any], Any]):
        self.auth, self.tokens, self.mcp, self.mask = auth, tokens, mcp, mask
        self.spec = json.loads(SPEC_FILE.read_text())

    def handle(
        self,
        dash: D.Dashboard,
        method: str,
        target: str,
        headers: Message,
        read: Callable[[int], bytes],
        address: str,
    ) -> Reply:
        """Answer one request. The caller has checked its Host. `read` gives that many bytes of the body."""
        try:
            return self._handle(dash, method, target, headers, read, address)
        except (T.Refused, M.Refused) as e:
            return Reply(e.code, error(e.code, self.mask(str(e))))
        except Exception as e:  # a failed request is an answer, not a dropped connection
            log.exception("%s %s failed", method, urlsplit(target).path)
            return Reply(500, error(500, f"That didn't work: {self.mask(str(e))}"))

    def _handle(
        self,
        dash: D.Dashboard,
        method: str,
        target: str,
        headers: Message,
        read: Callable[[int], bytes],
        address: str,
    ) -> Reply:
        url = urlsplit(target)
        path = url.path.removeprefix(PREFIX)
        found = [(r, p) for r in ROUTES if (p := r.match(path)) is not None]
        if not found:
            raise T.Refused("Not found.", 404)
        route, params = next(((r, p) for r, p in found if r.method == method), (None, {}))
        if not route:
            allowed = ", ".join(sorted({r.method for r, _ in found}))
            return Reply(405, error(405, f"Use {allowed} here."), {"Allow": allowed})
        if method != "GET" and headers.get("Origin") != f"http://{(headers.get('Host') or '').lower()}":
            raise T.Refused("Wrong origin.", 403)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        call = Call(self, dash, params, query, address, dt.datetime.now(dt.UTC))
        if route.scope != PUBLIC:
            call.scopes = self.allowed(route.scope, headers, call.now)
        if method != "GET":
            call.data = self.body(headers, read, SMALL_BODY_MAX if route.scope == PUBLIC else BODY_MAX)
        data = route.work(call)
        if method != "GET" and route.scope == OWNER and call.data.get("action") != "seen":
            log.info("%s %s from %s", method, url.path, address)
        return Reply(route.status, data if route.raw else self.mask(data))

    def allowed(self, scope: str, headers: Message, now: dt.datetime) -> frozenset[str]:
        """The caller's scopes, if they include this one."""
        scheme, _, token = (headers.get("Authorization") or "").partition(" ")
        if scheme != "Bearer":
            raise T.Refused("Sign in first.", 401)
        if self.auth.valid(token, now.timestamp()):
            return frozenset({OWNER, *SCOPES})
        scopes = self.tokens.scopes(token, now)
        if scopes is None:
            raise T.Refused("Sign in first.", 401)
        if scope not in scopes:
            needs = "the owner's sign-in" if scope == OWNER else f"the scope {scope}"
            raise T.Refused(f"This token can't do that: it needs {needs}.", 403)
        return scopes

    @staticmethod
    def body(headers: Message, read: Callable[[int], bytes], limit: int) -> dict:
        """The JSON object in the body. No body is an empty object."""
        length = headers.get("Content-Length") or "0"
        if not re.fullmatch(r"[0-9]{1,15}", length) or headers.get("Transfer-Encoding"):
            raise T.Refused("Bad request.", 400)
        if int(length) > limit:
            raise T.Refused("That is too long.", 413)
        if not int(length):
            return {}
        if headers.get("Content-Type") != "application/json":
            raise T.Refused("Send JSON, with Content-Type: application/json.", 400)
        try:
            data = json.loads(read(int(length)))
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise T.Refused("Send a JSON object.", 400)
        return data


# ---- what each route does ---------------------------------------------------------------------------------------
def get_spec(call: Call) -> dict:
    return call.api.spec


def sign_in(call: Call) -> dict:
    try:
        token = call.api.auth.login(str(call.data.get("password") or ""), call.address, time.time())
    except PermissionError:
        raise T.Refused("Too many wrong passwords. Wait 15 minutes.", 429) from None
    if not token:
        log.warning("wrong password from %s", call.address)
        raise T.Refused("Wrong password.", 401)
    log.info("sign-in from %s", call.address)
    return {"token": token}


def get_status(call: Call) -> dict:
    out = call.dash.snapshot(call.now)
    for scope, parts in STATUS_PARTS.items():
        if scope not in call.scopes:
            out = {k: v for k, v in out.items() if k not in parts}
    return out


def get_metrics(call: Call) -> dict:
    days = call.query.get("days", "30")
    if days not in map(str, dashboard_metrics.DAYS):
        raise T.Refused(f"`days` must be one of {', '.join(map(str, dashboard_metrics.DAYS))}.", 400)
    window = call.dash.cfg["window"]
    zone = (window.get("reset") or "UTC").split()[-1]
    dash = call.dash
    return dashboard_metrics.Report(dash.state, call.now, int(days), zone, window.get("hours", 0), dash.task_url).data()


def runner_action(call: Call) -> dict:
    try:
        return {"message": call.dash.act(call.params["action"].replace("-", "_"), call.now)}
    except ValueError:
        raise T.Refused("No such action.", 404) from None


def cli_action(call: Call) -> dict:
    try:
        action = call.params["action"].replace("-", "_")
        return {"message": call.dash.cli_act(call.params["name"], action, call.now)}
    except ValueError:
        raise T.Refused("No such CLI or action.", 404) from None


def one_runner_action(call: Call) -> dict:
    try:
        return {"message": call.dash.runner_act(call.params["name"], call.params["action"], call.now)}
    except ValueError:
        raise T.Refused("No such runner or action.", 404) from None


def add_runner(call: Call) -> dict:
    return call.dash.add_runner(call.data.get("name"))


def order_runners(call: Call) -> dict:
    return {"message": call.dash.order_runners(call.data.get("order", ""))}


def remove_runner(call: Call) -> dict:
    return {"message": call.dash.remove_runner(call.params["name"])}


def list_tasks(call: Call) -> dict:
    return call.dash.tasks(call.query.get("state", ""), call.query.get("q", "")[:200])


def create_task(call: Call) -> dict:
    return call.dash.create_task(call.data, call.now)


def get_task(call: Call) -> dict:
    return call.dash.task(call.dash.local_desk(), call.number, call.now)


def edit_task(call: Call) -> dict:
    return call.dash.act_on_task(call.number, "edit", call.data, call.now)


def task_action(call: Call) -> dict:
    action = call.data.get("action")
    if not isinstance(action, str) or action in ("comment", "edit"):  # they have their own routes
        raise T.Refused("Bad request.", 400)
    return call.dash.act_on_task(call.number, action, call.data, call.now)


def decide_address(call: Call) -> dict:
    return call.dash.decide_address(call.number, call.data, call.now)


def triage_tasks(call: Call) -> dict:
    return {"message": call.dash.writable_desk().triage(call.data)}


def list_messages(call: Call) -> dict:
    return call.dash.local_desk().messages(call.number, call.query.get("after", ""), call.now)


def send_message(call: Call) -> dict:
    return call.dash.act_on_task(call.number, "comment", call.data, call.now)


def get_forms(call: Call) -> dict:
    return call.dash.local_desk().form()


def get_activity(call: Call) -> dict:
    offset = call.query.get("offset", "")
    feed = call.dash.feed(
        f"{call.params['date']}/{call.params['run']}",
        int(offset) if re.fullmatch(r"[0-9]{1,15}", offset) else None,
        call.query.get("id", ""),
    )
    if not feed:
        raise T.Refused("No activity log for this run.", 404)
    return feed


def list_prs(call: Call) -> dict:
    return {"prs": call.dash.local_desk().pr_listing()}


def get_pr(call: Call) -> dict:
    return call.dash.pr(call.dash.local_desk(), *call.pr)


def pr_action(call: Call) -> dict:
    repo, number = call.pr
    return call.dash.act_on_pr({**call.data, "repo": repo, "number": number})


def list_rules(call: Call) -> dict:
    return call.dash.local_desk().rules()


def add_rule(call: Call) -> dict:
    return call.dash.add_rule(call.data)


def list_tokens(call: Call) -> dict:
    return {"tokens": call.api.tokens.listing(), "scopes": SCOPES}


def create_token(call: Call) -> dict:
    return call.api.tokens.create(call.data.get("name"), call.data.get("scopes"), call.now)


def revoke_token(call: Call) -> dict:
    call.api.tokens.revoke(call.params["id"])
    return {"message": "Revoked."}


def list_mcp_servers(call: Call) -> dict:
    servers, problem = call.api.mcp.overview()
    return {"servers": servers, "repos": call.dash.repos(), "problem": problem}


def add_mcp_server(call: Call) -> dict:
    return call.api.mcp.create(call.data, call.now)


def edit_mcp_server(call: Call) -> dict:
    return call.api.mcp.change(call.params["name"], call.data, call.now)


def remove_mcp_server(call: Call) -> dict:
    call.api.mcp.remove(call.params["name"])
    return {"message": "Removed."}


def clear_mcp_secrets(call: Call) -> dict:
    call.api.mcp.clear_unreadable()
    return {"message": "Cleared. Enter the secrets and sign in again."}


def start_mcp_sign_in(call: Call) -> dict:
    return call.api.mcp.sign_in(call.params["name"], call.data)


def finish_mcp_sign_in(call: Call) -> dict:
    return call.api.mcp.finish_sign_in(call.params["name"], call.data, call.now)


def end_mcp_sign_in(call: Call) -> dict:
    return call.api.mcp.sign_out(call.params["name"])


ROUTES = (
    Route("GET", "/openapi.json", PUBLIC, get_spec, raw=True),
    Route("POST", "/session", PUBLIC, sign_in, raw=True),
    Route("GET", "/status", "status:read", get_status),
    Route("GET", "/metrics", "status:read", get_metrics),
    Route("POST", "/runner/{action}", OWNER, runner_action),
    Route("POST", "/clis/{name}/{action}", OWNER, cli_action),
    Route("POST", "/runners", OWNER, add_runner, status=201, raw=True),
    Route("PATCH", "/runners", OWNER, order_runners),
    Route("DELETE", "/runners/{name}", OWNER, remove_runner),
    Route("POST", "/runners/{name}/{action}", OWNER, one_runner_action),
    Route("GET", "/tasks", "tasks:read", list_tasks),
    Route("POST", "/tasks", OWNER, create_task, status=201),
    Route("POST", "/tasks/triage", OWNER, triage_tasks),
    Route("GET", "/tasks/{n}", "tasks:read", get_task),
    Route("PATCH", "/tasks/{n}", OWNER, edit_task),
    Route("POST", "/tasks/{n}/actions", OWNER, task_action),
    Route("POST", "/tasks/{n}/addresses", OWNER, decide_address),
    Route("GET", "/tasks/{n}/messages", "tasks:read", list_messages),
    Route("POST", "/tasks/{n}/messages", OWNER, send_message, status=201),
    Route("GET", "/forms", "tasks:read", get_forms),
    Route("GET", "/runs/{date}/{run}/activity", "logs:read", get_activity),
    Route("GET", "/prs", "prs:read", list_prs),
    Route("GET", "/prs/{owner}/{repo}/{n}", "prs:read", get_pr),
    Route("POST", "/prs/{owner}/{repo}/{n}/actions", OWNER, pr_action),
    Route("GET", "/egress/rules", OWNER, list_rules),
    Route("POST", "/egress/rules", OWNER, add_rule),
    Route("GET", "/tokens", OWNER, list_tokens),
    Route("POST", "/tokens", OWNER, create_token, status=201, raw=True),
    Route("DELETE", "/tokens/{id}", OWNER, revoke_token),
    Route("GET", "/mcp-servers", OWNER, list_mcp_servers, raw=True),
    Route("POST", "/mcp-servers", OWNER, add_mcp_server, status=201, raw=True),
    Route("PATCH", "/mcp-servers/{name}", OWNER, edit_mcp_server, raw=True),
    Route("DELETE", "/mcp-servers/{name}", OWNER, remove_mcp_server),
    Route("POST", "/mcp-servers/clear-secrets", OWNER, clear_mcp_secrets),
    Route("POST", "/mcp-servers/{name}/sign-in", OWNER, start_mcp_sign_in, raw=True),
    Route("DELETE", "/mcp-servers/{name}/sign-in", OWNER, end_mcp_sign_in, raw=True),
    Route("POST", "/mcp-servers/{name}/sign-in/finish", OWNER, finish_mcp_sign_in, raw=True),
)
