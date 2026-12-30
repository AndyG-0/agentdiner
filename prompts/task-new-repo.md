# Task: queue issue #{{issue_number}} (new project scaffold)

Repository: `{{repo}}`. It was just created (it may hold only a README), and it is cloned at `/work` (default branch `{{default_branch}}`).
Branch (already checked out, commit here): `{{branch}}`

## Issue title
{{issue_title}}

## Project description (written by {{owner}})
{{issue_body}}

## Follow-up comments by {{owner}} (newest last)
{{owner_comments}}

Scaffold the project described above: a sensible layout, a README with setup and usage, a .gitignore,
a minimal working first version of the core functionality, and tests with a test command that passes.
Prefer boring, mainstream tooling for the stack. Do not add CI workflow files unless workflow changes are
allowed ({{allow_workflows}}); describe the suggested CI in `pr_body` instead.

Every repo must meet the queue's standards, and a repo that doesn't gets a standards uplift before any feature
work, so meet the ones you can from the start: a `CLAUDE.md` (how to run, test and structure changes), an
`ARCHITECTURE.md` (or an Architecture section in the README), `.github/dependabot.yml` for the stack's package
ecosystem and `github-actions`, a non-root Containerfile with digest-pinned base images if the project runs as a
service, and `.github/release.yml` with release-note categories (Breaking changes `breaking`; Features `feature`,
`enhancement`; Fixes `bug`, `fix`, `security`; Dependencies `dependencies`; Standards and maintenance `standards`,
`maintenance`, `ci`, `docs`; Other changes `*`). Releases go through channels (`edge` on every push to main, an
optional `test`, `stable`), promoted by a `promote.yml` workflow and `scripts/release.sh`: the standards uplift
adds those from the queue's templates, so don't write your own; just list what is still missing in `pr_body`.
Commit on `{{branch}}` and write `/out/result.json`, with a `test_plan` that starts with how to run it.
