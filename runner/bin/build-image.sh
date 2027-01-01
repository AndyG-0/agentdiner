#!/usr/bin/env bash
# Build the agent image, with the CLIs and the extras that the instance's config.toml asks for. Claude Code is always in it.
# --if-changed: rebuild only if runner/container/ or those settings changed since the last build.
# run-queue.sh calls it that way before every run, so a merged change to the image deploys by itself.
# --check: build nothing; exits with 3 if the image is missing or out of date.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"          # .../app/runner
home="${CLAUDE_RUNNER_HOME:-/srv/claude-runner}"
stamp="$home/state/image.hash"
{ read -r version image extras; read -r others || true; } < <(python3 -c '
import sys, tomllib
sys.path.insert(0, sys.argv[2])
from clis import CLIS, routing
cfg = routing.fill_old(tomllib.load(open(sys.argv[1], "rb")))
c = cfg["claude"]
print(c.get("claude_code_version") or "CHANGE-ME", c["image"], *routing.extras(cfg))
print(*(f"{name}={version}" for name, version in sorted(routing.installs(cfg, CLIS).items())))' "$home/queue/config.toml" "$here/bin")
[[ "$version" == CHANGE-ME* ]] && { echo "set the version of Claude Code in config.toml first ([cli.claude] version)" >&2; exit 1; }
args=()
for other in $others; do
  name="${other%%=*}"
  args+=(--build-arg "$(tr '[:lower:]' '[:upper:]' <<< "$name")_VERSION=${other#*=}")
done
hash="$( { echo "$version $image $extras${others:+ $others}"; find "$here/container" -type f -print0 | LC_ALL=C sort -z | xargs -0 cat; } | sha256sum | cut -d' ' -f1)"
if [[ "${1:-}" == "--if-changed" || "${1:-}" == "--check" ]]; then
  [[ -f "$stamp" && "$(cat "$stamp")" == "$hash" ]] && podman image exists "$image" && exit 0
  [[ "$1" == "--check" ]] && exit 3
  echo "agent image is out of date (runner/container/, the version of a CLI or the extras changed); rebuilding" >&2
fi
podman build --pull=newer --build-arg "CLAUDE_CODE_VERSION=$version" --build-arg "EXTRAS=$extras" ${args[@]+"${args[@]}"} -t "$image" "$here/container"
for name in claude $others; do podman run --rm "$image" "${name%%=*}" --version; done
mkdir -p "$(dirname "$stamp")" && echo "$hash" > "$stamp"
