"""State files that several processes change: nothing that one of them writes may get lost."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import runner as R  # noqa: E402

COUNT = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import runner as R
r = object.__new__(R.Runner)
r.state, r.readonly = Path(sys.argv[2]), False
for n in range(100):
    with r.update_json("x.json") as data:
        data["total"] = data.get("total", 0) + 1
        data[f"{sys.argv[3]}-{n}"] = True
"""


class StateCase(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.state = Path(d.name)
        self.r, self.other = self.make(), self.make()

    def make(self, readonly=False):
        r = object.__new__(R.Runner)
        r.state, r.readonly = self.state, readonly
        return r

    def put(self, data):
        (self.state / "x.json").write_text(json.dumps(data))

    def get(self):
        return json.loads((self.state / "x.json").read_text())


class StateFileTests(StateCase):
    def test_processes_lose_nothing(self):
        procs = [
            subprocess.Popen([sys.executable, "-c", COUNT, str(Path(R.__file__).parent), str(self.state), name])
            for name in "abc"
        ]
        self.assertEqual([p.wait(60) for p in procs], [0, 0, 0])
        self.assertEqual(self.get()["total"], 300)
        self.assertEqual(len(self.get()), 301)

    def test_a_failed_change_is_not_written(self):
        self.put({"a": 1})
        with self.assertRaises(ValueError), self.r.update_json("x.json") as data:
            data["a"] = 2
            raise ValueError
        self.assertEqual(self.get(), {"a": 1})
        with self.r.update_json("x.json") as data:  # and the lock is free again
            data["a"] = 3
        self.assertEqual(self.get(), {"a": 3})

    def test_no_change_writes_nothing(self):
        with self.r.update_json("x.json") as data:
            self.assertEqual(data, {})
        self.assertFalse((self.state / "x.json").exists())

    def test_a_file_that_is_no_object_starts_over(self):
        for text in ("[1]", "{", "null"):
            (self.state / "x.json").write_text(text)
            with self.r.update_json("x.json") as data:
                data["a"] = 1
            self.assertEqual(self.get(), {"a": 1})
            (self.state / "x.json").write_text(text)
            draft, save = self.r.draft_json("x.json")
            draft["a"] = 2
            save()
            self.assertEqual(self.get(), {"a": 2})

    def test_a_change_inside_a_change_is_refused(self):
        with self.assertRaises(R.RunnerError), self.r.update_json("x.json"), self.r.update_json("x.json"):
            pass
        with self.r.update_json("x.json") as a, self.r.update_json("y.json") as b:  # two files are fine
            a["n"] = b["n"] = 1

    def test_read_only_writes_nothing(self):
        self.put({"a": 1})
        r = self.make(readonly=True)
        with r.update_json("x.json") as data:
            data["a"] = 2
        draft, save = r.draft_json("x.json")
        draft["a"] = 3
        save()
        self.assertEqual(self.get(), {"a": 1})
        self.assertEqual([p.name for p in self.state.iterdir()], ["x.json"])

    def test_a_draft_keeps_what_others_wrote(self):
        self.put({"pr1": {"sha": "a", "review": {"n": 1}}, "pr2": {"sha": "b"}, "gone": {}})
        draft, save = self.r.draft_json("x.json")
        draft["pr1"]["sha"] = "new"
        del draft["gone"]
        with self.other.update_json("x.json") as data:
            data["pr1"]["review"]["n"] = 2
            data["pr2"]["sha"] = "c"
            data["pr3"] = {"sha": "d"}
        save()
        self.assertEqual(
            self.get(), {"pr1": {"sha": "new", "review": {"n": 2}}, "pr2": {"sha": "c"}, "pr3": {"sha": "d"}}
        )

    def test_a_second_save_repeats_nothing(self):
        draft, save = self.r.draft_json("x.json")
        draft["a"] = {"status": "requested"}
        save()
        with self.other.update_json("x.json") as data:
            data["a"]["status"] = "up"
        draft["a"]["comment"] = 7
        save()
        self.assertEqual(self.get(), {"a": {"status": "up", "comment": 7}})

    def test_a_draft_restores_an_entry_it_changed(self):
        self.put({"a": {"n": 1, "m": 1}})
        draft, save = self.r.draft_json("x.json")
        draft["a"]["n"] = 2
        with self.other.update_json("x.json") as data:
            del data["a"]
        save()
        self.assertEqual(self.get(), {"a": {"n": 2, "m": 1}})

    def test_a_damaged_file_is_reported_and_kept(self):
        for raw in (b'{"a": {"feedback_at": "2026', b"\xff\xfe", b"\0\0\0\0", b""):
            (self.state / "x.json").write_bytes(raw)
            r = self.make()
            with self.assertLogs(R.log, "WARNING") as logs:
                self.assertEqual(r.read_json("x.json", {"d": 1}), {"d": 1})
                r.read_json("x.json", {})  # said once for the same content
            self.assertEqual(len(logs.output), 1)
            self.assertIn("state/x.json is damaged", logs.output[0])
            self.assertIn("x.json.corrupt", logs.output[0])
            self.assertEqual((self.state / "x.json.corrupt").read_bytes(), raw)
        with r.update_json("x.json") as data:
            data["a"] = 1
        self.assertEqual(self.get(), {"a": 1})
        self.assertEqual((self.state / "x.json.corrupt").read_bytes(), raw)

    def test_a_missing_file_is_not_damaged(self):
        with self.assertNoLogs(R.log, "WARNING"):
            self.assertEqual(self.r.read_json("x.json", {}), {})
        self.assertEqual(list(self.state.iterdir()), [])

    def test_read_only_reports_damage_but_copies_nothing(self):
        (self.state / "x.json").write_text("{")
        with self.assertLogs(R.log, "WARNING"):
            self.assertEqual(self.make(readonly=True).read_json("x.json", {}), {})
        self.assertEqual([p.name for p in self.state.iterdir()], ["x.json"])

    def test_a_copy_that_cannot_be_written_stops_nothing(self):
        (self.state / "x.json").write_text("{")
        (self.state / "x.json.corrupt").mkdir()
        with self.assertLogs(R.log, "WARNING") as logs:
            self.assertEqual(self.r.read_json("x.json", {}), {})
        self.assertIn("could not be kept", logs.output[0])


class FollowupsTests(StateCase):
    def saved(self):
        return json.loads((self.state / "followups.json").read_text())

    def test_keys(self):
        self.assertEqual(R.pr_key("octo-owner/webapp", 7), "octo-owner/webapp#7")
        self.assertEqual(R.pr_key("octo-owner/webapp", "7"), "octo-owner/webapp#7")
        self.assertEqual(R.issue_key(7), "issue#7")

    def test_entries(self):
        key, f = R.pr_key("octo-owner/webapp", 7), self.r.followups
        self.assertEqual((f.all(), f.get(key)), ({}, {}))
        self.assertIsNone(f.update(key, lambda st: {**st, "sha": "a"}))
        self.assertEqual(f.update(key, lambda st: {**st, "gave_up_sha": "b"}), {"sha": "a"})
        self.other.followups.update(R.issue_key(3), lambda _: {"feedback_at": "x"})
        self.assertEqual(f.get(key), {"sha": "a", "gave_up_sha": "b"})
        self.assertEqual(self.saved(), {key: {"sha": "a", "gave_up_sha": "b"}, "issue#3": {"feedback_at": "x"}})
        f.update(key, lambda _: None)
        f.update("not there", lambda _: None)
        self.assertEqual(self.saved(), {"issue#3": {"feedback_at": "x"}})

    def test_the_old_entry_is_a_copy(self):
        f = self.r.followups
        f.update("a", lambda _: {"n": {"x": 1}})

        def change(st):
            st["n"]["x"] = 2
            return st

        old = f.update("a", change)
        self.assertEqual((old, f.get("a")), ({"n": {"x": 1}}, {"n": {"x": 2}}))
        f.update("a", lambda _: old)
        self.assertEqual(f.get("a"), {"n": {"x": 1}})


if __name__ == "__main__":
    unittest.main()
