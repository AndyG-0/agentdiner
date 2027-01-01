#!/usr/bin/env bash
# Install the image and the units, as the runner's user. `agentdiner setup` runs this. Safe to re-run.
# Needs this repo checked out in <home>/app. Clones your instance (the private repo with your settings) to <home>/queue.
# Usage: install.sh owner/my-queue [--enable-timer]
set -euo pipefail
queue_repo="${1:?usage: $0 owner/my-queue [--enable-timer]}"
home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"

here="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
if [[ "$here" != "$(readlink -f "$home/app")" ]]; then
  echo "this checkout has to be $home/app (it is $here): the systemd units and updates use that path" >&2; exit 1
fi

mkdir -p "$home"/{secrets,mirrors,work,logs,state}
chmod 700 "$home/secrets"
[[ -f "$home/secrets/gh-bot.env" ]] || { echo "missing $home/secrets/gh-bot.env (see docs/getting-started/server-setup.md)" >&2; exit 1; }
for f in gh-bot.env claude.env claude-api.env; do
  if [[ -f "$home/secrets/$f" ]]; then chmod 600 "$home/secrets/$f"; fi
done
grep -q '^GH_TOKEN=' "$home/secrets/gh-bot.env" || { echo "gh-bot.env needs GH_TOKEN=..." >&2; exit 1; }
if [[ -f "$home/secrets/claude.env" ]]; then
  grep -q '^CLAUDE_CODE_OAUTH_TOKEN=' "$home/secrets/claude.env" || { echo "claude.env needs CLAUDE_CODE_OAUTH_TOKEN=..." >&2; exit 1; }
  if grep -q 'ANTHROPIC_API_KEY' "$home/secrets/claude.env"; then
    echo "claude.env must not contain ANTHROPIC_API_KEY (it would override the subscription)" >&2; exit 1
  fi
fi

if [[ ! -d "$home/queue/.git" ]]; then
  GH_TOKEN="$(sed -n 's/^GH_TOKEN=//p' "$home/secrets/gh-bot.env")" GIT_TERMINAL_PROMPT=0 git \
    -c credential.helper= \
    -c credential.https://github.com.helper='!f() { test "$1" = get && echo username=x-access-token && echo "password=$GH_TOKEN"; }; f' \
    clone --quiet "https://github.com/$queue_repo.git" "$home/queue"
fi

# At least one of the CLIs that are on needs a login.
python3 - "$home" <<'PY'
import sys, tomllib
from pathlib import Path
home = Path(sys.argv[1])
sys.path.insert(0, str(home / "app/runner/bin"))
import clis
cfg = tomllib.loads((home / "queue/config.toml").read_text())
cfg = clis.routing.switch(cfg, clis.routing.switches(home / "state"))
on = {n: s for n, s in clis.routing.setups(cfg).items() if s.enabled and n in clis.CLIS}
wrong = {n: p[0] for n, s in on.items() if (p := clis.CLIS[n].problem(home / "secrets", s))}
for name, problem in wrong.items():
    print(f"{clis.CLIS[name].label} isn't ready: {problem} (see docs/guides/fix-a-runner.md)", file=sys.stderr)
sys.exit(len(wrong) == len(on))
PY

CLAUDE_RUNNER_HOME="$home" "$home/app/runner/bin/build-image.sh" --if-changed

mkdir -p ~/.config/systemd/user
sed "s#/srv/claude-runner#$home#g" "$home/app/runner/systemd/agentdiner.service" > ~/.config/systemd/user/agentdiner.service
cp "$home/app/runner/systemd/agentdiner.timer" ~/.config/systemd/user/
systemctl --user daemon-reload
# An install from before the rename has the same units as claude-queue. Only one timer may be on. The old unit files stay,
# so that you can go back.
old_timer=0
if systemctl --user is-enabled --quiet claude-queue.timer 2>/dev/null; then old_timer=1; fi
systemd-analyze --user verify ~/.config/systemd/user/agentdiner.service ~/.config/systemd/user/agentdiner.timer || true

if [[ "${2:-}" == "--enable-timer" ]]; then
  (( old_timer )) && systemctl --user disable --now claude-queue.timer
  systemctl --user enable --now agentdiner.timer
  systemctl --user list-timers agentdiner.timer
else
  echo "Installed. Try: $home/app/runner/bin/run-queue.sh --dry-run"
  (( old_timer )) && echo "claude-queue.timer is still on: turn it off first (systemctl --user disable --now claude-queue.timer)"
  echo "Enable when ready: systemctl --user enable --now agentdiner.timer"
fi
