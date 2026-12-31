# Task: queue issue #{{issue_number}} (code change)

Repository: `{{repo}}` (cloned at `/work`, default branch `{{default_branch}}`)
Branch (already checked out, commit here): `{{branch}}`
Workflow changes allowed: {{allow_workflows}}

## Issue title
{{issue_title}}

## Issue body (written by {{owner}})
{{issue_body}}

## Follow-up comments by {{owner}} (newest last)
{{owner_comments}}

## Earlier runner comments on this issue (your previous attempts, for context)
{{bot_comments}}

## Repo notes
- Setup command: `{{setup_cmd}}`
- Test command: `{{test_cmd}}`. The runner re-runs it in a clean container, normally without a network, and opens a PR only if it passes.

Do the work, commit on `{{branch}}`, and write `/out/result.json` with `pr_title`, `pr_body`, `summary`,
`tests` and `test_plan`. Don't invent changes: if all of it is already done on `{{default_branch}}`, make no commits, set
`"already_done": true` and give the evidence in `comment` (the runner then closes the issue). If it no longer makes
sense for another reason, say why in `comment` without that field.
