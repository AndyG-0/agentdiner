"""The agent CLIs that the queue can run, one adapter each. base.py says what an adapter does.

The runner loads this package when it starts, not on import (load_clis in runner.py): the previewer uses runner.py's
checks without it. Stdlib only.
"""

from __future__ import annotations

from .base import Ask, Cli, Launch
from .claude import Claude

__all__ = ["CLIS", "DEFAULT", "Ask", "Cli", "Launch", "get"]

CLIS: dict[str, Cli] = {c.name: c for c in (Claude(),)}
DEFAULT = Claude.name


def get(name: str = "") -> Cli:
    """The adapter with this name, or Claude's: everything from before there were several is about that one."""
    return CLIS[name or DEFAULT]
