# Our standards

An example of a list of your own. Under this name it does nothing. Called `STANDARDS.md`, it replaces agentdiner's built-in list
as a whole, so only these two items would be checked. Keep the ids: each belongs to a check in agentdiner. The built-in
`STANDARDS.md` has all of them, and explains the lines under each heading.

## ci
title: CI on PRs
fix: issue

A workflow in `.github/workflows/` runs on `pull_request` and checks lint, formatting, types and the unit tests. `test_cmd`
in `repos.toml` runs the same unit tests. Use the tools that the repo already has.
- Met when a workflow runs on `pull_request` with all four, and `test_cmd` is set.

## claude-md
title: CLAUDE.md
fix: pr
after: ci

A `CLAUDE.md` at the repo root: how to install, run and test the repo, its layout, and what surprises newcomers. At most one
page, and only what the code confirms.
- Met when `CLAUDE.md` exists and is at least 300 bytes.
