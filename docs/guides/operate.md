# Operating it

## Check, update, roll back

Run these as the runner's user.

| Command | What it does |
|---|---|
| `agentdiner doctor` | Checks the server, the settings, access to GitHub, the logins, the image, the databases and the services, and says what to do about each problem. It changes nothing. Exit code 1 if something fails. |
| `agentdiner doctor --public` | The same for a public bug report: accounts, repos and addresses from your settings are replaced. Read it before you post it. |
| `agentdiner update` | Updates now instead of before the next run, rebuilds the image if needed, and installs changed systemd units. `--then-hold` stays at that version afterwards. |
| `agentdiner rollback` | Goes back to the version that ran before, or to a tag or commit you name, and holds the code there (`state/app-pin`). Your settings still update. `agentdiner update` ends the hold. |
| `agentdiner runner add <name>`, `runner list`, `runner remove <name>` | Other machines that do this server's work: see [More runners](more-runners.md). |
| `agentdiner rollback --old-install` | Only for a server that ran claude-queue before: turns its old services on again and the new ones off. |

Update and rollback refuse while a run is in progress. A rollback also refuses a version that can't read the databases,
because a newer version has changed them since.

## Updating Claude Code or the image

1. Change `version` in `[cli.claude]` in `config.toml`. An update of agentdiner can also change `runner/container/`.
2. Nothing else to do: `run-queue.sh` rebuilds the image when those change (`state/image.hash`). To force it:
   `/srv/claude-runner/app/runner/bin/build-image.sh`.
3. Do a `--no-publish` test run. New Claude Code versions sometimes change flags or defaults.

**Extras in the image:** `extras` under `[container]` in `config.toml` lists the large parts you want: `"browser"`
(Chromium with Playwright, for UI work and e2e tests) and `"blender"`. Without that line, both are installed. Without
`"browser"`, the built-in `playwright` MCP server isn't started, though the Settings page still lists it.

**Blender:** for repos that make their art with scripts (games), this extra adds Blender's Python package
(`bpy`, about 1 GB, x86 only), `cwebp`, and `runner/container/blender.py`, installed as `blender`. It only runs scripts:
`blender -b --python script.py -- args`. There is no GPU, so building models is quick and rendering is slow. A repo that
wants it needs `Bash(blender *)` in its `allowed_tools`.

## Renewing credentials (put both in your calendar)

| Credential | Lifetime | Renew with |
|---|---|---|
| Claude token (`secrets/claude.env`) | 1 year | Run `claude setup-token` on your own computer, then on the server: `printf 'Token: '; read -rs t && printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$t" > claude.env && unset t` |
| Bot PAT (`secrets/gh-bot.env`) | As set when created | Signed in as octo-bot: create a new classic PAT with `repo` scope only, and replace `GH_TOKEN=` in the file. Or delete the file and run `agentdiner setup`. |
| Workflow PAT (`secrets/gh-bot-workflow.env`) | As set when created | The same, with `repo` and `workflow` scopes. Give it a short expiry: it is used only for approved workflow pushes. |

## Troubleshooting

| Symptom | Check |
|---|---|
| Anything | `agentdiner doctor` names most problems and how to fix them. |
| Nothing ever runs | `run-queue.sh --dry-run`: the gate line says why (window, PAUSE, cooldown). `systemctl --user list-timers` shows whether the timer is on. |
| An issue is ignored | The dry run lists the reason: not written or relabelled by you, another state label, or the repo isn't in `repos.toml`. |
| Every task fails right away | `claude.stderr`: an expired Claude token or an image problem. Run the smoke test: `podman run --rm --env-file secrets/claude.env localhost/agentdiner-agent:latest claude -p "Reply with just: ok"`. |
| PRs never appear, the issue goes `blocked` | `verify.log` in the task's log dir: the clean test re-run failed. Fix `setup_cmd`/`test_cmd`. If it could not download something: the tests have no network, see [Adding a repo](../getting-started/add-a-repo.md). |
| Claude can't run a command | `permission_denials` in `claude.json`. Add the rule to that repo's `allowed_tools`. |
| "GitHub rate limit: waiting until …" in the log | Nothing to do. The runner waits and tries again: until the reset for the hourly limit, otherwise a minute at first and twice as long each time, for up to 65 minutes (3 for the dashboard's PR buttons). |
| An MCP server didn't connect | Settings in the dashboard shows the last status. For a local one, start its command by hand in the agent's image: `podman run --rm -it localhost/agentdiner-agent:latest <command>`. |
| MCP secrets can't be saved or read | `echo ok \| systemd-creds encrypt --user --name=t - - \| systemd-creds decrypt --user --name=t - -` as `claude-runner` must print `ok`. It needs systemd 256 or newer (`systemctl --version`). |
| Stuck "cooldown" | `cat state/cooldown.json` (another CLI than Claude: `cooldown-<name>.json`). Deleting it is safe. |
| The dashboard doesn't open | `journalctl --user -u agent-dashboard`. No password or address: run `install-dashboard.sh`. Otherwise check the firewall for port 18080. |
| `systemctl --user` errors | Use `sudo machinectl shell claude-runner@`, not `su`. |
