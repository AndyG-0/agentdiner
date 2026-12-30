# Task: maintenance `{{item_id}}` on `{{repo}}`

Repository: `{{repo}}` (cloned at `/work`, default branch `{{default_branch}}`, all remote branches
are available as `origin/*`)
Branch (already checked out; commit here if this item allows commits): `{{branch}}`
Mode: `{{mode}}`. With `report`, do not commit; put findings in `summary` and `proposed_issues`.
Setup command: `{{setup_cmd}}`
Test command: `{{test_cmd}}`

## Instructions
{{item_instructions}}

## Context gathered by the runner
{{context}}

When you commit, include `test_plan` in the result. If there is nothing worth doing, say so in `summary` with `status: done` and make no commits.
That is a good outcome, not a failure.
