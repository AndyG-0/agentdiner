#!/usr/bin/env bash
# Build the agent image, pinning Claude Code to its version in the instance's config.toml.
# --if-changed: rebuild only if runner/container/ or the pinned version changed since the last build.
# run-queue.sh calls it that way before every run, so a merged change to the image deploys by itself.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"          # .../app/runner
home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"
stamp="$home/state/image.hash"
read -r version image < <(python3 -c '
import sys, tomllib
sys.path.insert(0, sys.argv[2])
from clis import routing
c = routing.fill_old(tomllib.load(open(sys.argv[1], "rb")))["claude"]
print(c.get("claude_code_version") or "CHANGE-ME", c["image"])' "$home/queue/config.toml" "$here/bin")
[[ "$version" == CHANGE-ME* ]] && { echo "set the version of Claude Code in config.toml first ([cli.claude] version)" >&2; exit 1; }
hash="$( { echo "$version $image"; find "$here/container" -type f -print0 | sort -z | xargs -0 cat; } | sha256sum | cut -d' ' -f1)"
if [[ "${1:-}" == "--if-changed" ]]; then
  [[ -f "$stamp" && "$(cat "$stamp")" == "$hash" ]] && podman image exists "$image" && exit 0
  echo "agent image is out of date (runner/container/ or the version of Claude Code changed); rebuilding" >&2
fi
podman build --pull=newer --build-arg "CLAUDE_CODE_VERSION=$version" -t "$image" "$here/container"
podman run --rm "$image" claude --version
mkdir -p "$(dirname "$stamp")" && echo "$hash" > "$stamp"
