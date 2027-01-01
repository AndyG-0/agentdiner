"""OpenCode (`opencode run --format json`), with a plan it can sign in to or the owner's own model server (server.py). Written
for version 1.19. Experimental: tried with a small model on Ollama and a model server that only pretends, not yet with a
real plan.

Not here: going on in a session, chat (a run can't be kept from using tools) and API keys that are paid by use (their cost
is only OpenCode's estimate). A repo's own OpenCode settings are off, as they could start any program as an MCP server.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from . import server as own_server
from .base import Launch
from .home import HomeCli, count, denied, ended, got, parsed, says, servers, table, tokens, tools_of, uses

if TYPE_CHECKING:
    from .routing import Setup

MCP_START_MS = 60_000  # npx and uvx download a local server when it first starts
PLAN = re.compile(
    r"-go$|coding|code-plan"
)  # providers whose key belongs to a plan with a fixed price, by OpenCode's name for them

# What it says when it can't reach the model's server, after trying for a minute and a half. "Bad Gateway" comes from the
# gate (cq-gate.py).
NO_SERVER = re.compile(
    r"Cannot connect to API|Unable to connect|ECONNREFUSED|ECONNRESET|EHOSTUNREACH|ETIMEDOUT|Bad Gateway", re.I
)

# Where each provider is, by the name before the / of a model. From OpenCode's own list. Another provider needs its host in
# `[egress] allow`.
PROVIDERS = {
    "opencode": ("opencode.ai",),
    "opencode-go": ("opencode.ai",),
    "openai": ("chatgpt.com", "api.openai.com", "auth.openai.com"),
    "github-copilot": ("api.githubcopilot.com",),
    "zai-coding-plan": ("api.z.ai",),
    "zhipuai-coding-plan": ("open.bigmodel.cn",),
    "kimi-code-plan-global": ("api.kimi.ai",),
    "kimi-code-plan-cn": ("api.kimi.com",),
    "minimax-coding-plan": ("api.minimax.io",),
    "minimax-cn-coding-plan": ("api.minimax.cn",),
    "alibaba-coding-plan": ("coding-intl.dashscope.aliyuncs.com",),
    "alibaba-coding-plan-cn": ("coding.dashscope.aliyuncs.com",),
    "tencent-coding-plan": ("api.lkeap.cloud.tencent.com",),
    "umans-ai-coding-plan": ("api.code.umans.ai",),
    "volcengine-coding-plan": ("ark.cn-beijing.volces.com",),
    "kuae-cloud-coding-plan": ("coding-plan-endpoint.kuaecloud.net",),
}


class OpenCode(HomeCli):
    name = "opencode"
    label = "OpenCode"
    secret_env = ("OPENCODE_API_KEY", "OPENCODE_AUTH_CONTENT")
    can = frozenset({"mcp", "server"})
    at = "/opencode"
    login_at = "opencode/auth.json"
    login_command = ("opencode", "auth", "login")
    login_over = re.compile(r"sign(?:ing)? in again|log(?:ging)? in again|token (?:has )?expired", re.I)
    watched = True

    def reaches(self, setup: Setup) -> tuple[str, ...]:
        """It has no service of its own: each model's provider is somewhere else. The owner's own server isn't on this list,
        as it may be in the home network: see Runner.egress()."""
        if setup.server:
            return ()
        names = [model.partition("/")[0] for model in (setup.model, *setup.models.values())]
        return tuple(dict.fromkeys(host for name in names for host in PROVIDERS.get(name, ())))

    def wrong(self, login: dict) -> str | None:
        for name, entry in login.items():
            kind = table(entry).get("type")
            if kind != "oauth" and not (kind == "api" and PLAN.search(name)):
                return (
                    f"has a login for {name} that isn't known to belong to a plan: it could be paid by use. Take it out "
                    "with `opencode auth logout`, or log in with a plan only"
                )
        return None

    def account(self, login: dict) -> str:
        return json.dumps({name: table(entry).get("accountId") or "" for name, entry in login.items()}, sort_keys=True)

    def env_args(self) -> list[str]:
        settings = {
            "XDG_DATA_HOME": self.at,  # where the login and the sessions are
            "OPENCODE_CONFIG": "/cfg/opencode.json",
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1",  # the list of models that came with this version is enough
        }
        return [a for k, v in settings.items() for a in ("-e", f"{k}={v}")]

    def mcp_usable(self, server: dict) -> bool:
        """Not one with a key or login for its address: OpenCode would need that in its settings, on the disk."""
        return "headersHelper" not in server

    def home_files(self, home: Path, cfgdir: Path) -> None:
        mcp = {
            name: {"type": "remote", "url": server["url"]}
            if server["type"] == "http"
            else {"type": "local", "command": [server["command"], *server["args"]]}
            for name, server in servers(cfgdir).items()
        }
        tools: dict[str, str] = {}
        for name in mcp:
            if only := tools_of(cfgdir, name):
                tools |= {f"{name}_*": "deny", **{f"{name}_{re.sub(r'[^a-zA-Z0-9_-]', '_', t)}": "allow" for t in only}}
        settings = {
            **self.own_provider(cfgdir),
            # Without the project's settings, its AGENTS.md isn't read by itself either. A missing file is no error.
            "instructions": ["/cfg/system.md", "/work/AGENTS.md", "/work/CLAUDE.md"],
            "share": "disabled",
            "autoupdate": False,
            "mcp": {name: {**s, "enabled": True, "timeout": MCP_START_MS} for name, s in mcp.items()},
            "permission": {  # the last rule that fits counts
                "*": "allow",
                **tools,
                "bash": {"*": "allow", **{f"{w}{end}": "deny" for w in denied(cfgdir, "Bash") for end in ("", " *")}},
                "read": {
                    "*": "allow",
                    **{p: "deny" for r in denied(cfgdir, "Read") for p in (r, r.removeprefix("**/"))},
                },
            },
        }
        (cfgdir / "opencode.json").write_text(json.dumps(settings, indent=2))

    @staticmethod
    def own_provider(cfgdir: Path) -> dict:
        """The settings for the owner's own model server. All else that OpenCode asks a model goes there too, such as a
        session's title. A slow model may take as long for an answer as the task may."""
        own = own_server.read(cfgdir)
        if not own:
            return {}
        name, _, model = own["model"].partition("/")
        limits = dict.fromkeys(("timeout", "headerTimeout", "chunkTimeout"), own["timeout_ms"])
        return {
            "enabled_providers": [name],
            "small_model": own["model"],
            "provider": {
                name: {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": name,
                    "options": {"baseURL": own["url"], **limits},
                    "models": {
                        model: {
                            "name": model,
                            "tool_call": True,
                            "limit": {"context": own["context"], "output": own["output"]},
                        }
                    },
                }
            },
        }

    def command(self, run: Launch) -> list[str]:
        """The logs are how a run that waits for a usage limit shows: see stuck()."""
        return [
            *("opencode", "run", "--pure", "--format", "json", "--auto", "--print-logs", "--log-level", "WARN"),
            *("--model", run.model),
        ]

    def stuck(self, line: str) -> bool:
        """At the limit of a plan, OpenCode waits until it ends without a word in its output. It tries again by itself after
        a short 429, so only what names a limit counts. The title of the session comes from another, small model."""
        return (
            "level=ERROR" in line
            and "small=true" not in line
            and bool(re.search(r"usage limit|usage exceeded", line, re.I))
        )

    def no_server(self, code: int | None, out: str, err: str) -> bool:
        if code == 0:
            return False
        final = parsed(out)
        logged = [line for line in err.splitlines() if "level=ERROR" in line]
        return bool(NO_SERVER.search(str(final.get("result") or "") if final else "".join(logged[-1:])))

    def messages(self, line: str | bytes, words: tuple[str, ...] = ()) -> list[dict]:
        msg = parsed(line)
        kind, part = msg.get("type"), table(msg.get("part"))
        if kind == "text":
            return [says(part.get("text"))]
        if kind == "tool_use":
            state, call = table(part.get("state")), part.get("callID")
            code = table(state.get("metadata")).get("exit")
            failed = state.get("status") == "error" or code not in (None, 0)
            name = "Bash" if part.get("tool") == "bash" else part.get("tool")
            return [uses(call, name, state.get("input")), got(call, failed, state.get("error") or state.get("output"))]
        if kind == "step_finish" and part.get("reason") != "tool-calls":
            return [ended(session_id=msg.get("sessionID"))]
        if kind == "error":
            error = table(msg.get("error"))
            data = table(error.get("data"))
            why = str(data.get("message") or error.get("name") or "")
            return [ended(why, session_id=msg.get("sessionID"), api_error_status=data.get("statusCode"))]
        return []

    def last_result(self, stream: Path, model: str = "") -> tuple[str, dict]:
        """With the tokens, which it reports for each step."""
        out, limits = super().last_result(stream, model)
        final = parsed(out)
        if final.get("type") != "result":
            return out, limits
        new = said = cached = stored = 0
        with open(stream, encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"step_finish"' in line:
                    used = table(table(parsed(line).get("part")).get("tokens"))
                    new += count(used, "input")
                    said += count(used, "output") + count(used, "reasoning")
                    cached += count(used.get("cache"), "read")
                    stored += count(used.get("cache"), "write")
        final["modelUsage"] = {model or self.name: tokens(new, said, cached, stored)[""]}
        return json.dumps(final, ensure_ascii=False) + "\n", limits
