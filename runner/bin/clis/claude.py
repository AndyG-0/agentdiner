"""Claude Code (`claude -p`). Its stream-json output is the common form, so its messages stay as they are."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .base import Ask, Cli, Launch


class Claude(Cli):
    name = "claude"
    label = "Claude"
    hosts = ("api.anthropic.com",)
    tested = True
    secret_env = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
    reads_pages = True
    can = frozenset({"resume", "mcp", "no_tools", "turn_cap", "limit_report", "permission_rules", "cost"})

    def login_file(self, secrets: Path, api_key: bool = False) -> Path:
        return secrets / ("claude-api.env" if api_key else "claude.env")

    def login_args(self, secrets: Path, api_key: bool = False) -> list[str]:
        return ["--env-file", str(self.login_file(secrets, api_key))]

    def login_problem(self, secrets: Path, api_key: bool = False) -> str | None:
        file, key = self.login_file(secrets, api_key), "ANTHROPIC_API_KEY" if api_key else "CLAUDE_CODE_OAUTH_TOKEN"
        try:
            text = file.read_text()
        except OSError:
            return f"{file} is missing or can't be read"
        if not re.search(rf"^{key}=\S+$", text, re.M):
            return f"{file} has no line {key}=..."
        if not api_key and "ANTHROPIC_API_KEY" in text:
            return f"{file} must not contain ANTHROPIC_API_KEY: it would be used instead of the subscription"
        return None

    def login_help(self, secrets: Path, api_key: bool = False) -> str:
        file, key = self.login_file(secrets, api_key), "ANTHROPIC_API_KEY" if api_key else "CLAUDE_CODE_OAUTH_TOKEN"
        first = (
            "Create an API key in the Claude Console."
            if api_key
            else "On a computer with Claude Code and a browser, run `claude setup-token` and log in. It prints a token."
        )
        return (
            f"{first}\nThen, on the machine that needs it, as the user that runs agentdiner there, run this and paste it:\n"
            f"  (umask 077; printf 'Paste it: '; read -rs t; echo \"{key}=$t\" > {file})"
        )

    def env_args(self) -> list[str]:
        """No update during a run, and at a usage limit stop at once instead of waiting for the reset."""
        return [
            "-e",
            "DISABLE_AUTOUPDATER=1",
            "-e",
            "CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS=0",
            "-e",
            "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1",
        ]  # for --add-dir in command()

    def home_args(self, home: Path, at: str) -> list[str]:
        return ["-e", f"CLAUDE_CONFIG_DIR={at}", "-v", f"{home}:{at}:Z"]

    def session_file(self, session: str) -> Path:
        return Path("projects", "-work", f"{session}.jsonl")

    def settings_files(
        self, cfgdir: Path, defaults: Path, allow: list[str], deny: list[str], only: bool = False
    ) -> None:
        """Also a plugin that is nothing but links to the repo's own skills, agents and commands: see command()."""
        super().settings_files(cfgdir, defaults, allow, deny, only)
        plugin = cfgdir / "repo"
        (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        about = {"name": "repo", "version": "1.0.0", "description": "The repo's own skills, agents and commands"}
        (plugin / ".claude-plugin/plugin.json").write_text(json.dumps(about))
        for part in ("skills", "agents", "commands"):
            link = plugin / part  # for the container only: here it leads nowhere
            link.unlink(missing_ok=True)
            link.symlink_to(f"/work/.claude/{part}")

    def command(self, run: Launch) -> list[str]:
        return [
            *("claude", "-p"),
            *(["--resume" if run.resume else "--session-id", run.session] if run.session else []),
            *("--output-format", "stream-json", "--verbose", "--permission-mode", "dontAsk"),
            *("--max-turns", str(run.max_turns), "--model", run.model),
            *(["--max-budget-usd", f"{run.budget:.2f}"] if run.budget else []),
            # Settings only from /cfg. Claude reads the files in the repo and in its home again while it runs, and a program in
            # the container can write them: they could send Claude's requests, with the login, to a server of its own.
            # Without them Claude doesn't look for the repo's CLAUDE.md, rules, skills and agents either. The other two
            # options bring those back.
            *("--setting-sources", "", "--add-dir", "/work", "--plugin-dir", "/cfg/repo"),
            # Always strict: a repo's own .mcp.json never starts anything.
            *("--strict-mcp-config", *(["--mcp-config", "/cfg/mcp.json"] if run.mcp else [])),
            *("--settings", "/cfg/settings.json", "--append-system-prompt-file", "/cfg/system.md"),
        ]

    def ask_command(self, ask: Ask) -> list[str]:
        return [
            *("claude", "-p", "--output-format"),
            *(["stream-json", "--verbose"] if ask.stream else ["json"]),
            *("--tools", "", "--strict-mcp-config", "--no-session-persistence", "--max-turns", "1"),
            *("--model", ask.model),
            *(["--max-budget-usd", f"{ask.budget:.2f}"] if ask.budget else []),
            *(["--system-prompt", ask.system] if ask.system else ["--system-prompt-file", "/cfg/system.md"]),
        ]

    def messages(self, line: str | bytes, words: tuple[str, ...] = ()) -> list[dict]:
        text = line.decode(errors="replace") if isinstance(line, bytes) else line
        if words and not any(w in text for w in words):
            return []
        try:
            msg = json.loads(text)
        except ValueError:  # cut off by a timeout
            return []
        return [msg] if isinstance(msg, dict) else []

    def pages(self, line: bytes) -> list[str]:
        """Claude writes the call of its WebFetch before the request leaves."""
        out = []
        for msg in self.messages(line, ('"WebFetch"',)):
            content = (msg.get("message") or {}).get("content") if msg.get("type") == "assistant" else None
            for part in content if isinstance(content, list) else []:
                if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") == "WebFetch":
                    url = (part.get("input") or {}).get("url")
                    out += [url] if isinstance(url, str) else []
        return out

    def usage_limit(self, text: str) -> str | None:
        """From messages such as "You've hit your weekly limit"."""
        m = re.search(r"hit your ([\w-]+) limit", text or "", re.I)
        if m:
            return "session" if m.group(1).lower() in ("session", "5-hour", "five-hour") else "weekly"
        if re.search(r"usage limit|rate[ _-]?limit|\b429\b", text or "", re.I):
            return "session"
        return None

    def worked(self, stream: Path) -> bool:
        """Also when the answer's line was cut off."""
        try:
            return bool(re.search(r'"type":\s*"assistant"', stream.read_text(errors="replace")))
        except OSError:
            return False
