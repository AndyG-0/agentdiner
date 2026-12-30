#!/usr/bin/env bash
# Entry point for systemd (and for manual runs). Refreshes the queue repo checkout (config, prompts,
# PAUSE file and this runner) from main or from the `[self] channel` tag, then runs runner.py. Every argument is passed through, e.g. --dry-run.
# Wrapped in main() so that a `git pull` that changes this file can't corrupt the running bash.
main() {
  set -euo pipefail
  local home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"
  # Never let an API key leak in: in -p mode it would override the subscription token (pay-per-token).
  unset ANTHROPIC_API_KEY GH_TOKEN GITHUB_TOKEN CLAUDE_CODE_OAUTH_TOKEN
  if [ ! -r "$home/secrets/gh-bot.env" ]; then
    echo "can't read $home/secrets/gh-bot.env: run this as claude-runner (sudo machinectl shell claude-runner@)" >&2
    exit 1
  fi
  local token channel pulled=1
  token="$(sed -n 's/^GH_TOKEN=//p' "$home/secrets/gh-bot.env")"
  qgit() {
    GH_TOKEN="$token" GIT_TERMINAL_PROMPT=0 git -C "$home/queue" \
      -c credential.helper= \
      -c credential.helper='!f() { test "$1" = get && echo username=x-access-token && echo "password=$GH_TOKEN"; }; f' \
      "$@"
  }
  # The release channel this server runs: [self] channel in local.toml. main (the default) follows the branch;
  # edge or stable check out that moving git tag, so the server only changes when the channel is promoted.
  channel="$(python3 -c 'import sys, tomllib; print((tomllib.load(open(sys.argv[1], "rb")).get("self") or {}).get("channel", "main"))' \
    "$home/local.toml" 2>/dev/null || echo main)"
  case "$channel" in
    edge|stable)
      { qgit fetch --quiet --tags --force origin && qgit checkout --quiet --detach "refs/tags/$channel"; } \
        || { pulled=0; echo "warning: queue repo update to tag $channel failed; using the existing checkout" >&2; } ;;
    *)
      { { git -C "$home/queue" symbolic-ref -q HEAD >/dev/null || qgit checkout --quiet main; } \
        && qgit pull --quiet --ff-only; } || { pulled=0; echo "warning: queue repo pull failed; using the existing checkout" >&2; } ;;
  esac
  if [ "$pulled" = 1 ]; then  # shown on the dashboard
    date -u +%Y-%m-%dT%H:%M:%SZ > "$home/state/last-pull" || true
  fi
  unset token
  # Rebuild the agent image if a merged change touched runner/container/ or the Claude Code version.
  # A failed build is not fatal: the run continues with the previous image.
  CLAUDE_RUNNER_HOME="$home" "$home/queue/runner/bin/build-image.sh" --if-changed >&2 \
    || echo "warning: image rebuild failed; using the existing image" >&2
  exec python3 "$home/queue/runner/bin/runner.py" --home "$home" "$@"
}
main "$@"; exit
