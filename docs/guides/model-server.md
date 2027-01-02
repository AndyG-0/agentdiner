# Use your own model server

OpenCode can work with a model server in your own network, such as Ollama, or any other with an OpenAI-compatible API. Then
there is no login and no plan, and your code stays at home.

```toml
[cli.opencode]
enabled = false
auth = "none"
version = "1.19.6"
model = "ollama/some-model:latest"   # "ollama" is only a name; the rest is the model as the server calls it
server = { url = "http://192.0.2.10:11434/v1", context = 65536, output = 8192 }
task_timeout_min = 360
```

1. **On the model server:** it has to listen on the network (Ollama: `OLLAMA_HOST=0.0.0.0`) and to have the model. Choose one
   that can call tools. **Set the model's context there as well**, for Ollama with `num_ctx` in a Modelfile or
   `OLLAMA_CONTEXT_LENGTH`. `context` only tells OpenCode how much there is: with a smaller one on the server, the start of
   the prompt can get lost without an error, and the model seems confused.
2. **In the network:** every runner has to reach it, and there is nothing else to set up on them. If you use the
   [firewall rules](../getting-started/server-setup.md), add an `accept` line for it on each. With `[egress] mode = "block"` no entry is
   needed: a run may reach this one address and port.
3. [Test it](add-a-cli.md#testing-a-cli) on every runner. The first answer can take minutes, as the model has to load.
4. [Say which repos may use it, and turn it on](add-a-cli.md#4-say-which-repos-may-use-it). A private repo has to name it here
   too.

## It works whenever it can

A model of your own costs only electricity, so it doesn't wait for anything that is there to save a plan:

- **A [`PAUSE` file without `mode: stop`](pausing.md#what-a-pause-still-does) doesn't hold it.** It goes on with maintenance that is due and with issues that it is the first choice for. What
  it opens then is reviewed by the other CLIs as usual, as open PRs are still finished then.
- The burn window, limits and reserve of other CLIs don't hold it, nor does a burn of their sessions.
- With [more than one runner](more-runners.md), its work goes before the queue, as another runner can go on with that.
- It has nothing to do when no maintenance is due and no issue is for it. To keep it busier, give it more
  [`work`](../reference/agent-clis.md#which-work-a-cli-gets).

To stop it: **Pause** on the dashboard, which holds everything, or **Pause** next to this CLI. To have it work on while
everything else is paused, press [**Resume** next to it](pausing.md#resume-one-cli-while-everything-is-paused). To turn it
off: **Settings → Agent CLIs**. While it works on a repo, other runners take no task of that repo.

## What is different from a CLI with a plan

- **It gets only routine maintenance**, as a model at home is usually much smaller than the one of a plan. To have it do that
  work before the others, put it first in `[cli] order` or in the repo's `cli`. For more, or other work, set
  [`work`](../reference/agent-clis.md#which-work-a-cli-gets), for example `work = ["maintenance", "research"]` or `work = "all"`.
- All runners together do one task at a time with it. Two would only slow each other down.
- OpenCode waits for an answer as long as the task may take. `task_timeout_min` is that time, at most 600 minutes. Every
  CLI can have it; it goes before the one in `[limits]` and a runner's own.
- When the server doesn't answer, the dashboard says so for each runner, with what to check. The task goes back to the queue
  and isn't counted as failed. Work goes on once the server answers again, or with the next CLI.
- **The server has no login, so an agent can do there whatever anybody in your network can**, such as deleting a model.
