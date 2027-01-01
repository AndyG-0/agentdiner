# CLAUDE.md

How to work in agentdiner. What it does and how to operate it: [docs/manual.md](docs/manual.md). How the parts fit and which
lines not to cross: [ARCHITECTURE.md](ARCHITECTURE.md).

## Install, run, test

There is nothing to install for the runner: Python 3.11+ standard library only. The commands CI runs
(`.github/workflows/ci.yml`):

```sh
python3 -m unittest discover -s runner/tests -v   # unit tests (the queue's test_cmd, with validate.py)
python3 scripts/validate.py                       # config.toml, repos.toml, settings, prompts, issue forms, secrets
pip install ruff==0.14.10 mypy==1.19.1 types-PyYAML==6.0.12.20261223   # lint only; versions as in ci.yml
ruff check . && ruff format --check . && mypy
shellcheck --severity=warning runner/bin/*.sh runner/container/*.sh scripts/*.sh docs/templates/*.sh
```

`validate.py` checks the issue forms only when PyYAML is installed (CI installs `pyyaml==6.0.2`).

The dashboard UI (Node 24), in `runner/dashboard-app/`:

```sh
npm ci --ignore-scripts
npm run check    # API types from runner/bin/openapi.json, tsc, eslint, vitest, vite build
```

Commit the build in `runner/bin/dashboard-ui/dist/` and `src/api/schema.d.ts` with the source: CI fails when they
differ from what `npm run check` makes.

Running it for real needs the server (`/srv/claude-runner`, secrets, podman). The safe way in is
`run-queue.sh --dry-run`; see [Testing, from safest to real](docs/getting-started/first-run.md).

`scripts/test-install.sh` checks that a new install works, on an empty VM it creates and deletes. It follows the README and
needs Lima and about two minutes, but no account. Run it after a change to setup, the install scripts, the image or the
README's install steps. `install-test.yml` runs it on PRs that change those, and the Promote workflow before a stable release.

## Layout

| Path | What lives there |
|---|---|
| `runner/bin/runner.py` | The runner: every decision and GitHub write. Most behaviour changes go here. |
| `runner/bin/tasks.py`, `metrics.py`, `tool_problems.py`, `mcp_servers.py`, `mcp_oauth.py`, `vault.py` | Modules the runner (and dashboard) load by file path. |
| `runner/bin/clis/` | One adapter per agent CLI. `base.py` says what each has to do and describes the message form that every reader uses. |
| `runner/bin/dashboard.py`, `api.py`, `dashboard_tasks.py`, `dashboard_metrics.py`, `openapi.json` | The dashboard server and its `/api/v1`. |
| `runner/bin/hub.py`, `hub_service.py`, `remote.py`, `wire.py`, `worker.py`, `worker_service.py` | Other machines as runners: the hub's side, what both share, the worker's side. |
| `runner/bin/health.py` | The form of a runner's problems and their fixes, for the worker, the hub, the dashboard and `admin.py`. |
| `runner/bin/previewer.py`, `cq-gate.py` | Preview stacks, run as the `claude-preview` user. |
| `runner/bin/cq_contract.py` | The preview contract: its parsing, its checks and the edge copy's compose file. Shipped to the previewer, so standard library only. |
| `runner/bin/*.sh` | Entry point (`run-queue.sh`), image build, installers, task-store migrations. |
| `runner/container/` | The agent image (`Containerfile`), its deny/allow `settings.json`, and tools baked into it. |
| `runner/dashboard-app/` | React + TypeScript source of the dashboard page. |
| `runner/systemd/` | User units and timers. |
| `runner/tests/` | `unittest` tests, one file per module (`test_runner.py`, `test_api.py`, ...). |
| `prompts/` | Prompt templates with `{{placeholders}}` filled by `runner.py`. |
| `examples/instance/` | An example of the private side: `config.toml` (settings), `repos.toml` (the allowlist with each repo's `test_cmd` and tools), `memory/`, task forms. |
| `MAINTENANCE.md`, `STANDARDS.md` | Maintenance items and the standards bar, parsed by the runner. |
| `docs/` | The manual: `getting-started/`, `guides/` and `reference/`, with `manual.md` as the index. Also the preview setup and the templates other repos copy (`docs/templates/`). |
| `scripts/` | `validate.py`, `preview-lint.py`, `release.sh`, `test-install.sh`, label and ruleset setup. |

## Conventions

- **Nothing personal.** This repo is written to be public. Accounts, repo names, addresses and logs belong in an
  instance. Tests and docs use `octo-owner`, `octo-bot` and `octo-owner/webapp`.
- **No dependencies** in the runner, dashboard or validator: standard library only. The previewer may use PyYAML.
- **Style:** ruff (`ruff.toml`, 120 columns) and mypy (`mypy.ini`). Every file is checked, except that mypy
  still ignores the errors in `runner.py`.
- **Errors:** the runner keeps going where a failure costs one feature, not safety: catch, `log.warning(...)` with
  the reason, and carry on (broad catches carry `# noqa: BLE001` and a comment saying why). A failure on a safety
  check stops the task instead: `blocked` with a comment, never a retry loop.
- **Tests:** plain `unittest`, no network and no podman. Build a `runner.Runner.__new__(runner.Runner)` and set only
  the attributes the code under test reads; patch `subprocess.run` / `runner.run` with `unittest.mock`. A bug fix
  comes with a test that fails without it.
- **Where new code goes:** task reads and writes in `tasks.py`; metrics in `metrics.py`; a new API route in
  `api.py`'s `ROUTES` and `openapi.json` together (a test compares them); a new config key in `validate.py`'s schema
  as well, or validation fails; a new prompt placeholder must be filled in `runner.py` (validate checks).
- **Agent CLIs:** one that is configured works on every runner (x86 and ARM, the server and each worker). An adapter says
  what it needs there with `reaches()` and `problem()`. Ask those, and never look for a login file yourself: what the
  server has says nothing about another runner. `test_cli_contract.py` checks every adapter, and
  [Write a CLI adapter](docs/guides/write-a-cli-adapter.md) goes through the steps.
- **Docs:** the user manual is the pages under `docs/`, listed in `docs/manual.md`. A behaviour change updates its page in the
  same PR. A new problem id of a runner gets its entry in `docs/guides/fix-a-runner.md` (`test_docs.py` checks that, and all links).
  A new page also goes in `zensical.toml`, the site's menu. In `docs/`, indent nested lists by four spaces.

## Gotchas

- **Two checkouts.** `self.app` is this repo (code, prompts, defaults), `self.queue` the owner's private instance
  (settings, memory). Never run code or read prompts from `self.queue`. A rule that protects the runner's own files uses
  `is_own(repo)`, not a comparison with `queue_repo`.
- **Merging deploys.** Servers pull `main` (or the `[self] channel` tag) into `<home>/app` before every run; a change to
  `runner/container/` rebuilds the image; `runner/systemd/` needs `install.sh` again.
- **Agent image user.** The image runs as `node` (uid 1000) and `podman_base()` passes
  `--userns=keep-id:uid=1000,gid=1000`. Change `USER` in the Containerfile and `AGENT_UID` in `executor.py` together.
- **CI doesn't build the image**: test a `Containerfile` change on the server with `build-image.sh` and a
  `--no-publish` run.
- **Workflow changes** are held for the owner's `approve-workflows`; the runner's workflow checks expect a top-level
  `permissions:`, actions pinned to a SHA, and inputs passed through `env:`.
- **Committed build output**: `runner/bin/dashboard-ui/dist/` is generated; edit `runner/dashboard-app/src/`.
- **Memory files** over 6000 bytes fail validation.
- The test suite takes about 25 seconds; the tests that parse compose files skip without PyYAML (CI installs it).
