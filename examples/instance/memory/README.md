# memory/

What the bot should remember between runs. The runner puts these files into the system prompt of **every** task,
as trusted instructions: a change gets here only if the owner merges it, or as a lesson that passed an independent review.
This README itself is not sent.

| File | Who writes it | Sent with |
|---|---|---|
| `PREFERENCES.md` | The owner | every task |
| `LESSONS.md` | the bot, through a reviewed PR | every task |
| `repos/<owner>__<name>.md` | either | tasks on that repo |

- **Size cap:** 6000 bytes per file (`MEMORY_MAX_BYTES` in `runner/bin/runner.py`). CI fails above it, and prompts
  truncate. When adding a lesson would take a file over the cap, the runner has a short agent run condense it on the
  memory PR (merging related lessons, dropping superseded ones), or drops the oldest lessons if that fails; the PR
  comment says which, so review the rewrite. You can also prune by hand: fold related lessons into one line, delete
  what's no longer true.
- **How the bot adds lessons:** a task's result can carry `lessons`. The runner commits them to one open PR on a
  `claude/memory-*` branch, labelled `memory`, and keeps adding to it until it is merged or closed. It merges by
  itself after a clean review and a few quiet hours (the manual, "Memory"); `cq:hold` stops it. You can edit or delete
  lines before that, or comment on the PR to have the bot revise it.
- Repo facts that a human contributor would also want (how to run, test, structure) belong in that repo's own
  `CLAUDE.md`. These files are for the owner's preferences and for what the bot learned working here.
