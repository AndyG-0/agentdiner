"""The agent CLIs that the queue can run, one adapter each. base.py says what an adapter does.

The runner loads this package when it starts, not on import (load_clis in runner.py): the previewer uses runner.py's
checks without it. Stdlib only.
"""

from __future__ import annotations

from pathlib import Path

from . import routing, server
from .agy import Agy
from .base import Ask, Cli, Launch, LoginError, ServerDown
from .claude import Claude
from .codex import Codex
from .home import HomeCli
from .opencode import OpenCode

__all__ = [
    "CLIS",
    "DEFAULT",
    "RUN_FILE",
    "Ask",
    "Cli",
    "HomeCli",
    "Launch",
    "LoginError",
    "ServerDown",
    "get",
    "of_run",
    "routing",
    "server",
]

CLIS: dict[str, Cli] = {c.name: c for c in (Claude(), Agy(), Codex(), OpenCode())}
DEFAULT = Claude.name
RUN_FILE = "cli"


def get(name: str = "") -> Cli:
    """The adapter with this name, or Claude's: everything from before there were several is about that one."""
    return CLIS[name or DEFAULT]


def of_run(folder: Path) -> Cli:
    """The CLI that a log folder's run was made with: the runner writes its name there, if it isn't Claude."""
    try:
        return CLIS.get((folder / RUN_FILE).read_text().strip()) or CLIS[DEFAULT]
    except OSError:
        return CLIS[DEFAULT]
