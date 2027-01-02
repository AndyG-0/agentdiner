"""Tests for runner/bin/dashboard.py: sign-in and request checks, the snapshot, the buttons, and the activity feed."""

import datetime as dt
import gzip
import http.client
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import dashboard as D  # noqa: E402

NOW = dt.datetime(2026, 12, 25, 1, 20, tzinfo=dt.UTC)
PASSWORD = "correct horse battery"
GH_TOKEN = "ghp_" + "a" * 36


class Home(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home)
        for d in ("queue", "state", "logs", "secrets", "spool/results"):
            (self.home / d).mkdir(parents=True)
        window = '[window]\nreset = "Fri 00:00 UTC"\nhours = 24\n'
        (self.home / "queue/config.toml").write_text(f'[preview]\nspool = "{self.home}/spool"\n{window}')
        (self.home / "queue/repos.toml").write_text("")
        self.dash = D.Dashboard(self.home)

    def ui(self, **fields: Any) -> None:
        (self.home / "state" / D.R.UI_FILE).write_text(json.dumps(fields))

    def running(self, **fields: Any) -> None:
        self.ui(run={"pid": os.getpid()}, **fields)
        patch = mock.patch.object(D, "pid_is_runner", side_effect=lambda pid: pid == os.getpid())
        patch.start()
        self.addCleanup(patch.stop)

    def stream(self, *messages: Any, log: str = "2026-12-25/i1") -> Path:
        path = self.home / "logs" / log / D.R.STREAM_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(m) + "\n" for m in messages))
        return path


def says(text: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


class Snapshot(Home):
    def mode(self) -> str:
        return self.dash.snapshot(NOW)["mode"]

    def test_empty_server(self) -> None:
        snap = self.dash.snapshot(NOW)
        self.assertEqual((snap["mode"], snap["queue"], snap["prs"], snap["recent"]), ("idle", [], [], []))

    def test_modes(self) -> None:
        reset = NOW + dt.timedelta(hours=60)
        window = {"closed": "outside burn window (…)", "hours": 48, "reset": reset.isoformat()}
        self.ui(window=window)
        snap = self.dash.snapshot(NOW)
        self.assertEqual(
            (snap["mode"], snap["window"]["opens"]), ("window", (NOW + dt.timedelta(hours=12)).isoformat())
        )
        self.assertEqual(self.dash.snapshot(NOW + dt.timedelta(hours=13))["mode"], "idle")  # opened since
        (self.home / "state/cooldown.json").write_text(
            json.dumps({"until": (NOW + dt.timedelta(minutes=5)).isoformat(), "reason": "session usage limit"})
        )
        self.assertEqual(self.mode(), "cooldown")
        (self.home / "queue/PAUSE").write_text("")
        snap = self.dash.snapshot(NOW)
        self.assertEqual((snap["mode"], snap["local_pause"]), ("paused", False))
        self.running(task={"id": "i1", "label": "x"})
        self.assertEqual(self.mode(), "working")
        self.running(task=None)
        self.assertEqual(self.mode(), "checking")

    def test_dead_run_is_not_running(self) -> None:
        self.ui(run={"pid": 2**22 + 12345}, task={"id": "i1"})
        snap = self.dash.snapshot(NOW)
        self.assertEqual((snap["mode"], snap["task"], snap["crashed"]), ("idle", None, True))

    def test_waiting_version(self) -> None:
        self.ui(version={"sha": "old", "subject": "a"})
        with mock.patch.object(self.dash, "checkout", return_value={"sha": "new", "at": "", "subject": "b"}):
            self.assertEqual(self.dash.snapshot(NOW)["version"]["waiting"]["sha"], "new")
        with mock.patch.object(self.dash, "checkout", return_value={"sha": "old", "at": "", "subject": "a"}):
            self.assertIsNone(self.dash.snapshot(NOW)["version"]["waiting"])

    def test_recent_preview_and_masking(self) -> None:
        self.stream(says("hi"))
        events = [
            {"kind": "task_finished", "label": "one", "log": "2026-12-25/i1", "outcome": "review"},
            {"kind": "task_started", "label": "no"},
            {"kind": "task_finished", "label": f"two {GH_TOKEN}", "log": "2026-12-25/i2", "outcome": "blocked"},
        ]
        (self.home / "state" / D.R.EVENTS_FILE).write_text("\n".join(map(json.dumps, events)) + "\nbroken")
        name = D.R.preview_id("o/app", 3)
        (self.home / f"spool/results/{name}.json").write_text(
            '{"status": "up", "entry_url": "http://192.0.2.1:18100/"}'
        )
        self.ui(prs=[{"key": "o/app#3"}, {"key": "o/app#4"}])
        snap = self.dash.snapshot(NOW)
        self.assertEqual(
            [(r["label"], r["has_log"], r["needs_you"]) for r in snap["recent"]],
            [("two [hidden]", False, True), ("one", True, False)],
        )
        self.assertEqual([p["preview"] for p in snap["prs"]], ["http://192.0.2.1:18100/", ""])

    def test_restarts_when_settings_change(self) -> None:
        self.assertFalse(self.dash.changed())
        (self.home / "secrets/dashboard.env").write_text("DASHBOARD_PASSWORD=x\n")
        self.assertTrue(self.dash.changed())


class Clis(Home):
    """Two CLIs on the page. The second is played: a Claude under another name."""

    def setUp(self) -> None:
        super().setUp()
        other = type("Codex", (type(D.clis.CLIS["claude"]),), {"name": "codex", "label": "Codex", "tested": False})()
        patch = mock.patch.dict(D.clis.CLIS, codex=other)
        patch.start()
        self.addCleanup(patch.stop)
        (self.home / "secrets/claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n")
        (self.home / "queue/config.toml").write_text(
            '[cli]\norder = ["codex", "claude"]\n[cli.claude]\nversion = "1.2.3"\nmodel = "m"\n'
            '[cli.codex]\nversion = "2.0.0"\nmodel = "n"\n'
        )
        self.dash = D.Dashboard(self.home)

    def cool(self, name: str, minutes: int) -> str:
        until = (NOW + dt.timedelta(minutes=minutes)).isoformat()
        (self.home / "state" / name).write_text(json.dumps({"until": until, "reason": "session usage limit"}))
        return until

    def states(self) -> dict[str, str]:
        return {c["name"]: c["state"] for c in self.dash.snapshot(NOW)["clis"]}

    def test_the_list(self) -> None:
        self.assertEqual(self.states(), {"codex": "ready", "claude": "ready"})
        (self.home / "state/limits-codex.json").write_text('{"unifiedWindows": {}}')
        self.cool("cooldown-codex.json", 5)
        first = self.dash.snapshot(NOW)["clis"][0]
        self.assertEqual((first["name"], first["state"], first["tested"]), ("codex", "cooldown", False))
        self.assertEqual((first["reason"], first["limits"]), ("session usage limit", {"unifiedWindows": {}}))
        (self.home / "secrets/claude.env").unlink()
        self.assertEqual(self.states()["claude"], "login")

    def test_it_waits_only_if_all_do(self) -> None:
        late = self.cool("cooldown-codex.json", 50)
        self.assertEqual((self.dash.snapshot(NOW)["mode"], self.dash.snapshot(NOW)["cooldown"]), ("idle", None))
        self.assertIn("Claude is paused", self.dash.cli_act("claude", "pause", NOW))
        snap = self.dash.snapshot(NOW)
        self.assertEqual(snap["mode"], "cooldown")
        self.assertEqual(snap["cooldown"], {"cli": "Codex", "until": late, "reason": "session usage limit"})
        self.assertIn("Codex usage limit ends", self.dash.start_now(NOW))
        self.dash.cli_act("codex", "pause", NOW)
        self.assertIn("Still waiting", self.dash.act("clear_cooldown", NOW))
        self.assertEqual(self.dash.snapshot(NOW)["cooldown"]["until"], "")
        self.assertIn("when you resume", self.dash.start_now(NOW))
        self.dash.cli_act("claude", "resume", NOW)
        self.assertEqual(self.states(), {"codex": "paused", "claude": "ready"})

    def test_clear_one_cooldown(self) -> None:
        self.cool("cooldown.json", 5)
        self.cool("cooldown-codex.json", 5)
        self.dash.cli_act("codex", "clear_cooldown", NOW)
        self.assertEqual(self.states(), {"codex": "ready", "claude": "cooldown"})
        for name, action in (("nope", "pause"), ("claude", "boil")):
            with self.assertRaises(ValueError):
                self.dash.cli_act(name, action, NOW)

    def burns(self) -> dict:
        return {c["name"]: (c["burn"] and c["burn"]["phase"], c["can_burn"]) for c in self.dash.snapshot(NOW)["clis"]}

    def test_burn_one_or_all(self) -> None:
        self.assertEqual(self.burns(), {"codex": (None, True), "claude": (None, True)})  # it then gets tasks first
        self.assertFalse(self.dash.snapshot(NOW)["can_burn"])  # with all of them, that changes nothing
        self.dash.act("pause", NOW)
        self.assertIn("Burning the Codex session", self.dash.cli_act("codex", "burn", NOW))
        self.assertEqual(self.burns(), {"codex": ("active", False), "claude": (None, True)})
        snap = self.dash.snapshot(NOW)
        self.assertEqual((snap["burn"]["clis"], snap["can_burn"], snap["mode"]), (["Codex"], True, "idle"))
        with self.assertRaises(D.T.Refused):
            self.dash.cli_act("codex", "burn", NOW)
        self.dash.act("burn_session", NOW)
        self.assertEqual(self.dash.snapshot(NOW)["burn"]["clis"], ["Claude", "Codex"])
        self.dash.cli_act("codex", "stop_burn", NOW)
        self.assertEqual(self.dash.snapshot(NOW)["burn"]["clis"], ["Claude"])
        self.dash.act("burn_session", NOW)
        self.assertIn("burns stopped", self.dash.act("stop_burn", NOW))
        self.assertIsNone(self.dash.snapshot(NOW)["burn"])
        self.dash.act("burn_session", NOW)
        self.dash.act("pause", NOW)
        self.assertIsNone(self.dash.snapshot(NOW)["burn"])

    def test_why_one_cannot_be_burned(self) -> None:
        def why() -> dict:
            return {c["name"]: c["cannot_burn"] for c in self.dash.snapshot(NOW)["clis"]}

        self.dash.cli_act("claude", "burn", NOW)
        self.dash.cli_act("claude", "pause", NOW)  # this ends its burn
        self.assertEqual(self.dash.burns(NOW), {})
        self.cool("cooldown-codex.json", 5)
        self.assertEqual(why()["claude"], "Claude is paused. Resume it first.")
        self.assertIn("Codex has nothing to burn now: ", why()["codex"])
        self.dash.cli_act("claude", "resume", NOW)
        self.assertEqual(why()["claude"], "")

    def test_resume_one_while_everything_is_paused(self) -> None:
        def resumed() -> dict:
            return {c["name"]: c["resumed"] for c in self.dash.snapshot(NOW)["clis"]}

        act, state = self.dash.cli_act, self.home / "state"
        act("codex", "pause", NOW)
        self.assertEqual(act("codex", "resume", NOW), "Codex is resumed.")  # nothing else is paused
        self.assertFalse((state / "resume-codex").exists())
        act("codex", "pause", NOW)
        self.dash.act("pause", NOW)
        with mock.patch.object(self.dash, "start_service") as start:
            self.assertIn("The rest stays paused. A run is starting", act("codex", "resume", NOW))
        start.assert_called_once()
        self.assertEqual(resumed(), {"codex": True, "claude": False})
        self.assertEqual(self.dash.snapshot(NOW)["mode"], "paused")
        self.ui(queue=[{"number": n, "held": "", "clis": names} for n, names in ((1, ["claude"]), (2, ["codex"]))])
        self.assertEqual([q["held"] for q in self.dash.snapshot(NOW)["queue"]], ["waits for Claude", ""])
        self.assertIn("paused with the rest", act("codex", "pause", NOW))
        self.assertEqual(resumed(), {"codex": False, "claude": False})
        self.dash.act("resume", NOW)
        self.assertEqual(self.states(), {"codex": "ready", "claude": "ready"})  # it had no pause of its own
        self.dash.act("pause", NOW)
        self.cool("cooldown-codex.json", 5)
        self.assertEqual(act("codex", "resume", NOW), "Codex is resumed. The rest stays paused.")
        self.dash.act("pause", NOW)  # holds that one again
        self.assertEqual(resumed(), {"codex": False, "claude": False})

    def test_a_cooldown_keeps_one_out_of_burn_all(self) -> None:
        self.cool("cooldown-codex.json", 5)
        self.dash.act("pause", NOW)
        self.assertIn("Burning the Claude session", self.dash.act("burn_session", NOW))

    def test_the_own_model_server(self) -> None:
        config = self.home / "queue/config.toml"
        config.write_text(config.read_text() + 'auth = "none"\nserver = {url = "http://model.example.lan:1/v1"}\n')
        with mock.patch.object(type(D.clis.CLIS["codex"]), "problem", return_value=None):
            self.dash.load_config()
            self.assertEqual(self.burns()["codex"], (None, False))
            self.assertIn("Everything is paused", self.dash.act("pause", NOW))
            self.assertTrue(self.dash.probe.stopped(NOW))  # its work waits too
            shown = {c["name"]: c["cannot_burn"] for c in self.dash.snapshot(NOW)["clis"]}
            self.assertIn("no session to use up", shown["codex"])
            self.assertEqual(shown["claude"], "")
            with self.assertRaises(D.T.Refused):
                self.dash.cli_act("codex", "burn", NOW)
            self.assertIn("Claude session", self.dash.act("burn_session", NOW))

    def test_turn_one_off_and_on(self) -> None:
        D.R.change_burn(self.home / "state", lambda old: {"id": "b"})
        self.assertIn("finishes first", self.dash.cli_act("claude", "turn_off", NOW))
        self.assertFalse((self.home / "state" / D.R.BURN_FILE).exists())  # the burn of its session ends
        self.assertEqual(self.states(), {"codex": "ready", "claude": "off"})
        found = {c["name"]: c for c in self.dash.snapshot(NOW)["clis"]}
        self.assertEqual([found[n]["switched"] for n in ("claude", "codex")], [True, False])
        self.assertIn("private repo only if", found["codex"]["note"])
        self.assertIn("Work that only it may do waits", found["claude"]["note"])
        for action in ("turn_off", "use_config"):  # the last one stays on
            if action == "use_config":
                config = self.home / "queue/config.toml"
                config.write_text(config.read_text() + "enabled = false\n")
            with self.assertRaises(D.T.Refused) as e:
                self.dash.cli_act("codex", action, NOW)
            self.assertEqual(e.exception.code, 409)
        self.assertEqual(D.Dashboard(self.home).cfg["cli"]["claude"]["enabled"], False)  # it is kept
        self.assertEqual(self.dash.cli_act("claude", "use_config", NOW), "Claude is on, as config.toml says.")
        self.assertEqual(self.states(), {"claude": "ready", "codex": "off"})
        self.assertEqual(self.dash.cli_act("codex", "turn_on", NOW), "Codex is on.")
        self.assertEqual(json.loads((self.home / "state/cli-switches.json").read_text()), {"codex": True})

    def test_the_cap(self) -> None:
        config = '[cli.claude]\nversion = "1.2.3"\nmodel = "m"\nauth = "api_key"\ndaily_usd_cap = 5\n'
        (self.home / "queue/config.toml").write_text(config)
        (self.home / "secrets/claude-api.env").write_text("ANTHROPIC_API_KEY=x\n")
        (self.home / "state/spend.json").write_text(json.dumps({"claude": {"2026-12-25": 5}}))
        snap = D.Dashboard(self.home).snapshot(NOW)
        one = snap["clis"][0]
        self.assertEqual((one["state"], one["cap"], one["spent"]), ("cap", 5, 5))
        self.assertEqual(snap["cooldown"]["until"], "2026-12-26T00:00:00+00:00")

    def test_what_a_queued_task_waits_for(self) -> None:
        self.cool("cooldown-codex.json", 5)
        one = {"number": 1, "held": ""}
        lines = [{**one, "clis": ["codex"]}, {**one, "clis": ["codex", "claude"]}, {**one, "clis": []}, one]
        lines.append({**one, "held": "standards uplift first", "clis": ["codex"]})
        self.ui(queue=lines)
        found = self.dash.snapshot(NOW)["queue"]
        self.assertEqual(
            [q["held"] for q in found],
            ["waits for Codex", "", "none of the CLIs may work on it", "", "standards uplift first"],
        )
        self.assertFalse(any("clis" in q for q in found))


class Buttons(Home):
    def test_pause_and_resume(self) -> None:
        self.assertIn("Everything is paused, also the work on open PRs", self.dash.act("pause", NOW))
        self.assertTrue(self.dash.snapshot(NOW)["stopped"])
        self.assertTrue(self.dash.snapshot(NOW)["local_pause"])
        self.assertIn("Resumed", self.dash.act("resume", NOW))
        self.assertFalse((self.home / "PAUSE").exists())

    def test_pause_replaces_an_expired_file_and_keeps_a_valid_one(self) -> None:
        (self.home / "PAUSE").write_text("until: 2026-12-01")
        self.dash.act("pause", NOW)
        self.assertTrue(self.dash.local_pause(NOW))
        text = "mode: stop\nuntil: 2026-12-30"
        (self.home / "PAUSE").write_text(text)
        self.dash.act("pause", NOW)
        self.assertEqual((self.home / "PAUSE").read_text(), text)

    def test_pause_also_holds_what_a_softer_one_lets_through(self) -> None:
        path = self.home / "PAUSE"
        path.write_text("until: 2026-12-30")
        self.assertFalse(self.dash.snapshot(NOW)["stopped"])
        self.assertIn("Everything is paused", self.dash.act("pause", NOW))
        self.assertTrue(self.dash.snapshot(NOW)["stopped"])
        text = path.read_text()
        self.assertIn("until: 2026-12-30", text)
        self.dash.act("stop_everything", NOW)  # the older name of it
        self.assertEqual(path.read_text(), text)
        self.dash.act("resume", NOW)
        self.assertFalse(self.dash.snapshot(NOW)["stopped"])
        path.write_text("until: 2026-12-01")  # expired: its date must not end the new stop
        self.dash.act("pause", NOW)
        self.assertTrue(self.dash.snapshot(NOW)["stopped"])

    def test_resume_leaves_the_repo_pause(self) -> None:
        (self.home / "queue/PAUSE").write_text("")
        self.assertIn("Still paused", self.dash.act("resume", NOW))
        self.assertTrue((self.home / "queue/PAUSE").exists())

    def test_clear_cooldown(self) -> None:
        path = self.home / "state/cooldown.json"
        path.write_text("{}")
        self.dash.act("clear_cooldown", NOW)
        self.assertFalse(path.exists())
        self.dash.act("clear_cooldown", NOW)  # already gone

    def test_refresh_usage_of_another_cli(self) -> None:
        """Also of one that is off: its plan may be in use elsewhere."""

        def config(**agy: str) -> None:
            self.dash.cfg = self.dash.probe.cfg = {**self.dash.cfg, "cli": {"agy": agy, "codex": {"enabled": False}}}

        act = self.dash.cli_act
        config(model="gemini-x")
        self.assertRaisesRegex(D.T.Refused, "doesn't say", act, "codex", "refresh_usage", NOW)
        self.assertRaisesRegex(D.T.Refused, "version", act, "agy", "refresh_usage", NOW)
        config(model="gemini-x", version="1.6.7")
        self.assertRaisesRegex(D.T.Refused, "no login", act, "agy", "refresh_usage", NOW)
        with (
            mock.patch.object(self.dash.probe, "logged_in", return_value=True),
            mock.patch.object(self.dash, "start_service") as start,
        ):
            act("agy", "refresh_usage", NOW)
            self.assertRaisesRegex(D.T.Refused, "already", act, "agy", "refresh_usage", NOW)
            self.dash.retry_helpers(NOW)
            self.assertEqual(start.call_args_list, [mock.call(D.CHAT_SERVICE)] * 2)
        self.assertTrue((self.home / "state/usage-check-agy.json").exists())
        self.assertIsNone(self.dash.usage_check(NOW))  # Claude's is its own
        self.assertEqual((self.dash.usage_check(NOW, "agy") or {})["error"], None)

    def test_refresh_usage(self) -> None:
        path = self.home / "state" / D.R.USAGE_CHECK_FILE
        self.assertRaisesRegex(D.T.Refused, "no login", self.dash.act, "refresh_usage", NOW)
        logins = mock.patch.object(self.dash.probe, "logged_in", return_value=True)
        logins.start()
        self.addCleanup(logins.stop)

        def shown(now: dt.datetime = NOW) -> str | None:
            check = self.dash.snapshot(now)["usage_check"]
            return check and (check["error"] or "waits")

        self.dash.act("pause", NOW)  # doesn't matter
        with mock.patch.object(self.dash, "start_service", side_effect=RuntimeError("no unit")):
            self.assertRaises(RuntimeError, self.dash.act, "refresh_usage", NOW)
        self.assertIsNone(shown())
        with mock.patch.object(self.dash, "start_service") as start:
            self.dash.retry_helpers(NOW)
            start.assert_not_called()
            self.dash.act("refresh_usage", NOW)
            self.assertEqual(shown(), "waits")
            self.assertRaises(D.T.Refused, self.dash.act, "refresh_usage", NOW)
            self.dash.retry_helpers(NOW)
            self.assertEqual(start.call_args_list, [mock.call(D.CHAT_SERVICE)] * 2)
            late = NOW + dt.timedelta(minutes=D.R.USAGE_CHECK_MAX_MIN + 1)
            self.assertEqual(shown(late), "The check didn't finish.")
            self.dash.retry_helpers(late)
            self.assertEqual(start.call_count, 2)
            self.dash.act("refresh_usage", late)
            self.assertEqual(shown(late), "waits")
        path.write_text(json.dumps({"asked_at": NOW.isoformat(), "error": "No."}))
        self.assertEqual(shown(), "No.")
        window = {"five_hour": {"utilization": 0.1, "resetsAt": 1}}
        self.ui(limits={"unifiedWindows": window, "at": (NOW + dt.timedelta(minutes=1)).isoformat()})
        self.assertIsNone(shown())  # a run has reported them since
        for broken in ("[]", "{", '{"asked_at": 5}'):
            path.write_text(broken)
            self.assertIsNone(shown())

    def test_usage_comes_from_the_newest_reading(self) -> None:
        resets = NOW + dt.timedelta(hours=2)
        metrics = D.R.load_metrics()

        def info(**used: float) -> dict:
            return {"unifiedWindows": {k: {"utilization": v, "resetsAt": resets.timestamp()} for k, v in used.items()}}

        def shown() -> dict:
            windows = self.dash.snapshot(NOW)["limits"]["unifiedWindows"]
            self.assertEqual({w["resetsAt"] for w in windows.values()}, {resets.timestamp()})
            return {k: (w["utilization"], w["at"]) for k, w in windows.items()}

        self.assertIsNone(self.dash.snapshot(NOW)["limits"])
        ended = (NOW - dt.timedelta(minutes=50)).isoformat()
        old = {**info(five_hour=0.1, seven_day=0.3), "at": ended}
        self.ui(limits=old)
        self.assertEqual(shown(), {"five_hour": (0.1, ended), "seven_day": (0.3, ended)})  # no metrics yet
        chat = metrics.stamp(NOW - dt.timedelta(minutes=20))
        with metrics.Metrics(self.home / "state").change() as db:
            db.execute("INSERT INTO limits VALUES ('five_hour', ?, ?, 0.2)", (metrics.stamp(resets), chat))
        self.assertEqual(shown(), {"five_hour": (0.2, chat), "seven_day": (0.3, ended)})
        said = metrics.stamp(NOW - dt.timedelta(minutes=1))
        event = {"type": "rate_limit_event", "rate_limit_info": info(five_hour=0.4)}
        self.stream({**says("Hi"), "timestamp": said}, event)
        started = (NOW - dt.timedelta(minutes=5)).isoformat()
        self.running(limits=old, task={"log": "2026-12-25/i1", "started": started})
        self.assertEqual(shown(), {"five_hour": (0.4, said), "seven_day": (0.3, ended)})
        self.assertEqual(self.dash.snapshot(NOW)["limits"]["at"], said)
        (self.home / "state" / metrics.DB_FILE).write_text("not a database, but long enough to look at" * 50)
        self.assertEqual(shown()["five_hour"], (0.4, said))

    def test_burn_this_session(self) -> None:
        def state() -> tuple:
            snap = self.dash.snapshot(NOW)
            return snap["mode"], snap["can_burn"], snap["burn"] and snap["burn"]["phase"]

        (self.home / "secrets/claude.env").write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n")
        config = self.home / "queue/config.toml"
        config.write_text(config.read_text().replace("hours = 24", "hours = 168"))
        self.dash.load_config()
        self.assertEqual(state(), ("idle", False, None))  # the window is open: tasks run anyway
        with self.assertRaises(D.T.Refused):
            self.dash.act("burn_session", NOW)
        resets = NOW + dt.timedelta(hours=2)
        self.ui(limits={"unifiedWindows": {"five_hour": {"utilization": 0.2, "resetsAt": resets.timestamp()}}})
        self.dash.act("pause", NOW)
        self.assertEqual(state(), ("paused", True, None))
        with mock.patch.object(D.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertIn("A run is starting", self.dash.act("burn_session", NOW))
        self.assertEqual(run.call_args.args[0][-1], D.SERVICE)
        self.assertEqual(state(), ("idle", False, "active"))
        self.assertEqual(self.dash.snapshot(NOW)["burn"]["until"], resets.isoformat())
        with self.assertRaises(D.T.Refused):
            self.dash.act("burn_session", NOW)
        self.assertEqual(self.dash.snapshot(resets)["mode"], "paused")  # over: the pause is back
        self.dash.act("stop_burn", NOW)
        self.assertEqual(state(), ("paused", True, None))

    def test_pause_ends_a_burn(self) -> None:
        record = {"id": "b", "asked_at": NOW.isoformat(), "phase": "active", "resets_at": None}
        path = self.home / "state" / D.R.BURN_FILE
        path.write_text(json.dumps(record))
        self.assertEqual(self.dash.snapshot(NOW)["burn"], {"phase": "active", "until": None, "clis": ["Claude"]})
        self.dash.act("pause", NOW)
        self.assertFalse(path.exists())

    def test_no_burn_during_a_cooldown(self) -> None:
        self.dash.act("pause", NOW)
        until = (NOW + dt.timedelta(hours=1)).isoformat()
        (self.home / "state/cooldown.json").write_text(json.dumps({"until": until, "reason": "session usage limit"}))
        self.assertFalse(self.dash.snapshot(NOW)["can_burn"])
        with self.assertRaises(D.T.Refused):
            self.dash.act("burn_session", NOW)

    def test_run_and_update_when_idle_start_the_service(self) -> None:
        with mock.patch.object(D.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.dash.act("run", NOW)
            self.dash.act("update", NOW)
        self.assertEqual([c.args[0][-1] for c in run.call_args_list], [D.SERVICE, D.SERVICE])
        self.assertFalse((self.home / "state" / D.R.STOP_FILE).exists())

    def test_run_and_update_during_a_run(self) -> None:
        self.running()
        with mock.patch.object(D.subprocess, "run") as run:
            self.assertEqual(self.dash.act("run", NOW), "A run is already going.")
            self.dash.act("update", NOW)
        run.assert_not_called()
        self.assertTrue((self.home / "state" / D.R.STOP_FILE).exists())

    def test_unknown_button(self) -> None:
        with self.assertRaises(ValueError):
            self.dash.act("rm", NOW)


class Feed(Home):
    def feed(self, path: Path, offset: int | None = None, seen: str = "") -> dict:
        got = D.read_feed(path, offset, seen)
        assert got is not None
        return got

    def test_messages(self) -> None:
        items = [
            i
            for m in (
                {"type": "system", "subtype": "init", "model": "claude-x"},
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "thinking", "thinking": "secret thoughts"},
                            {"type": "text", "text": "<b>hi</b>"},
                            {"type": "tool_use", "name": "Bash", "input": {"command": "ls /work/a"}},
                        ]
                    },
                },
                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "fine"}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "no"}]}},
                {"type": "user", "message": {"content": "text"}},
                {"type": "result", "subtype": "success", "num_turns": 3},
                {"type": "result", "subtype": "error_max_turns", "is_error": True},
                {"type": "new_thing"},
                [1],
            )
            for i in D.feed_items(json.dumps(m).encode())
        ]
        self.assertEqual(
            [(i["kind"], i["text"]) for i in items],
            [
                ("start", "Started claude-x"),
                ("text", "<b>hi</b>"),
                ("tool", "ls a"),
                ("error", "no"),
                ("result", "Claude finished after 3 turns. The runner checks the work next."),
                ("error", "Claude stopped: error_max_turns"),
            ],
        )
        self.assertEqual(D.feed_items(b"not json"), [])

    def test_tokens_are_hidden(self) -> None:
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlLWhlcmU"  # made up. gitleaks:allow
        for secret in (GH_TOKEN, "sk-ant-oat01-" + "b" * 40, jwt, "Bearer " + "c" * 30, "password=hunter2hunter2"):
            shown = D.clip(f"x {secret} y", 2000)
            self.assertNotIn(secret[-12:], shown, secret)
            self.assertTrue(shown.startswith("x ") and shown.endswith(" y"), shown)
        name = "RSA PRIVATE" + " KEY-----"  # in two parts, so validate.py doesn't take this file for a leak
        key = f"-----BEGIN {name}\nMIIabc\n-----END {name}"
        self.assertEqual(D.mask(f"a {key} b"), "a [hidden] b")
        self.assertNotIn("ghp_", D.clip("z" * 1990 + " " + GH_TOKEN, 2000))  # masked before it is cut

    def test_follows_and_starts_over(self) -> None:
        path = self.stream(says("one"))
        first = self.feed(path)
        self.assertEqual([i["text"] for i in first["items"]], ["one"])
        with open(path, "a") as f:
            f.write(json.dumps(says("two")) + "\n" + '{"type": "assis')
        more = self.feed(path, first["offset"], first["id"])
        self.assertEqual(([i["text"] for i in more["items"]], more["fresh"]), (["two"], False))
        with open(path, "a") as f:
            f.write('tant", "message": {"content": [{"type": "text", "text": "three"}]}}\n')
        self.assertEqual([i["text"] for i in self.feed(path, more["offset"], more["id"])["items"]], ["three"])
        self.stream(says("a new run, longer than the first one was " * 20))
        again = self.feed(path, more["offset"], more["id"])
        self.assertTrue(again["fresh"])
        self.assertEqual(len(again["items"]), 1)

    def test_long_log_starts_near_the_end(self) -> None:
        path = self.stream(*(says(f"{n} " + "x" * 100) for n in range(100)))
        with mock.patch.object(D, "FEED_FIRST", 1000):
            got = self.feed(path)
        self.assertTrue(got["cut"] and 0 < len(got["items"]) < 10)
        self.assertTrue(got["items"][-1]["text"].startswith("99 "))

    def test_a_huge_line_does_not_block_the_feed(self) -> None:
        path = self.stream(says("x" * 5000), says("after"))
        offset, seen, texts = 0, self.feed(path)["id"], []
        with mock.patch.object(D, "FEED_CHUNK", 1000):
            for _ in range(10):
                got = self.feed(path, offset, seen)
                offset = got["offset"]
                texts += [i["text"] for i in got["items"]]
        self.assertEqual(texts, ["after"])

    def test_log_ids_stay_inside_logs(self) -> None:
        self.stream(says("x"))
        (self.home / "secrets" / D.R.STREAM_FILE).write_text("{}")
        self.assertIsNotNone(self.dash.log_path("2026-12-25/i1"))
        for bad in ("", "2026-12-25/..", "../secrets", "2026-12-25/../../secrets", "2026-12-25/i1/", "2026-12-25/i1\n"):
            self.assertIsNone(self.dash.log_path(bad), bad)


class Online(Home):
    """The dashboard, listening on a free port."""

    def setUp(self) -> None:
        super().setUp()
        self.auth = D.Auth(PASSWORD, "s" * 64)
        self.server = D.Server(("127.0.0.1", 0), self.dash, self.auth, ["127.0.0.1"])
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def call(self, path: str, body: Any = None, token: str = "", **headers: str | None) -> tuple[int, dict, str]:
        """(status, response headers, body). A header given as None is left out."""
        send: dict[str, str | None] = {"Authorization": f"Bearer {token}" if token else None}
        if body is not None:
            send |= {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"}
        send |= {k.replace("_", "-"): v for k, v in headers.items()}
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            data = None if body is None else body if isinstance(body, str) else json.dumps(body)
            conn.request(
                "GET" if body is None else "POST", path, data, {k: v for k, v in send.items() if v is not None}
            )
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read().decode(errors="replace")
        finally:
            conn.close()

    def login(self) -> str:
        status, _, body = self.call("/api/v1/session", {"password": PASSWORD})
        self.assertEqual(status, 200)
        return json.loads(body)["token"]


class Web(Online):
    def test_page_is_public_but_empty_and_locked_down(self) -> None:
        self.assertIn("/", self.server.pages)
        for path in self.server.pages:
            status, headers, _ = self.call(path)
            self.assertEqual(status, 200)
            self.assertIn("default-src 'none'; script-src 'self'", headers["Content-Security-Policy"])
            self.assertNotIn("unsafe", headers["Content-Security-Policy"])
            self.assertNotIn("Set-Cookie", headers)

    def test_app_is_served_with_its_files(self) -> None:
        status, headers, html = self.call("/")
        self.assertEqual((status, headers["Cache-Control"]), (200, "no-store"))
        self.assertIn("img-src 'self' data:; manifest-src 'self'", headers["Content-Security-Policy"])
        self.assertNotRegex(html, r"<style|<script(?![^>]* src=)| style=| on\w+=")  # the CSP would block it
        named = re.findall(r'(?:src|href)="\./([^"]+)"', html)
        self.assertEqual(len([n for n in named if n.startswith("assets/")]), 2, named)
        for name in named:
            status, headers, _ = self.call(f"/{name}")
            self.assertEqual(status, 200, name)
            self.assertEqual("immutable" in headers["Cache-Control"], name.startswith("assets/"), name)
        manifest = json.loads(self.call("/manifest.webmanifest")[2])
        self.assertEqual((manifest["start_url"], manifest["scope"], manifest["display"]), ("./", "./", "standalone"))
        for icon in manifest["icons"]:
            self.assertIn(f"/{icon['src']}", self.server.pages)
        self.assertEqual(self.call("/../dashboard.py")[0], 404)

    def test_the_first_address_of_the_app_still_leads_to_it(self) -> None:
        for path in ("/next", "/next/"):
            status, headers, _ = self.call(path)
            self.assertEqual((status, headers["Location"], headers["Cache-Control"]), (308, "/", "no-store"))
            self.assertEqual(self.call(path, Host="evil.example")[0], 421)

    def test_app_is_compressed_only_when_asked(self) -> None:
        page = self.server.pages["/"]
        self.assertEqual(gzip.decompress(page.small), page.body)
        self.assertNotIn("Content-Encoding", self.call("/")[1])
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", "/", headers={"Accept-Encoding": "gzip, br"})
            res = conn.getresponse()
            self.assertEqual((res.headers["Content-Encoding"], res.read()), ("gzip", page.small))
        finally:
            conn.close()

    def test_sign_ins_that_are_not_valid(self) -> None:
        old = self.auth.issue(0)
        other = D.Auth("another password", "s" * 64).issue(9e9)
        payload = self.auth.issue(9e9).rsplit(".", 1)[0]
        for token in ("", "x", "1.2.3", old, other, payload + ".", payload + ".é"[:1]):
            self.assertEqual(self.call("/api/v1/status", token=token)[0], 401, token)
            self.assertEqual(self.call("/api/v1/runner/pause", {}, token=token)[0], 401, token)
        self.assertFalse((self.home / "PAUSE").exists())
        self.assertEqual(self.call("/api/v1/status", token=self.login())[0], 200)

    def test_a_page_from_before_an_update_is_told_to_reload(self) -> None:
        for path, body in (("/api/state", None), ("/api/action", {"action": "pause"}), ("/api/v1", None)):
            for token in ("", self.login()):
                status, _, got = self.call(path, body, token=token)
                self.assertEqual(status, 404, path)  # a 401 would sign it out
                self.assertIn("reload", json.loads(got)["error"])
        self.assertFalse((self.home / "PAUSE").exists())

    def test_a_blocked_address_can_try_again_later(self) -> None:
        for _ in range(D.LOGIN_TRIES):
            self.assertIsNone(self.auth.login("no", "127.0.0.1", D.time.time()))
        with self.assertRaises(PermissionError):
            self.auth.login(PASSWORD, "127.0.0.1", D.time.time())
        later = D.time.time() + D.LOGIN_WINDOW_S + 1
        self.assertIsNotNone(self.auth.login(PASSWORD, "127.0.0.1", later))

    def test_other_hosts_and_origins_are_refused(self) -> None:
        token = self.login()
        self.assertEqual(self.call("/", Host="evil.example")[0], 421)
        self.assertEqual(self.call("/api/v1/status", token=token, Host=f"evil.example:{self.port}")[0], 421)
        for origin in ("http://evil.example", f"http://127.0.0.1:{self.port + 1}", "null", None):
            self.assertEqual(self.call("/api/v1/runner/pause", {}, token=token, Origin=origin)[0], 403, origin)
        self.assertFalse((self.home / "PAUSE").exists())

    def test_agent_output_is_sent_as_json(self) -> None:
        self.stream(says("<script>alert(1)</script>"))
        status, headers, body = self.call("/api/v1/runs/2026-12-25/i1/activity", token=self.login())
        self.assertEqual((status, headers["Content-Type"]), (200, "application/json"))
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(json.loads(body)["items"][0]["text"], "<script>alert(1)</script>")


class Start(Home):
    def test_refuses_without_password_or_address(self) -> None:
        args = ["--home", str(self.home)]
        self.assertEqual(D.main(args), D.EXIT_CONFIG)
        env = self.home / "secrets/dashboard.env"
        env.write_text(f"DASHBOARD_PASSWORD=short\nDASHBOARD_SECRET={'s' * 64}\n")
        self.assertEqual(D.main(args), D.EXIT_CONFIG)
        env.write_text(f"DASHBOARD_PASSWORD={PASSWORD}\nDASHBOARD_SECRET={'s' * 64}\n")
        self.assertEqual(D.main(args), D.EXIT_CONFIG)  # no [preview] host

    def test_a_bug_in_the_helpers_is_not_the_end(self) -> None:
        bug, other = AttributeError("no such field"), KeyError("x")
        with (
            mock.patch.object(self.dash, "retry_helpers", side_effect=[bug, bug, other, None, other]),
            self.assertLogs(D.log, "ERROR") as logged,
        ):
            for _ in range(5):
                self.dash.run_helpers(NOW)
        self.assertEqual(len(logged.records), 3)  # not again for the same one in a row
        self.assertIn("no such field", logged.output[0])


if __name__ == "__main__":
    unittest.main()
