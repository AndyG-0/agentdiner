# Manual

How to use and run it. This page lists all others.

A queue of tasks that a coding agent (Claude Code, unless you [set up another](reference/agent-clis.md)) works through
unattended on your server. By default it starts new work only in the **last 48 hours before your weekly usage reset**,
so leftover subscription capacity isn't wasted. When the queue is empty, the runner falls back to rotating
maintenance (`MAINTENANCE.md`). When that is done too, it runs a weekly reflective "dream" pass.

**Output is only `agent/*` branches, PRs, comments and `proposed` issues. The owner merges, except PRs within
the risk level set for their kind of work, which [merge themselves](guides/pull-requests.md#reviewing-fast).**

## Getting started

- <a id="how-it-works"></a>[How it works](getting-started/how-it-works.md)
- <a id="server-setup-one-time"></a>[Server setup](getting-started/server-setup.md)
- <a id="testing-from-safest-to-real"></a>[Testing, from safest to real](getting-started/first-run.md)
- <a id="adding-a-repo"></a>[Adding a repo](getting-started/add-a-repo.md)
    - <a id="new-project-repos"></a>[New project repos](getting-started/add-a-repo.md#new-project-repos)

## Guides

- <a id="using-it"></a>[Tasks](guides/tasks.md)
    - <a id="adding-a-task-from-your-phone"></a>[Adding a task (from your phone)](guides/tasks.md#adding-a-task-from-your-phone)
    - <a id="plans"></a>[Plans](guides/tasks.md#plans)
    - <a id="labels"></a>[Labels](guides/tasks.md#labels)
    - <a id="continuing-an-issue"></a>[Continuing an issue](guides/tasks.md#continuing-an-issue)
    - <a id="running-something-right-now"></a>[Running something right now](guides/tasks.md#running-something-right-now)
    - <a id="repo-priority"></a>[Repo priority](guides/tasks.md#repo-priority)
    - <a id="comments-on-queue-issues"></a>[Comments on queue issues](guides/tasks.md#comments-on-queue-issues)
    - <a id="proposals"></a>[Proposals](guides/tasks.md#proposals)
    - <a id="when-an-issue-closes"></a>[When an issue closes](guides/tasks.md#when-an-issue-closes)
- [Pausing, and working at other times](guides/pausing.md)
    - <a id="stopping-it-kill-switches"></a>[Stopping it (kill switches)](guides/pausing.md#stopping-it-kill-switches)
    - <a id="what-a-pause-still-does"></a>[What a pause still does](guides/pausing.md#what-a-pause-still-does)
    - <a id="run-one-task-during-a-pause"></a>[Run one task during a pause](guides/pausing.md#run-one-task-during-a-pause)
    - <a id="burning-one-session"></a>[Burning one session](guides/pausing.md#burning-one-session)
- [Pull requests](guides/pull-requests.md)
    - <a id="pr-follow-ups"></a>[PR follow-ups](guides/pull-requests.md#pr-follow-ups)
    - <a id="limits-for-automatic-fixes"></a>[Limits for automatic fixes](guides/pull-requests.md#limits-for-automatic-fixes)
    - <a id="the-confidence-comment-and-the-independent-review"></a>[The Confidence comment and the independent review](guides/pull-requests.md#the-confidence-comment-and-the-independent-review)
    - <a id="reviewing-fast"></a>[Reviewing fast](guides/pull-requests.md#reviewing-fast)
- <a id="maintenance-and-dream"></a>[Maintenance and dream](guides/maintenance.md)
    - <a id="dream"></a>[Dream](guides/maintenance.md#dream)
- <a id="standards-one-bar-for-every-repo"></a>[Standards: one bar for every repo](guides/standards.md)
    - [Your own standards](guides/standards.md#your-own-standards)
- <a id="release-channels"></a>[Release channels](guides/release-channels.md)
- <a id="memory"></a>[Memory](guides/memory.md)
- <a id="previews"></a>[Previews](guides/previews.md)
    - <a id="edge-copies"></a>[Edge copies](guides/previews.md#edge-copies)
- <a id="dashboard"></a>[Dashboard](guides/dashboard.md)
    - <a id="the-task-pages"></a>[The task pages](guides/dashboard.md#the-task-pages)
    - <a id="talking-about-a-task"></a>[Talking about a task](guides/dashboard.md#talking-about-a-task)
    - <a id="on-your-phone"></a>[On your phone](guides/dashboard.md#on-your-phone)
    - <a id="notifications"></a>[Notifications](guides/dashboard.md#notifications)
- <a id="mcp-servers"></a>[MCP servers](guides/mcp-servers.md)
- [Add a CLI](guides/add-a-cli.md)
    - [Write a CLI adapter](guides/write-a-cli-adapter.md), for a CLI that agentdiner doesn't know
    - <a id="testing-a-cli"></a>[Testing a CLI](guides/add-a-cli.md#testing-a-cli)
    - <a id="turning-a-cli-on-or-off"></a>[Turning a CLI on or off](guides/add-a-cli.md#turning-a-cli-on-or-off)
- <a id="your-own-model-server"></a>[Use your own model server](guides/model-server.md)
- <a id="more-runners"></a>[More runners](guides/more-runners.md)
    - <a id="working-with-several-runners"></a>[Working with several runners](guides/more-runners.md#working-with-several-runners)
- <a id="windows-with-wsl2"></a>[Windows with WSL2](guides/windows-runner.md)
- <a id="macos"></a>[Add a Mac runner](guides/mac-runner.md)
- <a id="problems-of-a-runner"></a>[Fix a runner](guides/fix-a-runner.md)
- <a id="operating-it"></a>[Operating it](guides/operate.md)
    - <a id="check-update-roll-back"></a>[Check, update, roll back](guides/operate.md#check-update-roll-back)
    - <a id="updating-claude-code-or-the-image"></a>[Updating Claude Code or the image](guides/operate.md#updating-claude-code-or-the-image)
    - <a id="renewing-credentials-put-both-in-your-calendar"></a>[Renewing credentials (put both in your calendar)](guides/operate.md#renewing-credentials-put-both-in-your-calendar)
    - <a id="troubleshooting"></a>[Troubleshooting](guides/operate.md#troubleshooting)

## Reference

- <a id="safety-model"></a>[Safety model](reference/safety-model.md)
- <a id="configuration"></a>[Configuration](reference/configuration.md)
    - <a id="which-model-runs-what"></a>[Which model runs what](reference/configuration.md#which-model-runs-what)
- <a id="several-agent-clis"></a>[Several agent CLIs](reference/agent-clis.md)
    - [Which work a CLI gets](reference/agent-clis.md#which-work-a-cli-gets)
    - <a id="limits-reviews-and-api-keys"></a>[Limits, reviews and API keys](reference/agent-clis.md#limits-reviews-and-api-keys)
    - <a id="codex-opencode-and-agy"></a>[Codex, OpenCode and agy](reference/agent-clis.md#codex-opencode-and-agy)
    - <a id="network-logins-and-limits"></a>[Network, logins and limits](reference/agent-clis.md#network-logins-and-limits)
- <a id="what-a-run-may-reach"></a>[What a run may reach](reference/network.md)
- <a id="where-tasks-live"></a>[Where tasks live](reference/task-storage.md)
- <a id="reading-logs"></a>[Reading logs](reference/logs.md)
- <a id="metrics"></a>[Metrics](reference/metrics.md)
- <a id="the-api"></a>[The API](reference/api.md)
- <a id="changes-to-agentdiner-itself"></a>[Changes to agentdiner itself](reference/development.md)
    - <a id="ci-and-branch-rules"></a>[CI and branch rules](reference/development.md#ci-and-branch-rules)
    - <a id="changing-the-page"></a>[Changing the page](reference/development.md#changing-the-page)
    - <a id="how-the-dashboard-works"></a>[How the dashboard works](reference/development.md#how-the-dashboard-works)
- <a id="spikes-things-the-docs-dont-settle"></a>[Spikes (things the docs don't settle)](reference/open-questions.md)
