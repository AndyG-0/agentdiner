# How it works

```
 phone / laptop                     server (claude-runner user)                       GitHub
 ──────────────                     ───────────────────────────                       ──────
 file issue ──► octo-owner/my-queue     ◄── git pull ── run-queue.sh ◄── systemd timer (every 15 min)
                                                         │
                                                    runner.py (holds the bot token)
                                                         │ 1. gate   2. pick   3. clone into work/
                                                         ▼
                                              podman: claude -p  (no GitHub creds,
                                              only /work, /out, /cfg mounted)
                                                         │ commits locally, writes /out/result.json
                                                         ▼
                                                    runner.py  4. classify  5. check diff
                                                               6. re-run tests in a clean container
                                                               7. publish ──────────────────────► PR on agent/* branch,
                                                                                                    issue comment + label,
                                                                                                    RUN_LOG on runner-data
```

**Pieces**

| Piece | Where | What it does |
|---|---|---|
| Queue | A database on the server, or issues in your private queue repo (see [Where tasks live](../reference/task-storage.md)) | One task per entry, called an issue in this manual. Labels carry the state. |
| Settings, allowlist, memory | `main` of your private queue repo (the *instance*), in `queue/` on the server | Edited by the owner on GitHub. The server pulls before every run and between tasks. |
| Code, prompts, default maintenance items and standards | agentdiner, in `app/` on the server | The same for everyone. It follows `main` or a release channel (see [Changes to the code](../reference/development.md)). |
| Run history | `runner-data` branch | `RUN_LOG.md`, long research write-ups (`research/`), dream journals (`dreams/`). |
| Runner | `runner/bin/runner.py` | Stdlib only. It makes every decision and every GitHub write. |
| Task store | `runner/bin/tasks.py` | Every read and change of a task, in one place: GitHub issues, or a database on the server (see [Where tasks live](../reference/task-storage.md)). The runner loads it. |
| Metrics | `runner/bin/metrics.py`, `tool_problems.py`, `dashboard_metrics.py` | What every run used and got done (see [Metrics](../reference/metrics.md)). The runner loads the first two; the third works out what the dashboard's page shows. |
| CLI adapters | `runner/bin/clis/` | How the runner starts an agent CLI and reads its output. Claude Code and agy, and experimental ones for Codex and OpenCode. |
| Agent | `runner/container/` | A Podman image with a pinned Claude Code version. Disposable, one container per task. |
| Schedule | `runner/systemd/` | A user timer every 15 min, all week. Each fire exits within seconds unless there is work. |

**One run, step by step**

1. **Gate.** Stop if a cooldown from a usage limit is active. If a `PAUSE` file exists, start no new task: run only the
   issues you gave `run-now` [since the pause began](../guides/pausing.md#run-one-task-during-a-pause) and the work on open PRs, then stop.
   With `mode: stop` in the file, open PRs [wait too](../guides/pausing.md#stopping-it-kill-switches).
   Then check the **window**: inside the last 48 h before the reset, everything runs. Outside it, only
   issues labelled `run-now` and the work on open PRs run.
2. **Lock.** `flock` on `state/lane-local.lock`, so runs never overlap. A second run exits at once. Each run also shares
   `state/lock`, which an update, a rollback or a move of the tasks needs for itself. With
   [more runners](../guides/more-runners.md), each has a run of its own next to this one (`runner.py --lane NAME`). What each works on
   is in `state/claims.json`, and two never work on the same repo at once.
3. **Recover.** An issue left `in-progress` by a crash or reboot is marked `blocked` with a comment. It is not retried.
   What another runner worked on when it went away goes back to `ready` instead; after two such losses, that runner
   doesn't get the task again unless you chose it for the task.
4. **Pick**, deterministically: [follow-ups](../guides/pull-requests.md#pr-follow-ups) on the open PRs of `run-now` issues first (your review
   feedback, failed CI, merge conflicts), then `run-now` issues, then follow-ups on the bot's other open PRs,
   then new work: standards uplifts, then `ready` issues (security, bugs, features, maintenance), then due maintenance
   items, then the dream (if due). Finishing an open PR comes before starting new work. Within each step and group, the
   repo with the best [priority](../guides/tasks.md#repo-priority) goes first, then the oldest or most overdue. Issues count only if the owner wrote them or relabelled them `ready`.
5. **Run the agent** in a fresh clone on a pre-created `agent/<n>-<slug>` branch, with a 90-minute timeout
   and a 150-turn cap. Never for an issue that already has an open bot PR (checked against GitHub right before
   the run): more work on it goes on that PR as a follow-up, not into a second PR.
6. **Check.** Classify the result as done, needs_input, failed, timeout or usage_limit. Reject diffs to
   `.github/workflows/` unless allowed; hold allowed ones for approval of the exact commit. Re-run `test_cmd` from `repos.toml` in a clean container without a network.
7. **Publish.**
    - Push only the `agent/*` branch, then open a PR with the owner as reviewer and assignee, comment on the
        issue and set its label. The PR starts with **How to test this** (the agent's `test_plan`), and with a
        **Startup or setup may have changed** banner when it touches a Containerfile, compose file, `.env.example`,
        Makefile, `dev.sh`, `.preview/` or migrations.
    - Research answers and plans go in a comment.
    - Each run adds a row to `RUN_LOG.md`.
8. **Loop.** `git pull` the config, then go back to step 1. The run stops when there's no more work,
   a usage limit is hit, or a PAUSE appears. It also stops when the pull changed `runner.py`, since the run would
   keep using the old code; the next timer fire starts on the new version.

**When a Claude usage limit is hit**, the issue goes back to `ready`, and the runner writes
`state/cooldown.json` and stops:

- **5-hour session limit:** waits until that limit resets, as Claude Code last reported it (or 60 minutes if the reset
  time is unknown).
- **Weekly limit:** waits until the weekly reset.

During a cooldown nothing that runs Claude starts, not even `run-now`. The review digest says so at the top, with
the time it ends. Syncing with GitHub and pushing workflow changes you approved go on, as neither uses Claude.

The timer keeps firing, and the next run after the cooldown carries on. So inside the window it works
through one session allotment after another until the queue is empty or the weekly limit is reached.
**It does not check remaining capacity before starting**: Claude Code has no headless usage query.
`reserve_pct` can stop it early only if spike S2 shows the usage numbers can be captured.
