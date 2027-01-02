# Write a CLI adapter

For contributors: how to teach agentdiner another agent CLI. To use one that it knows, see [Add a CLI](add-a-cli.md).

**The rule: a CLI that is configured works on every runner.** That means the server and each worker, on x86 and ARM, with the same
settings and nothing to set up by hand but its login. Where it can't work, the dashboard says on which runner, why, and how to
fix it. `runner/tests/test_cli_contract.py` goes over all adapters, so one that leaves something out fails there.

## What the CLI must be able to do

- Run in a container without a terminal: take a prompt on stdin or from a file, work, and end by itself.
- Print what it does as it goes, best as one JSON object on each line.
- Use its tools without asking. The container is the boundary, not the CLI's questions.
- Log in from a terminal without a browser, or work with a token or key.
- Be there for Linux on x64 and arm64, in a fixed version.

Read its provider's terms about unattended use first, and add them to the
[table](../reference/agent-clis.md#codex-opencode-and-agy).

## The adapter

An adapter is a class in `runner/bin/clis/`, added to `CLIS` in `clis/__init__.py`. It uses the standard library only. `base.py`
describes each method and the form of the messages.

If the CLI keeps its login in a file that it renews itself, start from `HomeCli` in `home.py`. That takes care of the copy for
each run, of taking the renewed login back, and of `agentdiner login <name>`. `agy.py` is the shortest example. Otherwise start
from `Cli`, as `claude.py` does.

| Question | Where |
|---|---|
| What is it called, and what can it do? | `name`, `label`, `tested` (leave it `False`), `can` |
| Which hosts does it need? | `hosts`, or `reaches()` if that depends on the settings |
| Which hosts does it ask for, but works without? | `unneeded`: they stay refused, and the owner isn't asked about them |
| What is missing on this machine, and how is it fixed? | `problem()`. `HomeCli` answers it from `wrong()` and `login_help()` |
| Where is its login, and how is one made? | `at`, `login_at`, `login_command`, `wrong()`, `account()` |
| Which environment variables hold a login? | `secret_env`: they are never passed on |
| How is it started? | `command()` for a task, `ask_command()` for a question without tools, `stdin()`, `env_args()` |
| How does it get the owner's rules and MCP servers? | `home_files()` turns what is in `/cfg` into its own settings |
| What did it print? | `messages()` turns each line into the common form |
| Did it reach a limit, or has the login ended? | `usage_limit()`, `login_over`; `stuck()` with `watched` if it waits for the limit to end |
| Can it say how much of the plan is used? | `usage_command()`, which mustn't ask a model, and `usage()` for what that prints |
| Can it use the owner's own model server? | `"server"` in `can`, settings from `server.read()`, and `no_server()` |

Some rules for it:

- **Don't look for a login anywhere else in the code.** What the server has says nothing about another runner. The rest of agentdiner
  asks `problem()` and `reaches()`.
- **Write fixes for any machine.** The text appears in the dashboard for whichever runner has the problem, so it can't say
  "this server".
- **Never make up what the CLI doesn't report**, such as a cost or a turn count. Leave it out.
- **Turn off what a repo could bring along:** its own MCP servers, plugins or hooks for the CLI, and also updates during a run.

## The image

In `runner/container/Containerfile`, add `ARG <NAME>_VERSION=""` and install the CLI only if that is set. npm finds the right
package for the CPU by itself; a download has to choose between `x64` and `arm64`. `build-image.sh` passes the version from
`config.toml`, and runs `<name> --version` after the build.

## Tests

- `test_cli_contract.py` runs for it without a change, unless its hosts depend on the model: then add one to `MODELS` there.
- `test_clis.py` and `test_other_clis.py`: record what the real program prints for a run that worked, a refused command, an ended
  login and a usage limit. Put that in `runner/tests/transcripts/`, without account names, tokens or paths of yours.

```sh
python3 -m unittest discover -s runner/tests -p 'test_*cli*.py'
```

CI doesn't build the image or log in anywhere. So try it for real as well: build the image, log in, and press
[Test](add-a-cli.md#testing-a-cli) on a Linux runner and on a Mac. Say in the PR what you tried and what you didn't.

## Where else it is named

- The tables in [Several agent CLIs](../reference/agent-clis.md), [Add a CLI](add-a-cli.md) and the README.
- The sections in `examples/instance/config.toml`, and `THIRD_PARTY.md`.
