# Memory

What the bot should know about you and your repos, on every run. It lives in [`memory/`](https://github.com/AndyG-0/agentdiner/tree/main/examples/instance/memory) on `main`:

| File | Who writes it | Sent with |
|---|---|---|
| `memory/PREFERENCES.md` | You | every task |
| `memory/LESSONS.md` | The bot, through a reviewed PR | every task |
| `memory/repos/<owner>__<name>.md` | Either | tasks on that repo |

- **Edit your preferences** on GitHub, from the phone if you like. They take effect at the next task.
- **The bot learns through PRs.** Any task (and the weekly dream) can return `lessons`: a repo quirk, a command
  that works, a preference you stated in review. The runner commits them to **one** open PR on a
  `agent/memory-*` branch, labelled `memory`, and keeps adding to it until it is merged or closed.
  Delete or reword lines before merging. A comment on that PR gets a follow-up like any other bot PR.
- **It merges by itself** (`memory` in `[automerge.levels]`; a plain `auto_merge` for your queue repo in `repos.toml` goes
  first). An hour after the last lesson, but at most 3 hours after the first one that nobody reviewed, a separate
  Claude run reviews the PR (`prompts/task-review-memory.md`). With
  nothing above a low finding, it merges `quiet_hours_memory` (4) hours after the last lesson. Findings are
  fixed or refused and reviewed again, as on any PR. A comment or `cq:hold` stops it. If you push to the branch yourself, merge it
  yourself too. `"off"` leaves every memory PR to you.
- **Size:** at most 6000 bytes per file, because every file is in every prompt. CI fails above that, which is
  your cue to prune: fold related lessons together and drop what's no longer true.
- Facts a human contributor would also want (how to run and test the repo) belong in that repo's `CLAUDE.md`.
