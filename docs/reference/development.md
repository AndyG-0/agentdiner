# Changes to agentdiner itself

Two repos decide what the runner does: agentdiner (or your fork of it) and your queue repo. Put either in `repos.toml`
to queue changes to it like any other: file a Code task with `repo: octo-owner/agentdiner`. The tests of agentdiner are
the runner unit tests and `scripts/validate.py`.

Merging such a PR **deploys it**: the server pulls your queue repo's `main` before every run, and agentdiner's `main` or
[release channel](../guides/release-channels.md). So every PR of the bot in either repo carries a warning banner, and names any changed file under `runner/`, `.github/`, `prompts/system.md`, `config.toml`, `repos.toml` or
`scripts/validate.py`, the files that define what the bot may do. Review those diffs as you would a change to a sudoers file.

The runner knows which repo its code comes from by the `origin` of `/srv/claude-runner/app`. If that isn't a GitHub repo,
set `[self] repo` in `config.toml`. If neither is known, the log says so at every start, because PRs there would then be
handled like those of any other repo.

What deploys by itself after a merge:

| Change | Deployed |
|---|---|
| `runner.py`, prompts, `MAINTENANCE.md`, `config.toml`, `repos.toml`, `settings.json` | At the next run (within 15 min) |
| `runner/container/` or the version of Claude Code | `run-queue.sh` rebuilds the image before the next run (takes a few minutes; a failed build keeps the old image) |
| `runner/bin/dashboard.py`, `runner/bin/api.py`, `runner/bin/mcp_servers.py`, `runner/bin/mcp_oauth.py`, `runner/bin/vault.py`, `runner/bin/clis/`, `runner/bin/dashboard-ui/` | Once the server has pulled it (at the next run); the dashboard restarts itself |
| `runner/systemd/*` | **Not automatic**: run `agentdiner update` on the server |

## CI and branch rules

`.github/workflows/ci.yml` runs on every PR, the bot's included, and on pushes to `main`. It uses no secrets and
only reads the repo.

| Check | What it runs |
|---|---|
| `tests (3.11)`, `tests (3.13)` | The unit tests, on the oldest supported Python and a current one, then `scripts/validate.py`. |
| `frontend` | The dashboard's [React app](#changing-the-page): API types, typecheck, lint, tests and build, and that the committed build is current. |
| `secrets` | gitleaks over the whole history. |
| `lint` | `ruff check`, `ruff format --check` and `mypy` for the Python code (pinned, installed in CI only), `bash -n`, shellcheck, actionlint for the workflow, and `systemd-analyze verify` for the units. |

`.github/workflows/docs.yml` builds the [documentation site](https://andyg-0.github.io/agentdiner/) when `docs/` or
`zensical.toml` changes, and publishes it from `main`. A link to a page or heading that doesn't exist fails the build. To
see your change first, run `uvx zensical==0.1.8 serve`. The site is stricter than GitHub about lists: put an empty line
before a list, and indent what is inside an item by four spaces. Link to files outside `docs/` with their full GitHub address.

The format check covers every Python file. The type check has a baseline: `mypy.ini` still ignores the errors in
`runner.py`.

`scripts/validate.py` checks the things the unit tests don't see, in the example instance or in yours (`--instance <folder>`):

- `config.toml` and `repos.toml` parse, with the right keys and types. Unknown repo keys are errors, so a typo
  can't silently drop a setting.
- No `allowed_tools` rule, in `repos.toml` or `[new_repos]`, allows `Bash(*)`, `gh`, `git push`, `git config`,
  `curl`, `wget`, `ssh` or `sudo`.
- The container's deny list still has its core rules.
- Every `{{placeholder}}` in `prompts/` is filled by `runner.py`.
- Maintenance ids in `repos.toml` exist in `MAINTENANCE.md`.
- `STANDARDS.md` parses (unique ids, a `fix:` kind, `after:` pointing at an earlier item), and every
  `standards_na` id exists in it.
- Issue forms are valid.
- No committed file looks like a secret or a token.

The bot's own agentdiner PRs run the same checks as their clean test gate (`test_cmd` in `repos.toml`).

**Making CI required.** This is for agentdiner's own repo, or your fork of it. GitHub enforces these rules on a public
repo, and on a private one only with a paid plan. Without them, CI still runs and shows on every PR, but nothing stops a
red merge. Run `scripts/apply-rulesets.sh <owner>/agentdiner` once, as yourself, to apply `.github/rulesets/`:

- `main`: changes go through an approved PR whose checks pass. Deletion and force pushes are blocked.
  Admins (you) can bypass the rule, so you can still merge a red PR or push directly. The bot is a write
  collaborator, so it can't bypass; that makes "never on `main`" a server-side rule as well.
- Release tags (`v*`): once made, they can't be moved or deleted, not even by you. The tags `edge`, `test`
  and `stable` move.

## Changing the page

Its source is in `runner/dashboard-app/` (React, TypeScript, Vite; Node 24). The build is committed in
`runner/bin/dashboard-ui/dist/`, so the server needs no Node. After a change:

```bash
cd runner/dashboard-app
npm ci --ignore-scripts
DASHBOARD=http://<server-ip>:18080 npm run dev   # try it with a running dashboard's data
npm run check                                    # API types, typecheck, lint, tests, build; then commit dist/ too
```

## How the dashboard works

- **How it works:** `runner/bin/dashboard.py` runs as its own service, `agent-dashboard`. It reads `state/ui.json`,
  `state/events.jsonl` and the task logs, and it reads and writes `state/tasks.db` when tasks live there. It never calls GitHub or reads the GitHub and Claude tokens, and it restarts
  itself when its code or settings change. PRs and issues are as fresh as the last sync, shown at the top right.
- **Usage** on Home has no timer of its own. Claude's is what Claude Code last reported to a run or chat reply on this
  server, read from the running task's log and `state/metrics.db`. agy's is read with `agy usage --json` on the server after each
  of its runs, and kept in `state/limits-agy.json`. The page looks every 4 seconds. What you use on
  another computer or on claude.ai shows after the next run here, so each number says how old it is. **Refresh** stores
  a request in `state/usage-check.json` (`usage-check-agy.json` for agy) and starts `agent-chat`, which makes a one-word
  call to Haiku, or runs that command. It works with chat
  turned off too. If an answer to a message is being written, the check comes after it; after 10 minutes it is dropped.
- **PR buttons** only store a request. The dashboard then starts `agent-actions`, a service that runs
  `runner.py --pr-actions`, checks the PR on GitHub again and does it with the bot's token. It doesn't wait for a
  running task. If the service can't start, the runner does it at its next sync. A merge or hold request older than 30
  minutes is dropped. *Add to config* on the Metrics page works the same way.
- **Messages on a task** are stored the same way, and `agent-chat` (`runner.py --chat`) answers them, with its own lock
  next to `agentdiner`. It keeps each conversation's Claude session in `work/chats/<task>/` for 7 days. After that,
  or when the chat's rules or memory change, it starts a new session and reads the conversation from the database again. Work that a message asks for is stored too. The dashboard starts
  `agentdiner` when the time to undo it is over; a run that is going on takes it up after its task.
- **Security:** it listens only on the LAN address and needs the password for everything but the empty page. Five
  wrong passwords block an address for 15 minutes. Sign-in lasts 30 days and is kept in the page's own storage, not in
  a cookie, because a cookie would also be sent to the PR previews on the same address. Everything written on the task
  pages counts as yours, so the password can approve work and merge project PRs: keep it as safe as your GitHub login. Agent output is shown as
  text, never as HTML, with anything that looks like a token hidden. The connection is plain HTTP, like the previews, so use it only
  at home or over the VPN.
