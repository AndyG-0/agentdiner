# Configuration

Two checkouts on the server make up the runner:

| Folder | Repo | What it holds |
|---|---|---|
| `/srv/claude-runner/queue` | Your private queue repo, the *instance* | `config.toml`, `repos.toml`, `memory/`, the `PAUSE` and `BURN_NOW` files. Start from [`examples/instance/`](https://github.com/AndyG-0/agentdiner/tree/main/examples/instance). |
| `/srv/claude-runner/app` | agentdiner | The code, the prompts, and the default `MAINTENANCE.md` and `STANDARDS.md` |

You edit the instance on GitHub (from the phone if you like). The server pulls its `main` before every run and between
tasks, so an edit takes effect within one task.

- **Your own maintenance items or standards:** put a `MAINTENANCE.md` or `STANDARDS.md` in the instance. It replaces the
  default file as a whole, so copy that one first if you want to keep some of its items. A standard's templates come from
  agentdiner, or from the instance if agentdiner has no such file.
- **Code and prompts come only from agentdiner.** A `runner/` or `prompts/` folder in the instance is ignored.

| File | What's in it |
|---|---|
| `config.toml` | `[preview]` (per-PR previews); `[edge]` (edge copies); `[standards]`; `[issues]` (closing issues, status comments, queueing low-risk proposals); `[automerge]` (with the auto-merge levels per kind of work) and `[digest]` (see [Reviewing fast](../guides/pull-requests.md#reviewing-fast)); `[tasks]` (see [Where tasks live](task-storage.md)); `[notify]` (see [Notifications](../guides/dashboard.md#notifications)); owner and bot logins; limits (turns, timeout, PR cap); `[cli]`, with the login, pinned version and burn window of each agent CLI (see [Several agent CLIs](agent-clis.md)) and its model, also per kind of work (see [Which model runs what](#which-model-runs-what)); container caps; `[egress]` (see [What a run may reach](network.md)); `[followup]`; `[chat]` (see [Talking about a task](../guides/dashboard.md#talking-about-a-task)); `[dream]`. |
| `repos.toml` | The allowlist. Per repo: `setup_cmd`, `test_cmd` (the clean re-run gate, mirroring CI minus e2e/docker/rust/mobile), `test_network` (see [Adding a repo](../getting-started/add-a-repo.md)), `egress` (see [What a run may reach](network.md)), extra `allowed_tools`, `maintenance`, `priority` (see [Repo priority](../guides/tasks.md#repo-priority)), `e2e_ci` (the CI job that is the e2e gate, see [Previews](../guides/previews.md)), `cli`, `cli_kinds` and `review` (see [Several agent CLIs](agent-clis.md)), `runner` (the only runners that may work on it), and `auto_merge` (overrides `[automerge.levels]` in `config.toml`). |
| `MAINTENANCE.md` | Maintenance items: cadence, mode and the instructions Claude gets. |
| `STANDARDS.md` | The standard every repo is scored against, and how each gap gets fixed. |
| `memory/` | Your preferences, approved lessons and per-repo notes, sent with every prompt (see [Memory](../guides/memory.md)). |
| `prompts/` | `system.md` (rules, memory, trust policy, result contract) plus one template per task kind, including `task-followup.md` and `dream.md`. Chat replies have their own rules in `system-chat.md`; `system-chat-start.md` is for the check whether your words ask to start work. |
| `runner/container/settings.json` | The base tool allow/deny list inside the container. |
| `runner/container/Containerfile` | The agent image: Node 22, Python 3, uv, pnpm, git, ripgrep, Chromium and the Playwright MCP server. |

## Which model runs what

`model` in `[cli.claude]` in `config.toml` runs everything, except what `[cli.claude.models]` lists. There, routine upkeep
(dependencies, lint, docs drift, dead code, stale branches), answers on proposals and condensing memory use Sonnet, which
costs less. Tests, CI and the independent review check those PRs like any other. For each run, the first of these counts:

1. A run that goes on after a session limit keeps the model it started with.
2. `model:opus` or `model:sonnet` on the issue, if you added it. It also counts for answers on the proposal and for
   follow-ups on the issue's PR, but never for the independent review, which decides about merging. An issue with such a
   label isn't bundled with others. With both labels, neither counts.
3. For a review, `model` in the repo's `review`, then in `[review]`.
4. `[cli.claude.models]`: the maintenance item's id, then the kind of task.
5. `model` in `[cli.claude]`.

It works the same way for another CLI, with its own section. Only the `model:*` labels are about Claude.

A follow-up on a maintenance PR is a `followup`, not that item, so a PR from Sonnet that fails CI is fixed by Opus. Chat
has its own `model` in `[chat]`.

To compare models, each `task_finished` line in `state/events.jsonl` has `used`: the model asked for, the tokens per model
that ran, and `cost_usd`, an estimate at API list prices (the subscription isn't billed that way). With `resumed`, the
numbers include what the session used before. The file keeps the newest 500 events. A run's `claude.json` has the same
numbers for as long as its log is kept, and `state/metrics.db` keeps them for good.
