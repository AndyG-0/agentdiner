# More runners

Another Linux machine, a Windows PC with WSL2 or a Mac can work on your tasks too. It may be off at times. The server stays the
**hub**: it picks the tasks, checks the results and does everything on GitHub. The other machine, the **worker**, only
runs the agent and the tests. It connects to the hub over HTTPS in your own network, and nothing connects to it.

Each runner does one task at a time, and two never work on the same repo at once. All of them share the usage limits, the
burn window, the pause and `max_open_prs`, so a second runner gets more done at once but gives you no more usage.

**What the worker can do.** It gets the code of the repos it works on, and it has its own login for each CLI. It never gets
a GitHub token. It runs the code that the hub sends it, so **whoever controls the hub controls the worker's user**: give
that user nothing else, as on the server.

**1. Prepare the machine.** Do [step 1 of the server setup](../getting-started/server-setup.md) there, without the GitHub CLI, and as
the new user clone agentdiner into `app`, but don't run `setup`. On Windows, first set up
[WSL2](windows-runner.md). For a Mac, follow [Add a Mac runner](mac-runner.md) instead. Keep the machine's clock right. If you use the [firewall rules](../getting-started/server-setup.md), add this line to the worker's, above `limit`:
```
ip daddr HUB_IP tcp dport 18090 accept
```
If the server has a firewall for incoming connections, it must let the worker in on TCP port 18090. If one of the two is
missing, joining says that the hub doesn't answer.

**2. On the server:** in the dashboard, Settings → Runners → Add a runner. Or as the runner's user:
```
agentdiner runner add big-pc
```
The first time, this writes `[hub]` with `host` and `port` into `local.toml` and starts `agent-hub.service`. The address is
that of the dashboard, or what you give the command with `--host`. It has to stay the same: after a change, every worker has to
be removed, added and joined again. You get a join code that works once, for 15 minutes.

**3. On the worker**, as its user, in the folder that has `app`:
```
app/agentdiner worker join <code>
```
It checks the machine, joins, and starts `agentdiner-worker.service`, which builds the agent's image. Then put the login there
as it says: run `claude setup-token` again for this machine, with the same account. Every other CLI that `config.toml`
turns on needs its login here too: `app/agentdiner login <name>`.

**Every CLI works on every runner**, once it is logged in there. If one isn't, that runner does the tasks of the other CLIs
meanwhile, and the dashboard shows the command to run there. It uses a new login by itself, within a few minutes.
To see that each CLI really works there, [test it](add-a-cli.md#testing-a-cli).

**4. See whether it is ready:** `agentdiner runner list` on the server, `agentdiner doctor` on the worker.

| `runner list` says | What it means |
|---|---|
| `ready`, `working on a task` | It gets work at the next run, or at once when it comes online. |
| `offline` | Nothing heard for a minute. It gets no new tasks; the others go on. |
| `paused` | You paused it. |
| `updating` | It is getting the hub's version or building the image. This goes by itself. |
| `can't update: …` | It tries again every 10 minutes. The reason is in `journalctl --user -u agentdiner-worker` there. |
| `… isn't ready: …` | The machine can't run containers now. It tries again by itself. |
| `on another version` | It is too old or too new to work with this hub. It should update by itself; if not, look at the same log. |

## Working with several runners

- **Versions:** the worker always has the hub's code and image settings, also after a rollback. `agentdiner update` is only
  for the hub.
- **When it goes away during a task:** if it is back within 10 minutes, as after a short sleep, the task goes on.
  Otherwise the task goes back to `ready`, and starts from the beginning.
- **Who gets a task:** each free runner takes the next one it may do. If several are free, the one that gives a task the
  most CPUs and memory picks first, and the others wait for it, 2 minutes at most. Another order: move
  them in Settings → Runners, or set `order` under `[runners]` in `config.toml`. The one from Settings counts.
- **CPUs, memory and time per task:** under `[runners.big-pc]` in `config.toml`. Without it, `[container]` and `[limits]`
  count for every runner. Tests on the worker get the same.
- **A certain runner for a task:** choose it under New task, or later on the task's page under More. With tasks on GitHub,
  that is the label `runner:big-pc`, or `runner:local` for the server. For a whole repo: `runner = "big-pc"` or a list in
  `repos.toml`. For a kind of task: `kinds` under `[runners]` in `config.toml`. The first of these that is set counts.
- **If that runner is off,** the task waits. Its page says so and has a button **Run on any runner**. Nothing moves to
  another runner by itself.
- **To stop one for a while:** Settings → Runners → Pause. A task it is working on finishes first. You can pause the
  server too: it still syncs, merges and answers in the chat.
- **To remove one:** Settings → Runners → Remove, or `agentdiner runner remove big-pc` on the server. Then turn its service off
  there, with the command that it shows. On Linux that is `systemctl --user disable --now agentdiner-worker.service`.
- **Logs:** `journalctl --user -u agent-hub` and `-u agentdiner-lane@big-pc` on the server, and `-u agentdiner-worker` on the
  worker.
