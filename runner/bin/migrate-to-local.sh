#!/usr/bin/env bash
# Move every task from GitHub issues to the database on this server, once. This is a one-time move, not a sync:
# afterwards only the new place is used. Run it as claude-runner, after changing [tasks] store in config.toml to
# "local". Before that it only shows what would move and what is in the way. If it is interrupted, run it again.
# --close-moved also closes the moved issues on GitHub, with a comment. It can be done later too: run this again.
# Usage: migrate-to-local.sh [--close-moved]
main() {  # run-queue.sh updates this checkout, so bash has to have read all of this file first
  set -euo pipefail
  local run; run="$(dirname "$(readlink -f "$0")")/run-queue.sh"
  "$run" --switch-store local --dry-run "$@"  # stops here if the move isn't possible yet
  local answer=""
  read -r -p "Move the tasks now? [y/N] " answer || true
  case "$answer" in
    y|Y|yes) exec "$run" --switch-store local "$@" ;;
    *) echo "Nothing was moved."; exit 1 ;;
  esac
}
main "$@"; exit
