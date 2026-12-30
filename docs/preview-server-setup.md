# Preview server setup (one time)

What this sets up: per-PR previews. The **previewer** runs as a new user, `claude-preview`,
with no GitHub credential. The runner (`claude-runner`, which holds the bot token) hands it requests through
`/srv/cq-spool/`, and reads back results. Previews listen on the server's LAN IP, ports 18100–18149, reachable
from the LAN and the VPN only.

```
claude-runner ──writes──► /srv/cq-spool/requests/  (request JSON + git bundle of the exact commit)
              ──writes──► /srv/cq-spool/code/      (previewer.py, runner.py, config, units, installer)
claude-preview ─writes──► /srv/cq-spool/results/   (status, URLs, log tail) ──► runner updates the PR comment
```

Takes about 20 minutes. Steps 1–5 run as root; step 6 runs as `claude-preview`; step 7 as `claude-runner`.
Fill in these values first:

| Placeholder | Meaning | Example |
|---|---|---|
| `SERVER_IP` | The server's LAN IPv4 address | `192.168.1.10` |
| `LAN_CIDR` | Your LAN subnet | `192.168.1.0/24` |
| `VPN_CIDR` | The subnet VPN clients get | `10.8.0.0/24` |
| `DNS_IP` | The DNS server the server uses (`resolvectl status` or `/etc/resolv.conf`), if it's on the LAN | `192.168.1.1` |
| `DEVICE_IP` | A device on your LAN that a preview may reach (optional) | `192.168.1.50` |

## 1. Packages (root)

```sh
apt install podman podman-compose python3-yaml dbus-user-session   # Debian/Ubuntu
# dnf install podman podman-compose python3-pyyaml                 # Fedora
```

`podman compose` hands off to `podman-compose`. Check with `podman compose version`. `dbus-user-session` lets the
previewer start each stack in its own systemd scope (`systemd-run --user --scope`), so the stack keeps its ports
after the previewer's own run ends.

## 2. The previewer user (root)

```sh
useradd --create-home --shell /bin/bash claude-preview
grep claude-preview /etc/subuid || usermod --add-subuids 300000-365535 --add-subgids 300000-365535 claude-preview
loginctl enable-linger claude-preview
```

Like `claude-runner`: no sudo, and no docker, wheel or other service groups. The subuid range must not overlap
`claude-runner`'s (200000–265535 in the manual).

## 3. The spool (root)

A shared group lets each side read, but not write, the other's files. The setgid bit (the `2` in `2750`) gives
new files the group, and both sides write their files with mode 640.

```sh
groupadd cq-spool
usermod -aG cq-spool claude-runner
usermod -aG cq-spool claude-preview
mkdir -p /srv/cq-spool/code /srv/cq-spool/requests /srv/cq-spool/results /srv/claude-preview
chown root:cq-spool /srv/cq-spool                        && chmod 750  /srv/cq-spool
chown claude-runner:cq-spool /srv/cq-spool/code /srv/cq-spool/requests
chown claude-preview:cq-spool /srv/cq-spool/results
chmod 2750 /srv/cq-spool/code /srv/cq-spool/requests /srv/cq-spool/results
chown claude-preview:claude-preview /srv/claude-preview  && chmod 700  /srv/claude-preview
# group membership applies to new sessions: restart both users' service managers
systemctl restart "user@$(id -u claude-runner)" "user@$(id -u claude-preview)"
```

Restarting `claude-runner`'s manager stops a run in progress (that issue goes `blocked` and you relabel it).
Do it when nothing is running: `sudo -u claude-runner podman ps` is empty.

## 4. Inbound: the preview ports (root)

18100–18149 are previews, 18000–18049 the edge copies. Each preview publishes on the server's LAN
address only. With no inbound firewall on the server, there is nothing to do here. With one (ufw, nftables),
allow 18000–18199/tcp from your LAN and VPN ranges, e.g. `ufw allow from LAN_CIDR to SERVER_IP port 18000:18199 proto tcp`.

## 5. Outbound: keep previews off the LAN (root)

A preview runs code from a PR. It may reach the internet (images and packages), but not other machines or
services on your LAN, except the ones listed here. Rootless podman's outbound traffic leaves through processes
owned by `claude-preview`, so a rule on that user's uid covers every preview container and every build.

**This doesn't affect anything else on the server.** The table only matches packets sent by `claude-preview`, only
on the way out, and its default is accept. It is a separate table: loading it adds rules and removes none (yours,
Docker's or podman's). `nft delete table inet cq_preview` takes it away at once. No other firewall is needed.

`/etc/nftables.d/cq-preview.nft`, with **every** placeholder replaced (nft refuses to load a file with an unknown
word in it):

```nft
table inet cq_preview {
  chain output {
    type filter hook output priority 0; policy accept;
    meta skuid "claude-preview" ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 } ct state new jump lan
    meta skuid "claude-preview" ip6 daddr { fc00::/7, fe80::/10 } ct state new drop
  }
  chain lan {
    ip daddr SERVER_IP tcp dport 18000-18199 accept   # the previewer's own health checks
    ip daddr DNS_IP udp dport 53 accept               # delete if DNS isn't on the LAN
    ip daddr DNS_IP tcp dport 53 accept
    ip daddr DEVICE_IP tcp dport { 80 } accept   # optional: the one LAN device previews may reach
    # ip daddr FEED_IP tcp dport FEED_PORT accept    # any other LAN service a live preview uses
    limit rate 10/minute log prefix "cq-preview drop: " level info   # what was blocked: journalctl -k -g cq-preview
    counter drop
  }
}
```

**Try it by hand first.** Load it once, then use your real services the way you normally do:

```sh
nft -f /etc/nftables.d/cq-preview.nft && nft list table inet cq_preview
# anything wrong: nft delete table inet cq_preview
```

**Check it against a control.** A failed connection only proves the block if the same target answers without it.
Use something on the LAN that serves HTTP, such as the router's admin page:

```sh
curl -sS -m 3 -o /dev/null -w '%{http_code}\n' http://ROUTER_IP/                     # from your account: a status code
sudo -u claude-preview curl -sS -m 3 -o /dev/null -w '%{http_code}\n' http://ROUTER_IP/ ; echo "exit $?"
                                         # want exit 28 (timeout). exit 7 (refused) or a status code: not blocked
sudo -u claude-preview curl -sS -m 5 -o /dev/null -w '%{http_code}\n' https://pypi.org/simple/   # want 200
nft list chain inet cq_preview lan       # the drop counter went up
```

**Then load it at boot**, with its own unit. Don't enable `nftables.service` for this: on Debian and Ubuntu,
`/etc/nftables.conf` starts with `flush ruleset`, which wipes rules other software (Docker, libvirt) adds.

```sh
tee /etc/systemd/system/cq-preview-firewall.service >/dev/null <<'UNIT'
[Unit]
Description=Keep claude-preview (PR previews) off the LAN
After=network-pre.target
Before=user@.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/nftables.d/cq-preview.nft
ExecStop=/usr/sbin/nft delete table inet cq_preview

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload && systemctl enable cq-preview-firewall
```

After the next reboot, `systemctl status cq-preview-firewall` shows "active (exited)"; run the router check again.

Also check that preview containers can't reach services bound to the server's own loopback, after step 8. Pick a
port the server listens on (`ss -ltnp`, e.g. SSH on 22), then as `claude-preview`:
`podman run --rm docker.io/library/alpine nc -zv -w 3 host.containers.internal 22` should fail, while
`nc -zv -w 3 127.0.0.1 22` from your own shell succeeds. If the container gets through, tell Claude which podman
version you run.

## 6. Install the previewer (as claude-preview)

The runner copies the previewer, its units and this installer into `/srv/cq-spool/code/` on every run (every 15
minutes), once that folder exists, even while previews are still off. Check that they've arrived:

```sh
ls -l /srv/cq-spool/code        # previewer.py, runner.py, cq-gate.py, previewer.json, install-previewer.sh, claude-preview.*
```

Then:

```sh
sudo machinectl shell claude-preview@
id                                # must list cq-spool; if not, redo the restart at the end of step 3
bash /srv/cq-spool/code/install-previewer.sh
```

It checks podman, `podman compose`, PyYAML and git, installs `claude-preview.{service,path,timer}` as user units,
and enables the path unit (runs the moment a request lands) and the 10-minute timer (expiry, retries). While
previews are off, each run just logs "previews are off" and exits.

Unit changes later: the runner keeps `/srv/cq-spool/code/` current, but systemd reads its own copies. After a
merge that changes `runner/systemd/claude-preview.*`, run the installer again.

## 7. Tell the runner the server's address (as claude-runner)

Previews are turned on in `config.toml` (`[preview] enabled = true`), but the server's address isn't kept in
git. It goes in a server-only file that only `claude-runner` can read:

```sh
sudo machinectl shell claude-runner@
cat > /srv/claude-runner/local.toml <<'EOF2'
[preview]
host = "SERVER_IP"                  # ports are published on this address only; health checks use it
# link_host = "previews.home.arpa"  # optional: a DNS name for SERVER_IP, used in PR links and the apps' URLs
EOF2
chmod 600 /srv/claude-runner/local.toml
```

Only `[preview] host` and `link_host` may be set there; anything else is ignored and logged, so the file can't
loosen a guardrail. `validate.py` refuses an address in `config.toml`.

**Where the address shows up.** PR comments in **private** repos link to `http://SERVER_IP:<port>/`. Comments in
**public** repos never show `host`: it's replaced with `preview-server`, including in build
logs. That keeps the IP private, but the link isn't clickable. To get clickable links everywhere without
publishing the IP, give the server a name and set `link_host`:

- Add a DNS record on your router (or DNS server) such as `previews.home.arpa → SERVER_IP`. `home.arpa` is
  the name reserved for home networks. VPN clients must use that DNS server too; most router VPNs do.
- Check from the phone, on the LAN and on the VPN: `http://previews.home.arpa:18100/` once a preview is up.

The name is published in links on public repos. A name on `home.arpa` resolves only inside your network.

The next runner fire writes the address into the previewer's config:
`grep -E 'enabled|host' /srv/cq-spool/code/previewer.json` shows `"enabled": true` and the address.

## 8. First preview

As `claude-runner`:

```sh
/srv/claude-runner/queue/runner/bin/run-queue.sh --preview octo-owner/media-app#140
```

That requests a preview of the PR that added media-app's contract, and posts a "Preview: queued" comment on it.
Then watch it (the first build takes several minutes on a small server):

```sh
sudo machinectl shell claude-preview@
journalctl --user -u claude-preview -f
cat /srv/cq-spool/results/pv-octo-owner-media-app-140.json
```

The PR comment changes to ✅ with the link at the next runner fire. From the phone (LAN or VPN), open
`http://SERVER_IP:18100/`.

## 9. Keys for the live profile (as claude-preview)

Only for repos with `preview_profile = "live"` (or a PR labelled `preview:live`). Use keys made for previews
only: a separate account or key with a spending cap, which you can revoke in a minute. Assume a PR's code can
read them.

```sh
sudo machinectl shell claude-preview@
umask 077
f=/srv/claude-preview/secrets/octo-owner__media-app.env      # <owner>__<name>.env
read -rsp 'TMDB key: ' v && echo && printf 'TMDB_API_KEY=%s\n' "$v" >> "$f"; unset v
chmod 600 "$f"; cut -d= -f1 "$f"                           # names only
```

Addresses on your LAN (a device, a feed) go in the same file, so they stay out of the public repo, e.g.
`printf 'FEED_URL=%s\n' 'http://FEED_IP:FEED_PORT/...' >> "$f"`. Each LAN service a preview uses also needs its own
`accept` line in step 5's `lan` chain; everything else on the LAN stays blocked.

`read -s` keeps the value out of your shell history and off the screen. The repo's `preview.toml` says which
names each service gets (`[secrets]`). Names it asks for that aren't in the file are listed in the PR comment.
A change takes effect on the PR's next preview build (`run-queue.sh --preview` to rebuild now): the previewer
notices the keys changed and runs the repo's seed again, which puts them into the app.

### Generated secrets and the egress gate

Nothing to set up. Generated secrets (`[generated]` in a repo's `preview.toml`) are made by the previewer per
preview, in `~/work/<id>/generated/`, and deleted with the preview's data. For a repo with `preview_egress` in
`repos.toml`, the previewer pulls `gate_image` from `config.toml` on first use. A blocked call shows in the
preview log as `cq-gate: BLOCKED GET host:port`. If an app needs a host, add it to `preview_egress`; the next
build uses it.

## 10. Edge copies (as claude-preview)

Nothing to install: the previewer already runs every 10 minutes, and that is when it looks for new `:edge` images.
A repo gets an edge copy once its `.preview/preview.toml` has an `[edge]` table and `repos.toml` gives it
`edge_ports`. Then:
- **Private images.** Packages pushed by a public repo's workflow may still be private. If the edge result says the
  pull failed, give `claude-preview` read access with a classic token that has only `read:packages`:
  ```sh
  sudo machinectl shell claude-preview@
  podman login ghcr.io --username octo-owner --authfile /srv/claude-preview/registry-auth.json   # paste the token
  chmod 600 /srv/claude-preview/registry-auth.json
  ```
  The previewer uses that file for every pull when it exists. Or make the packages public on GitHub (the package's
  settings, "Change visibility").
- **Keys.** With `edge_profile = "live"` (the default), the edge copy reads
  `/srv/claude-preview/secrets/<owner>__<name>.edge.env`, made like step 9's file. Keep it to sandbox-tier keys:
  the edge copy runs whatever was merged last.
- **LAN services** (a device, a feed) need the same `accept` lines in step 5 as previews, since it runs as the same user.
- **Data** lives in named volumes `edge-<owner>-<name>_<volume>`. Updates, rollbacks and turning it off keep them;
  `podman volume ls` lists them, and `podman volume rm` deletes them for good.

## Day to day

| Want to | Do |
|---|---|
| See what's running | `sudo machinectl shell claude-preview@`, then `podman ps --filter label=cq.preview` |
| Stop one now | As `claude-preview`: `podman compose -p <id> down -v` (ids are `pv-<owner>-<repo>-<pr>`) |
| Stop all previews | As `claude-preview`: `systemctl --user stop claude-preview.path claude-preview.timer`, then `podman ps -q --filter label=cq.preview \| xargs -r podman rm -f` |
| Switch one PR between fake and real | Label it `preview:demo` or `preview:live`; the next runner run rebuilds it, with fresh data |
| Turn previews off | `enabled = false` in `config.toml`; running ones stay until they expire or you stop them |
| Free disk | Unused images are pruned weekly; `podman system df` shows usage |
| See an edge copy | `podman ps --filter label=cq.preview=edge-<owner>-<name>`; its log is `~/work/edge-<owner>-<name>/log.txt` |
| Force an edge update check | `systemctl --user start claude-preview.service` (it pulls `:edge` when 10 minutes have passed since the last check) |
| Go back by hand | `podman tag localhost/cq-edge/<id>-<svc>:previous localhost/cq-edge/<id>-<svc>:current`, then `podman compose -p <id> -f ~/work/<id>/edge-compose.json -f ~/work/<id>/override.json up -d` |

If a preview says ✅ but the port refuses connections: as `claude-preview`, `podman ps --filter label=cq.preview`
shows whether the containers run, and `ss -ltnp | grep 181` whether anything listens. Containers running with
nothing listening means the port forwarder died; request the preview again (`run-queue.sh --preview`).

If a live preview half-works (a list loads but playback or a page doesn't), it is usually a LAN port the firewall
blocks. Reproduce it, then `journalctl -k -g cq-preview --since -5min` shows each blocked `DST=` address and `DPT=`
port. Add the ones you expect (some devices serve their list on one port and the content on another) to the
`lan` chain and load the file again with `nft -f`. The template's log line came later; if your file lacks it, add it
just above `counter drop`.

A live preview that is slow: playback transcodes video in software, since previews get no GPU. `service_cpus` and
`service_memory` in `config.toml` are per-service ceilings; `top` as `claude-preview` shows whether ffmpeg sits at
the cap.

What the previewer refuses, and why, is in `lint_preview()` in `runner/bin/runner.py`.
