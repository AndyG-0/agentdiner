#!/usr/bin/env bash
# Install (or update) the dashboard's systemd user units. Run AS the claude-runner user; safe to re-run. It creates the
# password on the first run and keeps it afterwards. See docs/manual.md, "Dashboard".
# Usage: install-dashboard.sh [--new-password]
set -euo pipefail
home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"
env_file="$home/secrets/dashboard.env"
units=~/.config/systemd/user

[[ -r "$home/secrets/gh-bot.env" ]] || {
  echo "can't read $home/secrets: run this as claude-runner (sudo machinectl shell claude-runner@)" >&2; exit 1; }
read -r host port < <(python3 - "$home" <<'PY'
import sys, tomllib
from pathlib import Path
home = Path(sys.argv[1])
local = home / "local.toml"
cfg = tomllib.loads(local.read_text()) if local.exists() else {}
port = tomllib.loads((home / "queue/config.toml").read_text()).get("dashboard", {}).get("port", 18080)
print(cfg.get("preview", {}).get("host") or "-", port)
PY
)
[[ "$host" != "-" ]] || {
  echo "set the server's LAN address first, in $home/local.toml:" >&2
  printf '  [preview]\n  host = "<LAN IP>"\n' >&2
  exit 1; }

if [[ ! -f "$env_file" || "${1:-}" == "--new-password" ]]; then
  (umask 077; python3 -c 'import secrets
print("DASHBOARD_PASSWORD=" + secrets.token_urlsafe(18))
print("DASHBOARD_SECRET=" + secrets.token_hex(32))' > "$env_file")
fi
chmod 600 "$env_file"

mkdir -p "$units"
# The dashboard starts agent-actions and agent-chat when it needs them.
for unit in agent-dashboard.service agent-actions.service agent-chat.service; do
  sed "s#/srv/claude-runner#$home#g" "$home/app/runner/systemd/$unit" > "$units/$unit"
done
systemctl --user daemon-reload
# An install from before the rename: the old dashboard has the port. Its unit file stays, so that you can go back.
if systemctl --user is-enabled --quiet claude-dashboard.service 2>/dev/null; then
  systemctl --user disable --now claude-dashboard.service
fi
systemctl --user enable agent-dashboard.service
systemctl --user restart agent-dashboard.service
sleep 2
systemctl --user is-active --quiet agent-dashboard.service || {
  echo "the dashboard didn't start:" >&2
  journalctl --user -u agent-dashboard -n 20 --no-pager >&2 || true
  exit 1; }
echo "Dashboard: http://$host:$port  (home network or VPN only)"
echo "Password:  sed -n 's/^DASHBOARD_PASSWORD=//p' $env_file"
