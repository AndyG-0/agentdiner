# Pausing, and working at other times

## Stopping it (kill switches)

| What | Effect |
|---|---|
| **Pause** on the [dashboard](dashboard.md) | Same as the local `PAUSE` file below. Also ends every [session burn](#burning-one-session). **Resume** removes the file. |
| **Stop everything** on the dashboard | Same, with `mode: stop` in the file: open PRs wait too. |
| Commit a `PAUSE` file to `main` (works from the phone; see `PAUSE.example`) | No new task starts, except one you [start with `run-now`](#run-one-task-during-a-pause), and the current one finishes. Open PRs [are still finished](#what-a-pause-still-does), unless the file has the line `mode: stop`. `until: YYYY-MM-DD` makes it expire by itself, e.g. to skip a heavy week. A session burn goes on: press **Stop burn**. |
| `touch /srv/claude-runner/PAUSE` on the server | Same, local. |
| **Stop burn** on the dashboard | Ends every session burn. The current tasks finish. |
| `systemctl --user stop agentdiner` (as `claude-runner`) | Kills the run **and** the agent container immediately. That issue is marked `blocked` on the next run. |
| `systemctl --user disable --now agentdiner.timer` | Turns it off entirely. |

## What a pause still does

| | Pause | Stop everything (`mode: stop`) |
|---|---|---|
| New tasks, maintenance, re-runs, answers on proposals, chat replies | wait | wait |
| Automatic fixes, your PR comments and independent reviews, on the bot's open PRs | go on | wait |
| [Auto-merge](pull-requests.md#reviewing-fast) of what its rules allow | goes on | waits |
| A workflow commit you approved, for a PR that is already open | is pushed | waits |
| Work for [your own model server](model-server.md#it-works-whenever-it-can) | goes on | waits |
| Tasks you press **Run now** on, and those of a [session burn](#burning-one-session) | run | run |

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

A burn uses up what is left of a CLI's current session (Claude's are 5 hours) and starts no other, for example before a
night away or while the queue is paused. Each CLI with a plan has its own sessions, so each has its own burn:

- **One CLI:** **Burn the … session** next to its usage on the [dashboard](dashboard.md), or under **Settings → Agent CLIs**.
  With several CLIs on, it is there at any time: that CLI then gets the tasks that it may do before the others.
- **All of them:** **Burn all sessions** on the home page (**Burn this session** if there is only one to burn). It is shown
  while the queue is paused or a burn window is closed.

A CLI that is paid by use, or that works with [your own model server](model-server.md), has no session to burn.

- Tasks run in the usual order, whatever the window and both `PAUSE` files say. `reserve_pct`, the PR limits and every
  approval still apply. Chat replies stay paused during a pause.
- **During a pause**, only the CLIs that are burned get new tasks, and your own model server. Work that only another CLI
  may do waits. [Which CLI may do what](../reference/agent-clis.md) doesn't change.
- **When the session resets**, no new task starts for the burn. One that is running then finishes, on the next session's
  usage.
- **When the session limit cuts a task off**, only that task goes on after the reset, with the same CLI, and then the burn is
  over. The agent carries on in the same session, with its files as they were. It starts over on its commits instead if you
  changed the task or commented meanwhile, or if the session can't be loaded. If it hits a limit again, it goes back to
  the normal queue. Independent reviews and answers on proposals always start over from the normal queue. So does every task
  of a CLI other than Claude, as agentdiner can't continue their sessions: their burn ends at the limit.
- **When the weekly limit or the reserve is hit**, that CLI's burn is over.
- If the queue is empty, the burn stays on until the reset, for follow-ups that come up meanwhile.
- **Stop the … burn** ends one burn after the current task. **Stop burn** or **Stop all burns**, **Pause** and **Stop
  everything** end all of them, and turning a CLI off ends its own. A pause from before the burn applies again afterwards.
- If no session is active, the first task starts one, and that is the one it burns.
- If a CLI doesn't say when its session resets, the burn ends five hours after you began it.
