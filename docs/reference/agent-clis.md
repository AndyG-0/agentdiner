# Several agent CLIs

The queue can spread its work over several agent CLIs, each with its own plan. Claude Code and agy are tested,
Codex and OpenCode are experimental. [All but Claude Code](#codex-opencode-and-agy) are off until you [add them](../guides/add-a-cli.md).

```toml
[cli]
order = ["claude"]               # first choice first

[cli.claude]
enabled = true
auth = "subscription"
version = "2.1.348"
model = "opus"
models = { docs-drift = "sonnet" }
window = { reset = "Tue 23:00 UTC", hours = 48 }
```

A config with the older `[claude]` and `[window]` sections works as before.

**Which CLI gets a task.** The first of these that says something counts:

1. A run that goes on in the same session stays on its CLI.
2. The label `cli:<name>` on the issue, if you added it. `model:opus` and `model:sonnet` mean Claude.
3. `cli_kinds` of the repo in `repos.toml`: by maintenance item, then by kind of task.
4. `cli` of the repo.
5. `[cli] kinds`, then `[cli] order`.

In 4 and in `order`, a CLI with [`work`](#which-work-a-cli-gets) only counts for that work.

From that list, the task gets the first CLI that is enabled, logged in and free. If none is, it waits; a CLI that isn't on
the list is never used instead. So a task with the label `cli:agy` waits until agy is logged in. An enabled CLI that isn't in `order` gets only the work that names it.

## Which work a CLI gets

Not every model is strong enough for every task. `work` in a CLI's section says what it gets:

```toml
[cli]
order = ["opencode", "claude"]   # OpenCode first, for what it may do; all else goes to Claude

[cli.opencode]
work = "basic"
```

| `work` | What the CLI gets |
|---|---|
| `"all"` | Everything. The default for a CLI with a login. |
| `"basic"` | Routine maintenance: `lint-fix`, `docs-drift`, `dead-code-todo`, `stale-branches`, `deps-dependabot` and `deps-audit`. The default with [your own model server](../guides/model-server.md), as such a model is usually much smaller. |
| `["basic", "research"]` | What you list: kinds of task, [maintenance items](../guides/maintenance.md), and `"basic"`. `"maintenance"` means all items. The kinds are `code`, `research`, `plan`, `new-repo`, `maintenance`, `followup`, `review`, `proposal`, `dream`, `memory` and `chat`. |

- agentdiner doesn't measure how good a model is. The default only looks at whether the CLI uses your own model server, so set
  `work` yourself if your model can do more.
- What names the CLI for one kind of work or one issue goes before `work`: the label `cli:<name>`, `cli_kinds` and `[cli] kinds`.
- A follow-up on a PR is the kind `followup`, and a review is `review`. So when a PR of a CLI with basic work fails its
  checks, the next CLI on the list fixes it, and also reviews it.
- Work that no CLI on the list does waits. If only CLIs with limited work are on, the dashboard says so.

A CLI can also use another model for some work, with `models`: see [Which model runs what](configuration.md#which-model-runs-what).

## Limits, reviews and API keys

**Limits.** Each CLI has its own usage limit, burn window and reserve. When one reaches its limit in the middle of a task,
only that one cools down, and the next one on the list continues from the commits made so far. Other failures don't move a
task to another CLI. To hold one CLI back for a while, use **Pause** next to it on the home page of the
dashboard, or create `state/pause-<name>`; delete the file to go on. Its current task finishes first. While
everything is paused, you can [resume one CLI](../guides/pausing.md#resume-one-cli-while-everything-is-paused). A CLI without a
`window` may work at any time. [Burning a session](../guides/pausing.md#burning-one-session) is per CLI: one
that is burned gets tasks first.

**In the dashboard**, **Settings** lists the CLIs in the order they get tasks, each with its login, model, version, limits
and what holds it back. The order, logins and models are only changed in the files. With several CLIs, the current task
and the recent runs name theirs, and a queued task says which CLI it waits for.

**The review.** `[review] cli` is `same` (the CLI that wrote the commit; the default), `different` (another one if it is
free, else the same) or a name (the review waits for that one). A repo's `review` in `repos.toml` goes first. `model` is
the reviewer's model; with several CLIs it is a table, like `{ claude = "opus" }`.

**Experimental CLIs.** Support for a CLI is experimental until it has been used for a while. Such a CLI gets the code of a
private repo only if `repos.toml` or your label names it, because another company sees the code then. Its review never
counts for merging a PR automatically.

**An API key instead of a subscription.** Set `auth = "api_key"` and `daily_usd_cap`, and put the key in its own file, for
Claude `secrets/claude-api.env` with `ANTHROPIC_API_KEY=…`. The burn window doesn't apply then. No new run starts once the
day (UTC) has cost that much, and a run stops when it would go over. The amounts come from what the CLI reports. **A run
that is cut off, for example by the time limit, reports nothing and isn't counted**, so set a spend limit at the provider
too. The queue never changes from the subscription to a key by itself.

## Codex, OpenCode and agy

**The terms of each provider.** Read on 2026-12-30. This is no legal advice, and terms change: check them for your own
plan. agentdiner starts the makers' own unmodified programs, for one person, with that person's login.

| | What it says about unattended use with a subscription |
|---|---|
| Claude Code | Not mentioned. You may sign in to the unmodified program with your own subscription, but the limits "assume ordinary, individual usage", and nobody may route requests through a plan for other people. [Terms](https://code.claude.com/docs/en/legal-and-compliance). To be sure, use an [API key](#several-agent-clis) |
| Codex | OpenAI recommends an API key for automation. It describes a ChatGPT login for trusted, private automation, and says not to use that "for public or open-source repositories". [Guide](https://learn.chatgpt.com/docs/auth/ci-cd-auth) |
| agy | Headless use of the unmodified program is allowed. Using its login token in other software isn't, and neither is sharing a plan. [Terms](https://antigravity.google/terms), section 6. agentdiner keeps agy's login file between runs and gives it only to agy. Whether Google accepts that isn't settled |
| OpenCode | It has no plan of its own: the terms of the provider you log in to count |

**agy is tested.** It has done tasks and reviews here with a real plan. So once it is on, it also gets the code of private
repos that don't name their CLIs, and its review counts for merging a PR automatically, also when it wrote the PR itself
(`[review] cli = "same"`). To keep it away from a private repo, give that repo a `cli` list without it.

**Codex and OpenCode are experimental.** They were tried with the real programs (Codex 0.180.0, OpenCode 1.19.6), but
against a server that only pretends to be a model. Nobody has used them here with a real plan yet. OpenCode also did a
small job with a real model on Ollama. Start with one unimportant repo that the terms above allow.

[Add a CLI](../guides/add-a-cli.md) says how to turn one on.

## Network, logins and limits

**With `[egress] mode = "block"`,** a run also reaches the service of its CLI, without an entry of yours. For OpenCode that
depends on the provider of your model, the part before the `/`. agentdiner knows OpenCode's own plans, ChatGPT, GitHub
Copilot and the coding plans in `PROVIDERS` in `runner/bin/clis/opencode.py`. Add the host of any other one to
`[egress] allow`. agy's hosts come from its logs, not from Google's documentation, so look at
[what was blocked](network.md) if it can't connect.

**The login.** These CLIs renew their login while they work, so each does one task at a time and the renewed file is taken
back after a run. Don't copy the login from another computer: once one of the two renews it, the other may stop working.
When a login has ended, you get one "needs you" [notification](../guides/dashboard.md#notifications), the dashboard says so, and the work moves to
the next CLI. The queue tries again every hour, and within minutes after `agentdiner login <name>`. A login that ended on one
runner doesn't hold the CLI back on the others. A usage limit does, as it belongs to your account.

**What the agent can reach.** Unlike with Claude Code, the agent can read the login of the CLI it runs on, but not those of
the others. It can also be used to get new logins for a long time, so it is worth more to a thief than Claude's token.
If you suspect a leak, end all sessions in your account at the provider.

| | Claude Code | Codex | OpenCode | agy |
|---|---|---|---|---|
| Commands you forbid (`deny`) | yes | yes | yes | yes |
| Files the agent mustn't read (`deny`) | yes | **no** | yes | yes |
| Other tools | only the allowed ones | all | all | all |
| [MCP servers](../guides/mcp-servers.md) | yes | without a key or login | without a key or login | none |
| Goes on in the same session after a limit | yes | from the commits | from the commits | from the commits |
| Limit on the number of turns | yes | time only | time only | time only |
| Shows how much of the plan is used | yes | no | no | yes |
| API key with a spend cap | yes | no | no | no |

For every CLI, the container is the real boundary: it has no GitHub token, and only the runner pushes. The limit of a
Codex or OpenCode plan is known only once a run hits it. The CLI then waits an hour before it is tried again. agy says when
its limit ends, so it waits until then. That is read on the server, with the login there: if a runner uses another
Google account, its usage isn't shown.

The chat and the check whether a comment asks to start work always use Claude Code. So its `version` has to be set and it
is always in the image, also if another CLI does all the tasks.
