# Fix a runner

Every runner checks itself: a worker when it starts, every 5 minutes while it has nothing to do, and after a job that failed
because of the machine. What it finds is in the dashboard under **Settings → Runners**, each problem with its fix and, where
there is one, a command to copy. Run that on the machine it is about. The home page says "Runner big-pc needs you", you get
one [notification](dashboard.md#notifications) for each new problem, and `agentdiner runner list` shows the same. It goes away by itself
once it is fixed. The checks are those of `agentdiner doctor`, which you can run there for the full list. The server checks
itself too.

A machine that is off can't say why. For that one you see when it was last heard of, and the commands that restart the worker
and show its log.

Most problems come with their fix. Here is a little more about each.

| What you see | Look at |
|---|---|
| A CLI isn't ready, or needs a new login | [Login](#login) |
| The model server doesn't answer | [Server](#server) |
| "It doesn't answer", offline | [Offline](#offline) |
| The last job failed on this machine | [Job](#job) |
| It can't get the hub's version | [Update](#update) |
| This Mac isn't ready | [Not ready](#not-ready) |
| The Podman machine | [Podman machine](#podman-machine) |
| podman doesn't work, is too old or isn't rootless | [Podman](#podman) |
| systemd, D-Bus, services that stop at logout | [Systemd](#systemd) |
| Too little space | [Disk](#disk) |
| git is not installed | [Git](#git) |
| Others can read a secret | [Secrets](#secrets) |
| `config.toml` can't be read | [Settings](#settings) |
| Root, a powerful group, no range of user ids | [Machine](#machine) |

## Login

A CLI has no login on this machine, or the one it had has ended. Only this CLI stops, and only here: the runner goes on with
the others, and other runners go on with this one.

- **Codex, OpenCode, agy:** `app/agentdiner login <name>` on that machine, in agentdiner's folder.
- **Claude Code:** `claude setup-token` on a computer with a browser, then the command from the dashboard, which asks for the
  token.

The runner sees the new login by itself. Then press **Test** under Settings → Agent CLIs. If a login keeps ending, see whether the
same file is in use on two machines: each needs [a login of its own](add-a-cli.md#2-log-in-on-each-runner).

## Server

This machine can't reach [your own model server](model-server.md). Look at these, in this order:

1. Is that computer on, and the model server running?
2. Does it listen on the network, and not only for itself? For Ollama, set `OLLAMA_HOST=0.0.0.0`.
3. Is the address in `config.toml` right? From the runner, `curl http://192.0.2.10:11434/v1/models` has to answer, with your
   address.
4. Does a firewall block it, on that computer or on the runner? The [rules for the
   server](../getting-started/server-setup.md) need an `accept` line for it.
5. On a Mac: System Settings → Privacy & Security → Local Network has to allow `python3`.

If only some runners have this problem, it is in the last three. The tasks go back to the queue and don't count as failed.

## Offline

The hub heard nothing for a minute. The machine may be off, asleep or away from your network, and then this is fine: its
tasks wait or go to other runners. Otherwise start the worker again there:

```sh
systemctl --user restart agentdiner-worker                  # Linux, WSL
launchctl kickstart -k gui/$(id -u)/agentdiner-worker       # Mac
```

If it stays offline, look at its log: `journalctl --user -u agentdiner-worker -n 50`, or on a Mac
`tail -n 50 ~/agentdiner/state/worker.log`. If the log says that the hub doesn't answer, run `app/agentdiner doctor` there. Often
the cause is a firewall on the server (TCP port 18090), or a server address that changed: then remove the runner, add it again
and join with the new code. A Mac's worker runs only while its user is signed in, and WSL only after you signed in to Windows.

**On a Mac, the log says `No route to host`,** but the hub opens in a browser there: macOS keeps the worker off your local
network. Allow Python under System Settings → Privacy & Security → Local Network. If it is allowed already, turn it off and on
again and restart the Mac. Starting only the worker again may not be enough.

## Job

The last task didn't fail because of its tests or the model, but because this machine couldn't run it. The problem has the
error in it. Run `app/agentdiner doctor` there and fix what it names.
If the task is marked `blocked`, queue it again after that with the label `ready`, or on its page in the dashboard.

If doctor finds nothing, look at the worker's log (see [Offline](#offline)). The problem goes away with the next job that
works, such as a **Test** under Settings → Agent CLIs.

## Update

A worker always runs the hub's version, and it can't get that now. It tries again every 10 minutes. The reason is in its log
(see [Offline](#offline)). Until then it gets no tasks.

- **The image can't be built:** mostly the network, or [too little space](#disk).
- **The hub doesn't answer:** the same causes as for [Offline](#offline).

## Not ready

Only on a Mac: the worker runs, but its Podman machine doesn't start. It tries again by itself. See
[Podman machine](#podman-machine).

## Podman machine

On a Mac, the containers run in the Podman machine `agentdiner`.

- **There is none with that name:** make it, with the command from the dashboard or from [Add a Mac
  runner](mac-runner.md).
- **It doesn't work:** `podman machine start agentdiner` shows the error. If it says that it runs already, stop it first with
  `podman machine stop agentdiner`.
- **It sees other folders:** it may see only agentdiner's folder, because that is what keeps an agent away from your files.
  This can't be changed later, so remove it and make it anew. Only images are lost, and the worker builds them again. Your
  other Podman machines stay as they are.

## Podman

Podman 4.3 or newer has to work without root for the user that runs agentdiner. `podman info` as that user shows what is wrong
(on a Mac: `podman --connection agentdiner info`).

- **Not installed:** your distribution's package, or `brew install podman` on a Mac.
- **Too old:** it needs a newer version of the distribution, or its backports.
- **Not rootless:** agentdiner runs as root, or uses a remote Podman. Use an ordinary user for it.

## Systemd

The containers and the worker are services of agentdiner's user.

- **It doesn't answer for this user:** you changed to the user with `su` or `sudo -u`. Use
  `sudo machinectl shell <user>@` instead.
- **The services stop when it logs out:** as root, `loginctl enable-linger <user>`.
- **No D-Bus session:** as root, install `dbus-user-session` (Debian, Ubuntu), run `systemctl restart user@<uid>`, and log in
  again. `id -u` shows the uid. This also stops what that user runs now.

## Disk

The image and the tasks need space. The problem says how much, and in which folder. `podman image prune` removes old images that
have no name. On a Mac, the space is that of the Podman machine: `podman --connection agentdiner image prune` frees some, and
`podman machine set --disk-size 200 agentdiner` makes it larger while it is stopped.

## Git

Install your distribution's package. On a Mac: `xcode-select --install`.

## Secrets

Other users of this machine can read the folder `secrets` or a file in it, or the folder is missing. The problem has the
`chmod` command. If others do use this machine, renew what was in that file too.

## Settings

`config.toml` can't be read, mostly because of a typing error. The message names the line. Correct it in your private repo
and push. `python3 scripts/validate.py --instance <your private repo>` checks it beforehand. A worker gets its settings from the hub, so
there is nothing to change on the worker.

## Machine

Something about the machine or its user doesn't fit:

- **This is root:** agentdiner needs an ordinary user.
- **The user is in the group `docker`, `sudo` or the like:** whoever is in it can become root. As root:
  `gpasswd --delete <user> <group>`. Better give agentdiner a user of its own.
- **No range in `/etc/subuid` and `/etc/subgid`:** rootless containers need one. As root:
  `usermod --add-subuids 200000-265535 --add-subgids 200000-265535 <user>`. If another user has that range already, take another.
- **A check broke, or a CLI isn't supported:** the text says which. For a name that isn't supported, look for a typing error in
  the `[cli.<name>]` sections of `config.toml`.
