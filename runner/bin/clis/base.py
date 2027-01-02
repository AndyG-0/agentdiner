"""What the runner needs from an agent CLI.

An adapter does two things:

- It turns a run into the CLI's own arguments, environment and files. The runner makes the container and decides what is
  mounted: /work (the checkout), /out (the agent's result.json) and /cfg (read-only: settings, rules, MCP servers).
- It turns what the CLI prints into messages of one common form, so that nothing else has to know which CLI ran. The
  common form is that of Claude Code's `--output-format stream-json`, as far as it is used here:

  {"type": "system", "subtype": "init", "model", "mcp_servers": [{"name", "status"}]}
  {"type": "assistant", "message": {"content": [{"type": "text", "text"} | {"type": "tool_use", "id", "name", "input"}]}}
  {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id", "is_error", "content"}]}}
  {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour" | "seven_day":
      {"resetsAt": seconds since 1970, "utilization": 0 to 1}}}}
  {"type": "result", "subtype": "success" or what went wrong, "is_error", "result": its last words, "session_id",
      "num_turns", "total_cost_usd", "api_error_status", "errors", "modelUsage": {model: {"inputTokens", "outputTokens",
      "cacheReadInputTokens", "cacheCreationInputTokens", "costUSD"}}}

  Any message can have a "timestamp". What a CLI doesn't report is left out, never made up.

Whether a task succeeded is not the CLI's to say: that is /out/result.json, which every agent has to write.

A CLI that is configured works on every runner: on the server, and on each machine that joined it. So an adapter also
says what the CLI needs there, for its settings in config.toml: reaches() and problem(). Nothing else may assume where a
login is, or that there is one. tests/test_cli_contract.py checks this for every adapter.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from . import server

if TYPE_CHECKING:
    from .routing import Setup

OVER_BUDGET = "error_max_budget_usd"  # a result's subtype: it stopped at Launch.budget
LOGIN_WAIT_S = (
    90  # longer than usage_command() may take (USAGE_TIMEOUT_S in executor.py): a task must not fail over that
)


class LoginError(RuntimeError):
    """The CLI's login can't be used for a run now. The text says why."""


class ServerDown(LoginError):
    """The CLI needs no login, but the owner's own model server (server.py) doesn't answer this machine. For the queue it is
    the same: the CLI can't work here for now, and the task isn't to blame."""


@dataclasses.dataclass(frozen=True)
class Launch:
    """A run on a task or a chat reply. Its rules are in /cfg/system.md and its prompt comes on stdin."""

    model: str
    max_turns: int
    session: str = ""  # a session's id: to give it one, or with `resume` to go on in it
    resume: bool = False
    mcp: bool = False  # it has MCP servers, set up by mcp_files()
    budget: float = 0  # with an API key: stop at this many US dollars


@dataclasses.dataclass(frozen=True)
class Ask:
    """One question, answered without tools, files or a kept session. The question comes on stdin."""

    model: str
    system: str = ""  # its rules; "": they are in /cfg/system.md
    stream: bool = False  # print messages, for limits() to read, not only the answer
    budget: float = 0


class Cli:
    name = ""  # as in config.toml
    label = ""  # as people know it
    tested = False  # False: experimental
    secret_env: tuple[
        str, ...
    ] = ()  # environment variables with its login: never passed on, see SECRET_ENV in runner.py
    can: frozenset[str] = frozenset()  # resume, mcp, no_tools, turn_cap, limit_report, permission_rules, cost, server
    hosts: tuple[str, ...] = ()  # what it has to reach for its AI service, whatever its settings: see reaches()
    # Hosts that it asks for by itself but works without. They stay refused, and the owner isn't asked about them: only the
    # run's own records have them. If a new version needs one, move it to `hosts`.
    unneeded: tuple[str, ...] = ()
    login_over: re.Pattern[str] | None = None  # what its errors say when the login has ended
    reads_pages = False  # whether pages() can tell what its reader fetches
    watched = False  # whether stuck() has to see what it writes to stderr, while it runs

    def pages(self, line: bytes) -> list[str]:
        """The addresses of the web pages that the CLI is about to fetch itself, from one line of its output. Only what the
        CLI says of its own tool counts, never text that something else wrote."""
        return []

    # ---- what it needs on each runner ----------------------------------------------------------------
    def reaches(self, setup: Setup) -> tuple[str, ...]:
        """The hosts that it has to reach with these settings, on the list of every run (egress.py)."""
        return self.hosts

    def problem(self, secrets: Path, setup: Setup) -> tuple[str, str] | None:
        """Why it can't work on this machine with these settings, and how the owner fixes that. None if it is ready, as far
        as a look at the files here can tell."""
        if setup.server:
            return server.problem(setup.server["url"])
        key = setup.auth == "api_key"
        why = self.login_problem(secrets, key)
        return (why, self.login_help(secrets, key)) if why else None

    # ---- a launch ------------------------------------------------------------------------------------
    def login_file(self, secrets: Path, api_key: bool = False) -> Path:
        """The file or folder in `secrets` with this CLI's login: of its subscription, or its API key."""
        raise NotImplementedError

    def login_changed(self, secrets: Path, api_key: bool = False) -> float:
        """When the login was last made or renewed here, in seconds since 1970. 0 if there is none."""
        try:
            return self.login_file(secrets, api_key).stat().st_mtime
        except OSError:
            return 0

    def login_args(self, secrets: Path, api_key: bool = False) -> list[str]:
        """podman's options that give the container this CLI's login, and no other secret."""
        raise NotImplementedError

    def login_problem(self, secrets: Path, api_key: bool = False) -> str | None:
        """What is wrong with that file, as far as a look at it can tell."""
        raise NotImplementedError

    def login_help(self, secrets: Path, api_key: bool = False) -> str:
        """How the owner logs in. They do it themselves: nothing here asks for the login or passes it on."""
        raise NotImplementedError

    def env_args(self) -> list[str]:
        """podman's options for the environment of every run."""
        return []

    @contextlib.contextmanager
    def ready(self, secrets: Path, cfgdir: Path, wait_s: float = LOGIN_WAIT_S) -> Iterator[None]:
        """Around the run: what login_args() mounts has to exist meanwhile. LoginError if it can't. For a run on the owner's
        own model server, /cfg has its settings (server.read()), and there is no login. `wait_s`: how long to wait for
        another run that has the login, if two can't share it."""
        yield

    def home_args(self, home: Path, at: str) -> list[str]:
        """podman's options to keep the CLI's own files, with its sessions, in the folder `home`, seen as `at`."""
        raise NotImplementedError

    def session_file(self, session: str) -> Path:
        """Where in its home the CLI keeps this session's transcript, for a run in /work."""
        raise NotImplementedError

    def settings_files(
        self, cfgdir: Path, defaults: Path, allow: list[str], deny: list[str], only: bool = False
    ) -> None:
        """Write the permission rules into /cfg: the ones in `defaults` (runner/container/settings.json) and these. With
        `only`, nothing but `allow` is allowed. The rules are in Claude Code's form."""
        settings = json.loads(defaults.read_text())
        rules = settings["permissions"]
        rules["allow"] = [*([] if only else rules["allow"]), *allow]
        rules["deny"] = [*rules["deny"], *deny]
        (cfgdir / "settings.json").write_text(json.dumps(settings, indent=2))

    def mcp_usable(self, server: dict) -> bool:
        """Whether this CLI can use an MCP server (one of mcp_files()'s `servers`)."""
        return "mcp" in self.can

    def mcp_files(self, cfgdir: Path, servers: dict) -> None:
        """Write the settings of the MCP servers into /cfg, in Claude Code's form."""
        (cfgdir / "mcp.json").write_text(json.dumps({"mcpServers": servers}, indent=2))

    def stdin(self, system: str, prompt: str, cfgdir: Path) -> str:
        """What a run gets on stdin. `system`: the text of /cfg/system.md, for a CLI that can't be pointed to it."""
        return prompt

    def command(self, run: Launch) -> list[str]:
        raise NotImplementedError

    def ask_command(self, ask: Ask) -> list[str]:
        raise NotImplementedError

    def usage_command(self) -> list[str]:
        """Prints how much of the plan is used, without asking a model. [] if the CLI has no such command."""
        return []

    def usage(self, out: str, model: str) -> dict:
        """What usage_command() printed, as a rate_limit_event's info. {} if it isn't that. `model`: the one that runs
        here, for a plan that counts models apart. A limit that isn't counting yet has no `resetsAt`."""
        return {}

    # ---- what it printed -----------------------------------------------------------------------------
    def messages(self, line: str | bytes, words: tuple[str, ...] = ()) -> list[dict]:
        """A line of its output as messages of the common form; none if the line is cut off or unknown. `words`: the caller
        only wants messages whose JSON has one of these in it. That is a hint, to save time: others may come too."""
        raise NotImplementedError

    def usage_limit(self, text: str) -> str | None:
        """'session', 'weekly' or None: which usage limit an error text is about."""
        raise NotImplementedError

    def stuck(self, line: str) -> bool:
        """Whether this line on stderr says that the CLI now waits for a usage limit to end, which can take days. The
        runner stops it then. Only if `watched`."""
        return False

    def no_server(self, code: int | None, out: str, err: str) -> bool:
        """Whether a run on the owner's own model server failed because that stopped answering. `out`: last_result()'s."""
        return False

    def read(self, stream: Path, words: tuple[str, ...] = ()) -> Iterator[dict]:
        """The messages of a whole transcript. None if there is no such file."""
        try:
            with open(stream, encoding="utf-8", errors="replace") as f:
                for line in f:
                    yield from self.messages(line, words)
        except OSError:
            pass

    def worked(self, stream: Path) -> bool:
        """Whether the model answered at all in this run."""
        return any(m.get("type") == "assistant" for m in self.read(stream))

    def last_result(self, stream: Path, model: str = "") -> tuple[str, dict]:
        """From a transcript: (the last `result` message as JSON, the last rate_limit_event's info). `model`: the one the
        run was started with, for a CLI that doesn't say which one it used. The last result
        counts, as a background task's notification can start another turn after one. Without a result, only lines that
        aren't JSON are returned (an error the CLI printed before it could start), never the messages themselves: they
        hold the agent's text, and a mention of a usage limit there must not look like a real one to classify()."""
        result = ""
        limits: dict = {}
        plain: list[str] = []
        try:
            with open(stream, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if not line.lstrip().startswith("{"):
                        plain = [*plain, line][-50:]
                        continue
                    for msg in self.messages(line, ('"result"', '"rate_limit_event"')):
                        if msg.get("type") == "result":
                            result = json.dumps(msg, ensure_ascii=False) + "\n"
                        elif msg.get("type") == "rate_limit_event" and isinstance(msg.get("rate_limit_info"), dict):
                            limits = msg["rate_limit_info"]
        except OSError:
            pass
        return result or "".join(plain), limits

    def classify(
        self, exit_code: int | None, timed_out: bool, out: str, err: str, result: dict | None
    ) -> tuple[str, str | None]:
        """How a run ended: (outcome, detail), from last_result()'s text, stderr and the agent's result.json. Outcomes:
        usage_limit, timeout, failed, needs_input, done. The detail of a usage_limit is which one: session, weekly, cap
        (what an API key may spend) or login. That one is no limit, but it is the same for the queue: this CLI can't
        work for now, and the task isn't to blame."""
        final: dict = {}
        try:
            final = json.loads(out) if out.strip() else {}
        except json.JSONDecodeError:
            pass
        if final.get("is_error") or exit_code not in (0, None) or not final:
            said = [str(final.get("result") or ""), " ".join(final.get("errors") or []), err[-4000:]]
            text = " ".join([*said, "" if final else out[-4000:]])
            if self.login_over and (final.get("api_error_status") == 401 or self.login_over.search(text)):
                return "usage_limit", "login"
            kind = self.usage_limit(text)
            if final.get("api_error_status") == 429:
                return "usage_limit", kind or "session"
            if kind:
                return "usage_limit", kind
        if final.get("subtype") == OVER_BUDGET:
            return "usage_limit", "cap"
        if timed_out:
            return "timeout", None
        if result is None:
            how = final.get("subtype") or f"exit {exit_code}"
            return "failed", f"no valid /out/result.json ({self.name} ended with {how})"
        status = result.get("status")
        if status == "needs_input":
            return "needs_input", result.get("question") or result.get("summary")
        if status == "done":
            return "done", None
        return "failed", result.get("summary") or f"agent reported status {status!r}"
