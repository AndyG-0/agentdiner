# agentdiner

A self-hosted queue that lets a coding agent work through your GitHub tasks while you do something else. It runs the
agent in a throwaway container, checks the result, and opens a pull request for you to review.

These pages describe the newest version, on `main`.

## Start here

1. [How it works](getting-started/how-it-works.md): what happens to a task, from issue to pull request.
2. [Install it](https://github.com/AndyG-0/agentdiner#install), then finish the [server setup](getting-started/server-setup.md).
3. [Test it, from safest to real](getting-started/first-run.md).
4. [Add a repo](getting-started/add-a-repo.md) and give it its [first task](guides/tasks.md).

## Often needed

- [Add a CLI](guides/add-a-cli.md), or [use your own model server](guides/model-server.md), such as Ollama
- [More runners](guides/more-runners.md): another Linux machine, [Windows](guides/windows-runner.md) or [a Mac](guides/mac-runner.md)
- [Fix a runner](guides/fix-a-runner.md) that the dashboard says needs you
- [Pause it](guides/pausing.md), or [update it and roll back](guides/operate.md)
- [The safety model](reference/safety-model.md): what an agent can and can't do, and how that is enforced

[All pages](manual.md)
