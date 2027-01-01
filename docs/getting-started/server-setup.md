# Server setup

`agentdiner setup` does most of this. You need root once, for the user.

**1. Server user** (as root). Install git, the GitHub CLI and Podman first.
```
sudo useradd --create-home --shell /bin/bash agent-runner
sudo loginctl enable-linger agent-runner
sudo install -d -o agent-runner -g agent-runner /srv/agent-runner
sudo machinectl shell agent-runner@
```
Don't add the user to `sudo`, `docker`, `wheel` or any other service group. Do everything after this as that user, and
never use sudo for its files. Any name and folder work; this manual writes `claude-runner` and `/srv/claude-runner`. If
setup says that the user has no range in `/etc/subuid`, it shows the command for that.

**2. Setup** (as that user):
```
cd /srv/agent-runner
git clone --branch stable https://github.com/AndyG-0/agentdiner.git app
app/agentdiner setup
```
It goes through these steps, and you can stop and run it again at any time:

| Step | What you do |
|---|---|
| The server | Fix each line with `FAIL`. |
| The bot | Create a free GitHub account with 2FA for it. Paste a **classic PAT with the `repo` scope only**: fine-grained tokens can't reach repos where the bot is only a collaborator. Don't grant `workflow`, `delete_repo` or `admin:*`. |
| Your queue repo | Create an empty **private** repo and invite the bot with **Write** access. Setup accepts the invitation and fills the repo from [`examples/instance/`](https://github.com/AndyG-0/agentdiner/tree/main/examples/instance). If the repo has a `config.toml` already, that one is used. |
| Your repos | Name them and invite the bot to each. Setup accepts the invitations. |
| The agent's login | Run `claude setup-token` on your own computer and put the token on the server with the command that setup shows. Setup never asks for it. |
| The rest | Setup builds the image, installs the units, shows a dry run, and turns on the timer with the queue paused (`<home>/PAUSE`). |

Then work through [Testing](first-run.md), and press **Resume** in the dashboard last. Setup also links the
command to `~/.local/bin/agentdiner`.

**3. More secrets** (optional, in `<home>/secrets/`, dir mode 700, files mode 600). Setup writes `gh-bot.env`
(`GH_TOKEN=<bot PAT>`), and you write `claude.env` (`CLAUDE_CODE_OAUTH_TOKEN=<token>`, never with an `ANTHROPIC_API_KEY`).

- `claude-api.env`: to pay by API key instead, see [Several agent CLIs](../reference/agent-clis.md).
- `codex/`, `opencode/`, `agy/`: written by `agentdiner login <name>`, see
  [Codex, OpenCode and agy](../reference/agent-clis.md#codex-opencode-and-agy).
- `ntfy.env`: see [Notifications](../guides/dashboard.md#notifications).
- `mcp.cred` and `mcp-oauth.cred`: written by the dashboard and the runner, encrypted, with the keys and logins of the
  [MCP servers](../guides/mcp-servers.md).
- `gh-bot-workflow.env`: `GH_TOKEN=<second bot PAT>`, a classic PAT with `repo` and `workflow` scopes.
  The runner reads it only to push a workflow commit you approved. Without it, approved pushes fail and the issue
  goes `blocked`. A classic scope covers every repo the bot can reach, so your approval of each commit is what limits it.
  Also, on each repo whose workflows the bot may change: Settings → Actions → General → Workflow permissions
  → **Read repository contents**, and keep deploy secrets in environments restricted to `main`.

**4. Labels**, only if your tasks are [GitHub issues](../reference/task-storage.md): `scripts/create-labels.sh octo-owner/my-queue`
(from anywhere `gh` is logged in as you). It is safe to re-run.

**5. Keep the runner off your network** (optional, as root). An agent, and the `setup_cmd` of the clean test re-run, can
reach the internet and every device on your network. These firewall rules leave the internet open and block the private
addresses. They cover everything that the runner's user starts, containers included, because rootless Podman's traffic leaves through
processes of that user. Other users aren't affected: the rules are in a table of their own, which only looks at new
connections made by this user, so the dashboard still answers on your network.

Install `nftables` first. If your user isn't `agent-runner`, change the name in the two `skuid` lines. Save this as
`/etc/nftables.d/agent-runner.nft` (`sudo mkdir -p /etc/nftables.d` makes the folder):

```nft
table inet agent_runner
delete table inet agent_runner
table inet agent_runner {
  chain output {
    type filter hook output priority 0; policy accept;
    meta skuid "agent-runner" ip daddr { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 } ct state new jump lan
    meta skuid "agent-runner" ip6 daddr { fc00::/7, fe80::/10 } ct state new jump lan
  }
  chain lan {
    udp dport 53 accept
    tcp dport 53 accept
    # ip daddr DEVICE_IP tcp dport PORT accept   # something on your network that the runner needs
    limit rate 10/minute log prefix "agent-runner drop: " level info
    counter drop
  }
}
```

The first two lines remove an older copy of the table, so the file can be loaded again after a change. The runner needs an
`accept` line for each [MCP server](../guides/mcp-servers.md) on your network, for your own [ntfy](../guides/dashboard.md#notifications) server there, and for
[your own model server](../guides/model-server.md).

Check the file, then load it. Paste one command at a time:

```sh
sudo nft -c -f /etc/nftables.d/agent-runner.nft
sudo nft -f /etc/nftables.d/agent-runner.nft
```

If something stops working, `sudo nft delete table inet agent_runner` takes the rules away at once.

Now check that they work. Use something on your network that serves a web page, such as the router. From your own account
it must answer, or the next check proves nothing:

```sh
curl -sS -m 3 -o /dev/null http://ROUTER_IP/
echo $?
```

That prints 0. Then log in as the runner's user (`sudo machinectl shell agent-runner@`) and run:

```sh
curl -sS -m 3 -o /dev/null http://ROUTER_IP/
echo $?
curl -sS -m 5 -o /dev/null https://api.github.com
echo $?
podman run --rm docker.io/library/alpine nc -zv -w 3 host.containers.internal 22
echo $?
```

| Check | Must print |
|---|---|
| The router | 28 (timeout). 0 or 7 (refused): not blocked. |
| GitHub | 0 |
| A port of the server itself, from a container | Anything but 0. Use a port the server listens on (`ss -ltn`); 22 is SSH. |

`sudo nft list chain inet agent_runner lan` shows how much was dropped, and `sudo journalctl -k -g "agent-runner drop"`
the addresses.

To load the rules at every boot, save this as `/etc/systemd/system/agent-runner-firewall.service`. Don't enable
`nftables.service` for it: on Debian and Ubuntu its default file first deletes the rules of all other software.

```ini
[Unit]
Description=Keep the agent runner off the local network
After=network-pre.target
Before=systemd-user-sessions.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/nftables.d/agent-runner.nft
ExecStop=/usr/sbin/nft delete table inet agent_runner

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now agent-runner-firewall
```

After the next reboot, `systemctl status agent-runner-firewall` says "active (exited)". Check the router once more.

**What the rules don't cover:** devices on your network that have a public IPv6 address, and the internet. Code that an
agent runs can still send what it can read to any public address.
