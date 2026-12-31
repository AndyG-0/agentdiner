#!/usr/bin/env bash
# Create or update the rulesets in .github/rulesets/*.json on agent-queue's own repo, or a fork of it (free for a public
# repo, a private one needs GitHub Pro). It needs admin rights: run it as the owner, not the bot. Safe to re-run: a
# ruleset with the same name is updated.
#   scripts/apply-rulesets.sh owner/repo
set -euo pipefail
repo=${1:?usage: apply-rulesets.sh owner/name}
dir=$(cd "$(dirname "$0")/../.github/rulesets" && pwd)
for f in "$dir"/*.json; do
  name=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$f")
  id=$(gh api "repos/$repo/rulesets" --jq ".[] | select(.name == \"$name\") | .id")
  if [ -n "$id" ]; then
    gh api -X PUT "repos/$repo/rulesets/$id" --input "$f" --jq '"updated: \(.name) (#\(.id))"'
  else
    gh api -X POST "repos/$repo/rulesets" --input "$f" --jq '"created: \(.name) (#\(.id))"'
  fi
done
