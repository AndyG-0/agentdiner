"""Tests for runner/bin/vault.py. The encryption itself is a stand-in: the real one was checked on the server."""

import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fake_creds
from test_dashboard import D

V = D.M.V
DATA = {"docs": {"Authorization": "Bearer s3cr3t"}}


class Vault(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        fake_creds.install(self)
        self.file = V.File(self.home / "mcp.cred")

    def names(self) -> list[str]:
        return sorted(p.name for p in self.home.iterdir() if not p.name.startswith("."))

    def test_written_and_read(self) -> None:
        self.assertEqual((self.file.read(), self.file.signature()), ({}, None))
        self.file.write(DATA)
        self.assertEqual((self.names(), self.file.read()), (["mcp.cred"], DATA))
        self.assertEqual(stat.S_IMODE(self.file.path.stat().st_mode), 0o600)
        self.assertNotIn(b"s3cr3t", self.file.path.read_bytes())

    def test_decrypted_only_when_it_changed(self) -> None:
        self.file.write(DATA)
        self.file.read()["docs"].clear()  # a copy
        with mock.patch.object(V, "_creds", side_effect=AssertionError):
            self.assertEqual(self.file.read(), DATA)
        V.File(self.file.path).write({"new": {}})
        self.assertEqual(self.file.read(), {"new": {}})

    def test_a_plain_file_is_converted(self) -> None:
        plain = self.home / "mcp.json"
        plain.write_text(json.dumps(DATA))
        with mock.patch.object(V, "TOOL", "no-such-tool"), self.assertRaises(V.Problem):
            self.file.read()
        self.assertEqual(self.names(), ["mcp.json"])
        self.assertEqual((self.file.read(), self.names()), (DATA, ["mcp.cred"]))
        plain.write_text('{"older": {}}')  # it was stopped before the deletion
        self.assertEqual((self.file.read(), self.names()), (DATA, ["mcp.cred"]))

    def test_a_broken_plain_file_is_kept(self) -> None:
        (self.home / "mcp.json").write_text("broken")
        with self.assertRaises(V.Unreadable):
            self.file.read()
        self.assertEqual(self.names(), ["mcp.json"])

    def test_a_text_that_cant_be_read_back_is_not_saved(self) -> None:
        self.file.write(DATA)
        with mock.patch.object(V, "_creds", return_value=b"{}"), self.assertRaises(V.Problem):
            self.file.write({"new": {}})
        self.assertEqual(self.file.read(), DATA)

    def test_one_file_cant_take_anothers_place(self) -> None:
        self.file.write(DATA)
        other = V.File(self.home / "mcp-oauth.cred")
        self.file.path.rename(other.path)
        with self.assertLogs("claude-queue", "WARNING") as logs, self.assertRaises(V.Unreadable) as e:
            other.read()
        self.assertNotIn("s3cr3t", str(e.exception) + str(logs.output))


if __name__ == "__main__":
    unittest.main()
