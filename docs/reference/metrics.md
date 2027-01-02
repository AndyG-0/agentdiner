# Metrics

The dashboard's **Metrics** page (the chart icon at the top) shows the last 7, 30, 90 or 365 days:

| Part | What it shows |
|---|---|
| Totals | Finished tasks, opened PRs, agent time and estimated cost, compared with the same number of days before once those are recorded |
| Problem points | The tasks that stopped before they were done (failed, or waiting for you), by why: how many, how many in the period before, the time and cost of their runs, and the newest one. Stops by a usage limit, or because a runner went away, don't count. |
| Tools agents couldn't use | Commands that the permission rules refused, or that aren't in the image: in how many runs, how often, in which repos, and the newest one. See below. |
| Addresses agents asked for | What runs reached for on the network, those not on the list first: in how many runs, how often, in which repos, and the newest one. See [What a run may reach](network.md). |
| Results over time | How tasks ended, per day (per week from 90 days on) |
| Weekly usage | How much of the weekly limit was used, from reset to reset, with the burn window shaded. If Claude Code doesn't report that limit: the estimated cost per week. |
| Tasks per session | Tasks finished in each 5-hour session in which Claude ran |
| Models | Estimated cost, output tokens or runs, per day (per week from 90 days on) |
| Results per model | Tasks, how many stopped, and time and cost per task, by the main model of the task's last run |
| Time per run | How long one start of Claude took, per kind of work: the median, and in the table what 9 of 10 stay under, the longest, the total and the median turns |
| What became of PRs | The bot's PRs opened in the period: merged, closed without merging or still open, by what they were for |
| Why PRs needed more work | The reasons for the bot's follow-ups on its PRs, and how many merged PRs needed none |
| Independent reviews | The reviews by their worst finding |
| From proposal to merge | How many of the bot's proposals from the period were run, got a PR and were merged, with the median wait before each step |
| How tasks ended, Repos, Runners, Session burns | Results per kind of work; time and cost per repo; tasks and their time per [runner](../guides/more-runners.md), once there are several; what each burn got done |

- Costs are Claude Code's estimates of what the tokens would cost at Anthropic's
  [API list prices](https://platform.claude.com/docs/en/about-claude/pricing). A subscription has a fixed price, so this
  isn't what you pay.
- **Tools agents couldn't use** has two problems, each with its own fix:
    - *Not allowed*: no rule allows the command. If an agent may run it with nobody watching, add it to the repo's
        `allowed_tools` in `repos.toml`, such as `"Bash(docker compose *)"`. A refused command never starts, so it may
        also be missing from the image. Commands that a `deny` rule refuses (`git push`, `gh`, `curl`) aren't listed.
    - *Not installed*: the shell didn't find it. It has to go into the image (`runner/container/Containerfile`), unless
        one of the [extras](../guides/operate.md#updating-claude-code-or-the-image) has it. `repos.toml` can't add a program.
    - Only the start of a command is kept (`uvx actionlint`), and it is a good guess: a refusal of a long command doesn't
        say which part was the reason. "Not clear which" is often a path outside `/work`. Chat isn't counted.
- Proposals that only you can carry out (`needs-user`) aren't in the path to a merge. One bundled into another task's
  run counts with that run and PR.
- "Refused by a check" is for tasks without a record of which check it was.
- A resumed session can report its earlier runs again. The page leaves those out when no number is lower than before.
- A task that a usage limit stopped, or whose runner went away, counts once it is finished, in the session in which it finished.

`state/metrics.db` (SQLite, `runner/bin/metrics.py`) keeps one row for:

| Table | A row is |
|---|---|
| `calls`, `call_models` | One start of Claude, chat and usage checks included: kind, repo, model asked for, time, outcome, estimated cost, the session burn it ran for, when its 5-hour and weekly limits reset; and the tokens per model that ran. `resumed`: the numbers can include the session's earlier runs. |
| `tasks` | One finished task: kind, repo, outcome, link and time |
| `call_ends` | How Claude Code said a run ended, and its number of turns |
| `call_tools` | One command that a run couldn't use, why (`refused` or `missing`), and how many times |
| `run_hosts` | One address that a run asked for: host, port, whether its list had it, how many times, and how many of those failed |
| `causes` | Why the runner refused what a task made, or couldn't clone its repo |
| `limits` | How much of a usage limit was used, each time a run reported a change |
| `burns`, `burn_clis` | One [session burn](../guides/pausing.md#burning-one-session); and whose session it was, if not Claude's |
| `prs`, `proposals` | One PR of the bot, or one task it proposed, and how it ended. The runner reads them from GitHub and the task list at most once an hour: all of them the first time, then those that changed. |

- The first run with this version reads the older runs from `logs/` and `RUN_LOG.md`. Limits are there for the last 30
  days only, as they come from `stream.jsonl`. Older session burns, and the usage of runs that timed out, aren't known.
- The commands that older runs couldn't use are read from their logs once, with the permission rules of now.
- It doesn't need the task database, and it isn't backed up. If you delete it, the next run starts a new one and reads
  the logs again.
- If it can't be written, the runner logs a warning and goes on.
