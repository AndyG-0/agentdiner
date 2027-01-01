#!/usr/bin/env bash
# Install the previewer's systemd user units. Run as claude-preview, after the root steps in
# docs/preview-server-setup.md:   sudo machinectl shell claude-preview@  then  bash /srv/cq-spool/code/install-previewer.sh
# The runner ships this script and the unit files into /srv/cq-spool/code/ once [preview] is enabled.
set -euo pipefail

if [ "$(id -un)" != "claude-preview" ]; then
	echo "run this as claude-preview (sudo machinectl shell claude-preview@)" >&2
	exit 1
fi
units=/srv/cq-spool/code
if ! test -r "$units/claude-preview.service"; then
	echo "nothing in $units yet. The runner copies the previewer there on its next run (every 15 minutes)" >&2
	echo "once /srv/cq-spool/code exists. Check: ls -l $units; and that \`id\` lists the cq-spool group" >&2
	echo "(if not, see docs/preview-server-setup.md step 3: restart this user's service manager)." >&2
	exit 1
fi
for f in claude-preview.service claude-preview.path claude-preview.timer; do
	test -r "$units/$f" || { echo "missing or unreadable: $units/$f" >&2; exit 1; }
done
for cmd in podman python3 git; do
	command -v "$cmd" >/dev/null || { echo "missing $cmd" >&2; exit 1; }
done
python3 -c 'import yaml' 2>/dev/null || { echo "missing PyYAML (apt install python3-yaml)" >&2; exit 1; }
podman compose version >/dev/null 2>&1 || { echo "'podman compose' doesn't work (apt install podman-compose)" >&2; exit 1; }
systemd-run --user --scope --quiet --collect true 2>/dev/null || {
	echo "'systemd-run --user --scope' doesn't work: previews start in their own scope so their ports outlive the" >&2
	echo "previewer's run. Usually the user D-Bus session is missing (apt install dbus-user-session, then log out and in)." >&2
	exit 1
}
for f in cq_contract.py previewer.py; do
	test -r "$units/$f" || echo "note: no $f yet; the runner ships it on its next run" >&2
done

mkdir -p ~/.config/systemd/user /srv/claude-preview/state /srv/claude-preview/work
mkdir -p /srv/claude-preview/secrets && chmod 700 /srv/claude-preview/secrets   # live-profile keys, <owner>__<name>.env
cp "$units"/claude-preview.{service,path,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now claude-preview.path claude-preview.timer
systemctl --user list-timers claude-preview.timer --no-pager
echo "installed. Logs: journalctl --user -u claude-preview"
