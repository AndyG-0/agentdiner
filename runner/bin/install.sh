#!/usr/bin/env bash
# One-time setup, run AS the claude-runner user (see docs/manual.md, "Server setup"). Safe to re-run.
# Usage: install.sh owner/claude-queue [--enable-timer]
set -euo pipefail
queue_repo="${1:?usage: $0 owner/claude-queue [--enable-timer]}"
home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"

mkdir -p "$home"/{secrets,mirrors,work,logs,state}
chmod 700 "$home/secrets"
for f in gh-bot.env claude.env; do
  [[ -f "$home/secrets/$f" ]] || { echo "missing $home/secrets/$f (see docs/manual.md)" >&2; exit 1; }
  chmod 600 "$home/secrets/$f"
done
grep -q '^GH_TOKEN=' "$home/secrets/gh-bot.env" || { echo "gh-bot.env needs GH_TOKEN=..." >&2; exit 1; }
grep -q '^CLAUDE_CODE_OAUTH_TOKEN=' "$home/secrets/claude.env" || { echo "claude.env needs CLAUDE_CODE_OAUTH_TOKEN=..." >&2; exit 1; }
if grep -q 'ANTHROPIC_API_KEY' "$home/secrets/claude.env"; then
  echo "claude.env must not contain ANTHROPIC_API_KEY (it would override the subscription)" >&2; exit 1
fi

if [[ ! -d "$home/queue/.git" ]]; then
  GH_TOKEN="$(sed -n 's/^GH_TOKEN=//p' "$home/secrets/gh-bot.env")" GIT_TERMINAL_PROMPT=0 git \
    -c credential.helper= \
    -c credential.helper='!f() { test "$1" = get && echo username=x-access-token && echo "password=$GH_TOKEN"; }; f' \
    clone --quiet "https://github.com/$queue_repo.git" "$home/queue"
fi

CLAUDE_RUNNER_HOME="$home" "$home/queue/runner/bin/build-image.sh"

mkdir -p ~/.config/systemd/user
sed "s#/srv/claude-runner#$home#g" "$home/queue/runner/systemd/claude-queue.service" > ~/.config/systemd/user/claude-queue.service
cp "$home/queue/runner/systemd/claude-queue.timer" ~/.config/systemd/user/
systemctl --user daemon-reload
systemd-analyze --user verify ~/.config/systemd/user/claude-queue.service ~/.config/systemd/user/claude-queue.timer || true

if [[ "${2:-}" == "--enable-timer" ]]; then
  systemctl --user enable --now claude-queue.timer
  systemctl --user list-timers claude-queue.timer
else
  echo "Installed. Try: $home/queue/runner/bin/run-queue.sh --dry-run"
  echo "Enable when ready: systemctl --user enable --now claude-queue.timer"
fi
