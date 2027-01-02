# Pausing, and working at other times

## Stopping it (kill switches)

| What | Effect |
|---|---|
| **Pause** on the [dashboard](dashboard.md) | Everything waits: new tasks, the work on open PRs and [your own model server](model-server.md). The current task finishes. It writes the local `PAUSE` file below with the line `mode: stop`, and ends every [session burn](#burning-one-session). **Resume** removes the file. |
| **Pause** next to one CLI on the dashboard | Only [that CLI](../reference/agent-clis.md) gets no work, and its session burn ends. The others go on. |
| **Resume** next to one CLI, while everything is paused | [Only that CLI works](#resume-one-cli-while-everything-is-paused). The rest stays paused. |
| Commit a `PAUSE` file to `main` (works from the phone; see `PAUSE.example`) | No new task starts, except one you [start with `run-now`](#run-one-task-during-a-pause), and the current one finishes. Open PRs [are still finished](#what-a-pause-still-does), unless the file has the line `mode: stop`. `until: YYYY-MM-DD` makes it expire by itself, e.g. to skip a heavy week. A session burn goes on: press **Stop burn**. |
| `touch /srv/claude-runner/PAUSE` on the server | Same, local. |
| **Stop burn** / **Stop all burns** on the dashboard | Ends one CLI's session burn, or all of them. The current tasks finish. |
| `systemctl --user stop agentdiner` (as `claude-runner`) | Kills the run **and** the agent container immediately. That issue is marked `blocked` on the next run. |
| `systemctl --user disable --now agentdiner.timer` | Turns it off entirely. |

## What a pause still does

**Pause** on the dashboard is the strict one, with `mode: stop`. A `PAUSE` file that you make yourself without that line is
softer: it starts nothing new, and finishes what is open. **Pause everything** on the dashboard then makes it strict.

| | `PAUSE` file without `mode: stop` | Pause on the dashboard (`mode: stop`) |
|---|---|---|
| New tasks, maintenance, re-runs, answers on proposals, chat replies | wait | wait |
| Automatic fixes, your PR comments and independent reviews, on the bot's open PRs | go on | wait |
| [Auto-merge](pull-requests.md#reviewing-fast) of what its rules allow | goes on | waits |
| A workflow commit you approved, for a PR that is already open | is pushed | waits |
| Work for [your own model server](model-server.md#it-works-whenever-it-can) | goes on | waits |
| Tasks you press **Run now** on, those of a [session burn](#burning-one-session), and those of [a CLI you resumed](#resume-one-cli-while-everything-is-paused) | run | run |

Work on open PRs doesn't wait for the burn window either: what was started is finished. Usage-limit cooldowns,
`reserve_pct` and the limits of automatic fixes and review rounds apply as always. If there is a
`PAUSE` file both on the server and in the repo, the stricter one counts. A PR's page says what it waits for.

## Run one task during a pause

Press **Run now despite the pause** on a task (or **Start work despite the pause** under an answer), or add `run-now` to
its issue. That task runs and the rest of the queue stays paused.

- Only `run-now` that you added after the pause began counts. On an issue that already has the label, press the button
  again, or remove the label and add it again.
- On a task with an open PR, it continues that PR. If everything is paused, other follow-ups wait, also on the new PR:
  failed CI, conflicts, independent reviews and auto-merge.
- It waits for a running task and for a usage-limit cooldown. After a usage limit cuts the task off, it goes on when the
  cooldown ends, even if the queue is still paused.
- To call it off before it starts, press **Take out of the queue**. **Resume** and then **Pause** calls off all of them.

## Resume one CLI while everything is paused

Press **Resume** next to a CLI on the home page, for example to let [your own model server](model-server.md) work on while
the CLIs with a plan wait. The home page then says **Paused, except** that CLI.

- It takes every task that it may do, as if it was the only CLI and nothing was paused: also work on open PRs, and your
  messages if it can answer them. Its burn window, reserve and limits apply as always.
- What only another CLI may do waits. So do automatic merges and approved workflow commits. **Run now** on a task
  still works with every CLI.
- It lasts until you press **Pause** next to that CLI or **Pause everything**, or until the pause ends. After the next
  **Pause**, nothing works until you resume it again.
- It also works during a committed `PAUSE` file with `mode: stop`. A change to that file holds the CLI again.

By hand, it is the file `state/resume-<cli>` on the server, newer than the `PAUSE` file.

## Burning one session

A burn uses up what is left of a CLI's current session (Claude's are 5 hours) and starts no other, for example before a
night away or while the queue is paused. Each CLI with a plan has its own sessions, so each has its own burn:

- **One CLI:** **Burn this session** next to it on the home page of the [dashboard](dashboard.md), or under **Settings →
  Agent CLIs**. With several CLIs on, that works at any time: that CLI then gets the tasks that it may do before the others.
  If it can't be burned, the button is grey and the reason is next to it, such as a usage limit and when that ends.
- **All of them:** **Burn all sessions** on the home page. It is shown while the queue is paused or a burn window is closed,
  if there is more than one to burn.

A CLI that is paid by use, or that works with [your own model server](model-server.md), has no session to burn.

- Tasks run in the usual order, whatever the window and both `PAUSE` files say. `reserve_pct`, the PR limits and every
  approval still apply. Chat replies stay paused during a pause.
- **During a pause**, only the CLIs that are burned get new tasks, those you resumed, and your own model server. Work that only another CLI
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
- **Stop burn** next to a CLI ends its burn after the current task, and so does pausing that CLI or turning it off. **Stop
  all burns** and **Pause** end all of them. A pause from before the burn applies again afterwards.
- If no session is active, the first task starts one, and that is the one it burns.
- If a CLI doesn't say when its session resets, the burn ends five hours after you began it.
