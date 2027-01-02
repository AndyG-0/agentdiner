# agentdiner

[![Ko-fi](https://img.shields.io/badge/Ko--fi-donate-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/andyg0)

A self-hosted queue that lets a coding agent work through your GitHub tasks while you do something else. It runs the
agent in a throwaway container, checks the result, and opens a pull request for you to review.

**Status: early version.** It has run daily on one server, and the setup was tried on a clean Debian 13. Expect rough
edges, and read what an update changes. So far only Claude Code is tested with a real plan. Your settings live in a
private repo of your own, apart from the code.

## What it does

- **Tasks in, pull requests out.** Add a task in the dashboard. The runner clones the repo, starts the agent, runs your
  tests again in a clean container, and opens a PR.
- **Finishes what it starts.** It answers your review comments, fixes failing CI and merge conflicts, and reviews each
  PR with a second, independent run.
- **Uses the plan you already pay for.** It can work only in the last hours before your weekly limit resets, and stops
  when a limit is reached.
- **Maintenance when the queue is empty:** dependency updates, test coverage, docs that drifted from the code.
- **Optional:** preview deployments per PR, merging low-risk PRs by itself, notifications through ntfy.

## Agents

| CLI | State |
|---|---|
| Claude Code | Works today |
| Antigravity CLI (agy) | Works today. Off until you [add it](docs/guides/add-a-cli.md) |
| Codex, OpenCode | Experimental: not yet tried with a real plan. Off until you [add it](docs/guides/add-a-cli.md). OpenCode can also use [your own model server](docs/guides/model-server.md), such as Ollama |

You log in to each CLI yourself, with your own account. Check that the terms of your plan allow
unattended use: the manual has [links and what we found](docs/reference/agent-clis.md#codex-opencode-and-agy).

## Safety

The agent never gets a GitHub credential. It works in a rootless Podman container, and the runner, outside it, decides
what is pushed: only to its own branches, never by force. Changes to workflow files wait for your approval of the exact
commit. Only you can start tasks. The [safety model](docs/reference/safety-model.md) lists each rule and how it is enforced.

## What it needs

- A Linux server with systemd, rootless Podman, Python 3.11 or newer, git and the GitHub CLI
- A second GitHub account for the bot
- A subscription for a supported agent CLI

The agent's image is built on your server. No image is published.

## Install

Install what it needs. On Debian 13 or Ubuntu 26.04:

```sh
sudo apt update
sudo apt install git gh podman systemd-container dbus-user-session
```

Give the runner a user of its own, one that can't become root, and log in as that user:

```sh
sudo useradd --create-home --shell /bin/bash agent-runner
sudo loginctl enable-linger agent-runner
sudo install -d -o agent-runner -g agent-runner /srv/agent-runner
sudo machinectl shell agent-runner@
```

Then, as `agent-runner`:

```sh
cd /srv/agent-runner
git clone --branch stable https://github.com/AndyG-0/agentdiner.git app
app/agentdiner setup
```

Setup checks the server, asks for the bot's token, your repos and the hour your weekly limit resets, and tells you what to
do on GitHub. You log in to the agent CLI yourself. It then builds the image, installs the services and starts the
dashboard. The queue starts paused, and no PR is merged by itself. If setup stops, fix what it names and run it again.

This installs the newest release, and the server then follows the releases. To get changes earlier, clone without
`--branch stable`, or pick another [release channel](docs/guides/release-channels.md).

| Command | What it does |
|---|---|
| `agentdiner doctor` | Checks the installation and says how to fix each problem |
| `agentdiner update` | Gets the newest version now. The runner also updates itself before each run |
| `agentdiner rollback` | Goes back to the version before and stays there until the next `update` |
| `agentdiner runner add <name>` | Lets [another machine](docs/guides/more-runners.md) work on your tasks too |

## Documentation

Read it as a site: **[andyg-0.github.io/agentdiner](https://andyg-0.github.io/agentdiner/)**. The same pages are in this repo:

- [Manual](docs/manual.md): the list of all pages
  - To start: [how it works](docs/getting-started/how-it-works.md), [server setup](docs/getting-started/server-setup.md),
    [testing it safely](docs/getting-started/first-run.md)
  - Guides: [tasks](docs/guides/tasks.md), [adding a CLI](docs/guides/add-a-cli.md), [adding a Mac](docs/guides/mac-runner.md),
    [fixing a runner](docs/guides/fix-a-runner.md)
- [Architecture](ARCHITECTURE.md): the parts and the lines between them
- [Preview server setup](docs/preview-server-setup.md)
- [Example instance](examples/instance/): the settings you keep in a private repo of your own
- [Contributing](CONTRIBUTING.md) and [security](SECURITY.md)

## License

[AGPL-3.0](LICENSE). If you change it and let others use it over a network, you have to offer them your source.
[THIRD_PARTY.md](THIRD_PARTY.md) lists the software it includes or downloads.

This project isn't affiliated with Anthropic, Google, OpenAI or the makers of any other agent it runs.
