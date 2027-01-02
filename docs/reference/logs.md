# Reading logs

- **On GitHub** (GitHub notifications cover all of it):
    - issue comments, and PRs where you're the requested reviewer;
    - `RUN_LOG.md`, plus `research/` and `dreams/`, on the `runner-data` branch of your queue repo.
- **On the server** (`sudo machinectl shell claude-runner@`):
    - `journalctl --user -u agentdiner`, and `/srv/claude-runner/logs/runner.log`.
    - Per task, `/srv/claude-runner/logs/<date>/<task-id>/` holds (a chat reply's id starts with `c`, such as `c12-…`):
        - `prompt.md`: exactly what Claude saw;
        - `podman-cmd.txt`;
        - `stream.jsonl`: every message and tool call as it happened (the dashboard's activity log; kept 30 days);
        - `claude.json`: the full result, with `num_turns`, `permission_denials` and errors;
        - `claude.stderr`, `result.json`, and `verify.log` (the clean test re-run).
    - Failed tasks keep their checkout in `work/<task-id>/` for 7 days.
    - `state/` holds:
        - `rotation.json`: when each maintenance item last ran, per repo;
        - `default-tests.json`: per repo, whether its default branch passes its own tests, and the issue about it;
        - `first-sweeps.json`: when each new repo's first maintenance began;
        - `cooldown.json`;
        - `claims.json`: the task and repo that the runner works on now;
        - `session-burn.json`: the [session burn](../guides/pausing.md#burning-one-session) of Claude that is on, and the task it still has to finish; `session-burn-<cli>.json` for another CLI;
        - `health.json`: what is [wrong on the server](../guides/fix-a-runner.md), and `told-problems.json`: the problems you were
            already notified about;
        - `cli-switches.json`: which CLIs you [turned on or off](../guides/add-a-cli.md#turning-a-cli-on-or-off) in the dashboard;
        - `cli-tests.json`: the last [test](../guides/add-a-cli.md#testing-a-cli) of each CLI on each runner;
        - `ui.json` and `events.jsonl`: what the [dashboard](../guides/dashboard.md) shows, and the last 500 events;
        - `dream.json`;
        - `followups.json`: per open PR, which commit's CI/conflicts were handled, the newest feedback handled,
            and the automatic-fix count; per queue issue (`issue#N`), the newest comment that started a re-run;
        - `prs.json`: what the dashboard's PR pages show;
        - `metrics.db`: what every run used and got done, since the logs began (see [Metrics](metrics.md));
        - `tasks.db` and `task-store.json`: the tasks when they live on the server, and which store is in use;
        - `mcp-servers.json` and `mcp-status.json`: the [MCP servers](../guides/mcp-servers.md) without their secret values, and how
            each one started last time; `mcp-pauses.json`: which built-in ones are at their usage limit, and until when
            they are left out;
        - `usage-check.json`, `usage-check-<cli>.json`: a **Refresh usage** that is under way or failed;
        - `limits-<cli>.json`: how much of the plan of a CLI other than Claude is used, as it last said;
        - `usage.json`: the rate limits, if they can be captured (S2).

Useful one-liners:
```
python3 -m json.tool /srv/claude-runner/logs/*/<task-id>/claude.json | less   # task ids look like i12-202612160427
systemctl --user list-timers agentdiner.timer          # next fire
```
