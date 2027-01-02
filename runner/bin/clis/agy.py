"""Google's Antigravity CLI (`agy -p`), with a Google AI plan. Written for version 1.6. Experimental: tried against a model
server that only pretends, not yet with a real plan. Where it keeps its login is known only from the program itself.

Not here: going on in a session, chat (a run can't be kept from using tools), API keys (agy doesn't say what a run costs)
and MCP servers. Those are off for the whole image (agy-admin.json in runner/container/), because agy would also start the
ones that a repo brings along.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from .base import Launch
from .home import HomeCli, _read_inside, _write, count, denied, ended, got, parsed, says, table, tokens, uses

ALSO_READ = "If /work/CLAUDE.md exists, read it before you start: it has this repo's rules, like AGENTS.md."
MAX_PROMPT = 100_000  # bytes


class Agy(HomeCli):
    name = "agy"
    label = "Antigravity"
    # Seen with 1.6.7, which gives no answer without www.googleapis.com (it looks up the account there). The last one is
    # where Google renews a login.
    hosts = (
        "daily-cloudcode-pa.googleapis.com",
        "aicode.googleapis.com",
        "www.googleapis.com",
        "oauth2.googleapis.com",
    )
    unneeded = ("play.googleapis.com", "lh3.googleusercontent.com")  # 1.6.7 answers and finishes tasks without them
    secret_env = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
    can = frozenset()
    at = "/home/node/.gemini"
    login_at = "antigravity-cli/antigravity-oauth-token"
    # Since 1.6.7 the login is in the first of these, and the second one belongs to it. agy doesn't document either, so both
    # are kept exactly as it wrote them, in login.json as {"files": {name: text}}.
    unified = (
        "antigravity-cli/antigravity-oauth-token-unified",
        "antigravity-cli/antigravity-oauth-token-unified-session",
    )
    login_command = ("agy", "login", "--no-browser")
    login_over = re.compile(r"UNAUTHENTICATED|not signed in|authentication (?:required|failed)|\bError 401\b", re.I)

    def wrong(self, login: dict) -> str | None:
        """Its form isn't documented, so any JSON object passes, and for the newer login any text."""
        if "files" not in login:
            return None
        files = table(login["files"])
        known = all(name in self.unified and isinstance(text, str) for name, text in files.items())
        return None if known and files.get(self.unified[0]) else "has no login in it"

    def _read_login(self, home: Path, old: bytes = b"") -> bytes | None:
        before = table(parsed(old).get("files"))
        files = dict(before)
        for name in self.unified:
            data = _read_inside(home, name)
            if data is None:
                continue
            if parsed(before.get(name, "")) and not parsed(data):
                continue  # it was JSON, so this is damage
            files[name] = data.decode("latin-1")  # has a character for every byte, so nothing gets lost
        if not files.get(self.unified[0]):
            return super()._read_login(home, old)
        return json.dumps({"files": files}).encode() if files != before else old

    def _put_login(self, home: Path, login: bytes) -> None:
        files = table(parsed(login).get("files"))
        if not files:
            super()._put_login(home, login)
        for name, text in files.items():
            _write(home / name, text.encode("latin-1"))

    def env_args(self) -> list[str]:
        """No update during a run, and at a usage limit stop after a few tries."""
        return ["-e", "AGY_CLI_DISABLE_AUTO_UPDATE=1", "-e", "AGY_CLI_MODEL_API_MAX_RETRIES=3"]

    def home_files(self, home: Path, cfgdir: Path) -> None:
        rules = [
            *(f"command({words})" for words in denied(cfgdir, "Bash")),
            *(f"read_file({pattern})" for pattern in denied(cfgdir, "Read")),
        ]
        (home / "antigravity-cli/settings.json").write_text(json.dumps({"permissions": {"deny": rules}}, indent=2))

    def stdin(self, system: str, prompt: str, cfgdir: Path) -> str:
        """The rules are part of the message, as agy cuts off long files with rules. It also cuts off the end of a message
        of more than about 190 kB, without a word, so a long prompt is in a file."""
        if len(prompt.encode()) > MAX_PROMPT:
            (cfgdir / "prompt.md").write_text(prompt)
            prompt = (
                "Your task is in the file /cfg/prompt.md. It is long: read all of it, part by part, before you start."
            )
        text = f"{system}\n\n{ALSO_READ}\n\n---\n\n{prompt}"
        return json.dumps({"event": "user", "message": {"role": "user", "content": text}}) + "\n"

    def command(self, run: Launch) -> list[str]:
        """The rules from home_files() still count with that flag."""
        return [
            *("agy", "-p", "", "--input-format", "stream-json", "--output-format", "stream-json", "--no-server"),
            *("--dangerously-skip-permissions", "--model", run.model),
        ]

    def usage_command(self) -> list[str]:
        return ["agy", "usage", "--json"]

    def usage(self, out: str, model: str) -> dict:
        """Google counts its own models apart from the others: `gemini-5h` and `gemini-weekly`, or `3p-…`."""
        data = table(table(parsed(out).get("command")).get("data"))
        groups = [table(g).get("buckets") for g in data.get("groups") or []]
        buckets = {str(table(b).get("id")): table(b) for g in groups if isinstance(g, list) for b in g}
        whose, windows = "gemini" if model.startswith("gemini") else "3p", {}
        for ending, name in (("5h", "five_hour"), ("weekly", "seven_day")):
            bucket = buckets.get(f"{whose}-{ending}", {})
            left = bucket.get("remaining_fraction")
            if not isinstance(left, int | float):
                continue
            windows[name] = {"utilization": round(1 - left, 4)}
            try:
                resets = dt.datetime.fromisoformat(str(bucket.get("reset_time")))
                windows[name]["resetsAt"] = int(resets.timestamp())
            except ValueError:
                pass  # nothing is used yet
        return {"unifiedWindows": windows} if windows else {}

    def messages(self, line: str | bytes, words: tuple[str, ...] = ()) -> list[dict]:
        msg = parsed(line)
        step, result = table(msg.get("step_update")), table(msg.get("result"))
        if msg.get("event") == "result":
            used = result.get("usage")
            spent = tokens(
                count(used, "input_tokens"),
                count(used, "output_tokens") + count(used, "thinking_tokens"),
                count(used, "cache_read_tokens"),
            )
            why = None if result.get("status") == "SUCCESS" else str(result.get("error") or "")
            return [ended(why, session_id=result.get("conversation_id"), modelUsage=spent)]
        kind, at, state = step.get("step_type"), step.get("step_index"), step.get("state")
        if kind == "agent_response" and step.get("text_delta"):
            return [says(step["text_delta"])]
        if kind != "tool":
            return []
        tool = table(step.get("tool_info"))
        if state == "ACTIVE":
            args = table(tool.get("parameters"))
            command = args.get("CommandLine")
            return [uses(at, "Bash", {"command": command}) if command else uses(at, step.get("tool_name"), args)]
        why, out = table(tool.get("error")).get("message"), str(tool.get("output") or "")
        code = re.match(r"Command exited with code (\d+)", out)
        return [got(at, state == "ERROR" or bool(code and code[1] != "0"), why or out)]
