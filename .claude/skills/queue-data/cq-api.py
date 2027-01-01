#!/usr/bin/env python3
"""Read agentdiner's data from the dashboard's API: one GET request, with a read-only token. Standard library only.

    cq-api.py /status
    cq-api.py '/tasks?state=all&q=memory'

The address is in ~/.config/agentdiner/url and the token in the macOS Keychain (service agentdiner-api). The token
is never printed, and goes only to that address: no redirects, no proxy.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

URL_FILE = Path.home() / ".config" / "agentdiner" / "url"
SERVICE = "agentdiner-api"
# from before the renames: read when there is no new one
OLD_URL_FILES = tuple(Path.home() / ".config" / name / "url" for name in ("agent-queue", "claude-queue"))
OLD_SERVICES = ("agent-queue-api", "claude-queue-api")
PREFIX = "/api/v1"
TIMEOUT_S = 20
SETUP = 'See "Let Claude read the queue" in docs/reference/api.md.'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # urllib then raises HTTPError with the 3xx status


def request_path(arg: str) -> str:
    """The path and query to ask for, or ValueError. Nothing may lead out of /api/v1."""
    path, _, query = arg.removeprefix(PREFIX).partition("?")
    if not re.fullmatch(r"(/[A-Za-z0-9_.-]+)+", path) or {".", ".."} & set(path.split("/")):
        raise ValueError(f"not a path of the API: {path!r} (example: /status)")
    if not re.fullmatch(r"[A-Za-z0-9_.~%&=+:-]*", query):
        raise ValueError("write special characters in the query as %XX, and a space as +")
    return PREFIX + path + (f"?{query}" if query else "")


def base_url(text: str) -> str:
    url = text.strip().rstrip("/").removesuffix(PREFIX)
    if not re.fullmatch(r"https?://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(:\d+)?", url):
        raise ValueError(f"{URL_FILE} must hold only the dashboard's address, like http://server:18080")
    return url


def read_address() -> str:
    return next((f for f in (URL_FILE, *OLD_URL_FILES) if f.exists()), URL_FILE).read_text()


def read_token() -> str:
    for service in (SERVICE, *OLD_SERVICES):
        cmd = ["/usr/bin/security", "find-generic-password", "-s", service, "-w"]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError(f"the macOS Keychain can't be read. {SETUP}") from None
        token = out.stdout.strip()
        if out.returncode or not token:
            continue
        if not re.fullmatch(r"cqt_[A-Za-z0-9_-]+", token):
            raise ValueError(f"the Keychain entry {service!r} isn't a read-only API token (cqt_...). {SETUP}")
        return token
    raise ValueError(f"no token in the Keychain under {SERVICE!r}. {SETUP}")


def fetch(base: str, path: str, token: str) -> str:
    req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"}, method="GET")
    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=TIMEOUT_S) as res:
        return res.read().decode("utf-8", "replace")


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        path = request_path(argv[0])
        try:
            base = base_url(read_address())
        except OSError:
            raise ValueError(f"{URL_FILE} is missing. {SETUP}") from None
        text = fetch(base, path, read_token())
    except ValueError as e:
        print(f"cq-api: {e}", file=sys.stderr)
        return 2
    except urllib.error.HTTPError as e:
        print(f"cq-api: HTTP {e.code}: {e.read(2000).decode('utf-8', 'replace')}", file=sys.stderr)
        return 1
    except OSError as e:  # URLError and time-outs too
        print(f"cq-api: no answer from the dashboard: {e}", file=sys.stderr)
        return 1
    try:
        text = json.dumps(json.loads(text), indent=1, ensure_ascii=False)
    except ValueError:
        pass
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
