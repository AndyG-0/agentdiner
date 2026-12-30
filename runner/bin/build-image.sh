#!/usr/bin/env bash
# Build the agent image, with the version of Claude Code and the extras that the instance's config.toml asks for.
# --if-changed: rebuild only if runner/container/ or those settings changed since the last build.
# run-queue.sh calls it that way before every run, so a merged change to the image deploys by itself.
# --check: build nothing; exits with 3 if the image is missing or out of date.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"          # .../app/runner
home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"
stamp="$home/state/image.hash"
read -r version image extras < <(python3 -c '
import sys, tomllib
sys.path.insert(0, sys.argv[2])
from clis import routing
cfg = routing.fill_old(tomllib.load(open(sys.argv[1], "rb")))
c = cfg["claude"]
print(c.get("claude_code_version") or "CHANGE-ME", c["image"], *routing.extras(cfg))' "$home/queue/config.toml" "$here/bin")
[[ "$version" == CHANGE-ME* ]] && { echo "set the version of Claude Code in config.toml first ([cli.claude] version)" >&2; exit 1; }
hash="$( { echo "$version $image $extras"; find "$here/container" -type f -print0 | sort -z | xargs -0 cat; } | sha256sum | cut -d' ' -f1)"
if [[ "${1:-}" == "--if-changed" || "${1:-}" == "--check" ]]; then
  [[ -f "$stamp" && "$(cat "$stamp")" == "$hash" ]] && podman image exists "$image" && exit 0
  [[ "$1" == "--check" ]] && exit 3
  echo "agent image is out of date (runner/container/, the version of Claude Code or the extras changed); rebuilding" >&2
fi
podman build --pull=newer --build-arg "CLAUDE_CODE_VERSION=$version" --build-arg "EXTRAS=$extras" -t "$image" "$here/container"
podman run --rm "$image" claude --version
mkdir -p "$(dirname "$stamp")" && echo "$hash" > "$stamp"
