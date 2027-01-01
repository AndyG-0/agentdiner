# Pausing, and working at other times

## Stopping it (kill switches)

| What | Effect |
|---|---|
| **Pause** on the [dashboard](dashboard.md) | Same as the local `PAUSE` file below. Also ends a [session burn](#burning-one-session). **Resume** removes the file. |
| **Stop everything** on the dashboard | Same, with `mode: stop` in the file: open PRs wait too. |
| Commit a `PAUSE` file to `main` (works from the phone; see `PAUSE.example`) | No new task starts, except one you [start with `run-now`](#run-one-task-during-a-pause), and the current one finishes. Open PRs [are still finished](#what-a-pause-still-does), unless the file has the line `mode: stop`. `until: YYYY-MM-DD` makes it expire by itself, e.g. to skip a heavy week. A session burn goes on: press **Stop burn**. |
| `touch /srv/claude-runner/PAUSE` on the server | Same, local. |
| **Stop burn** on the dashboard | Ends a session burn. The current task finishes. |
| `systemctl --user stop agentdiner` (as `claude-runner`) | Kills the run **and** the agent container immediately. That issue is marked `blocked` on the next run. |
| `systemctl --user disable --now agentdiner.timer` | Turns it off entirely. |

## What a pause still does

| | Pause | Stop everything (`mode: stop`) |
|---|---|---|
| New tasks, maintenance, re-runs, answers on proposals, chat replies | wait | wait |
| Automatic fixes, your PR comments and independent reviews, on the bot's open PRs | go on | wait |
| [Auto-merge](pull-requests.md#reviewing-fast) of what its rules allow | goes on | waits |
| A workflow commit you approved, for a PR that is already open | is pushed | waits |
| Tasks you press **Run now** on, and **Burn this session** | run | run |

Work on open PRs doesn't wait for the burn window either: what was started is finished. Usage-limit cooldowns,
`reserve_pct` and the limits of automatic fixes and review rounds apply as always. If there is a
`PAUSE` file both on the server and in the repo, the stricter one counts. A PR's page says what it waits for.

## Run one task during a pause

Press **Run now despite the pause** on a task (or **Start work despite the pause** under an answer), or add `run-now` to
its issue. That task runs and the rest of the queue stays paused.

- Only `run-now` that you added after the pause began counts. On an issue that already has the label, press the button
  again, or remove the label and add it again.
- On a task with an open PR, it continues that PR. If everything is stopped, other follow-ups wait, also on the new PR:
  failed CI, conflicts, independent reviews and auto-merge.
- It waits for a running task and for a usage-limit cooldown. After a usage limit cuts the task off, it goes on when the
  cooldown ends, even if the queue is still paused.
- To call it off before it starts, press **Take out of the queue**. **Resume** and then **Pause** calls off all of them.

## Burning one session

**Burn this session** on the [dashboard](dashboard.md) uses up what is left of the current 5-hour session and starts no
other, for example before a night away or while the queue is paused. It is shown while the queue is paused or the burn
window is closed.

- Tasks run in the usual order, whatever the window and both `PAUSE` files say. `reserve_pct`, the PR limits and every
  approval still apply. Chat replies stay paused during a pause.
- **When the session resets**, no new task starts. One that is running then finishes, on the next session's usage.
- **When the session limit cuts a task off**, only that task goes on after the reset, and then the burn is over. The agent
  carries on in the same Claude session, with its files as they were. It starts over on its commits instead if you
  changed the task or commented meanwhile, or if the session can't be loaded. If it hits a limit again, it goes back to
  the normal queue. Independent reviews and answers on proposals always start over from the normal queue.
- **When the weekly limit is hit**, the burn is over.
- If the queue is empty, the burn stays on until the reset, for follow-ups that come up meanwhile.
- **Stop burn**, **Pause** and **Stop everything** end it after the current task. A pause from before the burn applies
  again afterwards.
- If no session is active, the first task starts one, and that is the one it burns.
