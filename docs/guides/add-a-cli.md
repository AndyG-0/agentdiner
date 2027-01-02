# Add a CLI

agentdiner comes with Claude Code and three more agent CLIs: Codex, OpenCode and agy (Google's Antigravity CLI). Here is how
to put one of those to work. You don't have to stop anything for it: the CLI stays off until the last step.

First read [what each provider's terms say](../reference/agent-clis.md#codex-opencode-and-agy). Another CLI needs an
[adapter](write-a-cli-adapter.md) first.

## 1. Add its section

In `config.toml` in your private repo:

```toml
[cli.agy]
enabled = false      # you turn it on in step 5
version = "1.6.6"
model = ""           # as the CLI itself calls the model
```

The [example config](https://github.com/AndyG-0/agentdiner/blob/main/examples/instance/config.toml) has a section for each, with the version it was tried with. Each CLI
names its models differently:

| CLI | Where to find the name |
|---|---|
| Codex | `/model` in Codex |
| OpenCode | `opencode models`; always `<provider>/<model>` |
| agy | `agy models` |

With `[egress] mode = "block"`, OpenCode may need [one more entry](../reference/agent-clis.md#network-logins-and-limits) for its
provider. For a model on a computer of your own, see [Use your own model server](model-server.md): it needs no login, so skip step 2.

Commit and push. Every runner gets the setting before its next task, and builds the agent image with the new CLI in it.
`agentdiner update` on the server gets it at once.

## 2. Log in on each runner

Each machine needs a login of its own. On the server, and on every [other runner](more-runners.md), as the user that runs
agentdiner there:

```sh
agentdiner login agy
```

Use `app/agentdiner`, in agentdiner's folder, if the shell doesn't find the command. It adds the CLI to the agent image and
starts the CLI's own login, which shows an address that you can open in any browser. agentdiner only keeps the file that the CLI
saves, in `secrets/<name>/login.json`. Don't copy that file to another machine: the CLI renews it, and then the other copy may
stop working.

## 3. Test it on every runner

**Settings → Agent CLIs → Test** in the dashboard. If it fails somewhere, you see on which runner, why, and what to do.
[More about the test](#testing-a-cli).

## 4. Say which repos may use it

Without more settings, a CLI that is on works on your public repos, in the place it has in the order. agy, which is no longer
experimental, then works on your private repos too:

```toml
[cli]
order = ["claude", "agy"]    # first choice first
```

**A private repo has to name an experimental CLI** (Codex or OpenCode), because another company gets to see the code. In `repos.toml`:

```toml
[repo."octo-owner/webapp"]
cli = ["claude", "codex"]              # instead of the order above, for this repo
cli_kinds = { research = ["codex"] }   # only for one kind of work
```

The same list keeps a CLI away: with `cli = ["claude"]`, agy never gets that repo's code.

If its model is only good enough for some work, say so with [`work`](../reference/agent-clis.md#which-work-a-cli-gets).

Or put the label `cli:agy` on a single issue. A CLI that isn't on the list is never used instead, so `cli = ["agy"]` means that
the repo waits while agy can't work. [Which CLI gets a task](../reference/agent-clis.md) has the full order of these settings.

## 5. Turn it on

**Settings → Agent CLIs → Turn on**, or `enabled = true` in `config.toml`. Start with one unimportant task: the label `cli:agy`
gives it to this CLI, and [`runner:<name>`](more-runners.md#working-with-several-runners) to a certain machine.

If a CLI stops working later, the dashboard says on which runner and how to fix it, and the work moves to the next CLI on
the list. See [Fix a runner](fix-a-runner.md#login).

## Testing a CLI

A login can exist and still not work. **Settings → Agent CLIs → Test** in the dashboard has every runner answer one short
prompt with that CLI, in the same container and with the same network rules as a task. Each runner does it before its next
task, also during a pause, and a CLI that is off can be tested too. You then see for each runner whether it works, or
what went wrong and how to fix it. A runner that is offline does it when it is back, for up to 6 hours. You can
test the others again in the meantime. A test uses a little of your plan, so none runs by itself.

A CLI is in the agent image as soon as its section has a `version`, also while it is off.

## Turning a CLI on or off

**Settings → Agent CLIs → Turn on / Turn off** in the dashboard goes before `enabled` in `config.toml`, until you press
**Use config.toml**. It counts for all runners and stays after an update. A task that is running finishes first, and the
agent image isn't built again. The CLI needs its section in `config.toml`. One that `config.toml` has off and that isn't
in `[cli] order` comes last in the order while you have it on.

The last CLI that is on can't be turned off: use [Pause](pausing.md#what-a-pause-still-does) to stop all work. While Claude is off,
what only Claude can do waits: answers to your messages on tasks, and tasks of repos that name only Claude.
Turning a CLI off also ends the burn of its session. Turning on an experimental CLI doesn't give it your private repos: you have to [name it for them](#4-say-which-repos-may-use-it).
