"""The names this project puts on GitHub: one to write, several to read. Stdlib only.

agent-queue used to be called claude-queue. Its branches, comments, labels and commit statuses from then are still on
GitHub, so they have to count as the bot's own. Everything new gets the current name. The previewer has a copy of this
file (Runner.sync_preview_code), because runner.py doesn't load without it.
"""

import re

NAME = "agent-queue"
OLD_NAMES = ("claude-queue", "agentdiner")  # agentdiner comes next: read already, so that a server can go back to here
SOURCE = "https://github.com/AndyG-0/agent-queue"  # where the code is, if the checkout doesn't say

BRANCH_PREFIX = "agent/"
BRANCH_PREFIXES = (BRANCH_PREFIX, "claude/")
BRANCH_START = "(?:" + "|".join(re.escape(p) for p in BRANCH_PREFIXES) + ")"  # for the start of a regular expression


def mark(kind: str = "", name: str = NAME) -> str:
    """The hidden comment that tells the bot's texts on GitHub apart."""
    return f"<!-- {name}:{kind} -->" if kind else f"<!-- {name} -->"


def current(text: str | None) -> str:
    """A text with old markers under the current name, to look for a marker in it. The rest stays as it is."""
    text = text or ""
    for old in OLD_NAMES:
        text = re.sub(rf"<!-- {re.escape(old)}(?=[ :])", f"<!-- {NAME}", text)
        text = text.replace(f"\nProposed by {old} ", f"\nProposed by {NAME} ")
    return text


def current_status(context: str) -> str:
    """A commit status's name, with an old one under the current name."""
    for old in OLD_NAMES:
        if context.startswith(f"{old}/"):
            return NAME + context.removeprefix(old)
    return context
