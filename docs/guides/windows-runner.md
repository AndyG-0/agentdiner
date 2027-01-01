# Windows with WSL2

WSL2 runs Linux on Windows. Give the worker a distribution of its own: in one that you also use, the agents' user would be
next to your files.

**1. Make the distribution**, in PowerShell. Choose any user name and password, then leave it with `exit`:
```powershell
wsl --update
wsl --install Debian --name agentdiner
```

**2. Turn on systemd, and turn off Windows' drives and programs.** Open it with `wsl -d agentdiner` and run:
```sh
sudo tee /etc/wsl.conf >/dev/null <<'EOF'
[boot]
systemd=true
[automount]
enabled=false
[interop]
enabled=false
appendWindowsPath=false
EOF
exit
```
Without the last two parts, programs in Linux can read your Windows files and start Windows programs. `agentdiner doctor`
warns about it.

**3. Keep it running, also after a restart of Windows.** WSL stops a distribution in which nothing was started from
Windows, even while the worker runs. In PowerShell, not as administrator:
```powershell
wsl --terminate agentdiner
$keep = 'powershell.exe -WindowStyle Hidden -Command "Start-Process -WindowStyle Hidden wsl.exe ''-d agentdiner --exec sleep infinity''"'
Set-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run -Name agentdiner -Value $keep
Start-Process -WindowStyle Hidden wsl.exe '-d agentdiner --exec sleep infinity'
```
This starts it now and each time you sign in to Windows; a window may flash up. It doesn't start before you sign in, and
it stops when you sign out. After `wsl --shutdown`, or an update of WSL, run the last line again, or sign in again. To undo it:
`Remove-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run -Name agentdiner`.

**4. Install the packages**, in `wsl -d agentdiner --cd ~`:
```sh
sudo apt update
sudo apt install -y git podman systemd-container dbus-user-session nftables curl python3
```
Then go on with the user in [step 1 of the server setup](../getting-started/server-setup.md), and the rest of [More runners](more-runners.md). The
[firewall rules](../getting-started/server-setup.md) work in WSL too. Set up their service as well: without it, they are gone after
each start of WSL.

**Memory and CPUs.** WSL gets half of the PC's memory and all its CPUs, for all distributions together. To change that, put
this into `%UserProfile%\.wslconfig`, run `wsl --shutdown`, and start the distribution as in step 3:
```ini
[wsl2]
memory=24GB
processors=12
```
Stay below that with what a task gets under `[runners.<name>]` in `config.toml`.

**When the PC sleeps,** the worker is offline. Windows' power settings decide when that is.
