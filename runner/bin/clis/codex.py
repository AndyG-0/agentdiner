"""OpenAI's Codex CLI (`codex exec --json`), with a ChatGPT plan. Written for version 0.180. Experimental: tried against a
model server that only pretends, not yet with a real plan.

Not here: going on in a session, chat (a run can't be kept from using tools) and API keys (Codex doesn't say what a run
costs). A repo's own .codex/ folder is ignored, because nothing marks the checkout as trusted. Its AGENTS.md is read.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .base import Launch
from .home import HomeCli, count, denied, ended, got, parsed, says, servers, table, tokens, tools_of, uses

MCP_START_S = 60  # npx and uvx download a local server when it first starts


class Codex(HomeCli):
    name = "codex"
    label = "Codex"
    hosts = ("chatgpt.com", "api.openai.com", "auth.openai.com")
    secret_env = ("CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY")
    can = frozenset({"mcp"})
    at = "/home/node/.codex"
    login_at = "auth.json"
    login_command = ("codex", "login", "--device-auth")
    login_over = re.compile(r"\b401 Unauthorized|not logged in|sign(?:ing)? in again|log(?:ging)? in again", re.I)

    def wrong(self, login: dict) -> str | None:
        if login.get("OPENAI_API_KEY"):
            return "has an API key, which would be paid by use. Log in with ChatGPT instead"
        tokens = login.get("tokens")
        if not isinstance(tokens, dict) or not tokens.get("access_token") or not tokens.get("refresh_token"):
            return "has no ChatGPT login"
        return None

    def account(self, login: dict) -> str:
        return str(login["tokens"].get("account_id") or "")

    def env_args(self) -> list[str]:
        return ["-e", f"CODEX_HOME={self.at}"]

    def mcp_usable(self, server: dict) -> bool:
        """Not one with a key or login for its address: Codex would need that in its settings, on the disk."""
        return "headersHelper" not in server

    def home_files(self, home: Path, cfgdir: Path) -> None:
        out = [
            f"developer_instructions = {_toml((cfgdir / 'system.md').read_text())}",
            'project_doc_fallback_filenames = ["CLAUDE.md"]',  # for a repo without an AGENTS.md
            "check_for_update_on_startup = false",
        ]
        for name, server in servers(cfgdir).items():
            out += ["", f"[mcp_servers.{_toml(name)}]", f"startup_timeout_sec = {MCP_START_S}"]
            if only := tools_of(cfgdir, name):
                out.append(f"enabled_tools = {_toml(only)}")
            if server["type"] == "http":
                out.append(f"url = {_toml(server['url'])}")
            else:
                out += [f"command = {_toml(server['command'])}", f"args = {_toml(server['args'])}"]
        (home / "config.toml").write_text("\n".join([*out, ""]))
        rules = [
            f'prefix_rule(pattern={json.dumps(words.split())}, decision="forbidden")'
            for words in denied(cfgdir, "Bash")
        ]
        (home / "rules").mkdir()
        (home / "rules/default.rules").write_text("\n".join([*rules, ""]))

    def command(self, run: Launch) -> list[str]:
        """Without Codex's own sandbox, which doesn't work in a container without more rights: the container is the
        sandbox. The rules from home_files() still count."""
        return [
            *("codex", "exec", "--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox"),
            *("--model", run.model, "-"),
        ]

    def messages(self, line: str | bytes, words: tuple[str, ...] = ()) -> list[dict]:
        msg = parsed(line)
        kind, item = msg.get("type"), table(msg.get("item"))
        if kind == "turn.completed":
            used = msg.get("usage")
            cached = count(used, "cached_input_tokens")
            new = max(0, count(used, "input_tokens") - cached)  # the one includes the other
            stored = count(used, "cache_write_input_tokens")
            return [ended(modelUsage=tokens(new, count(used, "output_tokens"), cached, stored))]
        if kind == "turn.failed":
            return [ended(str(table(msg.get("error")).get("message") or ""))]
        if kind in ("item.started", "item.completed"):
            return _item(item, kind == "item.completed")
        return []  # `error` too: Codex may try again after one


def _toml(value: object) -> str:
    """A string or a list of strings: JSON has the same form, but for one character."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _item(item: dict, over: bool) -> list[dict]:
    """A step of the run. Commands and MCP tools show when they start, and again when they are over; the others then."""
    kind, at = item.get("type"), item.get("id")
    failed = item.get("status") in ("failed", "declined")
    if kind == "command_execution":
        if over:
            return [got(at, failed, f"exit {item.get('exit_code')}\n{item.get('aggregated_output') or ''}")]
        return [uses(at, "Bash", {"command": item.get("command")})]
    if kind == "mcp_tool_call":
        if over:
            why = table(item.get("error")).get("message")
            return [got(at, failed, why or json.dumps(item.get("result")))]
        return [uses(at, f"mcp__{item.get('server')}__{item.get('tool')}", item.get("arguments"))]
    if not over:
        return []
    if kind == "agent_message":
        return [says(item.get("text"))]
    if kind == "file_change":
        paths = [str(c.get("path")) for c in item.get("changes") or [] if isinstance(c, dict)]
        return [uses(at, "Edit", {"file_path": ", ".join(paths)}), got(at, failed, "")]
    if kind == "web_search":
        return [uses(at, "WebSearch", {"query": item.get("query")}), got(at, failed, "")]
    if kind == "tool_call":  # any other tool. A command is only shown like this if a rule kept it from running
        refused = item.get("tool") == "exec_command"
        return [uses(at, item.get("tool"), {}), got(at, failed or refused, "It didn't run." if refused else "")]
    return []
