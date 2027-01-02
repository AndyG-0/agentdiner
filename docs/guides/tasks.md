# Tasks

## Adding a task (from your phone)

GitHub app or mobile web → your queue repo → **New issue** → pick **Code task**, **Plan**, **Research task** or
**New project**.
The form sets `ready` and the type label. The next run inside the burn window picks it up.
With tasks on the server, use **New task** on the [dashboard](dashboard.md#the-task-pages) instead: the same forms.
Plain issues work too: add the `ready` and `code`/`plan`/`research` labels, and put a line `repo: owner/name` in the body.

Good tasks are specific: what to change, where, and how you'll know it's done. A vague issue usually comes
back `blocked` with a question, which costs one round trip.

## Plans

For larger work, have a plan made first. A **Plan** task reads the repo (read-only) and posts how it would do the work:
the approach, the files to change, the steps and how to check them. It changes nothing.

1. Read the plan. To change it, say what on the task and, on the dashboard, press **Continue**. On GitHub the comment
   alone is enough. You get a complete new version.
2. Approve it. On the dashboard, press **Approve plan**, or **Approve and run now**; you choose the kind of work and the
   model there. On GitHub, add the `approve-plan` label. The type labels of the plan (`bug`, `security`, `chore`) go along.
3. The runner files a code task with the plan as its text, queues it, and closes the plan with a link to it.

Approving makes the plan your instruction to the next agent, so read it as if you had written it. You approve exactly the
version you saw: the button is refused if a newer one came in, and the label if you added it before the newest version or
commented after it. HTML comments and invisible characters in a plan are made visible or taken out. A plan waits as long
as it takes; it is never closed as answered. One over 40,000 characters can't be approved: ask for a shorter one, or split
the work.

## Labels

| Label | Meaning |
|---|---|
| `ready` | Waiting to run. On an issue in `review` or `blocked`, adding it asks for more work from where things stand: see [Continuing an issue](#continuing-an-issue). |
| `in-progress` | The runner is on it. |
| `review` | A PR is open, or the answer is posted. Comment on the PR or the issue, or add `ready`, to have the bot work on it again (see [PR follow-ups](pull-requests.md#pr-follow-ups)). The bot closes it for you: see [When an issue closes](#when-an-issue-closes). |
| `blocked` | Read the last comment and reply on the issue (or on its PR): the reply alone starts the next attempt. Only your comments go into it. Adding `ready` works too, without a comment. |
| `done` | Set by the bot when it closes the issue: its PR was merged, the work was already done, or its answer got no reply. To start again, reopen it and replace `done` with `ready`. |
| `code` / `plan` / `research` / `new-repo` | Task type. Research never commits; its answer goes in a comment. Plan: see [Plans](#plans). New project: see [New repos](../getting-started/add-a-repo.md#new-project-repos). |
| **`run-now`** | **Run it at the next timer fire (within 15 min), even outside the burn window.** Works alone or with `ready`; on a `proposed` issue it also approves it. It uses this week's capacity right away. Added during a pause, it [overrides the pause](pausing.md#run-one-task-during-a-pause) for this issue; added before, it waits. Usage-limit cooldowns still apply. |
| `allow-workflows` | Lets this issue, and follow-ups on its PR, change `.github/workflows/` (only if you add it). Not needed on repos with `allow_workflows = true`. The change is still held for `approve-workflows`. |
| `cli:<name>` | The agent CLI for this issue's runs, such as `cli:claude` (only if you add it): see [Several agent CLIs](../reference/agent-clis.md). |
| `runner:<name>` | The only runner that may work on this issue, such as `runner:big-pc`, or `runner:local` for the server itself (only if you add it). The issue waits while that runner is away: see [More runners](more-runners.md). |
| `model:opus` / `model:sonnet` | The model for this issue's runs, instead of the configured one (only if you add it): see [Which model runs what](../reference/configuration.md#which-model-runs-what). |
| `workflow-review` | Set by the runner: a workflow change is held, not pushed. Review the diff in the last comment. |
| `approve-workflows` | You add it to push exactly the held commit. Nothing else is needed. The agent does not run again, so this also works outside the burn window and during a usage-limit cooldown. While everything is [paused](pausing.md#what-a-pause-still-does), none is pushed. With a `PAUSE` file without `mode: stop`, only one for a PR that is already open. |
| `approve-plan` | You add it to a finished plan: the runner files and queues a code task with it. See [Plans](#plans). |
| `proposed` | Filed by the bot (from maintenance or the dream). Comment on it to ask questions: the bot answers within about 15 minutes, even outside the burn window, without starting the work. To approve it, add `ready` (runs in the window) or `run-now` (runs now). Or close it. Low-risk ones get `ready` by themselves: see [Proposals](#proposals). |
| `needs-user` | A proposal only you can carry out (a GitHub setting, deleting branches, a key). It says what to do. Close it when it's done. |
| `maintenance` / `dream` | Where a `proposed` issue came from. |
| `security` / `bug` / `chore` | Its group in the queue: see [Repo priority](#repo-priority). `security` and `bug` also go ahead while the repo's standards uplift is pending. |
| `memory` | A bot PR against `memory/`. Merging it adds the lessons to every future prompt. |

Every queue issue the bot works on also gets one **status** comment, edited in place: queued, worked on, PR opened,
checks, ready for you, merged. It shows where the work is without opening the PR.

**Labels on the bot's PRs** (in the project repos; the runner creates them there):

| Label | Meaning |
|---|---|
| `agentdiner` | Opened by this bot, so it is easy to tell apart from Dependabot and your own PRs in the PR list. Filter with `label:agentdiner`. |
| `cq:issue` / `cq:maint` | Where it came from: a queue issue, or a maintenance item (`MAINTENANCE.md`). |
| `cq:testing` | Not ready yet: tests, CI, the independent review or the e2e run are still going, or a failure is still being fixed automatically. |
| `review` | Ready for you: everything on the [Confidence comment](pull-requests.md#the-confidence-comment-and-the-independent-review) passed, e2e included. |
| `blocked` | Needs you: a check failed and the automatic fixes are used up, or it can't fix it by itself. |
| `cq:e2e-stuck` | Everything else passed, but the preview's e2e tests couldn't run and no e2e job in GitHub Actions covers the commit (server side, after one automatic retry). Check the preview comment; add `preview` to try again. |
| `preview` | **You add it** to bring the PR's preview back after it was stopped, and keep it running while the label is on (see [Previews](previews.md)). |
| `risk:low` / `risk:med` / `risk:high` | How closely to read it (see [Reviewing fast](pull-requests.md#reviewing-fast)). Filter with `label:risk:low label:review` for quick merges. |
| `cq:hold` | **You add it** so the PR is never merged automatically. |

A draft PR keeps its last state label.

## Continuing an issue

Add `ready` to an issue in `review` or `blocked`; you don't need to remove the old label. The bot goes on from the current
state and reads your comments on the issue and on the PR:

| The issue has… | What `ready` does |
|---|---|
| an open PR | More commits on that PR and branch, also if it is a draft or the bot had given up on it. Failed checks, conflicts and high review findings are fixed in the same run. |
| a commit held for workflow review | Works on from that commit. To push it as it is, add `approve-workflows` instead. |
| commits from a run that failed or was interrupted | Works on from those commits (kept for 7 days). Only commits count, not unsaved edits. Commits that touched an environment file, or a workflow file when the issue may not change workflows, are left out. |
| none of these (an answer, or a merged or closed PR) | A new run, with the earlier comments. |

- With an open PR it doesn't wait for the burn window. Without one it does; `run-now` only skips that wait. `run-now`
  alone asks for nothing new.
- A `ready` that was added before the `review` or `blocked` label doesn't count.
- Your PR is never thrown away for this. The bot closes one only if it finds the approach isn't worth building on; it
  says why, keeps the branch, and starts again on a new one.

## Running something right now

- **One task:** add `run-now` (with or without `ready`). It starts within about 15 minutes.
- **The whole queue, outside the window:** commit a `BURN_NOW` file to `main` containing `until: YYYY-MM-DD`.
- **Immediately, from the server:** `run-queue.sh --once --task <N> --ignore-window`.

## Repo priority

`priority` in `repos.toml` ranks the repos: 1 goes first, 99 last, and 50 is the default. Repos with the same number
share a tier. To re-rank, edit the numbers on `main`; the next task uses them.

| Work | Order |
|---|---|
| `ready` issues | `run-now`, then by group (below), then priority, then the oldest |
| [PR follow-ups](pull-requests.md#pr-follow-ups) | `run-now`, then your feedback, then CI failures and conflicts, then independent reviews; by priority within each |
| Maintenance | Priority, then the most overdue |

The groups, first to last. A group beats repo priority: a security fix for a P90 repo runs before a bug fix for a P1 repo.

| Group | Which issues |
|---|---|
| Standards uplifts | The bot's "Standards uplift" issues, once `ready`, together with the uplift PR runs ([Standards](standards.md)). They skip the open-PR cap. |
| Security | Label `security` |
| Bugs | Label `bug` |
| Features | Everything else, also `plan`, `research`, `new-repo` and `release` |
| Maintenance | Label `chore`. Not `maintenance`, which only says that a maintenance run found it. |

With labels from several groups, the first group counts. The bot labels its own proposals; add the label yourself on
issues you write.

- The steps themselves don't change: any repo's follow-up still comes before a new issue (only a `run-now` issue goes
  ahead of follow-ups on PRs whose issue isn't `run-now`), and any `ready` issue before
  maintenance.
- It is strict: a low-priority repo's issues wait until no higher-priority issue can run. A repo at its open-PR cap
  (`max_open_prs_per_repo_issues`) is passed over, so the next repo gets its turn. To jump the line, add `run-now`.
- `run-queue.sh --dry-run` lists the ready issues and due maintenance in this order.

## Comments on queue issues

This is for issues on GitHub. On the dashboard's task pages the agent answers you directly, see
[Talking about a task](dashboard.md#talking-about-a-task). With `[chat] enabled = false`, a comment there works as described here.

A comment from you on an open queue issue labelled `review` or `blocked` counts as new if it comes after the bot's
last comment there. What happens depends on the issue:

| The issue… | What your comment does |
|---|---|
| has an open bot PR | Feedback on that PR (same branch, new commits), see [PR follow-ups](pull-requests.md#pr-follow-ups) |
| has no open PR: a research answer, a plan, a `needs_input` question, a PR you merged or closed, "no changes needed" | The issue **runs again** with your comments as the newest instruction, as if relabelled `ready`. Code changes go on a new branch and PR. |
| is `proposed` (filed by the bot, not approved yet) | Answered at the next timer fire, **even outside the burn window** (only PAUSE and cooldowns hold it back). A **read-only discussion**: the bot answers your questions on the issue, and writes out a revised proposal if you asked for changes. It never commits, never changes labels and never starts the work. **You approve it by adding `ready` or `run-now`.** |

So you can ask a follow-up question on a research answer, reply to "I need input", or question a proposal,
without touching labels.
Comments on closed issues are ignored, and a "thanks" on an open one costs a short run. With a draft PR, the issue
is left alone too. Turn this off with `issue_comments = false`.

## Proposals

The bot rates each issue it proposes, and that decides who has to look at it:

| Proposal | What happens |
|---|---|
| **Low risk** | Gets `ready` straight away and runs in the burn window. Remove `ready` or close it to stop it. |
| **Medium or high risk** | Stays `proposed` until you add `ready` or `run-now`. |
| **Something only you can do** | Labelled `needs-user`, with the steps. |

The bot also gives each one a type, which becomes its `security`, `bug` or `chore` label (none for a feature) and sets
its [place in the queue](#repo-priority). Findings from `security-scan` are always `security`.

The runner doesn't take the bot's word for "low". A proposal still waits for you, and says why, if:

- it comes from `security-scan`, or its title mentions security, sign-in, secrets, migrations, workflows, deployment
  or a major upgrade;
- it mentions a file that would make a PR high risk (`.github/`, migrations, auth, Dockerfiles, compose, `.preview/`);
- it has no enabled repo from `repos.toml`;
- it comes from work that was itself queued without you, so the bot can't keep giving itself work.

**Stale proposals close.** One still `proposed` (not approved, no `needs-user`) that nobody commented on, labelled or
edited for `[issues] proposal_expire_days` (21) is closed with a comment. Reopen it and add `ready` to bring it back.

**Keeping the backlog small.** No proposal is filed for a repo that already has `max_open_proposals_per_repo` (10)
open proposals still to work (ones in `review` or `needs-user` don't count), and report-only maintenance items wait
for that repo until it drops below. `security-scan` is exempt. A proposal whose title says the same as an open queue
issue for the same repo is not filed, and maintenance prompts list the repo's open issues so they aren't proposed
again. When a run for a task or PR proposes something, its comment there lists what was filed and what wasn't, and why.

**Asking for one.** Write "add this as a proposal" in a comment on a task or PR. What you ask for this way is filed even
when the repo is at the limit (duplicates still aren't), and it always waits for you, also when it is low risk. The
runner checks that the run answers a new comment of yours. Chat replies can't file proposals.

**Bundles.** When the runner starts a ready bot proposal, it adds up to `[bundle] max_issues` - 1 (9) more ready
proposals for the same repo and [group](#repo-priority) to the same run: one branch, one PR, one review and one merge instead of ten. The agent
makes one commit per issue and leaves out any issue that turns out bigger, riskier or in conflict with the others,
saying so in the PR. Each bundled issue gets a comment, goes to `review` with the PR link, and closes when that PR
merges. If the run fails, they go back to `ready` and each runs on its own next time (`state/no-bundle.json`). Only
plain code proposals are bundled: never an issue you wrote, `run-now`, `allow-workflows`, or a proposal that mentions
anything the auto-queue check counts as risky (auth, secrets, migrations, workflows, Dockerfiles, ...). The bundled
PR gets the usual risk rating, so a big one is less likely to auto-merge.

The resulting PR goes through every usual check. A proposal without a rating waits
for you. `[issues] auto_ready = false` in `config.toml` makes them all wait, including ones already queued.

## When an issue closes

The bot checks at the start and end of every run, and between tasks once 15 minutes have passed (`sync_minutes`). A
task that is running is never interrupted, so a merge during a long task is noticed when that task ends.

It closes queue issues itself (as "completed", with the `done` label and a comment saying why) when:

- **Its PR is merged.** If you commented on the issue after the merge, it isn't closed: your comment is the next
  instruction.
- **Another merged PR already fixed it**, for example a duplicate's PR or one you wrote. Once a day per repo, if PRs
  were merged since the last check, the `fixed-issues` maintenance item compares them with the open `proposed`, `ready`
  and `blocked` issues filed before the merge, and confirms each match in the current code. The closing comment names
  the PR and the evidence. It runs before `ready` issues, so no run is spent on work that is already done. It
  skips `needs-user` and research issues, ones with a bot PR of their own, ones you commented on after the merge, and
  ones you reopened.
- **A run finds it is already done.** The bot checks everything the issue asks for on the default branch, makes no
  changes, and closes the issue with the evidence. It stays in `review` if part is missing, the bot isn't sure, you
  commented during the run, or it has an open PR.
- **It was answered with no PR** (research, or no changes for another reason) and you haven't replied for
  `auto_close_days` (7). A plan stays open until you approve or close it.

When **its PR is closed without merging**, the issue goes to `blocked` with a comment, and is never closed for you.
Reply with what to change, or close it yourself. Settings: `[issues]` in `config.toml` (`close_on_merge`, `close_fixed`,
`close_already_done`, `auto_close_days`, where 0 turns it off, and `status_comment`). To reopen a closed issue, reopen
it and replace `done` with `ready`.

State per PR lives in `state/followups.json`. Deleting an entry makes the runner look at that PR afresh (it may
act on older comments again).

If a file in `state/` is damaged, for example after a full disk, the runner goes on as if it were empty. `runner.log` then
says `state/<name> is damaged`, and the old content is kept next to it as `<name>.corrupt`. For `followups.json` the
runner may act on older comments again: press **Pause** on the dashboard, wait until the current task is done,
repair the copy, put it back as `followups.json` and press **Resume**.
