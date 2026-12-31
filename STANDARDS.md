# Repo standards

The baseline every repo in `repos.toml` should meet. The runner checks each repo's default branch against
these items once a day and writes the scorecard to `STANDARDS.md` on the `runner-data` branch. The checks are
plain file and config checks, with no Claude run, so they are free and give the same answer every time.

**Standards come before features.** A repo with a gap the bot can close gets one **standards uplift** at once,
ahead of every other new task in the queue, and its new feature work (`code` issues and their bundles) waits until the
uplift is merged. Bug and security fixes (issues labelled `bug` or `security`), follow-ups on open PRs, `run-now` issues
and other maintenance aren't held, and neither are repos whose only gaps are ones you must close: those are flagged on
the scorecard but hold nothing back.

How the gaps get closed depends on the items' `fix:` lines:

- `fix: pr`: the `standards-uplift` maintenance item (MAINTENANCE.md) closes every such gap, in the order below,
  in one PR. You merge it as usual.
- `fix: issue`: the change touches `.github/workflows/`, which the bot may only change on an issue you
  approve. When a repo has any such gap, the runner files one `proposed` "Standards uplift" issue that
  lists every gap, workflow or not, and no separate uplift PR runs: relabel it `ready`
  and one run makes one PR, the workflow commit held for `approve-workflows`. Close the issue to say no.
- `fix: owner`: only you can do it (a GitHub setting, or `repos.toml` in your queue repo). The scorecard says how.

A gap you say no to is left alone for 90 days, and holds nothing back meanwhile: closing the bot's uplift PR or
issue without merging it declines every gap it covered. A gap the bot failed to close twice stops holding work
back too, and moves to you on the scorecard. For an item that doesn't fit a repo at all, list it in that repo's
`standards_na` in `repos.toml` (e.g. `standards_na = ["preview", "e2e"]` for a library with no UI).

**Release channels.**

Every repo ships through the same channels, which `release`, `release-promote` and `release-notes` set up:

| Channel | Moved by | Images | Git | GitHub release |
|---|---|---|---|---|
| `edge` | every push to the default branch | `:edge`, `:sha-<commit>` | tag `edge` | none |
| `test` (optional) | promote with `channel=test` | `:test`, `:vX.Y.Z-rc.N` | tag `test`, `vX.Y.Z-rc.N` | pre-release |
| `stable` | promote with `channel=stable` | `:stable`, `:latest`, `:vX.Y.Z` | tag `stable`, `vX.Y.Z` | release |

A user picks a channel by pulling `image:<channel>`, or by fetching or checking out the git tag `<channel>`.
Promotion retags what edge built and never rebuilds, so stable is exactly what ran on edge. Release notes are
generated from the merged PRs.

A version has one name everywhere, always with the `v`: the git tag, the GitHub release and the image tag are all
`vX.Y.Z` (or `vX.Y.Z-rc.N`), so one pattern, `^v\d+\.\d+\.\d+$`, finds the releases in GitHub and in the registry.

Format (parsed by runner.py, so keep it intact):
- `## <id>` starts an item. The id is lowercase letters, digits and dashes, and never changes once used.
- `title:` a short name for the scorecard. `fix:` is `pr`, `issue` or `owner`.
- `after: <id>` (optional): not worked on until that item is met.
- `template: <path> [<path>...]` (optional): files in this repo that the bot gets along with the text, to start from.
- The rest, up to the next `## `, says what "met" means and how to get there. `standards-uplift` gets it verbatim.

---

## ci
title: CI on PRs
fix: issue

A workflow in `.github/workflows/` runs on `pull_request` and checks lint, formatting, types and the unit tests,
and `test_cmd` in `repos.toml` runs the same unit tests, so a bot PR is held to the same bar before it is opened.
- Use the repo's existing tools. Add a missing check with the ecosystem default (Python: `ruff check`,
  `ruff format --check`, `mypy` or `pyright`, `pytest`; TypeScript: `eslint`, `prettier --check`, `tsc --noEmit`,
  `vitest` or `jest`). A checker the code doesn't pass yet goes in with a baseline or limited to the files that pass;
  say which in the PR.
- The workflow must pass this queue's workflow checks: a top-level `permissions: contents: read`, no `write`
  permissions, actions pinned (third-party ones to a full commit SHA), no `pull_request_target`.
- Keep it fast: every job except e2e under 2 minutes, with dependency caches and independent jobs side by side
  (the `ci-performance` maintenance item watches this).
- Met when a PR workflow covers lint, format, types and tests, and `test_cmd` is set.

## coverage
title: Coverage floor
fix: owner

Coverage is measured on every bot PR, with a floor: set `coverage_cmd` and `coverage_floor` (and usually
`coverage_max_drop = 2`) for the repo in `repos.toml`. Start the floor at today's number, rounded down, and
raise it as tests are added. The long-term target is 80%.
- Met when `coverage_cmd` and `coverage_floor` are both set.

## claude-md
title: CLAUDE.md
fix: pr

A `CLAUDE.md` at the repo root that tells a new contributor (human or Claude) how to work in the repo:
- how to install, run and test it, with the exact commands, matching CI;
- the layout: the main folders and what lives where;
- conventions: code style, how errors are handled, how tests are written, where new code of each kind goes;
- gotchas: anything that surprised someone before (environment variables, generated files, slow tests).
Keep it short and factual (roughly 40 to 150 lines), and only state what the code confirms. Link to
`ARCHITECTURE.md` or `docs/` rather than repeating them.
- Met when `CLAUDE.md` exists and is at least 300 bytes.

## architecture
title: Architecture notes
fix: pr

An `ARCHITECTURE.md` (or an "Architecture" section in the README) that the `code-smells` review can judge the
code against: the main components and how they talk to each other, where state and data live, the boundaries
that must not be crossed (e.g. "routes never touch the database directly"), and the reasons behind the
non-obvious choices. Describe the code as it is, not as it should be; put known problems under "Known issues".
- Met when `ARCHITECTURE.md` or `docs/architecture*.md` exists, or the README has an "Architecture" heading.

## deps-updates
title: Dependency updates
fix: pr

`.github/dependabot.yml` (or a Renovate config) keeps every ecosystem in the repo up to date: each package
manifest (`pip`/`uv`, `npm`, `cargo`, `gomod`, ...), `docker` for every folder with a Containerfile or Dockerfile,
and `github-actions`. Weekly is enough. Group minor and patch updates per ecosystem so they come as one PR. Set a
`cooldown` with `default-days: 7` per ecosystem, so a release has a week to prove itself before it is proposed
(security updates are not delayed).
- Met when `.github/dependabot.yml` or a Renovate config exists.

## secret-scanning
title: Secret scanning
fix: owner

GitHub secret scanning and push protection are on: the repo's Settings, then "Advanced Security" (or
"Code security"), then enable "Secret Protection" and "Push protection". Free for public repos. For a private repo
it may need a paid plan; if it isn't available, list this item in the repo's `standards_na`.
- Met when GitHub reports secret scanning enabled. The bot's token often can't read this setting; the scorecard
  then shows ❔ until you mark it.

## container
title: Container image
fix: pr

Each app image is built from a `Containerfile` (or `Dockerfile`) that:
- pins every base image by digest (`FROM python:3.12-slim@sha256:...`), keeping the tag for readability, with
  Dependabot's `docker` ecosystem set up for that folder so the digests stay current;
- runs as a non-root user: the final stage creates one if the base has none and ends with `USER <name>`;
- copies only what it needs (a `.dockerignore`), and has a `HEALTHCHECK` or a health endpoint the preview uses.
Test images (e2e, `.preview/`) are not checked.
- Met when every app Containerfile pins all its base images by digest and its final stage sets a non-root `USER`.

## preview
title: Preview contract
fix: pr
after: container

A `.preview/` contract so every bot PR gets a running preview:
`.preview/preview.toml` and `.preview/compose.yaml` that pass `python3 scripts/preview-lint.py <repo>` in
agent-queue, a health endpoint for each exposed service, and a `seed` command that loads demo data when the app has
data. The default `demo` profile uses only fake data and mocked outside services, with no secrets; passwords
and keys the app needs go in `[generated]`.
Then set `preview = true` for the repo in `repos.toml` (the owner).
- Met when the contract exists and parses, and `preview = true` is set.

## e2e
title: E2E smoke tests
fix: pr
after: preview

A Playwright smoke suite that runs against the demo preview (the contract's `e2e` command) and covers
at least the critical user path: the app loads, sign-in if there is one, and the main thing the app is for, end to
end. Keep it under 5 minutes, with no fixed sleeps, and selectors by role or label. Use the same Playwright version
as the agent image, so its Chromium is already there (see `repos.toml`).
Also run the suite in GitHub Actions on every PR, on runners rather than the preview server, and name that check in
`e2e_ci` in `repos.toml`: it is then the merge gate, and PRs don't wait in line for a preview.
- Met when `.preview/preview.toml` has an `e2e` command.

## release
title: Edge channel
fix: issue
template: docs/templates/edge-release.yml

The `edge` channel: a workflow that, on every push to the default branch, runs the unit tests and then moves the git
tag `edge` to the commit. A repo that ships images also builds them in it, first, and pushes
`ghcr.io/<owner>/<image>:edge` and `:sha-<12 hex of the commit>` with `GITHUB_TOKEN`, so edge is always the default
branch: the owner tries the product there before promoting it (`release-promote`).
- Start from the template below. Its only action is `actions/checkout`; `packages: write` (the images) and
  `contents: write` (the tag) are the only write permissions, and the workflow runs on nothing but pushes to the
  default branch (and tags), or the workflow check flags it.
- A repo with no image (scripts, a library, a desktop app, a runner) deletes the `publish` job; the git tag is its
  channel, and its users fetch or check out tag `edge`.
- Build for `linux/amd64` (the server). Never push `:latest`, `:test`, `:stable` or version tags here: promotion
  retags the `:sha-` image instead of building it again.
- Met when a workflow on `push` moves the git tag `edge`. Partial when it pushes an `:edge` image without the git
  tag, or without the `:sha-` tag promotion needs.

## release-promote
title: Promotion to test/stable
fix: issue
after: release
template: docs/templates/promote.yml docs/templates/release.sh

The `test` (optional) and `stable` channels: `scripts/release.sh` and a `workflow_dispatch` workflow
`.github/workflows/promote.yml` that runs it with a `channel` input. Promotion never rebuilds: test takes the commit
tagged `edge`, stable takes the one tagged `test` (or `edge` in a repo without a test channel). Each promotion makes
a semver tag (`vX.Y.Z-rc.N` for test, `vX.Y.Z` for stable), a GitHub release (a pre-release for test) with notes
GitHub generates from the merged PRs, moves the channel's git tag, and retags each image `:<channel>` and
`:vX.Y.Z` or `:vX.Y.Z-rc.N`, the same name as the git tag (stable also `:latest`), from its `:sha-` build. The
version bump comes from the PRs' labels (`breaking` major, `feature`/`enhancement` minor, anything else patch) unless
a `version` is given.
- Copy both templates as they are: `release.sh` to `scripts/release.sh` (executable), `promote.yml` to
  `.github/workflows/promote.yml`. Then fit only its settings: drop `test` from the options and set
  `RELEASE_TEST_CHANNEL: "false"` for a repo without a test channel; images come from `.preview/preview.toml`'s
  `[edge]` table, else list them in `RELEASE_IMAGES`; a repo whose release carries build artifacts (a desktop app)
  builds them in a step before `Promote` and lists them in `RELEASE_ASSETS`.
- An older `scripts/release.sh` that tags images without the `v` (`:${tag#v}`): take over the template's line, and
  keep the repo's own settings. Then look for what relies on the old form (compose files, install and update scripts,
  docs) and make it use `vX.Y.Z` from the next release on. Versions that are already published keep their old image
  tags, so don't add a `v` to a pinned version that exists only without it.
- The workflow check flags it unless every job is kept to the default branch, the inputs reach the shell only
  through `env:`, and `contents`/`packages` are the only writes.
- The owner promotes from the Actions tab, with `gh workflow run promote.yml -f channel=stable`, or with a `release` issue
  in the queue repo (the runner dispatches the same workflow).
- Met when a `workflow_dispatch` workflow has a `channel` input offering `stable` and runs `scripts/release.sh`,
  that script exists, and it tags images with the `v`. Partial when it strips the `v`.

## release-notes
title: Release notes config
fix: pr
template: docs/templates/release-notes.yml

`.github/release.yml` sorts the generated release notes into sections by PR label (Breaking changes, Features,
Fixes, Dependencies, Standards and maintenance, Other changes).
- Copy the template. If the repo already labels its PRs differently, map its labels into the same sections rather
  than renaming them; create any label the template names that the repo lacks only if the PR says so.
- Met when `.github/release.yml` (or `.yaml`) has a `changelog:` with at least one category.

## edge
title: Edge contract
fix: pr
after: release

An `[edge]` table in `.preview/preview.toml` that names, for each service the preview's compose file builds, the
image the release workflow pushes, without a tag:

    [edge]
    backend = "ghcr.io/<owner>/<image>"
    frontend = "ghcr.io/<owner>/<other-image>"

The server's edge copy then runs those images' `:edge` tag with the preview's compose file (the e2e service left
out), keeps its data, pulls `:edge` as it moves and goes back to the last good images when new ones fail the health
check. So the compose file must work with the released images as they are: settings come from the environment at
run time, not from build arguments, and the seed (if any) must ship in the image. Read the release workflow for the
image names; a service built twice from the same Dockerfile (like a helper) names the same image.
Then the owner sets `edge_ports` for the repo in `repos.toml` to start its edge copy.
- Met when `.preview/preview.toml` has an `[edge]` table.
