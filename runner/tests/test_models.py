"""Tests for which model a run gets (README, "Which model runs what"), and for what is kept about it."""

import json
import unittest
from pathlib import Path
from typing import Any

import test_burn
from test_burn import R


class Models(test_burn.Burn):
    def setUp(self) -> None:
        super().setUp()
        self.r.cfg["claude"]["models"] = {"deps-audit": "sonnet", "proposal": "sonnet"}
        self.does = lambda mounts: {}

    def model(self, kind: str, **fields: Any) -> str:
        """What `claude` is started with for such a task."""
        logs = self.home / "logs" / "t"
        logs.mkdir(exist_ok=True)
        self.r.run_agent(R.Task(kind, "t", "o/app", **fields), "Do it", None, False, logs)
        cmd = self.calls[-1]["cmd"]
        self.assertEqual(cmd.count("--model"), 1)
        return cmd[cmd.index("--model") + 1]

    def issue(self, *mine: str, bots: str = "") -> dict:
        n = self.add(labels=",".join(("code", "ready", *mine)))
        if bots:
            self.bot.label(n, add=bots)
        issue = self.bot.view(n, "number,title,body,labels")
        assert issue is not None
        return issue

    @staticmethod
    def item(name: str) -> Any:
        return next(i for i in R.parse_maintenance((test_burn.ROOT / "MAINTENANCE.md").read_text()) if i.id == name)

    def test_the_config(self) -> None:
        audit, smells = self.item("deps-audit"), self.item("code-smells")
        self.assertEqual(self.model("code", issue=self.issue()), "some-model")
        self.assertEqual(self.model("proposal", issue=self.issue()), "sonnet")
        self.assertEqual(self.model("maintenance", item=audit), "sonnet")
        self.assertEqual(self.model("maintenance", item=smells), "some-model")
        self.assertEqual(self.model("followup", item=audit), "some-model")  # its PR failed: the usual model fixes it
        self.r.cfg["claude"]["models"]["maintenance"] = "other"
        self.assertEqual(self.model("maintenance", item=audit), "sonnet")
        self.assertEqual(self.model("maintenance", item=smells), "other")
        del self.r.cfg["claude"]["models"]
        self.assertEqual(self.model("maintenance", item=audit), "some-model")

    def test_the_owners_label(self) -> None:
        issue = self.issue("model:opus")
        self.assertEqual(self.model("code", issue=issue), "opus")
        self.assertEqual(self.model("proposal", issue=issue), "opus")
        self.assertEqual(self.model("followup", origin=issue), "opus")
        self.assertEqual(self.model("review", origin=self.issue("model:sonnet")), "some-model")

    def test_a_label_that_does_not_count(self) -> None:
        with self.assertLogs(R.log, "WARNING") as logs:
            self.assertEqual(self.model("code", issue=self.issue(bots="model:sonnet")), "some-model")
            self.assertEqual(self.model("code", issue=self.issue("model:opus", "model:sonnet")), "some-model")
            issue = self.issue("model:sonnet")
            self.r.labelled_by_owner = lambda *a: 1 / 0
            self.assertEqual(self.model("code", issue=issue), "some-model")
        self.assertEqual(len(logs.output), 3)

    def test_an_issue_with_a_model_is_not_bundled(self) -> None:
        for labels, alone in (((), False), (("model:sonnet",), True)):
            task = R.Task("code", "t", "o/app", issue=self.issue("proposed", *labels))
            self.assertEqual(self.r.bundleable(task), not alone)

    def finished(self) -> dict:
        lines = (self.r.state / R.EVENTS_FILE).read_text().splitlines()
        return [e for e in map(json.loads, lines) if e["kind"] == "task_finished"][-1]

    def test_what_a_run_used_is_kept(self) -> None:
        self.r.window_reason = lambda now: None
        del self.r.run_log  # the real one
        self.r.data_commit = lambda *a, **k: None
        tokens = {"inputTokens": 1, "outputTokens": 2, "cacheReadInputTokens": 3, "cacheCreationInputTokens": 4}
        used = {"total_cost_usd": 0.5, "modelUsage": {"claude-x": {**tokens, "costUSD": 0.5}}}
        self.does = lambda mounts: {**self.asks(mounts), **used}
        self.add()
        self.r.run_loop()
        counts = {"input": 1, "output": 2, "cache_read": 3, "cache_write": 4}
        want = {"model": "some-model", "resumed": False, "cost_usd": 0.5, "models": {"claude-x": counts}}
        self.assertEqual(self.finished()["used"], want)
        self.does = self.asks  # a Claude Code that doesn't say
        self.add()
        self.r.run_loop()
        self.assertEqual(self.finished()["used"], {"model": "some-model", "resumed": False})

    def test_who_made_it(self) -> None:
        task = R.Task("code", "t", "o/app", cli="claude")
        self.assertEqual((self.r.made_by(task), self.r.signed(task)), ("", ""))  # no agent ran yet
        task.model = "some-model"
        self.assertEqual(self.r.made_by(task), "Claude (`some-model`)")
        self.assertEqual(self.r.signed(task), "\n\n_Done by Claude (`some-model`)._")

    def test_the_running_task_shows_its_model(self) -> None:
        shown: list = []
        self.r.ui = lambda **f: shown.append(f.get("task"))
        self.r.shown = {"id": "t", "cli": "claude", "model": ""}
        self.model("code")
        self.assertIn({"id": "t", "cli": "claude", "model": "some-model"}, shown)
        shown.clear()
        self.r.shown = {"id": "another", "cli": "claude", "model": ""}
        self.model("code")
        self.assertFalse([s for s in shown if s])

    def test_odd_results(self) -> None:
        for out in ("", "not json", "[]", "{}", '{"modelUsage": 5}'):
            self.assertEqual(R.model_usage(out), {})
        self.assertEqual(R.model_usage('{"modelUsage": {"m": null}}'), {"cost_usd": None, "models": {}})

    def test_the_label_is_the_same_everywhere(self) -> None:
        script = (Path(test_burn.ROOT) / "scripts/create-labels.sh").read_text()
        for label in R.MODEL_LABELS:
            self.assertIn(f"\nlabel {label} ", script)


if __name__ == "__main__":
    unittest.main()
