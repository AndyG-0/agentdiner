"""The queue-data skill's API client: it only reads, only from /api/v1, and never shows its token."""

import contextlib
import importlib.util
import io
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[2] / ".claude" / "skills" / "queue-data"
spec = importlib.util.spec_from_file_location("cq_api", SKILL / "cq-api.py")
assert spec and spec.loader
cq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cq)

TOKEN = "cqt_secret-token"


class PathTests(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(cq.request_path("/status"), "/api/v1/status")
        self.assertEqual(cq.request_path("/api/v1/prs/octo-owner/app.js/4"), "/api/v1/prs/octo-owner/app.js/4")
        self.assertEqual(cq.request_path("/tasks?state=all&q=a+b%20c"), "/api/v1/tasks?state=all&q=a+b%20c")
        for bad in (
            "",
            "status",
            "/../login",
            "/a/./b",
            "//evil.example/x",
            "/%2e%2e/x",
            "@evil.example/",
            "/a b",
            "/a#b",
        ):
            with self.subTest(bad), self.assertRaises(ValueError):
                cq.request_path(bad)
        with self.assertRaises(ValueError):
            cq.request_path("/tasks?q=a b\r\nX: y")

    def test_base_url(self):
        self.assertEqual(cq.base_url("http://server:18080/\n"), "http://server:18080")
        self.assertEqual(cq.base_url("https://server.example/api/v1"), "https://server.example")
        for bad in ("", "server:18080", "file:///etc", "http://user:pw@server", "http://server/other"):
            with self.subTest(bad), self.assertRaises(ValueError):
                cq.base_url(bad)


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.seen = seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.command, self.path, self.headers["Authorization"]))
                code = {"/api/v1/moved": 302, "/api/v1/denied": 403}.get(self.path, 200)
                self.send_response(code)
                if code == 302:
                    self.send_header("Location", "/api/v1/status")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.url = Path(tmp.name) / "url"
        self.url.write_text(f"http://127.0.0.1:{server.server_port}\n")
        self.old_url = self.url.with_name("old")

    def call(self, path, token=TOKEN):
        done = mock.Mock(returncode=0 if token else 44, stdout=f"{token}\n", stderr="")
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cq, "URL_FILE", self.url),
            mock.patch.object(cq, "OLD_URL_FILES", (self.old_url,)),
            mock.patch.object(cq.subprocess, "run", return_value=done),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cq.main([path])
        self.assertNotIn("secret", out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def test_reads_with_the_token(self):
        code, out, _ = self.call("/status")
        self.assertEqual((code, out), (0, '{\n "ok": true\n}\n'))
        self.assertEqual(self.seen, [("GET", "/api/v1/status", f"Bearer {TOKEN}")])

    def test_refuses_redirects_and_shows_errors(self):
        code, _, err = self.call("/moved")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 302", err)
        self.assertEqual(len(self.seen), 1)
        self.assertIn("HTTP 403", self.call("/denied")[2])

    def test_the_setup_from_before_the_renames_still_works(self):
        self.url.rename(self.old_url)
        none, old = mock.Mock(returncode=44, stdout=""), mock.Mock(returncode=0, stdout=f"{TOKEN}\n")
        with (
            mock.patch.object(cq, "URL_FILE", self.url),
            mock.patch.object(cq, "OLD_URL_FILES", (self.old_url,)),
            mock.patch.object(cq.subprocess, "run", side_effect=[none, none, old]) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cq.main(["/status"]), 0)
        services = [c.args[0][3] for c in run.call_args_list]
        self.assertEqual(services, ["agentdiner-api", "agent-queue-api", "claude-queue-api"])
        self.assertEqual(len(self.seen), 1)

    def test_missing_setup_is_explained(self):
        self.assertIn("no token in the Keychain", self.call("/status", token="")[2])
        self.assertIn("isn't a read-only API token", self.call("/status", token="secret-session")[2])
        self.url.unlink()
        code, _, err = self.call("/status")
        self.assertEqual(code, 2)
        self.assertIn("is missing", err)
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
