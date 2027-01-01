# Architecture

How agentdiner is put together, for anyone changing it and for the `code-smells` review. [docs/manual.md](docs/manual.md) says what it
does and how to operate it; this file says where things live, how they talk, and which lines must not be crossed.

## Components

| Component | Code | Runs as | What it does |
|---|---|---|---|
| Runner | `runner/bin/runner.py` | `claude-runner`, `agentdiner.service` (timer every 15 min) via `run-queue.sh` | Every decision and every GitHub write: gate, pick, clone, start the agent, check its diff, re-run tests, push, open PRs, comment, label. |
| Command for the server | `agentdiner`, `runner/bin/admin.py` | the runner's user, by hand | Setup, checks, update and rollback. `state/app-pin` holds the code at a version. |
| Names | `runner/bin/names.py` | loaded by the runner and the dashboard | The names of branches, comments, labels and commit statuses: one to write, and the older ones (claude-queue, agent-queue) that are still read. |
| CLI adapters | `runner/bin/clis/` | loaded by the runner and the dashboard | One per agent CLI (Claude Code; experimental: agy, Codex, OpenCode). Turns a run into that CLI's command, login, settings and session files, and its output into messages of one form (`base.py`), so nothing else depends on the CLI. Also says what the CLI needs on each runner: which hosts, and a login or the owner's own model server (`server.py`). |
| Task store | `runner/bin/tasks.py` | loaded by the runner and the dashboard | Reads and changes tasks: GitHub issues or `state/tasks.db` (`[tasks] store`). Returns `gh --json` shapes either way. |
| Metrics | `runner/bin/metrics.py` (write), `tool_problems.py` (the commands a run couldn't use), `egress.py` (reads the addresses it asked for), `dashboard_metrics.py` (read) | loaded by the runner / the dashboard | `state/metrics.db`: what each Claude run used and what came of it. |
| MCP servers | `runner/bin/mcp_servers.py`, `mcp_oauth.py`, `vault.py` | loaded by the runner and the dashboard | Which MCP servers a run gets, their encrypted secrets (`systemd-creds`), OAuth sign-in. |
| Executor | `runner/bin/executor.py` | loaded by the runner | Runs a task's containers from a description of the job: the agent, and the clean re-run of a repo's tests. Podman, the egress gate and the CLI's login are here; what to run and what comes of it is the runner's. |
| Hub | `runner/bin/hub.py`, `hub_service.py`; `remote.py` is the executor for a lane whose runner is elsewhere | `claude-runner`, `agent-hub.service`, only with `[hub]` in `local.toml` | HTTPS server that workers ask for jobs, code and settings, with a pinned self-signed certificate (`wire.py`). Starts `agentdiner-lane@NAME.service`, the runner's process for that worker. |
| Worker | `runner/bin/worker.py`, `worker_service.py` | its own user on another machine, `agentdiner-worker.service` | Fetches jobs from the hub and runs them with `executor.py`. Keeps itself at the hub's commit and image settings. Has a login for the agent CLI, never a GitHub token. |
| Agent | `runner/container/` | one rootless Podman container per task, as the image's `node` user | `claude -p` with no GitHub credential. Sees only `/work` (the clone), `/out` (result), `/cfg` (read-only settings and prompt), a kept session home at `/claude` when the task has one, and, for MCP, `/mcp-auth`. |
| Dashboard | `runner/bin/dashboard.py`, `api.py`, `dashboard_tasks.py`; UI in `runner/dashboard-app/`, built into `runner/bin/dashboard-ui/dist/` | `claude-runner`, `agent-dashboard.service` | Web page and `/api/v1` on the LAN. Reads state and logs; its buttons write request files or start `agentdiner`, `agent-actions` (`runner.py --pr-actions`) or `agent-chat` (`runner.py --chat`). |
| Preview contract | `runner/bin/cq_contract.py` | loaded by the runner, the previewer and `scripts/preview-lint.py` | What a repo's `.preview/` files may say, and how they run as an edge copy. |
| Previewer | `runner/bin/previewer.py`, `cq-gate.py` | `claude-preview`, a separate user with no GitHub token | Builds and runs per-PR preview stacks and edge copies with `podman compose`. |
| Config | The instance, a private repo (example: `examples/instance/`): `config.toml`, `repos.toml`, `memory/`, and its own `MAINTENANCE.md` or `STANDARDS.md` if it has one. This repo: the defaults of those two, and `prompts/` | read from `<home>/queue` (the instance, on `main`) and `<home>/app` (this repo, on `main` or the `[self] channel` tag) | What the runner may do, for which repos, with which prompts. |
| Checks | `scripts/validate.py`, `runner/tests/` | CI and the clean test re-run | Config, sandbox and prompt checks; unit tests for the runner. |

### How they talk

```
worker_service.py (other machine) ─► HTTPS ─► hub_service.py ◄─ state/hub/ ─► runner.py --lane NAME
systemd timer ─► run-queue.sh ─► update queue/ and app/ ─► build-image.sh --if-changed ─► runner.py
runner.py ─► gh / git (bot token) ─────────────────────────────────────────► GitHub
runner.py ─► podman run (agent image) ─► /out/result.json + commits in /work ─► runner.py
runner.py ─► bare mirror (fetch the agent's branch via neutralised upload-pack) ─► checks ─► push agent/*
runner.py ─► /srv/cq-spool/requests ─► previewer.py ─► /srv/cq-spool/results ─► runner.py
dashboard.py ─► state/*.json, state/*.db, logs/ (read) ; request files, systemctl --user start (write)
```

- The runner and the previewer share nothing but files in the spool. The runner copies the previewer and
  `cq_contract.py` into `<spool>/code/`, and the previewer runs from there. Neither executes what the other writes.
- The dashboard never calls GitHub and never reads the GitHub or Claude tokens. Anything that needs GitHub becomes a
  request file that a runner process (`--pr-actions`, `--chat`, the next run) carries out.
- `tasks.py`, `metrics.py` and `mcp_servers.py` are loaded by file path (`load_tasks()`, `load_metrics()`,
  `load_mcp()`), not imported as a package, so `runner/bin/` needs no `__init__.py` or install step.

## State and data

| Where | What |
|---|---|
| `/srv/claude-runner/app/` | This repo's checkout: the code that runs, and the prompts. `runner.py` finds it from its own path (`APP_DIR`). |
| `/srv/claude-runner/queue/` | The instance's checkout: settings, allowlist, memory, `PAUSE`. Nothing in it is ever executed. |
| `/srv/claude-runner/state/` | Runner state: `tasks.db` (local task store), `metrics.db`, `ui.json` and `events.jsonl` (what the dashboard shows), `followups.json`, `gates.json`, `confidence.json`, `cooldown.json`, `spend.json`, `pause-<cli>`, `cooldown-<cli>.json` and `limits-<cli>.json` (a CLI other than Claude), `lock`, `image.hash`, and the other JSON records the manual names. |
| `/srv/claude-runner/work/<task>/` | The task's clone (mounted as `/work`), its `/out`, the clean test re-run checkouts, kept session homes. |
| `/srv/claude-runner/logs/` | Per-run logs: the rendered prompt, `podman-cmd.txt`, `stream.jsonl`, `claude.json`, `verify.log`. |
| `/srv/claude-runner/secrets/` | Tokens (`gh-bot.env`, `gh-bot-workflow.env`, `claude.env` or `claude-api.env`) and encrypted MCP secrets. Never mounted into a container. |
| `/srv/claude-runner/local.toml` | Server-only settings kept out of git (`[preview] host`, `[hub]`, `[self] channel`). |
| `runner-data` branch | `RUN_LOG.md`, research write-ups, dream journals, the standards scorecard, `tasks.jsonl` backups. |

## Boundaries

- **The agent container never gets a GitHub credential**, and `runner.py` never runs git inside the agent-writable
  checkout after the agent ran: the branch is fetched into the trusted bare mirror and checked and pushed from there.
- **Only `agent/*` refs (and the data branch) are pushed**, always through `validate_push_ref()`, never with force.
- **Workflow changes are held**: a diff under `.github/workflows/` is pinned in the mirror and pushed with the
  workflow-scoped token only after `approve-workflows` on that exact commit.
- **Trust comes from API events, not text**: who wrote a task or added `ready` is read from label events; third-party
  text goes into prompts inside `<untrusted>` blocks.
- **Every agent-image container starts from `podman_base()`** in `executor.py`: CPU, memory and pids caps, `no-new-privileges`, and
  `--userns=keep-id:uid=1000,gid=1000`, which maps `claude-runner` to the image's `node` user so mounted folders stay
  writable and owned by `claude-runner` on the host. The image's `USER` and `AGENT_UID` must change together.
- **The runner and the dashboard use only the Python standard library** (the previewer also needs PyYAML). A new
  dependency on the server is a deliberate change, not a convenience.
- **API routes are closed by default**: a route in `api.py`'s `ROUTES` without a read scope needs the owner's
  password, and `openapi.json` must match `ROUTES` (unit-tested).

## Why it is built this way

- **Stdlib only, one big runner file.** The server needs nothing but Python 3.11+, git, gh and podman, and a merge
  deploys by `git pull`. That is also why the dashboard's React build is committed: the server has no Node.
- **No credential in the container.** Prompt injection from third-party text can at worst produce a bad commit, and
  the runner's checks and the owner's review stand between that commit and `main`.
- **Rootless Podman with keep-id.** Rootless keeps the agent off the host's root; the non-root `node` user and the
  keep-id mapping mean what the agent writes is still owned by `claude-runner`, so the runner can read and delete it.
- **Files as the interface between users.** `claude-runner` and `claude-preview` are separate Unix users so a preview
  (third-party code) can't reach the bot token; the spool directory is the only channel.
- **Code and settings are two repos.** The code is public and the same for everyone; accounts, repo names and memory
  stay in a private repo. A PR to either can change what the runner does, so `Runner.is_own()` covers both: the owner
  merges those files by hand. The app's repo is read from its checkout's `origin`, so a setting can't unprotect it.
- **Releases are git tags.** This repo ships no image: `edge.yml` moves the `edge` tag on every push to `main`,
  `promote.yml` (`scripts/release.sh`) makes a `vX.Y.Z` release and moves `stable`, and `run-queue.sh` checks out
  the tag named by `[self] channel`.

## Known issues

- `runner/bin/runner.py` is over 12,000 lines; most new behaviour still lands in it.
- `mypy.ini` keeps a baseline: type errors in `runner` are ignored.
- CI doesn't build the agent image, so a broken `Containerfile` shows only when the server rebuilds it (the old image
  stays in use when the build fails).
- `runner/systemd/` changes don't deploy by themselves: `agentdiner update` has to be run on the server.
