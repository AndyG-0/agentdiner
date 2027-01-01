#!/usr/bin/env bash
# Create or refresh the agentdiner label set. Safe to re-run.
# Usage: scripts/create-labels.sh owner/my-queue
set -euo pipefail
repo="${1:?usage: $0 owner/my-queue}"

label() { gh label create "$1" --repo "$repo" --color "$2" --description "$3" --force; }

# State
label ready          0e8a16 "Queued: the runner may pick this up"
label in-progress    fbca04 "The runner is working on it right now"
label review         1d76db "Output ready: a PR or comment to review"
label blocked        b60205 "Needs the owner: failure or question (see the last comment)"
label "done"         cccccc "Closed by the bot: PR merged, or an answer with no reply"
# Type
label code           5319e7 "Code change, ends in a PR"
label research       c5def5 "Research, ends in a comment"
label plan           bfdadc "A plan to approve, ends in a comment; approved, it becomes a code task"
label new-repo       bfd4f2 "Scaffold a new project repo"
label release        0e8a16 "Promote a repo to test or stable: runs its promote workflow, no Claude run"
label bug            d73a4a "A bug fix: before new features, even while the repo's standards uplift is pending"
label security       b60205 "A security fix: before bugs and features, even while a standards uplift is pending"
label chore          fef2c0 "Upkeep (refactor, tests, docs, dependencies): after new features"
# Control
label proposed       d4c5f9 "Filed by the bot. Waits for ready: from the owner, or the runner if low risk"
label needs-user     d93f0b "Only you can do this: the bot can't"
label allow-workflows e99695 "This issue may change .github/workflows (not needed if repos.toml allows it)"
label workflow-review fbca04 "A workflow change is held: review the diff in the last comment"
label approve-workflows b60205 "The owner approves the held workflow commit: pushed at the next run, nothing else needed"
label approve-plan   0e8a16 "The owner approves the plan: a code task with it is filed and queued"
label maintenance    ededed "Finding from a maintenance run"
label run-now        b60205 "Run this issue even outside the burn window or during a pause"
label model:opus     d4c5f9 "The owner chose Opus for this issue's runs, whatever config.toml says"
label model:sonnet   d4c5f9 "The owner chose Sonnet for this issue's runs, whatever config.toml says"
label cli:claude   d4c5f9 "The owner chose Claude Code for this issue's runs, whatever config.toml says"
label dream          c2e0c6 "Proposed by the weekly dream pass"
label memory         0052cc "Bot-proposed edits to memory/: merging makes them part of every prompt"
