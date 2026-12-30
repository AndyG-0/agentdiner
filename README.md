# agent-queue

A self-hosted queue that lets a coding agent work through your GitHub tasks while you do something else. It runs the
agent in a throwaway container, checks the result, and opens a pull request for you to review.

**Status: in development, not ready to install.** The code comes from a private project that has run daily on one
server. It still has that project's name, `claude-queue`, in file names, branches and services. Your settings already
live in a private repo of your own, apart from the code. A setup command and the first release are still to come.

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
| Antigravity CLI (agy), Codex, OpenCode | Planned |

You log in to each CLI yourself, with your own account. Check that the terms of your plan allow unattended use.

## Safety

The agent never gets a GitHub credential. It works in a rootless Podman container, and the runner, outside it, decides
what is pushed: only to its own branches, never by force. Changes to workflow files wait for your approval of the exact
commit. Only you can start tasks. The [safety model](docs/manual.md#safety-model) lists each rule and how it is enforced.

## What it needs

- A Linux server with systemd, rootless Podman, Python 3.11 or newer, git and the GitHub CLI
- A second GitHub account for the bot
- A subscription for a supported agent CLI

The agent's image is built on your server. No image is published.

## Documentation

- [Manual](docs/manual.md): how it works, daily use, configuration, server setup
- [Architecture](ARCHITECTURE.md): the parts and the lines between them
- [Preview server setup](docs/preview-server-setup.md)
- [Example instance](examples/instance/): the settings you keep in a private repo of your own
- [Contributing](CONTRIBUTING.md) and [security](SECURITY.md)

## License

[AGPL-3.0](LICENSE). If you change it and let others use it over a network, you have to offer them your source.
[THIRD_PARTY.md](THIRD_PARTY.md) lists the software it includes or downloads.

This project isn't affiliated with Anthropic, Google, OpenAI or the makers of any other agent it runs.
