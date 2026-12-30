#!/usr/bin/env bash
# Build the agent image, pinning Claude Code to [claude].claude_code_version in the instance's config.toml.
# --if-changed: rebuild only if runner/container/ or the pinned version changed since the last build.
# run-queue.sh calls it that way before every run, so a merged change to the image deploys by itself.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"          # .../app/runner
home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"
stamp="$home/state/image.hash"
read -r version image < <(python3 -c '
import sys, tomllib
c = tomllib.load(open(sys.argv[1], "rb"))["claude"]
print(c["claude_code_version"], c["image"])' "$home/queue/config.toml")
[[ "$version" == CHANGE-ME* ]] && { echo "set [claude].claude_code_version in config.toml first" >&2; exit 1; }
hash="$( { echo "$version $image"; find "$here/container" -type f -print0 | sort -z | xargs -0 cat; } | sha256sum | cut -d' ' -f1)"
if [[ "${1:-}" == "--if-changed" ]]; then
  [[ -f "$stamp" && "$(cat "$stamp")" == "$hash" ]] && podman image exists "$image" && exit 0
  echo "agent image is out of date (runner/container/ or claude_code_version changed); rebuilding" >&2
fi
podman build --pull=newer --build-arg "CLAUDE_CODE_VERSION=$version" -t "$image" "$here/container"
podman run --rm "$image" claude --version
mkdir -p "$(dirname "$stamp")" && echo "$hash" > "$stamp"
