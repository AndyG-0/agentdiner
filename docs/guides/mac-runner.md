# Add a Mac runner

Only a worker can run on a Mac, not the server. It was tried on macOS 27 with Apple silicon and Podman 6.2. It needs
[Homebrew](https://brew.sh) and a user that is signed in on the Mac's screen: the worker starts when that user signs in, and
stops when they sign out.

The containers run in a small Linux VM of their own, the Podman machine `agentdiner`. It sees only agentdiner's folder, so
the worker can run as your own user: an agent never sees your files. It also can't reach what runs on the Mac itself.

**1. Install the tools and get agentdiner:**
```sh
brew install podman python git
mkdir ~/agentdiner
git clone https://github.com/AndyG-0/agentdiner ~/agentdiner/app
```
Don't use a folder in Documents, Desktop or iCloud Drive: macOS keeps services out of those.

**2. Make the Podman machine.** Give it more memory than one task gets, and leave enough for the Mac:
```sh
podman machine init --cpus 6 --memory 12288 --disk-size 100 --volume "$HOME/agentdiner:$HOME/agentdiner" agentdiner
```
It doesn't change which machine your own `podman` commands use. To change its size later: `podman machine stop agentdiner`,
then `podman machine set --memory 16384 agentdiner`. The worker starts it again.

**3. Get a join code.** In the dashboard, Settings → Runners → Add a runner. Or on the server, as the runner's user:
```sh
agentdiner runner add mac
```
The code works once, for 15 minutes. If the server has a firewall for incoming connections, it must let the Mac in on TCP port
18090.

**4. Join,** on the Mac:
```sh
~/agentdiner/app/agentdiner worker join <code>
```
It checks the Mac first. If something is missing, it says what; fix that and run it again with the same code. If macOS asks
whether `python3` may find devices on your local network, allow it: that is how it reaches the hub. You find it later under
System Settings → Privacy & Security → Local Network. If the worker's log says `No route to host` although Python is allowed
there, see [Offline](fix-a-runner.md#offline).

The worker then gets the hub's version and builds the agent's image, which takes a while the first time. To watch it:
`tail -f ~/agentdiner/state/worker.log`.

**5. Log in.** The Mac needs its own login for each CLI, with the same accounts. Joining printed what is missing. For Claude Code,
run `claude setup-token` on a computer with a browser, which can be this Mac. Then run this and paste the token:
```sh
(umask 077; printf 'Paste it: '; read -rs t; echo "CLAUDE_CODE_OAUTH_TOKEN=$t" > ~/agentdiner/secrets/claude.env)
```
For every other CLI that you use:
```sh
~/agentdiner/app/agentdiner login <name>
```
The worker sees a new login by itself. A CLI without one only holds back its own tasks on this Mac.

**6. See that it works.** `~/agentdiner/app/agentdiner doctor` checks the Mac. Then press **Test** for each CLI under Settings →
Agent CLIs in the dashboard: each runner answers one short prompt, in the same kind of container as a task. For a first real
task, choose the Mac under New task, or give an issue the label `runner:mac`.

If something is wrong later, the dashboard says what, with the command to run here. See [Fix a runner](fix-a-runner.md).
[Working with several runners](more-runners.md#working-with-several-runners) says who gets which task.

## What is different from Linux

- **Network:** the worker blocks the Mac itself, but not the rest of your home network. With `mode = "block"` under `[egress]`
  the proxy refuses private addresses. Without that, agents and tests can reach the devices in your network.
- **Tests run on ARM** on a Mac with Apple silicon. A test that needs x86 programs can fail there and pass on the server. Keep
  such a repo on the server with `runner = "local"` in `repos.toml`. Blender isn't in the ARM image.
- **Files:** the Mac's disk usually treats `File` and `file` as the same name. Keep a repo that has both away from it too.
- **Sleep:** during a task the Mac doesn't go to sleep by itself, unless it is on battery. With the lid closed it does.
- **Logs:** `~/agentdiner/state/worker.log`. To restart the worker: `launchctl kickstart -k gui/$(id -u)/agentdiner-worker`.
- **Registries:** it downloads images without your own logins for them.
- **To remove it:** remove the runner on the server, then run this on the Mac:
    ```sh
    launchctl bootout gui/$(id -u)/agentdiner-worker
    rm ~/Library/LaunchAgents/agentdiner-worker.plist
    podman machine stop agentdiner
    podman machine rm agentdiner
    umount ~/agentdiner/secrets/memory
    rm -rf ~/agentdiner
    ```
