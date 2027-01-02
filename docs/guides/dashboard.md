# Dashboard

A small web page on the server: what the agent is doing right now, what comes next and why an issue waits, the PRs
that need you, recent results with their activity logs, and the version that runs. It works on a phone.

It works with both [task stores](../reference/task-storage.md):

| | Tasks on GitHub | Tasks on the server |
|---|---|---|
| Home: status, live activity, queue, PRs, results, the buttons below | Yes; tasks and PRs open on GitHub | Yes |
| [Metrics](../reference/metrics.md): usage, models, results over time | Yes | Yes |
| Settings ([MCP servers](mcp-servers.md), [tokens](../reference/api.md)) and the API | Yes, without the task and PR addresses | Yes |
| [Task, proposal and PR pages](#the-task-pages) | No: use GitHub | Yes |

**Setup, once**, as `claude-runner`: `app/runner/bin/install-dashboard.sh`. It needs `[preview] host` in
`/srv/claude-runner/local.toml`, creates the password in `secrets/dashboard.env`, and prints the address
(`http://<server-ip>:18080`). If the server has a firewall, allow port 18080 from the LAN and the VPN only. To change
the password (this signs every device out and ends all [API tokens](../reference/api.md)), run it again with `--new-password`.

| Button | What it does |
|---|---|
| Pause / Resume | Holds [everything](pausing.md#stopping-it-kill-switches), also the work on open PRs and your own model server, or lets it go on. Creates or removes `/srv/claude-runner/PAUSE`. The current task finishes first. A `PAUSE` file in your queue repo is shown, but only you can remove it, on GitHub. |
| Check for work | Starts `agentdiner.service` instead of waiting for the timer. The burn window still applies. Not shown while everything is paused, unless you resumed a CLI. |
| Pause / Resume, next to a CLI | The same for [one CLI](../reference/agent-clis.md). The others go on. While everything is paused, **Resume** lets [only that CLI](pausing.md#resume-one-cli-while-everything-is-paused) work. Also in Settings, under Agent CLIs. |
| Burn this session / Stop burn, next to a CLI | Runs tasks on it until its current session resets, [whatever the pause and the window say](pausing.md#burning-one-session). Grey if that isn't possible, with the reason. Also in Settings. |
| Burn all sessions / Stop all burns | The same for every CLI with a plan, if there are several. |
| Refresh usage (under Usage, and in Settings under Agent CLIs) | Reads how much of that CLI's plan is used and when it resets, even while it is paused or off. For Claude this is one tiny call, which starts a 5-hour session if none is active. For Antigravity it uses nothing of the plan. |
| Clear cooldown | Ends the cooldown of every CLI by deleting its file, such as `state/cooldown.json` for Claude. If a CLI is still at its limit, the next task sets it again. |
| Turn on / Turn off / Use config.toml (Settings, under Agent CLIs) | Says which CLIs get work, [on all runners](add-a-cli.md#turning-a-cli-on-or-off), without a change to `config.toml`. |
| Clear cooldown (Settings, under Agent CLIs) | Ends the cooldown of one CLI. |
| Pause / Resume (Settings, under Runners) | Holds [one machine](more-runners.md) or lets it go on, if there are several. |
| Get a join code / Move up / Remove (Settings, under Runners) | Adds [another machine](more-runners.md), changes who picks tasks first, or takes a machine's access away. |
| Update now | The run that starts pulls the newest version first. During a run, the runner stops after the current task, and the next run (within 15 minutes) is on the new version. |

## The task pages

Only when [tasks live on the server](../reference/task-storage.md). Each button adds or removes the label it stands for, as you, so
the rules under [Labels](tasks.md#labels) apply unchanged.

| Page | What you can do |
|---|---|
| Home | See what needs you, new answers, what is queued and why it waits, and what each runner works on. The number in the menu counts what needs you and new answers. |
| Tasks | Search, and filter by status, repo and type. In sections: what needs you, what runs, the queue in the order it runs, results to review, and what isn't queued. Finished tasks are there when you filter for them. |
| Proposals | Queue or close several at once. Medium and high risk are marked. |
| New task | The same forms as on GitHub. **Queue** adds `ready`; **Run now** adds `run-now` too and starts a run, [even during a pause](pausing.md#run-one-task-during-a-pause). For a code task you also choose the kind of work, which adds the label `bug`, `security` or `chore` (a feature needs none). **Model** adds `model:opus` or `model:sonnet`. |
| A task | [Talk with the agent](#talking-about-a-task), see each run with its CLI, model and activity, **Continue** (a new `ready`), **Run now** ([even during a pause](pausing.md#run-one-task-during-a-pause)), edit, close, reopen, allow workflow changes, choose the model (both under **More**), and approve a held commit. |
| PRs | See the bot's open PRs: which need you, which are ready, and which are still being tested. A dot marks those you haven't opened, here and on Home; **Updated** means new commits since you did. |
| A PR | See the risk, checks, review, files and comments, which CLI and model each run on it used, and open the preview. **Comment**, **Hold** (adds `cq:hold`) and **Merge**. Diffs are read on GitHub. |

- Tasks, runs and PRs are marked with the sort of work: standards uplift, security fix, bug fix, feature, maintenance,
  research, plan, new project or release. A code task without a type label counts as a feature.
- An approval counts only for the held commit you were shown. If it changed meanwhile, you're asked to look again.
- Only a PR's page here counts as opened, not GitHub's. It is kept on the server, so your phone and computer agree.
- **Merge** merges only the commit you were shown. If something isn't green, it asks a second time. A PR that changes
  the queue's own runner, prompts or settings can only be merged on GitHub.
- A PR comment counts as yours: the bot works on it in a follow-up. The bot also posts it on the PR, quoted.
- Unsent text is kept on the device until you send it or sign out.
- A text with something that looks like a token is shown with it hidden, and can't be edited there.
- Images can't be attached.

## Talking about a task

A task's page is a conversation. Send a message, and the agent reads the task, what was said and the repo, and
answers, usually within a few minutes. It doesn't wait for the timer, the burn window or a running task.

- **The answer itself changes nothing**: no code, labels or PRs. If the next step is clear, a button appears under it:
  **Start work**, **Queue it** or **Close**. The run that follows reads the conversation. What you write there is an
  instruction; what the agent suggests becomes one when you agree to it ("yes, do both").
- **To start the work, say so**: "go ahead", "do it", "queue it". This also approves a proposal, and continues a task
  after "I need input" or a result. The page then shows **Undo** for at least 30 seconds, until the work starts. If your
  words aren't clear, you get the button instead: "yes, both" answers a question, "yes, both, go ahead" starts work.
- **"Go ahead" is like Run now**, but it waits for a pause to end: it skips the burn window, not a running task, a
  pause or a cooldown. **"Queue it"** waits for the window too.
- **It doesn't start** if you write again and say stop, if the task's text changed after your message, or if you press
  another button. A held workflow change, a merge and a step only you can do always need their buttons.
- **While the task is being worked on**, you get an answer, but it can't reach the run that is under way.
- Several messages in a row get one reply. You can also write on a proposal and on a closed task.
- **What holds a reply back:** a pause, a cooldown after a usage limit, `reserve_pct`, and outside the burn window the
  limit of 30 replies a day. The page says which one it is.
- **PR comments** still work as [feedback on the PR](pull-requests.md#pr-follow-ups).

Settings are under `[chat]` in `config.toml`; `enabled = false` turns it off. It needs the `agent-chat` service, which
`install-dashboard.sh` installs: run it again if the service is missing. Until then the runner
answers at its next sync.

## On your phone

Open the address in the browser, then use **Share > Add to Home Screen** (iPhone) or
**menu > Add to home screen** (Android). It needs the home network or the VPN. Because the address is plain HTTP, it
doesn't start offline and sends no notifications of its own ([ntfy](#notifications) does that), and Android may open it
as an ordinary browser page.

## Notifications

The runner can push to your phone through [ntfy](https://ntfy.sh), wherever the tasks live. Turn it on with `ntfy = true` under `[notify]` in `config.toml`;
nothing is sent until the server has a topic. It only ever sends one of these sentences, without a repo, title, number, link or address, because it passes through ntfy's server:

| Message | When |
|---|---|
| Something needs you | A task is blocked, gave up, or has a workflow commit waiting for your approval. |
| A pull request is ready | A PR of the bot turned all green. |
| A plan is ready | A plan task finished, and waits for your approval. |
| A runner went away during a task | [Another machine](more-runners.md) was gone for more than 10 minutes. The task is back in the queue. |
| A task has waited a day for its runner | You chose a runner for it, and that one is off, paused or not set up. Sent once per task. |
| An answer is ready | A research task finished, or a reply to your message is still unread after a minute. |

The same message is sent at most once per 15 minutes. Setup (no restart needed):

1. As `claude-runner`, create `secrets/ntfy.env` (mode 600) with `NTFY_TOPIC=<a long random name>`. Anyone who knows
   the topic on ntfy.sh can read it and write to it. For your own server add `NTFY_URL=https://…`, and
   `NTFY_TOKEN=…` if the topic needs one.
2. Subscribe to that topic in the ntfy app.

To turn it off, set `[notify] ntfy = false` in `config.toml`.

If nothing arrives, look for `notifier failed` in `logs/runner.log`. To send events somewhere else, add a function to
`NOTIFIERS` in `runner.py`; every event goes through `Runner.emit()`.
