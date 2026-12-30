#!/usr/bin/env bash
# Move every task from the database on this server to GitHub issues, once. This is a one-time move, not a sync:
# afterwards only the new place is used. Run it as claude-runner, after changing [tasks] store in config.toml to
# "github". Before that it only shows what would move and what is in the way. If it is interrupted, run it again.
# The bot can't approve anything on GitHub: at the end this lists the issues that need your `ready` again.
# Usage: migrate-to-github.sh
main() {  # run-queue.sh updates this checkout, so bash has to have read all of this file first
  set -euo pipefail
  local run; run="$(dirname "$(readlink -f "$0")")/run-queue.sh"
  "$run" --switch-store github --dry-run "$@"  # stops here if the move isn't possible yet
  local answer=""
  read -r -p "Move the tasks now? [y/N] " answer || true
  case "$answer" in
    y|Y|yes) exec "$run" --switch-store github "$@" ;;
    *) echo "Nothing was moved."; exit 1 ;;
  esac
}
main "$@"; exit
