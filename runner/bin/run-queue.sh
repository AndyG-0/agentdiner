#!/usr/bin/env bash
# Entry point for systemd (and for manual runs). Updates both checkouts, <home>/queue (your settings and PAUSE file, from
# its branch) and <home>/app (this code, from main or the `[self] channel` tag), then runs runner.py. Every argument is
# passed through, e.g. --dry-run.
# --update-only: stop after the updates, and fail if one failed (`agentdiner update`).
# <home>/state/app-pin holds the code at one commit, until `agentdiner update` removes it (`agentdiner rollback`).
# Wrapped in main() so that a `git pull` that changes this file can't corrupt the running bash.
main() {
  set -euo pipefail
  local home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"
  # Never let an API key leak in: in -p mode it would override the subscription token (pay-per-token).
  unset ANTHROPIC_API_KEY GH_TOKEN GITHUB_TOKEN CLAUDE_CODE_OAUTH_TOKEN
  if [ ! -r "$home/secrets/gh-bot.env" ]; then
    echo "can't read $home/secrets/gh-bot.env: run this as the runner's user (sudo machinectl shell <user>@)" >&2
    exit 1
  fi
  local token channel pin='' pulled=1
  token="$(sed -n 's/^GH_TOKEN=//p' "$home/secrets/gh-bot.env")"
  bgit() {  # git with the bot's token, which only github.com gets
    GH_TOKEN="$token" GIT_TERMINAL_PROMPT=0 git \
      -c credential.helper= \
      -c credential.https://github.com.helper='!f() { test "$1" = get && echo username=x-access-token && echo "password=$GH_TOKEN"; }; f' \
      "$@"
  }
  follow_main() {
    { git -C "$1" symbolic-ref -q HEAD >/dev/null || bgit -C "$1" checkout --quiet main; } \
      && bgit -C "$1" pull --quiet --ff-only
  }
  follow_tag() {
    bgit -C "$1" fetch --quiet --tags --force origin && bgit -C "$1" checkout --quiet --detach "refs/tags/$2"
  }
  # Your settings: always the branch.
  follow_main "$home/queue" \
    || { pulled=0; echo "warning: updating $home/queue failed; using the settings as they are" >&2; }
  # The code: the release channel this server runs, [self] channel in local.toml. main (the default) follows the branch;
  # edge, test or stable check out that moving git tag, so the server only changes when the channel is promoted.
  channel="$(python3 -c 'import sys, tomllib; print((tomllib.load(open(sys.argv[1], "rb")).get("self") or {}).get("channel", "main"))' \
    "$home/local.toml" 2>/dev/null || echo main)"
  if [ -s "$home/state/app-pin" ]; then pin="$(head -n 1 "$home/state/app-pin")"; channel="held at ${pin:0:12}"; fi
  case "${pin:+pin}$channel" in
    pin*) [ "$(git -C "$home/app" rev-parse HEAD)" = "$pin" ] || git -C "$home/app" checkout --quiet --detach "$pin" -- ;;
    edge|test|stable) follow_tag "$home/app" "$channel" ;;
    *) follow_main "$home/app" ;;
  esac || { pulled=0; echo "warning: updating $home/app ($channel) failed; using the code as it is" >&2; }
  if [ "$pulled" = 1 ]; then  # shown on the dashboard
    date -u +%Y-%m-%dT%H:%M:%SZ > "$home/state/last-pull" || true
  fi
  unset token
  if [ "${1:-}" = "--update-only" ]; then
    CLAUDE_RUNNER_HOME="$home" "$home/app/runner/bin/build-image.sh" --if-changed >&2 || exit 1
    [ "$pulled" = 1 ]; exit
  fi
  # Rebuild the agent image if a merged change touched runner/container/ or the Claude Code version.
  # A failed build is not fatal: the run continues with the previous image.
  CLAUDE_RUNNER_HOME="$home" "$home/app/runner/bin/build-image.sh" --if-changed >&2 \
    || echo "warning: image rebuild failed; using the existing image" >&2
  exec python3 "$home/app/runner/bin/runner.py" --home "$home" "$@"
}
main "$@"; exit
