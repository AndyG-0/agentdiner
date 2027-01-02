"""Tests for which agent CLI gets a task (docs/reference/agent-clis.md), and for the limits of each."""

import datetime as dt
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import test_burn
from test_burn import LIMIT, R

clis = R.load_clis()
routing = clis.routing


class Other(clis.get("claude").__class__):  # type: ignore[misc]
    """A second CLI: like Claude, but new and with a login of its own."""

    name, label, tested = "other", "Other", False

    def login_file(self, secrets: Path, api_key: bool = False) -> Path:
        return secrets / ("other-api.env" if api_key else "other.env")


class Third(Other):
    name, label, tested = "third", "Third", True
    can = Other.can - {"cost", "no_tools"}

    def login_file(self, secrets: Path, api_key: bool = False) -> Path:
        return secrets / "third.env"


CLIS = {"claude": clis.CLIS["claude"], "other": Other(), "third": Third()}
WINDOW = {"reset": "Friday 00:00 UTC", "hours": 24}


def config(**more: Any) -> dict:
    section = {"version": "1.2.3", "model": "m"}
    cli = {"order": ["claude", "other", "third"], **{n: dict(section, model=f"{n}-model") for n in CLIS}}
    return {"cli": {**cli, **more.pop("cli", {})}, **more}


class Choices(unittest.TestCase):
    def choose(self, cfg: dict | None = None, **how: Any) -> list[str]:
        how = {"kind": "code", "repo": {}, "public": lambda: True, **how}
        return routing.choices(cfg or config(), CLIS, **how)

    def test_what_comes_first(self) -> None:
        both = {"cli": ["third", "claude"], "cli_kinds": {"research": ["other"], "lint-fix": "claude"}}
        kinds = config(cli={"kinds": {"research": ["third"], "docs-drift": ["other", "claude"]}})
        for says, cfg, how, wanted in (
            ("global order", None, {}, ["claude", "other", "third"]),
            ("another order", config(cli={"order": ["third", "claude"]}), {}, ["third", "claude"]),
            ("kind", kinds, {"kind": "research"}, ["third"]),
            ("item", kinds, {"kind": "maintenance", "item": "docs-drift"}, ["other", "claude"]),
            ("repo", kinds, {"repo": both}, ["third", "claude"]),
            ("repo before kind", kinds, {"repo": {"cli": "claude"}, "kind": "research"}, ["claude"]),
            ("repo and kind", kinds, {"repo": both, "kind": "research"}, ["other"]),
            ("repo and item", None, {"repo": both, "kind": "maintenance", "item": "lint-fix"}, ["claude"]),
            ("label", None, {"repo": both, "kind": "research", "label": "third"}, ["third"]),
            ("a label for one that is off", config(cli={"third": {"enabled": False}}), {"label": "third"}, None),
            ("what it can do", None, {"needs": ("no_tools",)}, ["claude", "other"]),
        ):
            with self.subTest(says):
                self.assertEqual(self.choose(cfg, **how), wanted or ["claude", "other"])

    def test_which_ones_are_experimental(self) -> None:
        tested = {name: cli.tested for name, cli in clis.CLIS.items()}
        self.assertEqual(tested, {"claude": True, "agy": True, "codex": False, "opencode": False})

    def test_an_experimental_one_sees_a_private_repo_only_if_it_is_named(self) -> None:
        private: dict[str, Any] = {"public": lambda: False}
        kinds = config(cli={"kinds": {"code": ["other"]}})
        self.assertEqual(self.choose(**private), ["claude", "third"])
        self.assertEqual(self.choose(kinds, **private), [])
        self.assertEqual(self.choose(repo={"cli": ["other"]}, **private), ["other"])
        self.assertEqual(self.choose(repo={"cli_kinds": {"code": "other"}}, **private), ["other"])
        self.assertEqual(self.choose(label="other", **private), ["other"])
        self.assertEqual(self.choose(kind="review", author="other", **private), ["other"])
        self.assertEqual(self.choose(kind="review", author="claude", **private), ["claude"])
        named = config(review={"cli": "other"})
        self.assertEqual(self.choose(named, kind="review", author="claude", **private), ["claude"])
        ours = {"review": {"cli": "other"}}
        self.assertEqual(self.choose(repo=ours, kind="review", author="claude", **private), ["other"])

    def test_what_it_may_do(self) -> None:
        def cfg(work: object, **more: Any) -> dict:
            return config(cli={"order": ["third", "claude"], "third": {"work": work}, **more})

        def first(c: dict, **how: Any) -> str:
            return self.choose(c, **how)[0]

        lint, scan = ({"kind": "maintenance", "item": i} for i in ("lint-fix", "security-scan"))
        for work, kinds in (
            ("all", "code research lint scan"),
            ("basic", "lint"),
            (["maintenance"], "lint scan"),
            (["basic", "research"], "research lint"),
            (["security-scan"], "scan"),
        ):
            got = {"code": {}, "research": {"kind": "research"}, "lint": lint, "scan": scan}
            does = [n for n, how in got.items() if first(cfg(work), **how) == "third"]
            self.assertEqual(does, kinds.split(), work)
        basic = cfg("basic")
        self.assertEqual(self.choose(basic, repo={"cli": ["third", "claude"]}), ["claude"])
        self.assertEqual(self.choose(basic, repo={"cli": "third"}), [])  # nobody else may, so it waits
        self.assertEqual(self.choose(basic, label="third"), ["third"])
        self.assertEqual(self.choose(basic, repo={"cli_kinds": {"code": "third"}}), ["third"])
        self.assertEqual(self.choose(cfg("basic", kinds={"code": ["third"]})), ["third"])
        self.assertEqual(self.choose(cfg("basic", kinds={"dream": ["third"]}), kind="dream", repo=None), ["third"])
        self.assertEqual(self.choose(basic, kind="review", author="third"), ["claude"])

    def test_an_own_model_server_gets_basic_work_unless_the_config_says_more(self) -> None:
        own = {"auth": "none", "version": "1.2.3", "model": "a/b"}
        for section, wanted in (
            (own, routing.BASIC),
            ({**own, "work": "all"}, None),
            ({**own, "work": ["code"]}, ("code",)),
            ({"model": "m"}, None),
        ):
            self.assertEqual(routing.setups({"cli": {"opencode": section}})["opencode"].work, wanted)
        items = R.parse_maintenance((test_burn.ROOT / "MAINTENANCE.md").read_text())
        self.assertLessEqual(set(routing.BASIC), {i.id for i in items})

    def test_the_review(self) -> None:
        for who, author, wanted in (
            ("same", "third", ["third"]),
            ("different", "claude", ["other", "third", "claude"]),
            ("third", "claude", ["third"]),
        ):
            cfg = config(review={"cli": who})
            self.assertEqual(self.choose(cfg, kind="review", author=author, label="other"), wanted)
        off = config(cli={"third": {"enabled": False}})
        self.assertEqual(self.choose(off, kind="review", author="third"), ["claude", "other"])
        repo = {"review": {"cli": "same"}}
        self.assertEqual(
            self.choose(config(review={"cli": "third"}), repo=repo, kind="review", author="other"), ["other"]
        )

    def test_the_reviewers_model(self) -> None:
        one = {"claude": {"model": "m"}, "review": {"model": "big"}}
        self.assertEqual(routing.review_model(one, {}, "claude"), "big")
        cfg = config(review={"cli": "third", "model": "big"})
        self.assertEqual([routing.review_model(cfg, {}, n) for n in CLIS], ["", "", "big"])
        repo = {"review": {"model": {"claude": "best"}}}
        self.assertEqual([routing.review_model(cfg, repo, n) for n in CLIS], ["best", "", ""])
        self.assertEqual(routing.review_model(cfg, {"review": {"cli": "claude"}}, "claude"), "")


class Switches(unittest.TestCase):
    """What the dashboard turned on or off goes before config.toml."""

    def on(self, cfg: dict) -> list[str]:
        return [n for n, s in routing.setups(cfg).items() if s.enabled]

    def test_off_and_on(self) -> None:
        cfg = config(cli={"order": ["claude"], "other": {"enabled": False, "version": "1", "model": "m"}})
        routing.fill_old(routing.switch(cfg, {"claude": False, "other": True, "gone": True}))
        self.assertEqual(self.on(cfg), ["other", "third"])
        self.assertFalse(cfg["claude"]["enabled"])
        self.assertEqual(routing.order(cfg), ["other"])  # last in the order; "third" stays out of it
        found = routing.setups(cfg)
        self.assertEqual(
            [(s.in_config, s.switched) for s in found.values()], [(True, True), (False, True), (True, False)]
        )

    def test_one_that_config_toml_keeps_out_of_the_order_stays_out(self) -> None:
        cfg = routing.switch(config(cli={"order": ["claude"]}), {"other": True})
        self.assertEqual(routing.order(cfg), ["claude"])

    def test_an_old_config(self) -> None:
        cfg = routing.fill_old(routing.switch({"claude": {"model": "m"}, "window": WINDOW}, {"claude": False}))
        self.assertEqual((self.on(cfg), cfg["claude"]["model"]), ([], "m"))

    def test_the_reviewers_model_stays_with_the_cli_it_was_written_for(self) -> None:
        cfg = config(review={"model": "opus"}, cli={n: {"enabled": False, "model": "m"} for n in ("other", "third")})
        routing.switch(cfg, {"claude": False, "other": True})
        self.assertEqual([routing.review_model(cfg, {}, n) for n in CLIS], ["opus", "", ""])

    def test_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / routing.SWITCHES
            self.assertEqual(routing.switches(Path(tmp)), {})
            path.write_text('{"claude": false, "other": "yes"}')
            self.assertEqual(routing.switches(Path(tmp)), {"claude": False})
            path.write_text("{")
            with self.assertLogs("queue", "WARNING"):
                self.assertEqual(routing.switches(Path(tmp)), {})


class Config(unittest.TestCase):
    def check(self, cfg: dict) -> list[str]:
        return routing.check(cfg, CLIS, ["code", "research"])

    def test_an_old_config(self) -> None:
        old = {"claude": {"model": "m", "claude_code_version": "1.2.3", "image": "i"}, "window": WINDOW}
        found = routing.setups(old)
        self.assertEqual(list(found), ["claude"])
        self.assertEqual((found["claude"].version, found["claude"].window), ("1.2.3", WINDOW))
        self.assertEqual(self.check(old), [])
        self.assertEqual(routing.fill_old(json.loads(json.dumps(old))), old)

    def test_a_new_config_for_old_readers(self) -> None:
        cfg = config(container={"image": "i"})
        cfg["cli"]["claude"]["window"] = WINDOW
        routing.fill_old(cfg)
        self.assertEqual((cfg["claude"]["model"], cfg["claude"]["claude_code_version"]), ("claude-model", "1.2.3"))
        self.assertEqual((cfg["claude"]["image"], cfg["window"]), ("i", WINDOW))
        without = routing.fill_old({"cli": {"third": {"version": "1.2.3", "model": "m"}}})
        self.assertEqual((without["claude"]["image"], without["window"]), (routing.IMAGE, {}))
        self.assertEqual([n for n, s in routing.setups(without).items() if s.enabled], ["third"])

    def test_an_api_key_has_no_window(self) -> None:
        key = {"auth": "api_key", "daily_usd_cap": 5, "window": WINDOW, "version": "1.2.3", "model": "m"}
        self.assertEqual(dict(routing.setups({"cli": {"claude": key}})["claude"].window), {})

    def test_mistakes(self) -> None:
        good = {"version": "1.2.3", "model": "m"}
        self.assertEqual(self.check(config()), [])
        for says, cfg in (
            ("not a CLI", {"cli": {"nope": good}}),
            ("unknown key", {"cli": {"claude": {**good, "modle": "x"}}}),
            ("version is missing", {"cli": {"claude": {"model": "m"}}}),
            ("needs daily_usd_cap", {"cli": {"claude": {**good, "auth": "api_key"}}}),
            ("needs daily_usd_cap", {"cli": {"claude": {**good, "auth": "api_key", "daily_usd_cap": True}}}),
            ("doesn't report what a run costs", {"cli": {"third": {**good, "auth": "api_key", "daily_usd_cap": 5}}}),
            ("only for auth", {"cli": {"claude": {**good, "daily_usd_cap": 5}}}),
            ("no CLI is enabled", {"cli": {"claude": {**good, "enabled": False}}}),
            ("has no [cli.other]", {"cli": {"claude": good, "order": ["claude", "other"]}}),
            ("unknown kind", config(cli={"kinds": {"cooking": ["claude"]}})),
            ("unknown kind", {"cli": {"claude": {**good, "work": ["cooking"]}}}),
            ("work must be", {"cli": {"claude": {**good, "work": "lint-fix"}}}),
            ("work must be", {"cli": {"claude": {**good, "work": []}}}),
            ("name the model of each", config(review={"model": "big"})),
            ("both [claude]", {**config(), "claude": good}),
            ("hours is missing", {"cli": {"claude": {**good, "window": {"reset": "Friday 00:00 UTC"}}}}),
        ):
            with self.subTest(says):
                found = self.check(cfg)
                self.assertTrue(any(says in p for p in found), found)

    def test_mistakes_in_a_repo(self) -> None:
        def check(entry: dict) -> list[str]:
            return routing.check_repo("o/app", entry, config(), ["code"])

        self.assertEqual(check({"cli": "other", "cli_kinds": {"code": ["third"]}, "review": {"cli": "claude"}}), [])
        for entry in ({"cli": ["nope"]}, {"cli_kinds": {"cooking": "claude"}}, {"review": {"who": "claude"}}):
            self.assertEqual(len(check(entry)), 1, entry)

    def test_new_repos(self) -> None:
        def check(cli: object) -> list[str]:
            with mock.patch.dict(clis.CLIS, CLIS, clear=True):
                return routing.check_new_repos(config(new_repos={"cli": cli}))

        self.assertEqual(check(["claude", "other"]), [])
        self.assertEqual(len(check(["nope"])), 1)

    def test_the_example(self) -> None:
        text = (test_burn.ROOT / "examples/instance/config.toml").read_text()
        self.assertEqual(routing.setups(tomllib.loads(text))["claude"].window["hours"], 48)


class Several(test_burn.Burn):
    """The runner with two CLIs. Only the container is played."""

    def setUp(self) -> None:
        super().setUp()
        for patch in (mock.patch.dict(clis.CLIS, CLIS, clear=True), mock.patch.dict(self.r.repos["o/app"], {})):
            patch.start()
            self.addCleanup(patch.stop)
        self.r.cfg.update(config(cli={"order": ["claude", "third"]}))
        del self.r.cfg["cli"]["other"]
        for name in ("claude.env", "third.env", "other.env"):
            (self.r.secrets / name).write_text("CLAUDE_CODE_OAUTH_TOKEN=x\n")
        (self.r.secrets / "claude-api.env").write_text("ANTHROPIC_API_KEY=x\n")
        self.r.repo_is_public = lambda repo: True
        del self.r.window_reason, self.r.cfg["window"]
        self.does = self.asks

    def logins(self) -> list[str]:
        """Whose login each run got."""
        out = []
        for call in self.calls:
            at = call["cmd"].index("--env-file")
            out.append(Path(call["cmd"][at + 1]).stem)
        return out

    def cool(self, cli: str, hours: float = 1) -> None:
        self.r.write_json(
            self.r.state_file("cooldown.json", cli),
            {"until": (self.now + dt.timedelta(hours=hours)).isoformat(), "reason": "session usage limit"},
        )

    def test_the_first_free_one_runs(self) -> None:
        self.add()
        self.r.run_loop()
        self.assertEqual(self.logins(), ["claude"])
        cmd = self.calls[0]["cmd"]
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-model")

    def burn_of(self, cli: str) -> dict | None:
        return self.r.read_json(R.cli_file(R.BURN_FILE, cli), None)

    def burn_on(self, cli: str) -> None:
        record = {"id": f"b-{cli}", "asked_at": self.now.isoformat(), "phase": "active", "resets_at": None}
        R.change_burn(self.r.state, lambda old: record, cli)

    def test_a_burn_while_paused_is_for_its_own_cli(self) -> None:
        (self.r.home / "PAUSE").write_text("")
        self.add()
        self.r.run_loop()
        self.assertEqual(self.logins(), [])
        self.burn_on("third")
        self.r.run_loop()
        self.assertEqual(self.logins(), ["third"])
        self.assertEqual([self.r.cli_level(c, self.now) for c in ("claude", "third")], [0, 3])
        self.add(labels="code,ready,cli:claude")
        self.r.run_loop()
        self.assertEqual(self.logins(), ["third"])

    def test_burned_sessions_go_first_and_each_has_its_own_end(self) -> None:
        self.burn_on("third")
        self.add()
        self.r.run_loop()
        self.assertEqual(self.logins(), ["third"])  # Claude comes first in the order
        ends = (self.burn_of("third") or {})["resets_at"]
        self.assertEqual(R.parse_time(ends), self.reset)
        self.burn_on("claude")
        self.assertEqual(sorted(self.r.burning(self.now)), ["claude", "third"])
        self.now = self.reset + dt.timedelta(minutes=1)
        self.assertEqual(self.r.burning(self.now), ["claude"])

    def test_the_reserve_ends_only_its_own_burn(self) -> None:
        self.burn_on("claude")
        self.burn_on("third")
        with mock.patch.object(
            self.r, "reserve_of", side_effect=lambda c, now: "weekly usage 90%" if c == "third" else ""
        ):
            self.r.choose_task()
        self.assertEqual([bool(self.burn_of(c)) for c in ("claude", "third")], [True, False])

    def test_the_burn_that_cut_a_task_off_finishes_it(self) -> None:
        self.burn_on("third")
        self.does = self.half_done
        self.add()
        self.r.run_loop()
        rec = self.burn_of("third") or {}
        self.assertEqual((rec["phase"], rec["resume"]["cli"]), ("finishing", "third"))
        self.assertEqual(self.logins(), ["third"])  # Claude is free, but doesn't start it again
        self.now = self.reset + dt.timedelta(minutes=1)
        self.does = self.asks
        self.r.run_loop()
        self.assertEqual(self.logins(), ["third", "third"])
        self.assertEqual(self.calls[1]["flag"], "--resume")
        self.assertIsNone(self.burn_of("third"))

    def test_a_burn_of_one_that_keeps_no_session_ends_at_its_limit(self) -> None:
        with mock.patch.object(Third, "can", Third.can - {"resume"}):
            self.burn_on("third")
            self.does = self.half_done
            self.add(labels="code,ready,cli:third")
            self.r.run_loop()
        self.assertIsNone(self.calls[0]["flag"])
        self.assertIsNone(self.burn_of("third"))

    def own_server(self) -> None:
        """Third works with the owner's own model server, and does only lint-fix without being asked by name."""
        self.r.cfg["cli"]["third"].update(
            auth="none", server={"url": "http://model.example.lan:1/v1"}, work=["lint-fix"]
        )
        for patch in (
            mock.patch.object(Third, "problem", return_value=None),
            mock.patch.object(clis.server, "write"),
            mock.patch.object(self.r, "server_taken", return_value=False),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_own_server_works_during_a_pause(self) -> None:
        self.own_server()
        self.add()
        mine = self.add(labels="code,ready,cli:third")
        (self.r.home / "PAUSE").write_text("mode: stop\n")
        self.assertIsNone(self.r.choose_task())
        (self.r.home / "PAUSE").write_text("")
        task = self.r.choose_task()
        assert task is not None
        self.assertEqual((task.cli, task.issue["number"]), ("third", mine))
        self.burn_on("claude")
        self.assertEqual(self.r.cli_level("third", self.now), 3)  # nor does another CLI's burn hold it

    def test_a_resumed_one_works_while_everything_is_paused(self) -> None:
        self.add(labels="code,ready,cli:claude")
        mine = self.add(labels="code,ready,cli:third")
        stop, again = self.r.home / "PAUSE", self.r.state / "resume-third"
        again.touch()
        os.utime(again, (1, 1))  # from an earlier stop
        stop.write_text("mode: stop\n")
        self.assertIsNone(self.r.choose_task())
        again.write_text("")
        task = self.r.choose_task()
        assert task is not None
        self.assertEqual((task.cli, task.issue["number"]), ("third", mine))
        self.assertEqual(self.r.usable(self.now), ["claude", "third"])  # only the search was for that one
        with mock.patch.object(self.r, "window_reason", return_value="outside burn window"):
            self.assertIsNone(self.r.choose_task())  # as if nothing was paused
        (self.r.state / "pause-third").touch()
        self.assertIsNone(self.r.choose_task())
        (self.r.state / "pause-third").unlink()
        self.burn_on("claude")
        self.assertEqual(self.r.cli_level("third", self.now), 3)  # a burn of another one doesn't hold it

    def test_a_resumed_one_brings_no_push_along_and_run_now_still_works(self) -> None:
        number = self.add(labels="code,ready,cli:claude")
        (self.r.home / "PAUSE").write_text("mode: stop\n")
        (self.r.state / "resume-third").touch()
        push = R.Task("workflow-push", "w", "o/app", issue=self.bot.view(number, "number,title,labels"))
        with mock.patch.object(self.r, "candidate_issues", return_value=[(push.issue, push, "")]):
            self.assertIsNone(self.r.pick_despite_pause(self.now, None))
        with mock.patch.object(self.r, "overrides_pause", return_value=True):  # Run now, pressed since the stop
            task = self.r.choose_task()
        self.assertEqual(task and task.cli, "claude")

    def test_only_a_resumed_one_answers_messages(self) -> None:
        store = mock.Mock(next_chat=lambda: None, chat_runs=lambda since: [])
        (self.r.home / "PAUSE").write_text("mode: stop\n")
        self.assertIn("Answers are paused", self.r.chat_wait(self.now, store) or "")
        (self.r.state / "resume-third").touch()
        self.assertIn("Answers are paused", self.r.chat_wait(self.now, store) or "")
        (self.r.state / "resume-claude").touch()
        self.assertIsNone(self.r.chat_wait(self.now, store))

    def test_the_own_server_has_work_first_if_others_go_on(self) -> None:
        self.own_server()
        for at, labels in (("01", "code,ready"), ("02", "code,ready,cli:third")):  # the older one is first
            with mock.patch.object(test_burn.tasks, "stamp", return_value=f"2026-01-{at}T00:00:00Z"):
                self.add(labels=labels)
        for others, wanted in ((False, "claude"), (True, "third")):
            with self.subTest(others=others), mock.patch.object(self.r, "others_work", return_value=others):
                task = self.r.choose_task()
                self.assertEqual(task and task.cli, wanted)

    def test_the_own_server_takes_maintenance_that_it_may_do(self) -> None:
        self.own_server()
        with mock.patch.object(self.r, "pick_maintenance", return_value=None) as pick:
            self.assertIsNone(self.r.pick_own_server(self.now))
        pick.assert_called_once_with(self.now, cli="third")

    def test_a_cooldown_or_pause_moves_the_work(self) -> None:
        self.cool("claude")
        self.add()
        self.r.run_loop()
        self.assertEqual(self.logins(), ["third"])
        cmd = self.calls[0]["cmd"]
        self.assertEqual(cmd[cmd.index("--model") + 1], "third-model")
        log = Path(self.calls[0]["mounts"]["/out"]).name
        self.assertTrue(log)
        self.assertTrue(any(f.read_text() == "third" for f in self.r.logs.rglob(clis.RUN_FILE)))
        (self.r.state / "pause-third").touch()
        self.assertIn("cooldown until", self.r.cooling_down(self.now))
        self.add()
        self.r.run_loop()
        self.assertEqual(len(self.calls), 1)

    def test_a_limit_during_a_task_moves_it_to_the_next(self) -> None:
        def does(mounts: dict) -> dict:
            return self.half_done(mounts) if len(self.calls) == 1 else self.asks(mounts)

        self.does = does
        self.add()
        self.r.run_loop()
        self.assertEqual(self.logins(), ["claude", "third"])
        self.assertTrue((self.r.state / "cooldown.json").exists())
        self.assertFalse((self.r.state / "cooldown-third.json").exists())
        self.assertIn("half", self.git("-C", self.calls[1]["mounts"]["/work"], "log", "--format=%s", "--all"))

    def test_a_login_that_has_ended(self) -> None:
        def ready(cli: Any, *_: Any) -> Any:
            raise clis.LoginError("it is gone")

        n = self.add()
        with (
            mock.patch.object(clis.CLIS["claude"].__class__, "ready", ready),
            mock.patch.object(self.r, "ntfy") as ntfy,
        ):
            self.r.run_loop()
            told = [c.args[0]["kind"] for c in ntfy.call_args_list]
            self.assertEqual(told.count("needs_you"), 2)
            self.r.set_cooldown("login", self.now + dt.timedelta(hours=2), "third")  # still so: nothing new to say
            self.assertEqual(ntfy.call_count, len(told))
        self.assertEqual(self.calls, [])
        for name in ("cooldown.json", "cooldown-third.json"):
            self.assertEqual(json.loads((self.r.state / name).read_text())["reason"], routing.LOGIN_ENDED)
        self.assertIsNone(self.r.blocked("claude", self.now + dt.timedelta(hours=2)))
        self.assertIn("Claude needs a new login", json.dumps(self.bot.view(n, "comments")))

    def test_limits_of_all_stop_the_run(self) -> None:
        self.does = lambda mounts: LIMIT
        self.add()
        self.add("Another")
        self.r.run_loop()
        self.assertEqual(self.logins(), ["claude", "third"])
        self.assertTrue((self.r.state / "cooldown-third.json").exists())
        self.assertTrue((self.r.state / "limits-third.json").exists())

    def test_other_failures_do_not_move_it(self) -> None:
        self.does = lambda mounts: {"is_error": True, "result": "Something broke"}
        self.add()
        self.r.run_loop()
        self.assertNotIn("third", self.logins())

    def test_the_owners_label(self) -> None:
        self.add(labels="code,ready,cli:third")
        self.r.run_loop()
        self.assertEqual(self.logins(), ["third"])
        self.cool("third")
        self.add(labels="code,ready,cli:third")
        self.r.run_loop()
        self.assertEqual(self.logins(), ["third"])  # it waits for that one

    def test_labels_that_do_not_count(self) -> None:
        self.r.cfg["cli"]["order"] = ["third", "claude"]
        for labels, wanted in (
            ("cli:nope", "third"),
            ("cli:claude,cli:third", "third"),
            ("model:opus", "claude"),
            ("cli:claude", "claude"),
        ):
            n = self.add(labels=f"code,ready,{labels}")
            task = R.Task("code", "t", "o/app", issue=self.bot.view(n, "number,title,body,labels"))
            self.assertTrue(self.r.routed(task, self.now))
            self.assertEqual(task.cli, wanted, labels)
            self.assertFalse(self.r.bundleable(task))
        n = self.add()
        self.bot.label(n, add="cli:claude")
        task = R.Task("code", "t", "o/app", issue=self.bot.view(n, "number,title,body,labels"))
        self.assertTrue(self.r.routed(task, self.now))
        self.assertEqual(task.cli, "third")  # the bot can't choose

    def test_the_window_of_each(self) -> None:
        far = f"{self.now + dt.timedelta(days=3):%a} 00:00 UTC"
        self.r.cfg["cli"]["claude"]["window"] = {"reset": far, "hours": 1}
        task = R.Task("code", "t", "o/app")
        self.assertIsNone(self.r.window_reason(self.now))  # the other one has none
        self.assertTrue(self.r.routed(task, self.now))
        self.assertEqual(task.cli, "third")
        on_a_pr = R.Task("followup", "t", "o/app", pr={"number": 1})
        self.assertTrue(self.r.routed(on_a_pr, self.now))
        self.assertEqual(on_a_pr.cli, "claude")  # open PRs don't wait for it
        (self.r.state / "pause-third").touch()
        self.assertIn("outside burn window", self.r.window_reason(self.now))
        self.assertFalse(self.r.routed(task, self.now))

    def test_without_a_login_it_gets_nothing(self) -> None:
        (self.r.secrets / "claude.env").unlink()
        self.assertEqual(self.r.usable(self.now), ["third"])
        (self.r.secrets / "third.env").write_text("")  # there, but with nothing in it
        self.assertEqual(self.r.usable(self.now), ["claude", "third"])  # so a task says what is wrong

    def test_a_private_repo(self) -> None:
        self.r.cfg["cli"] = {"order": ["other"], "other": {"version": "1.2.3", "model": "m"}}
        self.r.repo_is_public = lambda repo: False
        self.add()
        self.r.run_loop()
        self.assertEqual(self.calls, [])
        self.r.repos["o/app"] = {"cli": ["other"]}
        self.r.run_loop()
        self.assertEqual(self.logins(), ["other"])

    def test_the_review_goes_to_the_author(self) -> None:
        self.r.write_json(R.GATES_FILE, {"o/app#7": {"sha": "abc", "cli": "third"}})
        for who, wanted in (("same", "third"), ("different", "claude")):
            self.r.cfg["review"] = {"cli": who}
            task = R.Task("review", "t", "o/app", pr={"number": 7})
            self.assertTrue(self.r.routed(task, self.now))
            self.assertEqual(task.cli, wanted)

    def key(self) -> None:
        self.r.cfg["cli"]["claude"].update(auth="api_key", daily_usd_cap=1)
        del self.r.cfg["cli"]["third"]

    def test_the_spend_cap(self) -> None:
        def does(mounts: dict) -> dict:
            return {**self.asks(mounts), "total_cost_usd": 0.6}

        self.key()
        self.does = does
        for title in "abc":
            self.add(title)
        self.r.run_loop()
        budgets = [c["cmd"][c["cmd"].index("--max-budget-usd") + 1] for c in self.calls]
        self.assertEqual((self.logins(), budgets), (["claude-api"] * 2, ["1.00", "0.40"]))
        self.assertIn("daily spend cap of $1", self.r.cooling_down(self.now))
        self.assertIsNone(self.r.blocked("claude", self.now + dt.timedelta(days=1)))

    def test_a_run_that_stops_at_the_cap(self) -> None:
        self.key()
        self.does = lambda mounts: {"is_error": True, "subtype": "error_max_budget_usd", "total_cost_usd": 0.9}
        self.add()
        self.r.run_loop()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.r.read_json("cooldown.json", {})["reason"], "daily spend cap")

    def test_an_experimental_review_never_merges(self) -> None:
        self.assertEqual([self.r.is_tested(n) for n in ("claude", "other", "gone")], [True, False, False])

    def test_who_answers_messages(self) -> None:
        self.r.cfg["cli"]["order"] = ["third", "claude"]
        self.assertEqual(self.r.chat_cli("o/app"), "claude")  # the other can't run without tools
        self.r.cfg["chat"] = {"model": "small"}
        self.assertEqual(self.r.chat_model("claude"), "small")
        self.assertEqual(self.r.chat_model("third"), "third-model")


if __name__ == "__main__":
    unittest.main()
