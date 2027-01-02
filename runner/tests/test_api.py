"""Tests for runner/bin/api.py: every route's scope, the read-only tokens, the request checks, and openapi.json."""

import datetime as dt
import http.client
import json
import re
import stat
from typing import Any
from unittest import mock

from test_dashboard import GH_TOKEN, PASSWORD, D, Online, says
from test_dashboard_tasks import Local, PRs, T

A = D.A
SPEC = json.loads(A.SPEC_FILE.read_text())


def problems(value: Any, schema: dict, at: str = "$") -> list[str]:
    """Where `value` differs from `schema`: the part of JSON Schema that openapi.json uses."""
    if "$ref" in schema:
        return problems(value, SPEC["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]], at)
    if "anyOf" in schema:
        tried = [problems(value, s, at) for s in schema["anyOf"]]
        return [] if [] in tried else [p for t in tried for p in t]
    kinds = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
    names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
    if value is None and "null" in names:
        return []
    good = [n for n in names if n != "null" and isinstance(value, kinds[n])]  # type: ignore[arg-type]
    if not good or (isinstance(value, bool) and "boolean" not in names):
        return [f"{at}: {value!r} is not {names}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{at}: {value!r} is not one of {schema['enum']}"]
    out = []
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            out.append(f"{at}: {len(value)} items")
        for i, v in enumerate(value):
            out += problems(v, schema["items"], f"{at}[{i}]")
    if isinstance(value, dict):
        known, more = schema.get("properties", {}), schema.get("additionalProperties", True)
        out += [f"{at}.{k} is missing" for k in schema.get("required", []) if k not in value]
        for k, v in value.items():
            if k in known:
                out += problems(v, known[k], f"{at}.{k}")
            elif more is False:
                out.append(f"{at}.{k} is not documented")
            elif isinstance(more, dict):
                out += problems(v, more, f"{at}.{k}")
    return out


class V1(Online):
    def setUp(self) -> None:
        super().setUp()
        self.owner = self.login()

    def send(self, method: str, path: str, body: Any = None, token: str = "", **headers: Any) -> tuple[int, dict]:
        """A request, whose answer must be what openapi.json says. A header given as None is left out."""
        send = {"Authorization": f"Bearer {token}" if token else None, "Origin": f"http://127.0.0.1:{self.port}"}
        send |= {"Content-Type": "application/json"} if body is not None else {}
        send |= {k.replace("_", "-"): v for k, v in headers.items()}
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            data = None if body is None else body if isinstance(body, str) else json.dumps(body)
            conn.request(method, A.PREFIX + path, data, {k: v for k, v in send.items() if v is not None})
            res = conn.getresponse()
            status, got = res.status, json.loads(res.read())
        finally:
            conn.close()
        route = next((r for r in A.ROUTES if r.method == method and r.match(path.partition("?")[0]) is not None), None)
        schema: dict = {"$ref": "#/components/schemas/Error"}
        if status < 400:
            assert route
            said = SPEC["paths"][route.path][method.lower()]["responses"]
            self.assertIn(str(status), said, path)
            schema = said[str(status)]["content"]["application/json"]["schema"]
        self.assertEqual(problems(got, schema), [], (method, path))
        return status, got

    def ask(self, method: str, path: str, body: Any = None, **headers: Any) -> tuple[int, dict]:
        return self.send(method, path, body, self.owner, **headers)

    def token(self, *scopes: str) -> str:
        status, got = self.ask("POST", "/tokens", {"name": "widget", "scopes": list(scopes)})
        self.assertEqual(status, 201, got)
        return got["token"]


class Table(V1):
    EXAMPLE = {
        "n": "7",
        "date": "2026-12-25",
        "run": "i1",
        "owner": "a",
        "repo": "b",
        "action": "run",
        "id": "0" * 8,
        "name": "x",
    }

    def path(self, route: Any) -> str:
        return re.sub(r"\{(\w+)\}", lambda m: self.EXAMPLE[m.group(1)], route.path)

    def test_the_file_describes_exactly_these_routes(self) -> None:
        said = {(m.upper(), p): op for p, ops in SPEC["paths"].items() for m, op in ops.items()}
        self.assertEqual(set(said), {(r.method, r.path) for r in A.ROUTES})
        self.assertEqual(len({op["operationId"] for op in said.values()}), len(A.ROUTES))
        for r in A.ROUTES:
            op = said[r.method, r.path]
            self.assertEqual((op["x-scope"], op.get("security") == []), (r.scope, r.scope == A.PUBLIC), r)
            self.assertIn(str(r.status), op["responses"])
            named = [p["name"] for p in op.get("parameters", []) if p["in"] == "path"]
            self.assertEqual(named, re.findall(r"\{(\w+)\}", r.path))
        schemas = SPEC["components"]["schemas"]
        for name in re.findall(r"#/components/schemas/(\w+)", json.dumps(SPEC)):
            self.assertIn(name, schemas)
        self.assertEqual(schemas["Scope"]["enum"], list(A.SCOPES))
        self.assertEqual(
            schemas["Error"]["properties"]["error"]["properties"]["code"]["enum"], [*A.ERROR_CODES.values()]
        )

    def test_the_buttons_of_a_cli(self) -> None:
        self.assertEqual(self.ask("POST", "/clis/claude/pause")[0], 200)
        self.assertTrue((self.home / "state/pause-claude").exists())
        self.assertEqual(self.ask("GET", "/status")[1]["clis"][0]["name"], "claude")
        self.assertEqual(self.ask("POST", "/clis/claude/resume")[0], 200)
        self.assertFalse((self.home / "state/pause-claude").exists())
        self.assertEqual(self.ask("POST", "/clis/claude/clear-cooldown")[0], 200)
        self.assertEqual(self.ask("GET", "/status")[1]["clis"][0]["tests"][0]["state"], "untested")
        with mock.patch.object(self.dash, "start_service") as start:
            self.assertEqual(self.ask("POST", "/clis/claude/test")[0], 200)
        start.assert_called_once()
        self.assertEqual(self.ask("GET", "/status")[1]["clis"][0]["tests"][0]["state"], "waiting")
        self.assertEqual(self.ask("POST", "/clis/claude/turn-off")[0], 409)  # the only one
        self.assertEqual(self.ask("POST", "/clis/claude/turn-on")[0], 200)
        self.assertTrue(self.ask("GET", "/status")[1]["clis"][0]["switched"])
        self.assertEqual(self.ask("POST", "/clis/claude/use-config")[0], 200)
        shown = self.ask("GET", "/status")[1]["clis"][0]
        self.assertEqual((shown["work"], shown["note"]), (None, ""))
        setup = D.clis.routing.Setup("claude", work=("lint-fix",))
        with mock.patch.object(D.clis.routing, "setups", return_value={"claude": setup}):
            self.assertIn("some tasks may wait", self.dash.cli_note("claude"))
        for path in ("/clis/nope/pause", "/clis/claude/boil"):
            self.assertEqual(self.ask("POST", path)[0], 404)

    def test_runners_are_added_ordered_and_removed(self) -> None:
        import admin

        state = self.home / "state"
        (self.home / "local.toml").write_text('[hub]\nhost = "127.0.0.1"\nport = 18090\n')

        def systemctl(_: object, *args: str) -> str:
            if args[0] == "restart":
                (state / "hub").mkdir(exist_ok=True)
                admin.H.Hub(state).listening.touch()
            return ""

        with (
            mock.patch.object(admin.Server, "systemctl", systemctl),
            mock.patch.object(admin.Server, "install_units"),
            mock.patch.object(admin.H.Hub, "fingerprint", return_value="ab" * 32),
        ):
            self.assertEqual(self.ask("POST", "/runners", {"name": "Big PC"})[0], 409)
            self.assertEqual(self.ask("POST", "/runners", {"name": 5})[0], 400)
            status, got = self.ask("POST", "/runners", {"name": "big-pc"})
        self.assertEqual((status, got["name"]), (201, "big-pc"), got)
        self.assertTrue(got["code"].startswith("cqj_"), "the code must not be masked")
        (state / "hub/runners.json").write_text('{"big-pc": {"hash": "x"}}')  # it has joined
        for order in (["local"], ["local", "local"], ["local", "nas"], "local", [["local"], "big-pc"]):
            self.assertEqual(self.ask("PATCH", "/runners", {"order": order})[0], 409, order)
        for order in (["local", "big-pc"], ["big-pc", "local"]):
            self.assertEqual(self.ask("PATCH", "/runners", {"order": order})[0], 200)
            got = self.ask("GET", "/status")[1]
            self.assertEqual(([r["name"] for r in got["runners"]], got["runner_order_set"]), (order, True))
        self.assertEqual(self.ask("PATCH", "/runners", {"order": None})[0], 200)
        self.assertFalse(self.ask("GET", "/status")[1]["runner_order_set"])
        self.assertEqual(self.ask("DELETE", "/runners/big-pc")[0], 200)
        for name in ("big-pc", "local"):
            self.assertEqual(self.ask("DELETE", f"/runners/{name}")[0], 404)

    def test_the_buttons_of_a_runner(self) -> None:
        self.assertEqual(
            self.ask("GET", "/status")[1]["runners"],
            [{"name": "local", "state": "ready", "reason": "", "seen": "", "task": None, "problems": []}],
        )
        hub = self.home / "state/hub"
        (hub / "seen").mkdir(parents=True)
        (hub / "runners.json").write_text('{"big-pc": {"hash": "x"}}')
        self.assertEqual(self.ask("POST", "/runners/local/pause")[0], 200)
        said = {r["name"]: r["state"] for r in self.ask("GET", "/status")[1]["runners"]}
        self.assertEqual(said, {"big-pc": "offline", "local": "paused"})
        with mock.patch.object(self.dash, "start_service") as start:
            self.assertEqual(self.ask("POST", "/runners/local/resume")[0], 200)
        start.assert_called_once()
        self.assertFalse((self.home / "state/pause-runner-local").exists())
        for path in ("/runners/nope/pause", "/runners/local/burn"):
            self.assertEqual(self.ask("POST", path)[0], 404)

    def test_nothing_is_open_by_accident(self) -> None:
        public = {(r.method, r.path) for r in A.ROUTES if r.scope == A.PUBLIC}
        self.assertEqual(public, {("GET", "/openapi.json"), ("POST", "/session")})
        for r in A.ROUTES:
            self.assertIn(r.scope, {A.PUBLIC, A.OWNER, *A.SCOPES}, r)
            if r.method != "GET":
                self.assertIn(r.scope, (A.PUBLIC, A.OWNER), r)

    def test_every_route_checks_its_scope(self) -> None:
        tokens = {s: self.token(s) for s in A.SCOPES}
        with mock.patch.object(self.dash, "start_service") as start:
            for r in A.ROUTES:
                if r.scope == A.PUBLIC:
                    continue
                path = self.path(r)
                body: dict | None = None if r.method == "GET" else {}
                for bad in ("", "x", "1.2.3", "cqt_00000000_" + "0" * 64):
                    self.assertEqual(self.send(r.method, path, body, bad)[0], 401, (r, bad))
                for scope, token in tokens.items():
                    status = self.send(r.method, path, body, token)[0]
                    (self.assertNotIn if scope == r.scope else self.assertIn)(status, (401, 403), (r, scope))
            start.assert_not_called()
        self.assertEqual(len(self.ask("GET", "/tokens")[1]["tokens"]), len(A.SCOPES))

    def test_writes_need_the_pages_own_origin(self) -> None:
        for r in A.ROUTES:
            if r.method != "GET":
                for origin in ("http://evil.example", "null", None):
                    self.assertEqual(self.ask(r.method, self.path(r), {}, Origin=origin)[0], 403, (r, origin))

    def test_other_hosts_methods_and_paths(self) -> None:
        status, got = self.ask("GET", "/status", Host="evil.example")
        self.assertEqual((status, got["error"]["code"]), (421, "wrong_host"))
        for method in ("PATCH", "DELETE"):
            self.assertEqual(self.ask(method, "/status", {}, Host="evil.example")[0], 421)
        self.assertEqual(self.ask("DELETE", "/status")[0], 405)
        for path in (
            "/",
            "/nothing",
            "/tasks/",
            "/tasks/x",
            "/tasks/1%20or%201",
            "/tasks/" + "9" * 30,
            "/prs/../..//1",
        ):
            self.assertEqual(self.ask("GET", path)[0], 404, path)
        for path in ("/runs/2026-12-25/../activity", "/runs/2026-12-25/..%2f..%2fsecrets/activity"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)

    def test_bad_bodies(self) -> None:
        for body, headers, status in (
            ("nonsense", {}, 400),
            ("[]", {}, 400),
            ("{}", {"Content_Type": "text/plain"}, 400),
            ({"x": "y" * A.BODY_MAX}, {}, 413),
        ):
            self.assertEqual(self.ask("POST", "/tasks", body, **headers)[0], status, str(body)[:20])
        self.assertEqual(self.send("POST", "/session", {"password": "x" * A.SMALL_BODY_MAX})[0], 413)

    def test_a_failure_is_an_answer(self) -> None:
        with (
            mock.patch.object(self.dash, "start_service", side_effect=RuntimeError(f"no bus {GH_TOKEN}")),
            self.assertLogs("agent-dashboard", "ERROR"),
        ):
            status, got = self.ask("POST", "/runner/run")
        self.assertEqual((status, got["error"]["message"]), (500, "That didn't work: no bus [hidden]"))


class Session(V1):
    def test_sign_in(self) -> None:
        status, got = self.send("POST", "/session", {"password": PASSWORD})
        self.assertEqual(status, 200)
        self.assertEqual(self.send("GET", "/status", token=got["token"])[0], 200)
        for _ in range(D.LOGIN_TRIES):
            self.assertEqual(self.send("POST", "/session", {"password": "no"})[0], 401)
        self.assertEqual(self.send("POST", "/session", {"password": PASSWORD})[0], 429)
        self.assertEqual(self.send("GET", "/openapi.json")[1]["openapi"], "3.1.0")


class ReadTokens(V1):
    def test_from_making_to_revoking(self) -> None:
        body = {"name": "  my\nwidget ", "scopes": ["logs:read", "status:read", "status:read"]}
        status, made = self.ask("POST", "/tokens", body)
        self.assertEqual((status, made["name"], made["scopes"]), (201, "my widget", ["status:read", "logs:read"]))
        path = self.home / "state" / A.TOKENS_FILE
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn(made["token"], path.read_text())
        self.assertNotIn(made["token"].rsplit("_", 1)[1], path.read_text())
        self.assertEqual(self.send("GET", "/status", token=made["token"])[0], 200)
        listed = self.ask("GET", "/tokens")[1]["tokens"]
        self.assertEqual([t["id"] for t in listed], [made["id"]])
        self.assertIsNotNone(listed[0]["last_used"])
        self.assertEqual(self.ask("DELETE", f"/tokens/{made['id']}")[0], 200)
        self.assertEqual(self.ask("DELETE", f"/tokens/{made['id']}")[0], 404)
        self.assertEqual(self.send("GET", "/status", token=made["token"])[0], 401)

    def test_bad_ones_are_refused(self) -> None:
        for name, scopes in (
            ("", ["status:read"]),
            ("x" * 61, ["status:read"]),
            (5, ["status:read"]),
            ("x", []),
            ("x", "status:read"),
            ("x", ["owner"]),
            ("x", ["status:read", 5]),
        ):
            self.assertEqual(self.ask("POST", "/tokens", {"name": name, "scopes": scopes})[0], 400, (name, scopes))
        with mock.patch.object(A, "TOKENS_MAX", 0):
            self.assertEqual(self.ask("POST", "/tokens", {"name": "x", "scopes": ["status:read"]})[0], 409)

    def test_a_changed_token_and_a_new_password(self) -> None:
        token = self.token("status:read")
        wrong = token[:-1] + ("0" if token[-1] != "0" else "1")
        self.assertEqual(self.send("GET", "/status", token=wrong)[0], 401)
        path, now = self.home / "state" / A.TOKENS_FILE, dt.datetime.now(dt.UTC)
        self.assertIsNotNone(A.Tokens(path, self.auth.sign).scopes(token, now))
        after = A.Tokens(path, D.Auth("a new password", "s" * 64).sign)
        self.assertEqual((after.scopes(token, now), after.listing()), (None, []))

    def test_an_unreadable_file_opens_nothing_and_is_kept(self) -> None:
        token = self.token("status:read")
        path = self.home / "state" / A.TOKENS_FILE
        path.write_text("broken")
        with self.assertLogs("agent-dashboard", "ERROR"):
            self.assertEqual(self.send("GET", "/status", token=token)[0], 500)
            self.assertEqual(self.ask("POST", "/tokens", {"name": "x", "scopes": ["status:read"]})[0], 500)
        self.assertEqual(path.read_text(), "broken")
        self.assertEqual(self.ask("GET", "/status")[0], 200)

    def test_a_token_in_a_text_is_hidden(self) -> None:
        self.assertEqual(D.mask(f"use {self.token('logs:read')} for it"), "use [hidden] for it")

    def test_status_holds_only_what_the_scopes_cover(self) -> None:
        alone = self.send("GET", "/status", token=self.token("status:read"))[1]
        self.assertFalse({"queue", "queue_at", "tasks", "blocked", "prs"} & alone.keys())
        both = self.send("GET", "/status", token=self.token("status:read", "prs:read"))[1]
        self.assertEqual(both.keys() - alone.keys(), {"prs"})
        self.assertEqual(self.ask("GET", "/status")[1].keys() - both.keys(), {"queue", "queue_at", "tasks", "blocked"})


class Runner(V1):
    def test_status_of_a_busy_server(self) -> None:
        log = {"log": "2026-12-25/i1", "label": "one", "id": "i1", "task_kind": "code", "repo": "a/b", "url": ""}
        self.stream(says("hi"))
        done = {**log, "kind": "task_finished", "at": "x", "outcome": "review", "minutes": 1.5, "link": ""}
        (self.home / "state" / D.R.EVENTS_FILE).write_text(json.dumps(done) + "\n")
        (self.home / "state/cooldown.json").write_text(
            json.dumps({"until": "2999-01-01T00:00:00+00:00", "reason": "weekly usage limit"})
        )
        issue = {"number": 3, "title": "t", "url": "https://github.com/a/b/issues/3", "repo": None}
        self.running(
            task={**log, "started": "x"},
            at="x",
            queue=[{**issue, "kind": "code", "run_now": False, "held": ""}],
            blocked=[issue],
            prs=[{"key": "a/b#3", "group": "ready", "url": "u", "title": "t", "risk": "low", "risk_reasons": []}
                 | {"merge_at": "", "summary": "s", "draft": False}],
            limits={"unifiedWindows": {}},
            version={"sha": "1", "at": "x", "subject": "y", "channel": "main"},
        )  # fmt: skip
        got = self.ask("GET", "/status")[1]
        self.assertEqual((got["mode"], got["store"], got["recent"][0]["has_log"]), ("working", "github", True))

    def test_metrics(self) -> None:
        got = self.ask("GET", "/metrics")[1]  # nothing recorded yet
        self.assertEqual((got["days"], got["since"], got["weeks"], got["before"]), (30, None, [], None))
        self.assertFalse((self.dash.state / "metrics.db").exists())
        store, now = D.R.load_metrics().Metrics(self.dash.state), dt.datetime.now(dt.UTC)
        self.assertEqual(self.ask("GET", "/metrics?days=7")[1]["days"], 7)
        used = {"modelUsage": {"claude-x": {"outputTokens": 5, "costUSD": 1}}, "total_cost_usd": 1, "session_id": "s"}
        start, reset = now - dt.timedelta(minutes=9), now + dt.timedelta(hours=2)
        about: dict = {"kind": "code", "repo": "o/app", "model": "x", "session_reset": reset, "week_reset": reset}
        store.add_call("d/t", **about, started=start, ended=now, outcome="done", out=json.dumps(used), burn="b",
                       tools={("refused", "docker compose"): 2})  # fmt: skip
        host = {"host": "a.example.com", "port": 443, "listed": False, "lan": False, "times": 1, "failed": 0}
        store.add_hosts("d/t", "egress.json", "o/app", {"hosts": [host]}, now)
        info = {"log": "d/t", "task_kind": "code", "repo": f"o/{GH_TOKEN}", "outcome": "review"}
        store.add_task(info, start, 9)
        store.note_burn(None, {"id": "b", "asked_at": start.isoformat(), "resets_at": reset.isoformat()}, now)
        got = self.ask("GET", "/metrics?days=365")[1]
        kept = ("weeks", "sessions", "models", "kinds", "burns", "tools", "addresses")
        self.assertEqual([len(got[k]) for k in kept], [1] * 7)
        self.assertNotIn(GH_TOKEN, json.dumps(got))
        for days in ("8", "x", "-7"):
            self.assertEqual(self.ask("GET", f"/metrics?days={days}")[0], 400)

    def test_buttons(self) -> None:
        self.assertIn("Everything is paused", self.ask("POST", "/runner/pause")[1]["message"])
        self.assertTrue((self.home / "PAUSE").exists())
        self.assertEqual(self.ask("POST", "/runner/resume", {})[0], 200)
        (self.home / "state/cooldown.json").write_text("{}")
        self.assertEqual(self.ask("POST", "/runner/clear-cooldown")[0], 200)
        self.assertFalse((self.home / "state/cooldown.json").exists())
        self.assertEqual(self.ask("POST", "/runner/rm")[0], 404)
        actions = SPEC["paths"]["/runner/{action}"]["post"]["parameters"][0]["schema"]["enum"]
        (self.home / "queue/PAUSE").write_text("")  # else there is nothing to burn
        login = mock.patch.object(self.dash.probe, "logged_in", return_value=True)
        with login, mock.patch.object(self.dash, "start_service"):
            for action in actions:
                self.assertEqual(self.ask("POST", f"/runner/{action}")[0], 200, action)
                if action == "burn-session":
                    self.assertEqual(
                        self.ask("GET", "/status")[1]["burn"], {"phase": "active", "until": None, "clis": ["Claude"]}
                    )
                    self.assertEqual(self.ask("POST", "/runner/burn-session")[0], 409)

    def test_activity(self) -> None:
        self.stream(says("one"))
        first = self.ask("GET", "/runs/2026-12-25/i1/activity")[1]
        self.assertEqual([i["text"] for i in first["items"]], ["one"])
        path = f"/runs/2026-12-25/i1/activity?offset={first['offset']}&id={first['id']}"
        self.assertEqual(self.ask("GET", path)[1]["items"], [])
        self.assertEqual(self.ask("GET", "/runs/2026-12-25/none/activity")[0], 404)

    def test_no_tasks_while_they_are_on_github(self) -> None:
        for path in ("/tasks", "/tasks/1", "/tasks/1/messages", "/forms", "/prs", "/prs/a/b/1"):
            status, got = self.ask("GET", path)
            self.assertEqual(status, 404, path)
            self.assertIn("GitHub issues", got["error"]["message"])
        self.assertEqual(self.ask("POST", "/tasks/1/messages", {"text": "x"})[0], 404)
        self.assertEqual(self.ask("POST", "/tasks/1/actions", {"action": "queue"})[0], 404)
        self.assertIsNone(self.ask("GET", "/status")[1]["tasks"])


class Tasks(Local, V1):
    def setUp(self) -> None:
        super().setUp()
        self.server.dashboard = self.dash  # Local has made a new one

    def test_from_form_to_close(self) -> None:
        self.assertEqual(self.ask("GET", "/forms")[1]["repos"], ["Owner/app", "Owner/site"])
        new = {"type": "code", "fields": {"repo": "Owner/app", "task": "é" * 30_000}, "run_now": True}
        with mock.patch.object(self.dash, "start_service") as start:
            status, made = self.ask("POST", "/tasks", new)
        self.assertEqual((status, start.call_count), (201, 1))
        n = made["number"]
        task = self.ask("GET", f"/tasks/{n}")[1]
        edit = {"title": "New", "body": task["body"], "version": task["version"]}
        self.assertEqual(self.ask("PATCH", f"/tasks/{n}", edit)[0], 200)
        self.assertEqual(self.ask("PATCH", f"/tasks/{n}", edit)[0], 409)  # the version is old now
        self.assertEqual(self.ask("GET", "/tasks?q=new")[1]["tasks"][0]["title"], "New")
        self.assertEqual(self.ask("GET", "/status")[1]["queue"][0]["number"], n)
        self.finish(n)
        self.assertEqual(self.ask("GET", "/status")[1]["tasks"]["unread"][0]["number"], n)
        seen = self.ask("GET", f"/tasks/{n}")[1]["seen"]
        self.assertEqual(self.ask("POST", f"/tasks/{n}/actions", {"action": "seen", **seen})[0], 200)
        self.assertEqual(self.ask("GET", "/status")[1]["tasks"]["unread"], [])
        self.assertEqual(self.ask("POST", f"/tasks/{n}/actions", {"action": "close"})[0], 200)
        self.assertEqual(self.ask("POST", f"/tasks/{n}/actions", {"action": "close"})[0], 409)
        self.assertEqual(self.ask("GET", "/tasks?state=closed")[1]["tasks"][0]["number"], n)

    def test_errors(self) -> None:
        n = self.add()
        self.assertEqual(self.ask("GET", "/tasks/5")[0], 404)
        self.assertEqual(self.ask("GET", "/tasks/5/messages")[0], 404)
        self.assertEqual(self.ask("GET", f"/tasks/{n}/messages?after=x")[0], 400)
        for action in (None, 5, "comment", "edit"):
            self.assertEqual(self.ask("POST", f"/tasks/{n}/actions", {"action": action})[0], 400, action)
        self.assertEqual(self.ask("POST", f"/tasks/{n}/actions", {"action": "rm"})[0], 409)
        self.assertEqual(self.ask("POST", f"/tasks/{n}/messages", {"text": " "})[0], 400)

    def test_a_run_that_does_not_start_is_no_failure(self) -> None:
        n = self.add()
        with mock.patch.object(self.dash, "start_service", side_effect=RuntimeError("no bus")):
            status, got = self.ask("POST", f"/tasks/{n}/actions", {"action": "run_now"})
        self.assertEqual((status, got["message"]), (200, "Queued to run now. It starts within 15 minutes."))
        (self.home / "PAUSE").write_text("")
        self.desk.act(n, "unqueue", {})
        with mock.patch.object(self.dash, "start_service") as start:
            got = self.ask("POST", f"/tasks/{n}/actions", {"action": "run_now"})[1]
            self.assertIn("Besides it, only work on open PRs runs; the queue stays paused.", got["message"])
            start.assert_called_once()
            self.finish(n)
            self.hold(n, "abc")
            got = self.ask("POST", f"/tasks/{n}/actions", {"action": "approve_push", "sha": "abc"})[1]
            self.assertIn("It waits while the queue is paused", got["message"])
            start.assert_called_once()
            n = self.add()
            self.finish(n)
            self.hold(n, "abc")
            path = self.home / "state" / D.R.PENDING_FILE
            held = json.loads(path.read_text())
            held[str(n)]["pr"] = {"number": 4}  # for an open PR: a pause lets it through
            path.write_text(json.dumps(held))
            got = self.ask("POST", f"/tasks/{n}/actions", {"action": "approve_push", "sha": "abc"})[1]
            self.assertIn("A run is starting.", got["message"])

    def test_held_commit_and_triage(self) -> None:
        n, idea = self.add(), self.propose(f"Rated low risk. {GH_TOKEN}")
        self.finish(n)
        self.hold(n, "abc")
        got = self.ask("GET", f"/tasks/{n}")[1]
        self.assertEqual((got["status"], got["held"]["sha"]), ("approve", "abc"))
        self.assertTrue(self.ask("GET", f"/tasks/{idea}")[1]["masked"])
        self.assertEqual(self.ask("POST", "/tasks/triage", {"action": "queue", "numbers": [idea]})[0], 200)
        self.assertEqual(self.ask("POST", "/tasks/triage", {"action": "queue", "numbers": [str(idea)]})[0], 400)
        self.assertEqual(self.status(idea), "queued")

    def test_egress_rules(self) -> None:
        rule = {"repo": "Owner/app", "rule": "a.example.com"}
        self.assertIn("pull request", self.ask("POST", "/egress/rules", rule)[1]["message"])
        self.assertEqual(self.ask("POST", "/egress/rules", rule)[0], 409)
        self.assertEqual(self.ask("POST", "/egress/rules", {**rule, "rule": "192.0.2.7"})[0], 400)
        (got,) = self.ask("GET", "/egress/rules")[1]["requests"]
        self.assertEqual((got["rule"], got["status"], got["url"]), ("a.example.com", "pending", ""))

    def test_refused_addresses(self) -> None:
        n = self.add()
        self.bot.note_refused(n, [("a.example.com", False, [("GET", "https://a.example.com/x", False)])])
        (ask,) = self.ask("GET", f"/tasks/{n}")[1]["addresses"]
        path = f"/tasks/{n}/addresses"
        said = self.ask("POST", path, {"id": ask["id"], "choice": "repo"})[1]["message"]
        self.assertIn("pull request", said)
        self.assertEqual(self.ask("POST", path, {"id": ask["id"], "choice": "task"})[0], 409)  # decided already
        self.assertEqual(self.ask("POST", path, {"id": "x", "choice": "task"})[0], 400)
        self.assertEqual(self.ask("GET", f"/tasks/{n}")[1]["addresses"][0]["status"], "allowed")
        self.assertEqual(self.ask("GET", "/egress/rules")[1]["requests"][0]["repo"], "Owner/app")

    def test_the_actions_are_documented(self) -> None:
        said = set(SPEC["components"]["schemas"]["TaskDetail"]["properties"]["actions"]["items"]["enum"])
        self.assertEqual(
            said,
            {a for own in T.ACTIONS.values() for a in own}
            | {"allow_workflows", "block_workflows", "set_model", "set_runner", "undo_start", "approve_plan"},
        )
        body = SPEC["paths"]["/tasks/{n}/actions"]["post"]["requestBody"]["content"]["application/json"]["schema"]
        self.assertEqual(set(body["properties"]["action"]["enum"]), said - {"comment", "edit"} | {"seen"})
        self.assertEqual(set(SPEC["components"]["schemas"]["TaskStatus"]["enum"]), set(T.ACTIONS))

    def test_messages_since_a_cursor(self) -> None:
        n = self.add()
        path = f"/tasks/{n}/messages"
        first = self.ask("GET", path)[1]
        self.assertEqual([m["text"] for m in first["messages"]], ["queued it"])
        self.assertEqual(self.ask("GET", f"{path}?after={first['cursor']}")[1], {**first, "messages": []})
        self.assertEqual(self.ask("POST", path, {"text": f"hi {GH_TOKEN}"})[0], 201)
        self.bot.comment(n, "hello")
        new = self.ask("GET", f"{path}?after={first['cursor']}")[1]
        said = [(m["who"], m["kind"], m["text"]) for m in new["messages"]]
        self.assertEqual(said, [("You", "comment", "hi [hidden]"), ("Bot", "comment", "hello")])
        self.assertEqual(self.ask("GET", f"{path}?after={new['cursor']}")[1]["messages"], [])
        self.bot.edit_comment(n, new["messages"][1]["id"][1:], "hello again")
        edited = self.ask("GET", f"{path}?after={new['cursor']}")[1]
        self.assertEqual(
            [(m["id"], m["text"]) for m in edited["messages"]], [(new["messages"][1]["id"], "hello again")]
        )

    def test_an_edit_within_the_same_second_is_not_missed(self) -> None:
        n = self.add()
        now = dt.datetime(2026, 12, 25, 1, 20, 5, tzinfo=dt.UTC)
        with mock.patch.object(D.R.load_tasks(), "stamp", return_value="2026-12-25T01:20:05Z"):
            self.bot.comment(n, "one")
            cursor = self.desk.messages(n, "", now)["cursor"]
            self.bot.edit_comment(n, self.bot.view(n, "comments")["comments"][0]["id"], "two")
        again = self.desk.messages(n, cursor, now)
        self.assertEqual([m["text"] for m in again["messages"]], ["two"])
        later = self.desk.messages(n, again["cursor"], now + dt.timedelta(seconds=5))
        self.assertEqual([m["text"] for m in later["messages"]], ["two"])  # once more, then never again
        self.assertEqual(self.desk.messages(n, later["cursor"], now + dt.timedelta(seconds=6))["messages"], [])

    def test_prs(self) -> None:
        self.assertEqual(self.ask("GET", "/prs"), (200, {"prs": []}))
        PRs.see(self, title=f"a {GH_TOKEN}")  # type: ignore[arg-type]
        self.assertEqual(self.ask("GET", "/prs")[1]["prs"][0]["title"], "a [hidden]")
        self.assertEqual(self.ask("GET", "/prs/Owner/app/8")[0], 404)
        path = "/prs/Owner/app/7"
        with mock.patch.object(self.dash, "start_service") as start:
            for body in ({"action": "comment", "text": "hi"}, {"action": "merge", "sha": "h1"}):
                self.assertEqual(self.ask("POST", f"{path}/actions", body)[0], 200, body)
            other = {"action": "comment", "text": "x", "repo": "Else/where", "number": 1}
            self.assertEqual(self.ask("POST", f"{path}/actions", other)[0], 200)  # the path decides which PR
        start.assert_called_with(D.ACTIONS_SERVICE)
        got = self.ask("GET", path)[1]
        self.assertEqual((got["title"], got["preview"], got["runs"]), ("a [hidden]", "", []))
        self.assertEqual((got["request"]["kind"], len(got["comments"])), ("merge", 2))
        self.assertEqual(self.ask("POST", f"{path}/actions", {"action": "hold"})[0], 409)

    def test_the_runs_of_a_pr(self) -> None:
        PRs.see(self)  # type: ignore[arg-type]
        url = "https://github.com/Owner/app/pull/7"
        run = {"kind": "task_finished", "at": "2026-12-20T00:00:00+00:00", "outcome": "review", "minutes": 1}
        run |= {"cli": "codex", "runner": "local", "needs_you": False}
        events = [
            {**run, "label": "made it", "link": url, "used": {"model": "older"}},  # from before events had `model`
            {**run, "label": "other", "link": url + "1", "model": "x"},
            {**run, "label": "reviewed it", "url": url, "link": "", "model": "newer", "used": {"model": "newer"}},
        ]
        (self.home / "state" / D.R.EVENTS_FILE).write_text("\n".join(map(json.dumps, events)))
        runs = self.ask("GET", "/prs/Owner/app/7")[1]["runs"]
        self.assertEqual(
            [(r["label"], r["cli"], r["model"]) for r in runs],
            [("reviewed it", "codex", "newer"), ("made it", "codex", "older")],
        )

    def test_a_pr_with_a_review(self) -> None:
        look = {"path": "a.py", "line": None, "why": "x"}
        found = {"severity": "high", "title": "t", "body": "b", "path": "a.py", "line": 3, "security": False}
        review = {"verdict": "high", "fresh": True, "findings": [found]}
        review["brief"] = {"what": ["x"], "look_at": [look], "not_checked": [], "sha": "h1"}
        files = [{"path": "a.py", "additions": 1, "deletions": 0}]
        PRs.see(self, review=review, rows=[["✅", "Tests", "passed"]], files=files)  # type: ignore[arg-type]
        self.assertEqual(self.ask("GET", "/prs/Owner/app/7")[1]["review"]["verdict"], "high")

    def test_nothing_changes_while_a_move_is_due(self) -> None:
        n = self.add()
        self.finish(n)
        config = self.home / "queue/config.toml"
        config.write_text(config.read_text().replace('store = "local"', 'store = "github"'))
        self.server.dashboard = self.dash = D.Dashboard(self.home)
        for method, path, body in (
            ("POST", f"/tasks/{n}/actions", {"action": "close"}),
            ("POST", f"/tasks/{n}/messages", {"text": "x"}),
            ("PATCH", f"/tasks/{n}", {"title": "x", "body": "x", "version": 1}),
            ("POST", "/tasks", {}),
            ("POST", "/tasks/triage", {"action": "close", "numbers": [n]}),
            ("POST", "/prs/Owner/app/7/actions", {"action": "hold"}),
            ("POST", "/egress/rules", {"repo": "", "rule": "a.example.com"}),
        ):
            self.assertEqual(self.ask(method, path, body)[0], 409, path)
        seen = {"action": "seen", **self.desk.view(n)["seen"]}
        self.assertEqual(self.ask("POST", f"/tasks/{n}/actions", seen)[0], 200)  # only a note of what was read
        PRs.see(self)  # type: ignore[arg-type]
        opened = {"action": "seen", "sha": "h1"}
        self.assertEqual(self.ask("POST", "/prs/Owner/app/7/actions", opened), (200, {"message": ""}))
        self.assertIn("migrate-to-github.sh", self.ask("GET", "/status")[1]["store_problem"])
        self.assertEqual(self.status(n), "review")
