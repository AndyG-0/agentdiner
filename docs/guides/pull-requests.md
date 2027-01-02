# Pull requests

## Who made it

The end of a PR's description says which CLI and model made it. The bot's comment after a follow-up and the independent
review say the same of their own run, as each can use another one. The dashboard's page of a PR lists all its runs.

## PR follow-ups

Opening a PR isn't the end of a task. On every run the runner checks the bot's open PRs (in `repos.toml` repos and the
bot's own repos), and starts a **follow-up** on the PR's existing branch when:

| Trigger | What the agent gets | Budget |
|---|---|---|
| **You comment or review** (comment, inline comment, "request changes"; an approval doesn't count) | Your new comments, with file and line for inline ones | Every new round of feedback. It also starts the counts of automatic fixes again, and takes open review findings along. |
| **You comment on the queue issue** while it is `review` or `blocked` and its PR is open | Same as a PR comment. The bot also answers on the issue with a link to its PR reply. | Same as PR feedback |
| **You add `ready`** to the queue issue | The task, all your comments, and any of the problems below | Every time. It also starts the counts of automatic fixes again. See [Continuing an issue](tasks.md#continuing-an-issue). |
| **CI fails** on the PR's latest commit, once every check has finished | Which checks failed, and the end of each GitHub Actions job log (`<untrusted>`) | Once per commit, and 2 fixes for each check (see [the limits](#limits-for-automatic-fixes)) |
| **Merge conflicts** with the base branch | An instruction to merge the base branch in (never rebase) | Once per commit, 2 fixes |
| **The independent review** has findings, of any severity in `[review] fix_severities` (default: all) | All of them (`<untrusted>`: the reviewer read PR code) | 2 fixes for each finding. See [the review](#the-confidence-comment-and-the-independent-review). |
| **Coverage** is below the repo's floor, or dropped more than `coverage_max_drop` | The numbers, the floor and the base | Once per commit, 2 fixes |

What happens next:

- The agent commits on top of the PR branch. The runner checks that the old head is still an ancestor (no rewritten
  history), applies the workflow-file rule and the clean test re-run, then pushes without force. A follow-up that
  changes workflows is held on the PR's queue issue first, and goes to the same PR once you add `approve-workflows`.
- It replies on the PR saying what it changed, or why it didn't, and asks you to review again if you left feedback. A
  question gets an answer and no commits.
- If it can't reproduce a CI failure (e2e, Docker and the like aren't in the container), it says so on the PR
  instead of guessing.
- The queue issue moves `in-progress` → `review` (or `blocked`), as with the first run.

### Limits for automatic fixes

| Limit | Default | Counts |
|---|---|---|
| `[followup] max_auto_attempts` | 2 | Fixes for **one item**: one CI check, the merge conflicts, the coverage, or one review finding. A finding that is reported again keeps its count. An item that was solved starts at 0 if it comes back. |
| `[followup] max_total_attempts` | 10 | Fixes for **the whole PR**. One follow-up counts once, even if it works on several items. |

- **What is used** is in the "Automatic fixes" row of the Confidence comment and of the dashboard's PR page, for example
  "3 of 10 used on this PR (CI `lint` 2 of 2, 1 review finding(s) 1 of 2)".
- **When a limit is reached**, both say which one, and what you can do. The bot also comments once ("I'm stopping here").
  If something that is left holds the PR up (CI, conflicts, coverage, a high finding), its queue issue goes `blocked`.
  Other items that still have fixes left go on.
- **To go on:** comment on the PR, with guidance if you can, or add `ready` to its issue. Both counts then start again.
  On a **draft**, comment and then mark it ready for review: the bot leaves drafts alone. Or push a fix yourself.
  If only medium and low findings are left, you can also merge the PR as it is.

Controls:

- **Stop follow-ups on one PR:** convert it to a draft. Mark it ready for review again, or add `ready` to its issue, to resume.
- **Outside the burn window:** follow-ups and reviews on open PRs run at any time, all week. Only new tasks, maintenance
  and re-runs of issues without an open PR wait for the window. To limit what this uses, set `reserve_pct` in `[cli.claude.window]`:
  above it, only `run-now` work goes on.
- **Turn parts off:** `[followup]` in `config.toml` (`feedback`, `ci`, `conflicts`, `max_auto_attempts`,
  `max_total_attempts`, `enabled`).
- **One PR now, from the server:** `run-queue.sh --pr octo-owner/<repo>#<n> --ignore-window`. Add `--no-publish` to try it
  without writing to GitHub.

## The Confidence comment and the independent review

Every open bot PR carries one **Confidence** comment, edited in place at the start and end of each run. It has one row
per gate: the clean test re-run, the diff policy (environment files, workflows), coverage, GitHub CI, merge
conflicts, the preview and its e2e tests, the independent review, the security scan, and how many automatic fixes
are used. The headline says what's
missing: "All green", "Waiting on …" or "Not ready: …". ➖ means a gate doesn't apply, for example a commit you
pushed yourself. The goal: all green, plus the preview looks right, is enough to merge from the phone.

Under the headline are the PR's **risk** and the reviewer's **brief** (see [Reviewing fast](#reviewing-fast)).

The **independent review** is a second agent run (by the same CLI, unless
[you choose another](../reference/agent-clis.md)), with a fresh context, on each commit the runner pushes. It reads
the issue, the diff, the repo's `CLAUDE.md` and `memory/`, may run the tests, and can't commit (anything it commits
is thrown away). It skips diffs that only touch docs and images, and has a lower turn cap (`[review]` in
`config.toml`). Its findings are posted as one PR review, and **every one gets an answer** (or only the severities in
`[review] fix_severities`; the others are just listed):

1. A follow-up fixes each finding, or refuses it with a reason. The answers are in its PR comment.
2. The review runs again, on the new commit or, if nothing was changed, on the same one. It checks the fixes and the
   reasons: a finding is settled, or reported again.
3. This repeats until a review is clean, or until [the fixes are used up](#limits-for-automatic-fixes): 2 for each
   finding, 10 for the PR. The last fix is reviewed too. After the first one, a new low finding is only listed and starts
   no fix by itself, so a reviewer that always finds one more small thing can't use them all up.

What is left then depends on the severity:

- **High** (a reachable security hole, data loss, broken auth, an unasked-for breaking change, weakened tests): the PR
  becomes a **draft** with a "needs your call" comment. To overrule it, mark the PR ready for review again. To have
  it fixed, comment with guidance first and then mark it ready, or add `ready` to its issue.
- **Medium and low:** they stay listed in the review, and the PR is ready for you.

If the follow-up itself fails (its tests fail, or it has a question), the PR waits for your reply. Until the findings
are answered and checked, the PR stays `cq:testing` and never merges by itself.

- **Security findings on a public repo:** the PR review shows only their severity. The details go to the PR's queue
  issue, or a new issue in the private queue repo.

**The security scan** runs first, in the agent image with no network and a read-only checkout: Semgrep (pinned
rules baked into the image) and Bandit, on the changed files. Only findings on changed lines count. Semgrep's
`audit` rules (patterns to look at, not bugs) and other low ones are only counted. The reviewer gets the rest and
confirms or dismisses each one, with a reason. A high finding nobody dismissed counts like a review high, and a
dismissed one is listed in the review, so you can disagree. `[review] scan` turns it off.

**Coverage:** a repo with a `coverage_cmd` in `repos.toml` measures coverage in the clean test re-run: after
`test_cmd`, in the same container. It prints `coverage <name>: <pct>` lines, usually through `cq-coverage
name=path/to/report`, which reads Cobertura XML, `lcov.info` and `coverage-summary.json`. The base branch is
measured once per base commit (`state/coverage.json`), so the comment shows the change. A failing `coverage_cmd`
never fails the tests; the row shows ❔. Below `coverage_floor`, or more than `coverage_max_drop` points down,
a follow-up adds tests.

A review never runs on a draft. It runs before new work and doesn't wait for the burn window, like every follow-up
(but never past `reserve_pct`, except for `run-now` issues). Records: `state/gates.json` (the commits the runner pushed), and `state/followups.json` (`review`) and
`state/confidence.json` (the comment ids).

## Reviewing fast

The goal: you read closely only what's risky, and the rest takes a minute or merges itself.

- **Risk** on every bot PR, as a `risk:*` label and the first line of the Confidence comment, with the reasons.
    It comes from facts, not opinion:
    - **High:** auth, sessions, secrets, migrations, CI workflows, Dockerfiles, compose, infra or `.preview/`, or
        over 800 changed lines outside lock files, or a high finding from the review or the security scan.
    - **Medium:** a dependency manifest, over 250 lines or 20 files, code changed with no test changed, or
        medium review findings. Also over 800 lines when it is the lock files that make it that long.
    - **Low:** docs, tests or lock files only, or a small code change with tests.

    The reviewer also rates it and can raise the level, never lower it.

- **The review brief**, in the Confidence comment: what changed in up to 3 bullets, the 1 to 3 places worth your
  look (linked to the line), and what nobody checked. The gates table under it says what was verified.
- **Auto-merge, by kind of work.** `[automerge.levels]` in `config.toml` sets a level for every repo:

    | Key | PRs from | Now |
    |---|---|---|
    | `features` | issues you wrote, or approved from anyone but the bot | `off` |
    | `bugs` | the same, with the `bug` label (add it yourself: the issue form doesn't) | `low` |
    | `proposals` | issues the bot filed itself, bundles included | `low` |
    | `maintenance` | maintenance items without their own line | `medium` |
    | an item id, e.g. `deps-dependabot`, `deps-audit` | that `mode: pr` item of `MAINTENANCE.md` | `medium` |
    | `memory` | the bot's lessons (see [Memory](memory.md)) | `low` |

    In `repos.toml`, `auto_merge = { features = "low" }` overrides only the kinds it names, and `auto_merge = "low"`
    covers every PR of that repo. The repo goes before the global levels, so its `maintenance = "off"` also stops its
    dependency PRs. Repos in the bot's own namespace never auto-merge. The Confidence comment names the setting that
    held a PR back. PRs left to you still count toward the cap on open PRs below.

    The levels: `"off"`; `"trivial"` merges docs, tests or lock file-only PRs; `"low"` merges any low-risk
    PR; `"medium"` (or `"med"`) also merges medium-risk PRs and accepts medium review findings; `"high"` merges any
    risk level. A high finding from the review never merges (if it can't be settled, the PR becomes a draft), and riskier
    PRs wait longer (`quiet_hours_medium` and `quiet_hours_high`, by default 2x and 3x `quiet_hours`). A PR merges only
    when:

    - it is all green, e2e included;
    - it has a clean independent review of its head commit (docs-only PRs skip the review, but never for `memory/`);
    - it was pushed by the runner;
    - it doesn't change `runner/`, `prompts/`, `scripts/`, `.github/`, `config.toml`, `repos.toml` or `MAINTENANCE.md`
        in agentdiner or in your queue repo: merging those changes the runner itself, so you always do it;
    - it doesn't change your queue repo's `memory/`, unless it is the memory PR and changes only lessons;
    - it has stayed unchanged, with no comment from you, for `[automerge] quiet_hours` (24; 48 for medium, 72 for high;
        `quiet_hours_memory`, 4, for the memory PR).

    The Confidence comment says when it will merge. `cq:hold`, a comment or making it a draft stops it. It merges
    with `--match-head-commit`, and says so on the PR; the queue issue then closes as usual.

- **A cap on open PRs:** a `ready` code issue waits while its repo has `max_open_prs_per_repo_issues` (4) open bot
  PRs. Merging or closing one lets the next start. `run-now` skips the cap, and research and plans aren't capped.
- **Grouped dependency updates:** `deps-dependabot` runs weekly and combines the open Dependabot PRs (up to 10)
  into one bot PR, listing the ones it supersedes. It leaves out GitHub Actions bumps, because a maintenance run may
  not change workflows: merge those Dependabot PRs yourself.
- **The digest:** one pinned queue issue, labelled `digest`, lists every bot PR by what it needs from you:
    - **Needs you:** blocked, e2e stuck or drafts.
    - **Ready for review:** lowest risk first, with when each would merge itself.
    - **Still testing.**
    - **Waiting for the cap:** the queue issues held back by it.
    - **Proposals waiting for you:** every bot proposal not yet approved, grouped by repo (up to 15 each), each with a
        checkbox. **Tick one to queue it.** Tick a repo's last box ("close the proposals above that I didn't tick") to
        close that repo's unticked ones. Ticking works from the GitHub mobile app. The runner acts on it at its next run,
        but only when the digest's latest edit is yours (checked with GitHub's `editor` field, not the body text) and newer
        than the last edit it handled. Someone else's edit, or the bot's own, does nothing. An approval is recorded with a
        hash of the proposal's text (`state/digest-approved.json`), like a `ready` label you added, so editing the
        proposal afterwards cancels it.

    It is edited every run. Once a day after `[digest] hour` (8, in the time zone of the weekly `reset`), it gets a short
    comment if the list changed, so GitHub notifies you, by email if you have that on. Records:
    `state/automerge.json`, `state/digest.json`, `state/capped.json`.
