# Manual

How to use and run it.

A queue of tasks that a coding agent (Claude Code, unless you [set up another](#several-agent-clis)) works through
unattended on your server. By default it starts new work only in the **last 48 hours before your weekly usage reset**,
so leftover subscription capacity isn't wasted. When the queue is empty, the runner falls back to rotating
maintenance (`MAINTENANCE.md`). When that is done too, it runs a weekly reflective "dream" pass.

**Output is only `agent/*` branches, PRs, comments and `proposed` issues. The owner merges, except PRs within
the risk level set for their kind of work, which [merge themselves](#reviewing-fast).**

Contents: [How it works](#how-it-works) · [Safety model](#safety-model) · [Using it](#using-it) ·
[PR follow-ups](#pr-follow-ups) · [Maintenance and dream](#maintenance-and-dream) · [Memory](#memory) · [Previews](#previews) · [Dashboard](#dashboard) · [Logs](#reading-logs) · [Configuration](#configuration) ·
[Operating it](#operating-it) · [Server setup](#server-setup-one-time) · [New repos](#new-project-repos) ·
[Changing agentdiner](#changes-to-agentdiner-itself) ·
[Open questions](#spikes-things-the-docs-dont-settle)

---

## How it works

```
 phone / laptop                     server (claude-runner user)                       GitHub
 ──────────────                     ───────────────────────────                       ──────
 file issue ──► octo-owner/my-queue     ◄── git pull ── run-queue.sh ◄── systemd timer (every 15 min)
                                                         │
                                                    runner.py (holds the bot token)
                                                         │ 1. gate   2. pick   3. clone into work/
                                                         ▼
                                              podman: claude -p  (no GitHub creds,
                                              only /work, /out, /cfg mounted)
                                                         │ commits locally, writes /out/result.json
                                                         ▼
                                                    runner.py  4. classify  5. check diff
                                                               6. re-run tests in a clean container
                                                               7. publish ──────────────────────► PR on agent/* branch,
                                                                                                    issue comment + label,
                                                                                                    RUN_LOG on runner-data
```

**Pieces**

| Piece | Where | What it does |
|---|---|---|
| Queue | A database on the server, or issues in your private queue repo (see [Where tasks live](#where-tasks-live)) | One task per entry, called an issue in this manual. Labels carry the state. |
| Settings, allowlist, memory | `main` of your private queue repo (the *instance*), in `queue/` on the server | Edited by the owner on GitHub. The server pulls before every run and between tasks. |
| Code, prompts, default maintenance items and standards | agentdiner, in `app/` on the server | The same for everyone. It follows `main` or a release channel (see [Changes to the code](#changes-to-agentdiner-itself)). |
| Run history | `runner-data` branch | `RUN_LOG.md`, long research write-ups (`research/`), dream journals (`dreams/`). |
| Runner | `runner/bin/runner.py` | Stdlib only. It makes every decision and every GitHub write. |
| Task store | `runner/bin/tasks.py` | Every read and change of a task, in one place: GitHub issues, or a database on the server (see [Where tasks live](#where-tasks-live)). The runner loads it. |
| Metrics | `runner/bin/metrics.py`, `tool_problems.py`, `dashboard_metrics.py` | What every run used and got done (see [Metrics](#metrics)). The runner loads the first two; the third works out what the dashboard's page shows. |
| CLI adapters | `runner/bin/clis/` | How the runner starts an agent CLI and reads its output. Claude Code, and experimental ones for agy, Codex and OpenCode. |
| Agent | `runner/container/` | A Podman image with a pinned Claude Code version. Disposable, one container per task. |
| Schedule | `runner/systemd/` | A user timer every 15 min, all week. Each fire exits within seconds unless there is work. |

**One run, step by step**

1. **Gate.** Stop if a cooldown from a usage limit is active. If a `PAUSE` file exists, start no new task: run only the
   issues you gave `run-now` [since the pause began](#run-one-task-during-a-pause) and the work on open PRs, then stop.
   With `mode: stop` in the file, open PRs [wait too](#stopping-it-kill-switches).
   Then check the **window**: inside the last 48 h before the reset, everything runs. Outside it, only
   issues labelled `run-now` and the work on open PRs run.
2. **Lock.** `flock` on `state/lane-local.lock`, so runs never overlap. A second run exits at once. Each run also shares
   `state/lock`, which an update, a rollback or a move of the tasks needs for itself. With
   [more runners](#more-runners), each has a run of its own next to this one (`runner.py --lane NAME`). What each works on
   is in `state/claims.json`, and two never work on the same repo at once.
3. **Recover.** An issue left `in-progress` by a crash or reboot is marked `blocked` with a comment. It is not retried.
   What another runner worked on when it went away goes back to `ready` instead; after two such losses, that runner
   doesn't get the task again unless you chose it for the task.
4. **Pick**, deterministically: [follow-ups](#pr-follow-ups) on the open PRs of `run-now` issues first (your review
   feedback, failed CI, merge conflicts), then `run-now` issues, then follow-ups on the bot's other open PRs,
   then new work: standards uplifts, then `ready` issues (security, bugs, features, maintenance), then due maintenance
   items, then the dream (if due). Finishing an open PR comes before starting new work. Within each step and group, the
   repo with the best [priority](#repo-priority) goes first, then the oldest or most overdue. Issues count only if the owner wrote them or relabelled them `ready`.
5. **Run the agent** in a fresh clone on a pre-created `agent/<n>-<slug>` branch, with a 90-minute timeout
   and a 150-turn cap. Never for an issue that already has an open bot PR (checked against GitHub right before
   the run): more work on it goes on that PR as a follow-up, not into a second PR.
6. **Check.** Classify the result as done, needs_input, failed, timeout or usage_limit. Reject diffs to
   `.github/workflows/` unless allowed; hold allowed ones for approval of the exact commit. Re-run `test_cmd` from `repos.toml` in a clean container without a network.
7. **Publish.**
   - Push only the `agent/*` branch, then open a PR with the owner as reviewer and assignee, comment on the
     issue and set its label. The PR starts with **How to test this** (the agent's `test_plan`), and with a
     **Startup or setup may have changed** banner when it touches a Containerfile, compose file, `.env.example`,
     Makefile, `dev.sh`, `.preview/` or migrations.
   - Research answers and plans go in a comment.
   - Each run adds a row to `RUN_LOG.md`.
8. **Loop.** `git pull` the config, then go back to step 1. The run stops when there's no more work,
   a usage limit is hit, or a PAUSE appears. It also stops when the pull changed `runner.py`, since the run would
   keep using the old code; the next timer fire starts on the new version.

**When a Claude usage limit is hit**, the issue goes back to `ready`, and the runner writes
`state/cooldown.json` and stops:
- **5-hour session limit:** waits until that limit resets, as Claude Code last reported it (or 60 minutes if the reset
  time is unknown).
- **Weekly limit:** waits until the weekly reset.

During a cooldown nothing that runs Claude starts, not even `run-now`. The review digest says so at the top, with
the time it ends. Syncing with GitHub and pushing workflow changes you approved go on, as neither uses Claude.

The timer keeps firing, and the next run after the cooldown carries on. So inside the window it works
through one session allotment after another until the queue is empty or the weekly limit is reached.
**It does not check remaining capacity before starting**: Claude Code has no headless usage query.
`reserve_pct` can stop it early only if spike S2 shows the usage numbers can be captured.

### Burning one session

**Burn this session** on the [dashboard](#dashboard) uses up what is left of the current 5-hour session and starts no
other, for example before a night away or while the queue is paused. It is shown while the queue is paused or the burn
window is closed.

- Tasks run in the usual order, whatever the window and both `PAUSE` files say. `reserve_pct`, the PR limits and every
  approval still apply. Chat replies stay paused during a pause.
- **When the session resets**, no new task starts. One that is running then finishes, on the next session's usage.
- **When the session limit cuts a task off**, only that task goes on after the reset, and then the burn is over. The agent
  carries on in the same Claude session, with its files as they were. It starts over on its commits instead if you
  changed the task or commented meanwhile, or if the session can't be loaded. If it hits a limit again, it goes back to
  the normal queue. Independent reviews and answers on proposals always start over from the normal queue.
- **When the weekly limit is hit**, the burn is over.
- If the queue is empty, the burn stays on until the reset, for follow-ups that come up meanwhile.
- **Stop burn**, **Pause** and **Stop everything** end it after the current task. A pause from before the burn applies
  again afterwards.
- If no session is active, the first task starts one, and that is the one it burns.

---

## Safety model

| Guardrail | How it is enforced |
|---|---|
| Never on a default branch | The agent container has **no GitHub credential**. `runner.py` pushes from a trusted bare mirror with an explicit refspec, and `validate_push_ref()` allows only `agent/*` and the older `claude/*` (unit-tested; the second is for follow-ups on PRs from before the project was renamed). It never force-pushes. Without GitHub Pro there is no server-side branch protection, so this check is what stands in for it. |
| Only the owner's tasks | An issue is executed only if `github.owner` wrote it or added `ready`/`run-now` last (checked via the API events, not the issue text; the bot re-adding `ready` after a usage limit doesn't count). Comments by others are dropped from the prompt. |
| Prompt injection | Third-party text (Dependabot PRs, earlier bot output, web pages) is wrapped in `<untrusted>` blocks, and the system prompt says to treat it as data. Even a successful injection can't push, comment or read the bot token. |
| Bot output can't trigger things | Every @mention in bot-posted text is broken except `@octo-owner`. That stops an "@claude" from starting a Claude workflow in one of your repos, and stops the bot pinging strangers. |
| Only allowlisted repos | `repos.toml`. An issue naming any other repo gets a "blocked, setup needed" comment. |
| No secrets or prod access | Rootless Podman. Only the task's checkout, `/out` and a read-only config dir are mounted. Real `.env` files are gitignored, so they're never in the agent's clone; deny rules cover `.env`, `.env.local`, `.env.production` and similar names, every other non-template `.env*` file found in the clone, keys, `curl`, `gh` and `git push`. Templates (`.env.example`, `.sample`, `.template`, `.dist`) are editable documentation; the runner refuses a diff that commits a real env file or adds a token-like value to a template. The runner is the `claude-runner` user, with no sudo. Inside the container the agent is the image's non-root `node` user, which `--userns=keep-id` maps to `claude-runner`. |
| Guarded only if you say so: the network | The agent, and `setup_cmd` in the clean test re-run, can use the internet **and reach your home network**. Many repos' tools (`npm`, `uv`, `python3`) can run any code, so the deny rule for `curl` is no barrier. The agent container also holds the login of the CLI it runs. Claude's is kept from that code (see below), those of the other CLIs aren't. To keep them off your home network, add the firewall rules in step 5 of the [server setup](#server-setup-one-time), or give the server its own network segment. That leaves the internet open. `[egress] mode = "block"` closes both: a run then reaches only a list of addresses, and nothing at home. See [What a run may reach](#what-a-run-may-reach). The security scan and the [tests of the clean re-run](#adding-a-repo) have no network, unless the repo sets `test_network`. |
| Planted git hooks | After the agent runs, the runner never runs git inside the agent's checkout. It fetches the branch into the mirror through a neutralised `upload-pack`. |
| Workflow files | Diffs touching `.github/workflows/` are rejected unless the repo has `allow_workflows = true` in `repos.toml` **or** the owner added `allow-workflows` to the queue issue (checked via the API events). Even then nothing is pushed straight away, because a pushed workflow runs at once. The runner pins the commit in its mirror, and posts the diff, what its workflow checks flag (see below) and the SHA with `workflow-review`. The owner's `approve-workflows`, added **after** that comment, is the one approval: the runner then pushes that commit, only if it is unchanged. Follow-ups on a PR work the same way, held on the PR's queue issue. Maintenance runs and PRs without an open queue issue can't change workflows, and a bundled run that does is split up, so each issue runs on its own. That push, and dispatching a repo's promote workflow for a `release` issue, are the only uses of the second, workflow-scoped PAT (`gh-bot-workflow.env`); the main PAT has no `workflow` scope. The checks refuse nothing: they tell the owner what to look at. What the change adds comes first in the comment, and what the file already had on the default branch is listed apart (a `write` counts as new if its job, that job's `if:` or the workflow's triggers change). They flag anything but: top-level `permissions:`; no `write` except `contents` and `packages` in a release workflow (one that runs only on `push` to the default branch or of tags, and/or `workflow_dispatch`; a dispatch workflow must guard each job with `if: github.ref == format('refs/heads/{0}', github.event.repository.default_branch)`); `workflow_dispatch` inputs only through `env:`; no `pull_request_target`/`workflow_run`/self-hosted, third-party actions pinned to a commit SHA, no secrets beyond `GITHUB_TOKEN` and the repo's `workflow_secrets`, no event text inside `${{ }}`. |
| Failing upgrades | Tests are re-run in a **clean container** before any PR. A failure means no PR. |
| Failures | One comment plus the `blocked` label, with no retry loop. |
| PR follow-ups | Only new commits on the PR's own `agent/*` branch, fast-forward only, after the clean test re-run. Each CI failure or conflict is acted on once per commit, at most `max_auto_attempts` times per item and `max_total_attempts` times per PR, and recorded *before* the agent runs, so a crash can't loop. Only your PR comments are read; CI logs are `<untrusted>`. A draft PR is left alone. |
| Self-generated work | Bot-filed issues are `proposed` and wait for the owner to relabel them `ready`, except low-risk ones, which the runner queues itself (see [Proposals](#proposals)). It trusts its own record of them (`state/auto-ready.json`), not the label, and only while the title and body are unchanged. Commenting on one only gets a read-only answer, with no labels changed. |
| Chat on a task page | The agent that answers has a fresh clone mounted read-only, no credential and no access to `state/`. It can't change a label, a file or a PR: it writes one reply, and may ask for one of three buttons (**Start work**, **Queue it**, **Close**) to be shown, or for work to start because the owner said so. It doesn't decide that: a second Claude call without tools does, and it sees only the owner's new messages and which button was shown, never the task, the repo or the reply. The runner then checks again that the message is the owner's and that the task's text is unchanged. It trusts its own record of this (`chat_starts` in `state/tasks.db`), not the label it adds. A message can never approve a workflow change, add `allow-workflows`, or merge a PR. |
| Memory | Only files on `main` under `memory/` reach the prompt. Lessons the bot proposes go into a `memory` PR. It takes effect when the owner merges it, or by itself once a separate Claude run has checked every line for planted instructions, secrets and wrong claims, and it stayed unchanged for 4 hours. `PREFERENCES.md`, and any other bot PR that touches `memory/`, always wait for the owner. Each file is capped at 6000 bytes (CI fails above it; the runner truncates). |
| Public repos | Security findings become `proposed` tasks in your private queue, never text in a public PR. |
| MCP servers | Two are built in: Context7 and Playwright, both without a login (see [MCP servers](#mcp-servers)). Any other only if the owner adds it in the dashboard. Each is only for the repos and the kind of run chosen there. Independent reviews, proposal answers, the dream and the check of the owner's words never get one. `--strict-mcp-config` is always set, so a repo's own `.mcp.json` starts nothing. Keys and logins are stored encrypted. A run gets them in a folder in memory (`/mcp-auth`) that is deleted afterwards, never in a command line, the container's environment or the config file, and the dashboard can't show them. A login's refresh token never reaches the container. **The agent itself can read what is in that folder, though**, and a local server is third-party code next to the agent: see [MCP servers](#mcp-servers). |
| Dashboard API | Changing anything needs the dashboard password. [Tokens](#the-api) for scripts only read, and only what their scopes cover; a new API route is closed to them until it is given a scope (unit-tested). |
| Server load | Container caps (`--cpus 2 --memory 4g`; a chat reply runs next to it with 1 CPU and 2 GB), plus `Nice=15`, `IOSchedulingClass=idle` and `CPUWeight=20` on the unit. |
| Claude's login | It is in the environment of the `claude` process, and commands that Claude starts don't inherit it. They can't read it from `/proc` or the process's memory either: the image makes the `claude` file runnable but not readable, and Linux then refuses that. The image build fails if the file is still readable. |
| Claude's settings | They come only from the runner. Claude ignores `.claude/settings.json` and `.claude/settings.local.json` of the repo, with their hooks, permissions and variables: it reads such files again while it runs, so a command could change them and have the login sent elsewhere. The repo's `CLAUDE.md`, rules, skills, agents and commands still count. An `AGENTS.md`, and a `CLAUDE.md` in a subfolder, count because the instructions tell the agent to read them. Skills, agents and commands have `repo:` before their name. |
| Subscription, not the API | Auth is `CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`. An `ANTHROPIC_API_KEY` in the environment or in `claude.env` is never used, because in `-p` mode it overrides the subscription. Paying by key takes [its own setting, file and daily cap](#several-agent-clis). |

---

## Using it

### Adding a task (from your phone)

GitHub app or mobile web → your queue repo → **New issue** → pick **Code task**, **Plan**, **Research task** or
**New project**.
The form sets `ready` and the type label. The next run inside the burn window picks it up.
With tasks on the server, use **New task** on the [dashboard](#the-task-pages) instead: the same forms.
Plain issues work too: add the `ready` and `code`/`plan`/`research` labels, and put a line `repo: owner/name` in the body.

Good tasks are specific: what to change, where, and how you'll know it's done. A vague issue usually comes
back `blocked` with a question, which costs one round trip.

### Plans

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

### Labels

| Label | Meaning |
|---|---|
| `ready` | Waiting to run. On an issue in `review` or `blocked`, adding it asks for more work from where things stand: see [Continuing an issue](#continuing-an-issue). |
| `in-progress` | The runner is on it. |
| `review` | A PR is open, or the answer is posted. Comment on the PR or the issue, or add `ready`, to have the bot work on it again (see [PR follow-ups](#pr-follow-ups)). The bot closes it for you: see [When an issue closes](#when-an-issue-closes). |
| `blocked` | Read the last comment and reply on the issue (or on its PR): the reply alone starts the next attempt. Only your comments go into it. Adding `ready` works too, without a comment. |
| `done` | Set by the bot when it closes the issue: its PR was merged, the work was already done, or its answer got no reply. To start again, reopen it and replace `done` with `ready`. |
| `code` / `plan` / `research` / `new-repo` | Task type. Research never commits; its answer goes in a comment. Plan: see [Plans](#plans). New project: see [New repos](#new-project-repos). |
| **`run-now`** | **Run it at the next timer fire (within 15 min), even outside the burn window.** Works alone or with `ready`; on a `proposed` issue it also approves it. It uses this week's capacity right away. Added during a pause, it [overrides the pause](#run-one-task-during-a-pause) for this issue; added before, it waits. Usage-limit cooldowns still apply. |
| `allow-workflows` | Lets this issue, and follow-ups on its PR, change `.github/workflows/` (only if you add it). Not needed on repos with `allow_workflows = true`. The change is still held for `approve-workflows`. |
| `cli:<name>` | The agent CLI for this issue's runs, such as `cli:claude` (only if you add it): see [Several agent CLIs](#several-agent-clis). |
| `runner:<name>` | The only runner that may work on this issue, such as `runner:big-pc`, or `runner:local` for the server itself (only if you add it). The issue waits while that runner is away: see [More runners](#more-runners). |
| `model:opus` / `model:sonnet` | The model for this issue's runs, instead of the configured one (only if you add it): see [Which model runs what](#which-model-runs-what). |
| `workflow-review` | Set by the runner: a workflow change is held, not pushed. Review the diff in the last comment. |
| `approve-workflows` | You add it to push exactly the held commit. Nothing else is needed. The agent does not run again, so this also works outside the burn window and during a usage-limit cooldown. During a pause, only a commit for a PR that is already open is pushed, and with `mode: stop` none. |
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
| `review` | Ready for you: everything on the [Confidence comment](#the-confidence-comment-and-the-independent-review) passed, e2e included. |
| `blocked` | Needs you: a check failed and the automatic fixes are used up, or it can't fix it by itself. |
| `cq:e2e-stuck` | Everything else passed, but the preview's e2e tests couldn't run and no e2e job in GitHub Actions covers the commit (server side, after one automatic retry). Check the preview comment; add `preview` to try again. |
| `preview` | **You add it** to bring the PR's preview back after it was stopped, and keep it running while the label is on (see [Previews](#previews)). |
| `risk:low` / `risk:med` / `risk:high` | How closely to read it (see [Reviewing fast](#reviewing-fast)). Filter with `label:risk:low label:review` for quick merges. |
| `cq:hold` | **You add it** so the PR is never merged automatically. |

A draft PR keeps its last state label.

### Continuing an issue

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

### Running something right now

- **One task:** add `run-now` (with or without `ready`). It starts within about 15 minutes.
- **The whole queue, outside the window:** commit a `BURN_NOW` file to `main` containing `until: YYYY-MM-DD`.
- **Immediately, from the server:** `run-queue.sh --once --task <N> --ignore-window`.

### Repo priority

`priority` in `repos.toml` ranks the repos: 1 goes first, 99 last, and 50 is the default. Repos with the same number
share a tier. To re-rank, edit the numbers on `main`; the next task uses them.

| Work | Order |
|---|---|
| `ready` issues | `run-now`, then by group (below), then priority, then the oldest |
| [PR follow-ups](#pr-follow-ups) | `run-now`, then your feedback, then CI failures and conflicts, then independent reviews; by priority within each |
| Maintenance | Priority, then the most overdue |

The groups, first to last. A group beats repo priority: a security fix for a P90 repo runs before a bug fix for a P1 repo.

| Group | Which issues |
|---|---|
| Standards uplifts | The bot's "Standards uplift" issues, once `ready`, together with the uplift PR runs ([Standards](#standards-one-bar-for-every-repo)). They skip the open-PR cap. |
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

### Stopping it (kill switches)

| What | Effect |
|---|---|
| **Pause** on the [dashboard](#dashboard) | Same as the local `PAUSE` file below. Also ends a [session burn](#burning-one-session). **Resume** removes the file. |
| **Stop everything** on the dashboard | Same, with `mode: stop` in the file: open PRs wait too. |
| Commit a `PAUSE` file to `main` (works from the phone; see `PAUSE.example`) | No new task starts, except one you [start with `run-now`](#run-one-task-during-a-pause), and the current one finishes. Open PRs [are still finished](#what-a-pause-still-does), unless the file has the line `mode: stop`. `until: YYYY-MM-DD` makes it expire by itself, e.g. to skip a heavy week. A session burn goes on: press **Stop burn**. |
| `touch /srv/claude-runner/PAUSE` on the server | Same, local. |
| **Stop burn** on the dashboard | Ends a session burn. The current task finishes. |
| `systemctl --user stop agentdiner` (as `claude-runner`) | Kills the run **and** the agent container immediately. That issue is marked `blocked` on the next run. |
| `systemctl --user disable --now agentdiner.timer` | Turns it off entirely. |

### What a pause still does

| | Pause | Stop everything (`mode: stop`) |
|---|---|---|
| New tasks, maintenance, re-runs, answers on proposals, chat replies | wait | wait |
| Automatic fixes, your PR comments and independent reviews, on the bot's open PRs | go on | wait |
| [Auto-merge](#reviewing-fast) of what its rules allow | goes on | waits |
| A workflow commit you approved, for a PR that is already open | is pushed | waits |
| Tasks you press **Run now** on, and **Burn this session** | run | run |

Work on open PRs doesn't wait for the burn window either: what was started is finished. Usage-limit cooldowns,
`reserve_pct` and the limits of automatic fixes and review rounds apply as always. If there is a
`PAUSE` file both on the server and in the repo, the stricter one counts. A PR's page says what it waits for.

### Run one task during a pause

Press **Run now despite the pause** on a task (or **Start work despite the pause** under an answer), or add `run-now` to
its issue. That task runs and the rest of the queue stays paused.

- Only `run-now` that you added after the pause began counts. On an issue that already has the label, press the button
  again, or remove the label and add it again.
- On a task with an open PR, it continues that PR. If everything is stopped, other follow-ups wait, also on the new PR:
  failed CI, conflicts, independent reviews and auto-merge.
- It waits for a running task and for a usage-limit cooldown. After a usage limit cuts the task off, it goes on when the
  cooldown ends, even if the queue is still paused.
- To call it off before it starts, press **Take out of the queue**. **Resume** and then **Pause** calls off all of them.

---

## PR follow-ups

Opening a PR isn't the end of a task. On every run the runner checks the bot's open PRs (in `repos.toml` repos and the
bot's own repos), and starts a **follow-up** on the PR's existing branch when:

| Trigger | What the agent gets | Budget |
|---|---|---|
| **You comment or review** (comment, inline comment, "request changes"; an approval doesn't count) | Your new comments, with file and line for inline ones | Every new round of feedback. It also starts the counts of automatic fixes again, and takes open review findings along. |
| **You comment on the queue issue** while it is `review` or `blocked` and its PR is open | Same as a PR comment. The bot also answers on the issue with a link to its PR reply. | Same as PR feedback |
| **You add `ready`** to the queue issue | The task, all your comments, and any of the problems below | Every time. It also starts the counts of automatic fixes again. See [Continuing an issue](#continuing-an-issue). |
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

### Comments on queue issues

This is for issues on GitHub. On the dashboard's task pages the agent answers you directly, see
[Talking about a task](#talking-about-a-task). With `[chat] enabled = false`, a comment there works as described here.

A comment from you on an open queue issue labelled `review` or `blocked` counts as new if it comes after the bot's
last comment there. What happens depends on the issue:

| The issue… | What your comment does |
|---|---|
| has an open bot PR | Feedback on that PR, as above (same branch, new commits) |
| has no open PR: a research answer, a plan, a `needs_input` question, a PR you merged or closed, "no changes needed" | The issue **runs again** with your comments as the newest instruction, as if relabelled `ready`. Code changes go on a new branch and PR. |
| is `proposed` (filed by the bot, not approved yet) | Answered at the next timer fire, **even outside the burn window** (only PAUSE and cooldowns hold it back). A **read-only discussion**: the bot answers your questions on the issue, and writes out a revised proposal if you asked for changes. It never commits, never changes labels and never starts the work. **You approve it by adding `ready` or `run-now`.** |

So you can ask a follow-up question on a research answer, reply to "I need input", or question a proposal,
without touching labels.
Comments on closed issues are ignored, and a "thanks" on an open one costs a short run. With a draft PR, the issue
is left alone too. Turn this off with `issue_comments = false`.

### Proposals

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

### When an issue closes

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
runner may act on older comments again: press **Stop everything** on the dashboard, wait until the current task is done,
repair the copy, put it back as `followups.json` and press **Resume**.

---

## The Confidence comment and the independent review

Every open bot PR carries one **Confidence** comment, edited in place at the start and end of each run. It has one row
per gate: the clean test re-run, the diff policy (environment files, workflows), coverage, GitHub CI, merge
conflicts, the preview and its e2e tests, the independent review, the security scan, and how many automatic fixes
are used. The headline says what's
missing: "All green", "Waiting on …" or "Not ready: …". ➖ means a gate doesn't apply, for example a commit you
pushed yourself. The goal: all green, plus the preview looks right, is enough to merge from the phone.

Under the headline are the PR's **risk** and the reviewer's **brief** (see [Reviewing fast](#reviewing-fast)).

The **independent review** is a second agent run (by the same CLI, unless
[you choose another](#several-agent-clis)), with a fresh context, on each commit the runner pushes. It reads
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
  | `memory` | the bot's lessons (see [Memory](#memory)) | `low` |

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

## Maintenance and dream

When no issue is waiting, the runner works through `MAINTENANCE.md` (`fixed-issues` alone runs before the queue). It always takes the (repo, item) pair
that is due and has waited longest.

| Item | Every | Output |
|---|---|---|
| `fixed-issues` | 1 d | Closes open queue issues that a merged PR already fixed (see [When an issue closes](#when-an-issue-closes)). Skipped without a Claude run when nothing was merged. |
| `ci-performance` | 7 d | Report: what makes CI slow, from the job and step times of recent runs (the runner fetches them). Every job over 2 minutes except e2e is an outlier. Workflow changes come as one `proposed` issue for you to approve. |
| `app-performance` | 30 d | Report: thread, memory and wasted-work problems in the app's own code, up to 3 proposals. |
| `deps-dependabot` | 7 d | Combines the open Dependabot PRs (and fixes for failing ones) into one PR on an `agent/` branch. GitHub Actions bumps are left for you to merge. |
| `deps-audit` | 7 d | Patch/minor upgrades that fix known vulnerabilities, only if tests pass. |
| `lint-fix` | 7 d | Mechanical lint fixes, at most about 300 lines. |
| `test-coverage` | 14 d | If coverage is under 80%, adds tests to the weakest important modules. Reports before and after. |
| `dead-code-todo` | 14 d | Report: dead code and stale TODOs. |
| `security-scan` | 14 d | Report: semgrep and bandit plus a manual review. Findings go to private `proposed` issues. |
| `stale-branches` | 30 d | Report only. Never deletes. |
| `docs-drift` | 30 d | Brings the README back in line with the code. |
| `code-smells` | 30 d | Report: architecture and code health, plus up to 3 refactor proposals. |
| `standards-uplift` | at once | Closes every `fix: pr` gap from the standards scorecard in one PR, before the repo's feature work (see below). Not in the weekly rotation: picked whenever a repo has gaps. |

**Dependency policy:** a transitive dependency (one only another package needs) is never forced. There are no
`overrides`, `resolutions`, constraints files or pins. It changes only through a lock file refresh within its
parent's declared range, or by upgrading the parent. Otherwise the run reports "waiting on upstream `<parent>`"
and changes nothing. The runner refuses a maintenance PR that breaks this (see `MAINTENANCE.md`). Old pins like
that are removed when the parent catches up, never moved.

- **Limits:** a repo with `max_open_bot_prs_per_repo` (2) open bot PRs is skipped for PR-mode items until you
  merge or close some. An item whose previous PR is still open isn't repeated.
- **Failing default branch:** before an item that opens a PR (the standards uplift too), the runner runs the repo's
  `setup_cmd` and `test_cmd` on its default branch, once per commit. If they fail, the repo gets no maintenance PRs until
  they pass, and one `proposed` bug issue says what failed. Approve it with `ready` to have it fixed. Reports still run,
  and missing `fix: pr` standards don't hold features back meanwhile. The same commit is tested again after a day, because
  the cause can be outside the repo. The runner's log names the skipped repo. Once the tests pass, the issue is closed if
  you haven't approved it.
- **New repos:** the first maintenance, including the standards uplift, begins for at most 2 new repos in 24 hours, so that
  adding several doesn't use up the plan. Your own issues don't wait for this.
- **Per-repo control:** set `maintenance = [...]` in `repos.toml` to choose items for a repo; `[]` turns it off.
- **Adding an item:** add a `## <id>` section with `cadence_days` and `mode`. The format is described at the top of
  `MAINTENANCE.md`.

### Standards: one bar for every repo

`STANDARDS.md` lists what every repo should have: CI on PRs, a coverage floor, `CLAUDE.md`, architecture notes,
Dependabot, secret scanning, a non-root Containerfile with pinned base images, a preview contract, an e2e smoke
suite, release channels (edge, optional test, stable) with promotion and generated release notes, and an edge copy.
**Standards come before features:** a repo below the bar is brought up to it first.
- **The scorecard.** Once a day the runner checks each repo's default branch against it, with plain file and config
  checks and no Claude run. It writes the table, and what happens next for each gap, to
  `STANDARDS.md` on the `runner-data` branch of your queue repo.
- **Closing gaps.** Each item says how its gaps get closed:
  - `fix: pr`: one **standards uplift** PR (`agent/maint-standards-uplift-<date>`) closes every such gap at once,
    one commit per item. It runs before ready issues, and again `retry_hours` (6) after a run that left gaps;
  - `fix: issue`: changes to `.github/workflows/`. The runner files **one** "Standards uplift: <repo>" `proposed`
    issue listing every gap. You approve it with `ready` (the repo needs `allow_workflows = true` in
    `repos.toml`, or the issue `allow-workflows`), and one run makes one PR, the workflow commit held for
    `approve-workflows` as usual. While it is open no separate uplift PR runs;
  - `fix: owner`: you do it (a GitHub setting, or `repos.toml`). These are flagged but never hold work back.
- **The gate.** While a repo has gaps the bot can close, its new feature issues wait, with "held: standards uplift
  first" in the digest and the issue's status. Issues labelled `bug` or `security` (`hold_labels_exempt`), `run-now`,
  research, plans, follow-ups on open PRs and other maintenance still go ahead. `[standards] gate = false` turns it off.
- **Saying no.** Close the uplift PR without merging, or the uplift issue as *not planned*, and every item it covered
  is left alone for `decline_days` (90). After `max_attempts` (2) runs that leave an item unmet, it is left to you
  and stops holding work back.
- **Opting out.** Per repo, `standards_na = [...]` marks items that don't fit (➖ in the table), and
  `standards = false` leaves the repo out. `[standards]` in `config.toml` turns the whole thing off.
- **Onboarding a repo** is then: add it to `repos.toml`. It is audited on the next tick, and the uplift (PR, or issue
  when workflows are missing) follows at once, for at most 2 new repos a day.

### Release channels

Every repo ships through channels, and you pick the one you run:

| Channel | Moved by | Images | Git | GitHub release |
|---|---|---|---|---|
| `edge` | every push to main | `:edge`, `:sha-<12>` | tag `edge` | none |
| `test` (optional) | promote `channel=test` | `:test`, `:vX.Y.Z-rc.N` | tag `test`, `vX.Y.Z-rc.N` | pre-release |
| `stable` | promote `channel=stable` | `:stable`, `:latest`, `:vX.Y.Z` | tag `stable`, `vX.Y.Z` | release |

- **Promote, never rebuild.** `scripts/release.sh` (from `docs/templates/release.sh`) takes the commit `edge` (for
  test) or `test` (for stable; `edge` when the repo has no test channel) points to, retags its `:sha-` images by
  digest, creates the release, which makes the `vX.Y.Z` tag, and moves the channel tag. The version comes from the
  labels on the PRs merged since the last release: `breaking` → major, `feature`/`enhancement` → minor, otherwise
  patch. `--version` overrides it, and `--dry-run` prints the plan.
- **One name per version, with a `v`:** the git tag, the GitHub release and the image tag are all `vX.Y.Z`, so other
  tools can filter them with one regex. A repo whose `release.sh` still strips the `v` shows as partial.
- **Release notes** are generated by GitHub, sorted by the repo's `.github/release.yml` (Features, Fixes,
  Dependencies, Standards and maintenance).
- **Three ways to promote, one workflow.** Run `scripts/release.sh stable` yourself; press *Run workflow* on the
  repo's **Promote** action; or open a **Release** issue in the queue (repo, channel, optional version). The runner
  dispatches `promote.yml` with the workflow-scoped token, with no Claude run, follows the run, and closes the issue
  with the release link (or marks it `blocked` with the failed run). That token needs **Actions: write** on each repo
  (a fine-grained PAT; a classic one with `repo` and `workflow` scopes has it).
- **Your server** follows what you cloned: setup writes `stable` or `test` into `local.toml` when `app/` was cloned at
  that tag, otherwise `main`. To change it, put `[self] channel = "stable"` (or `"test"`, `"edge"`) in `local.toml` and
  `run-queue.sh` checks out that tag in `app/` instead, so the runner only changes when that channel is promoted. Your settings in `queue/` always follow `main`. agentdiner's
  `.github/workflows/edge.yml` moves `edge` after the tests pass on every push to `main`, and its **Promote** workflow
  takes that commit to `test` as the pre-release `vX.Y.Z-rc.N`, then the `test` commit to `stable` as `vX.Y.Z`. Before
  `stable` it installs that commit on an empty VM (`scripts/test-install.sh`), and releases nothing if that fails. It has
  no image.

### Dream

"Dreaming" in AI agents means using idle time to reflect: review what happened, consolidate lessons, and
come up with ideas, instead of doing new work. Here it is a weekly task that runs **only when nothing else is
left**. It uses the window's leftover capacity, which would otherwise expire.

- **What it reads** (from a read-only folder): the run log, the bot's PRs with your review comments and whether
  you merged or closed them, the queue's issues, and its previous dream notes.
- **What it writes:** a journal entry in `dreams/<date>.md` on `runner-data`, covering:
  - what happened;
  - what your reviews are telling it;
  - exact suggested edits to prompts, maintenance items and test commands;
  - up to 3 ideas.

  It also files up to 3 `proposed` + `dream` issues.
- **What it can't do:** change anything. Its suggestions take effect only if you apply them, or relabel a
  proposal `ready`. The exception is a low-risk proposal for a repo, which is queued by itself (see
  [Proposals](#proposals)).
- **Settings:** `[dream]` in `config.toml` (`enabled`, `cadence_days = 7`, `lookback_days = 14`).
- **Lessons:** the dream's durable lessons go into the memory PR (see [Memory](#memory)), so applying them is one merge.

---

## Memory

What the bot should know about you and your repos, on every run. It lives in [`memory/`](../examples/instance/memory/) on `main`:

| File | Who writes it | Sent with |
|---|---|---|
| `memory/PREFERENCES.md` | You | every task |
| `memory/LESSONS.md` | The bot, through a reviewed PR | every task |
| `memory/repos/<owner>__<name>.md` | Either | tasks on that repo |

- **Edit your preferences** on GitHub, from the phone if you like. They take effect at the next task.
- **The bot learns through PRs.** Any task (and the weekly dream) can return `lessons`: a repo quirk, a command
  that works, a preference you stated in review. The runner commits them to **one** open PR on a
  `agent/memory-*` branch, labelled `memory`, and keeps adding to it until it is merged or closed.
  Delete or reword lines before merging. A comment on that PR gets a follow-up like any other bot PR.
- **It merges by itself** (`memory` in `[automerge.levels]`; a plain `auto_merge` for your queue repo in `repos.toml` goes
  first). An hour after the last lesson, but at most 3 hours after the first one that nobody reviewed, a separate
  Claude run reviews the PR (`prompts/task-review-memory.md`). With
  nothing above a low finding, it merges `quiet_hours_memory` (4) hours after the last lesson. Findings are
  fixed or refused and reviewed again, as on any PR. A comment or `cq:hold` stops it. If you push to the branch yourself, merge it
  yourself too. `"off"` leaves every memory PR to you.
- **Size:** at most 6000 bytes per file, because every file is in every prompt. CI fails above that, which is
  your cue to prune: fold related lessons together and drop what's no longer true.
- Facts a human contributor would also want (how to run and test the repo) belong in that repo's `CLAUDE.md`.

---

## Previews

For repos with `preview = true` in `repos.toml` and a `.preview/` contract, every bot PR (and every follow-up push)
is started on the server after the clean test re-run passes. One comment on the PR shows the state and the link,
e.g. `http://<server-ip>:18100/`, reachable on the LAN or over the VPN.

- It runs as a separate user, `claude-preview`, with no GitHub token; the runner talks to it only through
  `/srv/cq-spool/`. Every compose file is checked first (`lint_preview()`), and gets the runner's ports and caps.
- At most `max_previews` (2) at once. Builds run **one at a time, in order**: every waiting PR says "queued, N
  ahead". A new build stops the oldest running stack. Its e2e result is kept, so every PR still gets its
  `agentdiner/preview-e2e` status. Torn down when the PR closes, or after `ttl_days` (5). A build waits for
  the running agent task for at most `max_defer_min` (20), then runs next to it. Results reach the PR at the next
  sync: when a run starts and ends, and between tasks (`[issues] sync_minutes`). One previewer run
  starts no new build after `run_budget_min` (30); the rest wait for the next run.
- **Bring a preview back:** add the `preview` label to the PR. It is rebuilt within about 15 minutes and stays up
  (pinned: stopped last, only if pins would fill every slot) until you remove the label. Only your label counts.
- If a preview stops before its e2e run finishes (stopped for a newer one, or the server was interrupted), the
  runner retries once for that commit; after that the status is `error` and the PR gets `cq:e2e-stuck`, unless its
  own e2e job in GitHub Actions passed.
- Preview any open PR from a branch of the repo itself: `run-queue.sh --preview owner/repo#N`.
- Two profiles: `demo` (seeded fake data, mocked services, no secrets) and `live` (real integrations with
  preview-only keys kept on the server, mounted as files). `preview_profile` in `repos.toml` sets the default; label
  a PR `preview:demo` or `preview:live` to override it. Automated tests only ever use `demo`.
- E2E gate: a repo whose contract names an `e2e` service gets its tests run against the demo preview after the
  seed. The result is in the PR comment and an `agentdiner/preview-e2e` commit status; a failure starts a
  follow-up like failing CI. 
- E2E in GitHub Actions instead: `e2e_ci = "<check name>"` in `repos.toml` names the repo's own e2e job. On a commit
  where that job ran, it is the gate, and the preview is only there for you to look at: a preview that is queued,
  building, evicted or stopped by server trouble holds up no label, follow-up or merge. A failure the PR caused in
  the preview still counts. Where the job is missing or skipped (path filters), the preview's e2e run is the gate.
- Generated secrets: `[generated]` in the contract names passwords and keys nobody needs to know (a DB password,
  `SECRET_KEY`). Each preview gets random values as files at `/run/secrets/<NAME>`, deleted with its data.
- Egress allowlist: `preview_egress = ["api.example.com"]` on a repo in `repos.toml` puts its previews behind a
  gate that lets them reach only those hosts (`[]`: none). Blocked calls show as `cq-gate: BLOCKED` in the preview
  log. Off by default; host names only, so LAN services can't be reached through it.
- Settings: `[preview]` in `config.toml`. The server's address is kept out of git, in `/srv/claude-runner/local.toml`
  (`host`, optional `link_host`); comments on public repos never show it (they say `preview-server`, which the
  dashboard's PR pages turn back into the real address). Check a repo's contract:
  `python3 scripts/preview-lint.py <repo>`.
- One-time server setup, operating and troubleshooting: [docs/preview-server-setup.md](preview-server-setup.md).

### Edge copies

Each repo can also have one long-lived **edge copy** of its default branch, at a fixed link like
`http://<server-ip>:18000/`. A merge reaches it within minutes, with no step from you.
- **How a merge gets there:** the repo's release workflow pushes `ghcr.io/<owner>/<image>:edge` on every push to the
  default branch (the `release` standard, from [docs/templates/edge-release.yml](templates/edge-release.yml)).
  The workflow checks allow `packages: write` only in such a workflow.
- **What runs:** the preview contract's compose file, with each built service swapped for its released image (the
  `[edge]` table in `.preview/preview.toml`, the `edge` standard). It runs as `claude-preview`, with the same checks,
  caps and egress rules as previews, and is never evicted or expired.
- **Updates and rollback:** every 10 minutes the previewer pulls the `:edge` tags. When one moved, it restarts the
  stack on the new images. If an exposed service then fails its health check, it goes back to the last good images
  and doesn't try the bad ones again. A rollback or failed update opens one task in your queue; the next healthy update
  closes it. A new commit on the default branch redeploys the compose file, and the data is always kept.
- **Turning it on:** `edge_ports = { frontend = 18000, backend = 18001 }` for the repo in `repos.toml` (one port per
  exposed service, from `[edge] ports`). `edge_profile` is `live` (keys in
  `/srv/claude-preview/secrets/<owner>__<name>.edge.env`, sandbox-tier only) or `demo`. Removing `edge_ports` stops
  the copy and keeps its data volumes.
- Version tags and production deploys stay manual.

---

## Dashboard

A small web page on the server: what the agent is doing right now, what comes next and why an issue waits, the PRs
that need you, recent results with their activity logs, and the version that runs. It works on a phone.

It works with both [task stores](#where-tasks-live):

| | Tasks on GitHub | Tasks on the server |
|---|---|---|
| Home: status, live activity, queue, PRs, results, the buttons below | Yes; tasks and PRs open on GitHub | Yes |
| [Metrics](#metrics): usage, models, results over time | Yes | Yes |
| Settings ([MCP servers](#mcp-servers), [tokens](#the-api)) and the API | Yes, without the task and PR addresses | Yes |
| [Task, proposal and PR pages](#the-task-pages) | No: use GitHub | Yes |

**Setup, once**, as `claude-runner`: `app/runner/bin/install-dashboard.sh`. It needs `[preview] host` in
`/srv/claude-runner/local.toml`, creates the password in `secrets/dashboard.env`, and prints the address
(`http://<server-ip>:18080`). If the server has a firewall, allow port 18080 from the LAN and the VPN only. To change
the password (this signs every device out and ends all [API tokens](#the-api)), run it again with `--new-password`.

| Button | What it does |
|---|---|
| Pause / Stop everything / Resume | Creates or removes `/srv/claude-runner/PAUSE`. [Pause](#what-a-pause-still-does) still finishes open PRs. The current task finishes first. A `PAUSE` file in your queue repo is shown, but only you can remove it, on GitHub. |
| Check for work | Starts `agentdiner.service` instead of waiting for the timer. The burn window still applies. Not shown while everything is stopped. |
| Burn this session / Stop burn | Runs tasks until the current Claude session resets, [whatever the pause and the window say](#burning-one-session). |
| Refresh (under Claude usage) | Makes one tiny Claude call on the server that reports both limits, even while paused. It starts a 5-hour session if none is active. |
| Clear cooldown | Ends the cooldown of every CLI by deleting its file, such as `state/cooldown.json` for Claude. If a CLI is still at its limit, the next task sets it again. |
| Turn on / Turn off / Use config.toml (Settings, under Agent CLIs) | Says which CLIs get work, [on all runners](#turning-a-cli-on-or-off), without a change to `config.toml`. |
| Pause / Resume / Clear cooldown (Settings, under Agent CLIs) | The same for [one CLI](#several-agent-clis). The others go on. |
| Pause / Resume (Settings, under Runners) | The same for [one machine](#more-runners), if there are several. |
| Get a join code / Move up / Remove (Settings, under Runners) | Adds [another machine](#more-runners), changes who picks tasks first, or takes a machine's access away. |
| Update now | The run that starts pulls the newest version first. During a run, the runner stops after the current task, and the next run (within 15 minutes) is on the new version. |

### The task pages

Only when [tasks live on the server](#where-tasks-live). Each button adds or removes the label it stands for, as you, so
the rules under [Labels](#labels) apply unchanged.

| Page | What you can do |
|---|---|
| Home | See what needs you, new answers, what is queued and why it waits, and what each runner works on. The number in the menu counts what needs you and new answers. |
| Tasks | Search, and filter by status, repo and type. In sections: what needs you, what runs, the queue in the order it runs, results to review, and what isn't queued. Finished tasks are there when you filter for them. |
| Proposals | Queue or close several at once. Medium and high risk are marked. |
| New task | The same forms as on GitHub. **Queue** adds `ready`; **Run now** adds `run-now` too and starts a run, [even during a pause](#run-one-task-during-a-pause). For a code task you also choose the kind of work, which adds the label `bug`, `security` or `chore` (a feature needs none). **Model** adds `model:opus` or `model:sonnet`. |
| A task | [Talk with the agent](#talking-about-a-task), see each run and its activity, **Continue** (a new `ready`), **Run now** ([even during a pause](#run-one-task-during-a-pause)), edit, close, reopen, allow workflow changes, choose the model (both under **More**), and approve a held commit. |
| PRs | See the bot's open PRs: which need you, which are ready, and which are still being tested. A dot marks those you haven't opened, here and on Home; **Updated** means new commits since you did. |
| A PR | See the risk, checks, review, files and comments, and open the preview. **Comment**, **Hold** (adds `cq:hold`) and **Merge**. Diffs are read on GitHub. |

- Tasks, runs and PRs are marked with the sort of work: standards uplift, security fix, bug fix, feature, maintenance,
  research, plan, new project or release. A code task without a type label counts as a feature.
- An approval counts only for the held commit you were shown. If it changed meanwhile, you're asked to look again.
- Only a PR's page here counts as opened, not GitHub's. It is kept on the server, so your phone and computer agree.
- **Merge** merges only the commit you were shown. If something isn't green, it asks a second time. A PR that changes
  the queue's own runner, prompts or settings can only be merged on GitHub.
- A PR comment counts as yours: the bot works on it in a follow-up. The bot also posts it on the PR, quoted.
- Unsent text is kept on the device until you send it or sign out.
- A text with something that looks like a token is shown with it hidden, and can't be edited there.
- Images can't be attached.

### Talking about a task

A task's page is a conversation. Send a message, and the agent reads the task, what was said and the repo, and
answers, usually within a few minutes. It doesn't wait for the timer, the burn window or a running task.

- **The answer itself changes nothing**: no code, labels or PRs. If the next step is clear, a button appears under it:
  **Start work**, **Queue it** or **Close**. The run that follows reads the conversation. What you write there is an
  instruction; what the agent suggests becomes one when you agree to it ("yes, do both").
- **To start the work, say so**: "go ahead", "do it", "queue it". This also approves a proposal, and continues a task
  after "I need input" or a result. The page then shows **Undo** for at least 30 seconds, until the work starts. If your
  words aren't clear, you get the button instead: "yes, both" answers a question, "yes, both, go ahead" starts work.
- **"Go ahead" is like Run now**, but it waits for a pause to end: it skips the burn window, not a running task, a
  pause or a cooldown. **"Queue it"** waits for the window too.
- **It doesn't start** if you write again and say stop, if the task's text changed after your message, or if you press
  another button. A held workflow change, a merge and a step only you can do always need their buttons.
- **While the task is being worked on**, you get an answer, but it can't reach the run that is under way.
- Several messages in a row get one reply. You can also write on a proposal and on a closed task.
- **What holds a reply back:** a pause, a cooldown after a usage limit, `reserve_pct`, and outside the burn window the
  limit of 30 replies a day. The page says which one it is.
- **PR comments** still work as [feedback on the PR](#pr-follow-ups).

Settings are under `[chat]` in `config.toml`; `enabled = false` turns it off. It needs the `agent-chat` service, which
`install-dashboard.sh` installs: run it again if the service is missing. Until then the runner
answers at its next sync.

### On your phone

Open the address in the browser, then use **Share > Add to Home Screen** (iPhone) or
**menu > Add to home screen** (Android). It needs the home network or the VPN. Because the address is plain HTTP, it
doesn't start offline and sends no notifications of its own ([ntfy](#notifications) does that), and Android may open it
as an ordinary browser page.

### Changing the page

Its source is in `runner/dashboard-app/` (React, TypeScript, Vite; Node 24). The build is committed in
`runner/bin/dashboard-ui/dist/`, so the server needs no Node. After a change:

```bash
cd runner/dashboard-app
npm ci --ignore-scripts
DASHBOARD=http://<server-ip>:18080 npm run dev   # try it with a running dashboard's data
npm run check                                    # API types, typecheck, lint, tests, build; then commit dist/ too
```

### How the dashboard works

- **How it works:** `runner/bin/dashboard.py` runs as its own service, `agent-dashboard`. It reads `state/ui.json`,
  `state/events.jsonl` and the task logs, and it reads and writes `state/tasks.db` when tasks live there. It never calls GitHub or reads the GitHub and Claude tokens, and it restarts
  itself when its code or settings change. PRs and issues are as fresh as the last sync, shown at the top right.
- **Claude usage** on Home has no timer of its own: it is what Claude Code last reported to a run or chat reply on this
  server, read from the running task's log and `state/metrics.db`. The page looks every 4 seconds. What you use on
  another computer or on claude.ai shows after the next run here, so each number says how old it is. **Refresh** stores
  a request in `state/usage-check.json` and starts `agent-chat`, which makes a one-word call to Haiku. It works with chat
  turned off too. If an answer to a message is being written, the check comes after it; after 10 minutes it is dropped.
- **PR buttons** only store a request. The dashboard then starts `agent-actions`, a service that runs
  `runner.py --pr-actions`, checks the PR on GitHub again and does it with the bot's token. It doesn't wait for a
  running task. If the service can't start, the runner does it at its next sync. A merge or hold request older than 30
  minutes is dropped. *Add to config* on the Metrics page works the same way.
- **Messages on a task** are stored the same way, and `agent-chat` (`runner.py --chat`) answers them, with its own lock
  next to `agentdiner`. It keeps each conversation's Claude session in `work/chats/<task>/` for 7 days. After that,
  or when the chat's rules or memory change, it starts a new session and reads the conversation from the database again. Work that a message asks for is stored too. The dashboard starts
  `agentdiner` when the time to undo it is over; a run that is going on takes it up after its task.
- **Security:** it listens only on the LAN address and needs the password for everything but the empty page. Five
  wrong passwords block an address for 15 minutes. Sign-in lasts 30 days and is kept in the page's own storage, not in
  a cookie, because a cookie would also be sent to the PR previews on the same address. Everything written on the task
  pages counts as yours, so the password can approve work and merge project PRs: keep it as safe as your GitHub login. Agent output is shown as
  text, never as HTML, with anything that looks like a token hidden. The connection is plain HTTP, like the previews, so use it only
  at home or over the VPN.

### The API

`http://<server-ip>:18080/api/v1` gives scripts and widgets the same information as the page. `/api/v1/openapi.json`
describes every request and answer. The page uses it too.

**A read-only token** can't change anything, and reads only what its scopes cover:

| Scope | Opens |
|---|---|
| `status:read` | `/status`: what the runner is doing, its limits, and recent results. The titles of the current and recent tasks are in it. The queue and the PRs are only there with the two scopes below. `/metrics`: the numbers of the [Metrics](#metrics) page, with the names of the repos. |
| `tasks:read` | `/tasks`, `/tasks/{n}`, `/tasks/{n}/messages`, `/forms` |
| `prs:read` | `/prs`, `/prs/{owner}/{repo}/{n}` |
| `logs:read` | `/runs/{date}/{run}/activity` |

Everything else needs a sign-in with the password. Tasks and PRs are only there when
[tasks live on the server](#where-tasks-live). To make a token, use **Settings** in
the dashboard, or:

```bash
url=http://<server-ip>:18080
read -rs -p "Dashboard password: " pw; echo
session=$(jq -n --arg p "$pw" '{password: $p}' |
  curl -s "$url/api/v1/session" -H "Origin: $url" --json @- | jq -r .token)
curl -s "$url/api/v1/tokens" -H "Origin: $url" -H "Authorization: Bearer $session" \
  --json '{"name": "widget", "scopes": ["status:read"]}'
```

The answer shows the token once. Use it as `Authorization: Bearer cqt_…`. `GET /tokens` lists the tokens and
`DELETE /tokens/{id}` revokes one, both with the session. `/mcp-servers`, `/clis` and `/runners` need the session too. The server keeps only a keyed hash of each, in
`state/api-tokens.json`. A new dashboard password ends all of them.

**Let Claude read the queue.** With the `queue-data` skill (`.claude/skills/queue-data`), Claude Code on a Mac can
answer questions like "why didn't this PR merge?" from the API. It only sends GET requests. Set it up once:

1. In **Settings**, make a token named `claude-code` with all four scopes.
2. Store it in the Keychain. The command asks for it, so it stays out of your shell history:
   `security add-generic-password -a "$USER" -s agentdiner-api -w`
3. Save the address: `mkdir -p ~/.config/agentdiner && echo 'http://<server-ip>:18080' > ~/.config/agentdiner/url`

To end its access, revoke the token in **Settings**.

### Notifications

The runner can push to your phone through [ntfy](https://ntfy.sh), wherever the tasks live. Turn it on with `ntfy = true` under `[notify]` in `config.toml`;
nothing is sent until the server has a topic. It only ever sends one of these sentences, without a repo, title, number, link or address, because it passes through ntfy's server:

| Message | When |
|---|---|
| Something needs you | A task is blocked, gave up, or has a workflow commit waiting for your approval. |
| A pull request is ready | A PR of the bot turned all green. |
| A plan is ready | A plan task finished, and waits for your approval. |
| A runner went away during a task | [Another machine](#more-runners) was gone for more than 10 minutes. The task is back in the queue. |
| A task has waited a day for its runner | You chose a runner for it, and that one is off, paused or not set up. Sent once per task. |
| An answer is ready | A research task finished, or a reply to your message is still unread after a minute. |

The same message is sent at most once per 15 minutes. Setup (no restart needed):

1. As `claude-runner`, create `secrets/ntfy.env` (mode 600) with `NTFY_TOPIC=<a long random name>`. Anyone who knows
   the topic on ntfy.sh can read it and write to it. For your own server add `NTFY_URL=https://…`, and
   `NTFY_TOKEN=…` if the topic needs one.
2. Subscribe to that topic in the ntfy app.

To turn it off, set `[notify] ntfy = false` in `config.toml`.

If nothing arrives, look for `notifier failed` in `logs/runner.log`. To send events somewhere else, add a function to
`NOTIFIERS` in `runner.py`; every event goes through `Runner.emit()`.

---

## Reading logs

- **On GitHub** (GitHub notifications cover all of it):
  - issue comments, and PRs where you're the requested reviewer;
  - `RUN_LOG.md`, plus `research/` and `dreams/`, on the `runner-data` branch of your queue repo.
- **On the server** (`sudo machinectl shell claude-runner@`):
  - `journalctl --user -u agentdiner`, and `/srv/claude-runner/logs/runner.log`.
  - Per task, `/srv/claude-runner/logs/<date>/<task-id>/` holds (a chat reply's id starts with `c`, such as `c12-…`):
    - `prompt.md`: exactly what Claude saw;
    - `podman-cmd.txt`;
    - `stream.jsonl`: every message and tool call as it happened (the dashboard's activity log; kept 30 days);
    - `claude.json`: the full result, with `num_turns`, `permission_denials` and errors;
    - `claude.stderr`, `result.json`, and `verify.log` (the clean test re-run).
  - Failed tasks keep their checkout in `work/<task-id>/` for 7 days.
  - `state/` holds:
    - `rotation.json`: when each maintenance item last ran, per repo;
    - `default-tests.json`: per repo, whether its default branch passes its own tests, and the issue about it;
    - `first-sweeps.json`: when each new repo's first maintenance began;
    - `cooldown.json`;
    - `claims.json`: the task and repo that the runner works on now;
    - `session-burn.json`: the [session burn](#burning-one-session) that is on, and the task it still has to finish;
    - `health.json`: what is [wrong on the server](#problems-of-a-runner), and `told-problems.json`: the problems you were
      already notified about;
    - `cli-switches.json`: which CLIs you [turned on or off](#turning-a-cli-on-or-off) in the dashboard;
    - `cli-tests.json`: the last [test](#testing-a-cli) of each CLI on each runner;
    - `ui.json` and `events.jsonl`: what the [dashboard](#dashboard) shows, and the last 500 events;
    - `dream.json`;
    - `followups.json`: per open PR, which commit's CI/conflicts were handled, the newest feedback handled,
      and the automatic-fix count; per queue issue (`issue#N`), the newest comment that started a re-run;
    - `prs.json`: what the dashboard's PR pages show;
    - `metrics.db`: what every run used and got done, since the logs began (see [Metrics](#metrics));
    - `tasks.db` and `task-store.json`: the tasks when they live on the server, and which store is in use;
    - `mcp-servers.json` and `mcp-status.json`: the [MCP servers](#mcp-servers) without their secret values, and how
      each one started last time; `mcp-pauses.json`: which built-in ones are at their usage limit, and until when
      they are left out;
    - `usage-check.json`: a **Refresh** of the Claude usage that is under way or failed;
    - `usage.json`: the rate limits, if they can be captured (S2).

Useful one-liners:
```
python3 -m json.tool /srv/claude-runner/logs/*/<task-id>/claude.json | less   # task ids look like i12-202612160427
systemctl --user list-timers agentdiner.timer          # next fire
```

---

## Configuration

Two checkouts on the server make up the runner:

| Folder | Repo | What it holds |
|---|---|---|
| `/srv/claude-runner/queue` | Your private queue repo, the *instance* | `config.toml`, `repos.toml`, `memory/`, the `PAUSE` and `BURN_NOW` files. Start from [`examples/instance/`](../examples/instance/). |
| `/srv/claude-runner/app` | agentdiner | The code, the prompts, and the default `MAINTENANCE.md` and `STANDARDS.md` |

You edit the instance on GitHub (from the phone if you like). The server pulls its `main` before every run and between
tasks, so an edit takes effect within one task.

- **Your own maintenance items or standards:** put a `MAINTENANCE.md` or `STANDARDS.md` in the instance. It replaces the
  default file as a whole, so copy that one first if you want to keep some of its items. A standard's templates come from
  agentdiner, or from the instance if agentdiner has no such file.
- **Code and prompts come only from agentdiner.** A `runner/` or `prompts/` folder in the instance is ignored.

| File | What's in it |
|---|---|
| `config.toml` | `[preview]` (per-PR previews); `[edge]` (edge copies); `[standards]`; `[issues]` (closing issues, status comments, queueing low-risk proposals); `[automerge]` (with the auto-merge levels per kind of work) and `[digest]` (see [Reviewing fast](#reviewing-fast)); `[tasks]` (see [Where tasks live](#where-tasks-live)); `[notify]` (see [Notifications](#notifications)); owner and bot logins; limits (turns, timeout, PR cap); `[cli]`, with the login, pinned version and burn window of each agent CLI (see [Several agent CLIs](#several-agent-clis)) and its model, also per kind of work (see [Which model runs what](#which-model-runs-what)); container caps; `[egress]` (see [What a run may reach](#what-a-run-may-reach)); `[followup]`; `[chat]` (see [Talking about a task](#talking-about-a-task)); `[dream]`. |
| `repos.toml` | The allowlist. Per repo: `setup_cmd`, `test_cmd` (the clean re-run gate, mirroring CI minus e2e/docker/rust/mobile), `test_network` (see [Adding a repo](#adding-a-repo)), `egress` (see [What a run may reach](#what-a-run-may-reach)), extra `allowed_tools`, `maintenance`, `priority` (see [Repo priority](#repo-priority)), `e2e_ci` (the CI job that is the e2e gate, see [Previews](#previews)), `cli`, `cli_kinds` and `review` (see [Several agent CLIs](#several-agent-clis)), `runner` (the only runners that may work on it), and `auto_merge` (overrides `[automerge.levels]` in `config.toml`). |
| `MAINTENANCE.md` | Maintenance items: cadence, mode and the instructions Claude gets. |
| `STANDARDS.md` | The standard every repo is scored against, and how each gap gets fixed. |
| `memory/` | Your preferences, approved lessons and per-repo notes, sent with every prompt (see [Memory](#memory)). |
| `prompts/` | `system.md` (rules, memory, trust policy, result contract) plus one template per task kind, including `task-followup.md` and `dream.md`. Chat replies have their own rules in `system-chat.md`; `system-chat-start.md` is for the check whether your words ask to start work. |
| `runner/container/settings.json` | The base tool allow/deny list inside the container. |
| `runner/container/Containerfile` | The agent image: Node 22, Python 3, uv, pnpm, git, ripgrep, Chromium and the Playwright MCP server. |

---

### Several agent CLIs

The queue can spread its work over several agent CLIs, each with its own plan. Claude Code is the one that is tested.
[Codex, OpenCode and agy](#codex-opencode-and-agy) are experimental, and off until you add their section.

```toml
[cli]
order = ["claude"]               # first choice first

[cli.claude]
enabled = true
auth = "subscription"
version = "2.1.348"
model = "opus"
models = { docs-drift = "sonnet" }
window = { reset = "Tue 23:00 UTC", hours = 48 }
```

A config with the older `[claude]` and `[window]` sections works as before.

**Which CLI gets a task.** The first of these that says something counts:

1. A run that goes on in the same session stays on its CLI.
2. The label `cli:<name>` on the issue, if you added it. `model:opus` and `model:sonnet` mean Claude.
3. `cli_kinds` of the repo in `repos.toml`: by maintenance item, then by kind of task.
4. `cli` of the repo.
5. `[cli] kinds`, then `[cli] order`.

From that list, the task gets the first CLI that is enabled, logged in and free. If none is, it waits; a CLI that isn't on
the list is never used instead. So a task with the label `cli:agy` waits until agy is logged in. An enabled CLI that isn't in `order` gets only the work that names it.

#### Turning a CLI on or off

**Settings → Agent CLIs → Turn on / Turn off** in the dashboard goes before `enabled` in `config.toml`, until you press
**Use config.toml**. It counts for all runners and stays after an update. A task that is running finishes first, and the
agent image isn't built again. The CLI needs its section in `config.toml`. One that `config.toml` has off and that isn't
in `[cli] order` comes last in the order while you have it on.

The last CLI that is on can't be turned off: use [Pause](#what-a-pause-still-does) to stop all work. While Claude is off,
what only Claude can do waits: answers to your messages on tasks, session burns, and tasks of repos that name only Claude.
Turning it off also ends a session burn. Turning on an experimental CLI doesn't give it your private repos: see below.

#### Limits, reviews and API keys

**Limits.** Each CLI has its own usage limit, burn window and reserve. When one reaches its limit in the middle of a task,
only that one cools down, and the next one on the list continues from the commits made so far. Other failures don't move a
task to another CLI. To hold one CLI back for a while, use **Pause** under **Settings → Agent CLIs** in the
dashboard, or create `state/pause-<name>`; delete the file to go on. Its current task finishes first. A CLI without a
`window` may work at any time. [Burning a session](#burning-one-session) is about Claude's session, so only Claude runs
during one.

**In the dashboard**, **Settings** lists the CLIs in the order they get tasks, each with its login, model, version, limits
and what holds it back. The order, logins and models are only changed in the files. With several CLIs, the current task
and the recent runs name theirs, and a queued task says which CLI it waits for.

**The review.** `[review] cli` is `same` (the CLI that wrote the commit; the default), `different` (another one if it is
free, else the same) or a name (the review waits for that one). A repo's `review` in `repos.toml` goes first. `model` is
the reviewer's model; with several CLIs it is a table, like `{ claude = "opus" }`.

**Experimental CLIs.** Support for a CLI is experimental until it has been used for a while. Such a CLI gets the code of a
private repo only if `repos.toml` or your label names it, because another company sees the code then. Its review never
counts for merging a PR automatically.

**An API key instead of a subscription.** Set `auth = "api_key"` and `daily_usd_cap`, and put the key in its own file, for
Claude `secrets/claude-api.env` with `ANTHROPIC_API_KEY=…`. The burn window doesn't apply then. No new run starts once the
day (UTC) has cost that much, and a run stops when it would go over. The amounts come from what the CLI reports. **A run
that is cut off, for example by the time limit, reports nothing and isn't counted**, so set a spend limit at the provider
too. The queue never changes from the subscription to a key by itself.

### Codex, OpenCode and agy

**The terms of each provider.** Read on 2026-12-30. This is no legal advice, and terms change: check them for your own
plan. agentdiner starts the makers' own unmodified programs, for one person, with that person's login.

| | What it says about unattended use with a subscription |
|---|---|
| Claude Code | Not mentioned. You may sign in to the unmodified program with your own subscription, but the limits "assume ordinary, individual usage", and nobody may route requests through a plan for other people. [Terms](https://code.claude.com/docs/en/legal-and-compliance). To be sure, use an [API key](#several-agent-clis) |
| Codex | OpenAI recommends an API key for automation. It describes a ChatGPT login for trusted, private automation, and says not to use that "for public or open-source repositories". [Guide](https://learn.chatgpt.com/docs/auth/ci-cd-auth) |
| agy | Headless use of the unmodified program is allowed. Using its login token in other software isn't, and neither is sharing a plan. [Terms](https://antigravity.google/terms), section 6. agentdiner keeps agy's login file between runs and gives it only to agy. Whether Google accepts that isn't settled |
| OpenCode | It has no plan of its own: the terms of the provider you log in to count |

**These three are experimental.** They were tried with the real programs (Codex 0.180.0, OpenCode 1.19.6, agy 1.6.6), but
against a server that only pretends to be a model. Nobody has used them here with a real plan yet. OpenCode also did a
small job with a real model on Ollama. Start with one unimportant repo that the terms above allow.

To turn one on:

1. Add its section to `config.toml`, with a `version` and a `model`. The example config has all three.
2. On the server, as the runner's user, run `agentdiner login codex` (or `opencode`, `agy`). Do the same on every
   [other runner](#more-runners), as each needs a login of its own. That adds the CLI to the agent image and starts its
   own login. It shows an address that you can open in any browser. agentdiner only keeps the
   file that the CLI saves, in `secrets/<name>/login.json`.
3. [Test it](#testing-a-cli) on every runner. It can still be off for that.
4. Add its name to `[cli] order`, or to `cli` of one repo.
5. Set `enabled = true`, or [turn it on](#turning-a-cli-on-or-off) in the dashboard.

#### Your own model server

OpenCode can work with a model server in your own network, such as Ollama, or any other with an OpenAI-compatible API. Then
there is no login and no plan, and your code stays at home.

```toml
[cli.opencode]
enabled = false
auth = "none"
version = "1.19.6"
model = "ollama/some-model:latest"   # "ollama" is only a name; the rest is the model as the server calls it
server = { url = "http://192.0.2.10:11434/v1", context = 65536, output = 8192 }
task_timeout_min = 360
```

1. **On the model server:** it has to listen on the network (Ollama: `OLLAMA_HOST=0.0.0.0`) and to have the model. Choose one
   that can call tools. **Set the model's context there as well**, for Ollama with `num_ctx` in a Modelfile or
   `OLLAMA_CONTEXT_LENGTH`. `context` only tells OpenCode how much there is: with a smaller one on the server, the start of
   the prompt can get lost without an error, and the model seems confused.
2. **In the network:** every runner has to reach it, and there is nothing else to set up on them. If you use the
   [firewall rules](#server-setup-one-time), add an `accept` line for it on each. With `[egress] mode = "block"` no entry is
   needed: a run may reach this one address and port.
3. [Test it](#testing-a-cli) on every runner. The first answer can take minutes, as the model has to load.
4. Turn it on, as in steps 4 and 5 above. A private repo has to name it here too.

What is different from a CLI with a plan:

- All runners together do one task at a time with it. Two would only slow each other down.
- OpenCode waits for an answer as long as the task may take. `task_timeout_min` is that time, at most 600 minutes. Every
  CLI can have it; it goes before the one in `[limits]` and a runner's own.
- When the server doesn't answer, the dashboard says so for each runner, with what to check. The task goes back to the queue
  and isn't counted as failed. Work goes on once the server answers again, or with the next CLI.
- **The server has no login, so an agent can do there whatever anybody in your network can**, such as deleting a model.

#### Testing a CLI

A login can exist and still not work. **Settings → Agent CLIs → Test** in the dashboard has every runner answer one short
prompt with that CLI, in the same container and with the same network rules as a task. Each runner does it before its next
task, also during a pause, and a CLI that is off can be tested too. You then see for each runner whether it works, or
what went wrong and how to fix it. A runner that is offline does it when it is back, for up to 6 hours. A test uses a
little of your plan, so none runs by itself.

A CLI is in the agent image as soon as its section has a `version`, also while it is off.

#### Network, logins and limits

**With `[egress] mode = "block"`,** a run also reaches the service of its CLI, without an entry of yours. For OpenCode that
depends on the provider of your model, the part before the `/`. agentdiner knows OpenCode's own plans, ChatGPT, GitHub
Copilot and the coding plans in `PROVIDERS` in `runner/bin/clis/opencode.py`. Add the host of any other one to
`[egress] allow`. agy's hosts come from its logs, not from Google's documentation, so look at
[what was blocked](#what-a-run-may-reach) if it can't connect.

**The login.** These CLIs renew their login while they work, so each does one task at a time and the renewed file is taken
back after a run. Don't copy the login from another computer: once one of the two renews it, the other may stop working.
When a login has ended, you get one "needs you" [notification](#notifications), the dashboard says so, and the work moves to
the next CLI. The queue tries again every hour, and within minutes after `agentdiner login <name>`. A login that ended on one
runner doesn't hold the CLI back on the others. A usage limit does, as it belongs to your account.

**What the agent can reach.** Unlike with Claude Code, the agent can read the login of the CLI it runs on, but not those of
the others. It can also be used to get new logins for a long time, so it is worth more to a thief than Claude's token.
If you suspect a leak, end all sessions in your account at the provider.

| | Claude Code | Codex | OpenCode | agy |
|---|---|---|---|---|
| Commands you forbid (`deny`) | yes | yes | yes | yes |
| Files the agent mustn't read (`deny`) | yes | **no** | yes | yes |
| Other tools | only the allowed ones | all | all | all |
| [MCP servers](#mcp-servers) | yes | without a key or login | without a key or login | none |
| Goes on in the same session after a limit | yes | from the commits | from the commits | from the commits |
| Limit on the number of turns | yes | time only | time only | time only |
| Shows how much of the plan is used | yes | no | no | no |
| API key with a spend cap | yes | no | no | no |

For every CLI, the container is the real boundary: it has no GitHub token, and only the runner pushes. The limit of a
plan is known only once a run hits it. The CLI then waits an hour before it is tried again.

The chat and the check whether a comment asks to start work always use Claude Code. So its `version` has to be set and it
is always in the image, also if another CLI does all the tasks.

### Which model runs what

`model` in `[cli.claude]` in `config.toml` runs everything, except what `[cli.claude.models]` lists. There, routine upkeep
(dependencies, lint, docs drift, dead code, stale branches), answers on proposals and condensing memory use Sonnet, which
costs less. Tests, CI and the independent review check those PRs like any other. For each run, the first of these counts:

1. A run that goes on after a session limit keeps the model it started with.
2. `model:opus` or `model:sonnet` on the issue, if you added it. It also counts for answers on the proposal and for
   follow-ups on the issue's PR, but never for the independent review, which decides about merging. An issue with such a
   label isn't bundled with others. With both labels, neither counts.
3. For a review, `model` in the repo's `review`, then in `[review]`.
4. `[cli.claude.models]`: the maintenance item's id, then the kind of task.
5. `model` in `[cli.claude]`.

It works the same way for another CLI, with its own section. Only the `model:*` labels are about Claude.

A follow-up on a maintenance PR is a `followup`, not that item, so a PR from Sonnet that fails CI is fixed by Opus. Chat
has its own `model` in `[chat]`.

To compare models, each `task_finished` line in `state/events.jsonl` has `used`: the model asked for, the tokens per model
that ran, and `cost_usd`, an estimate at API list prices (the subscription isn't billed that way). With `resumed`, the
numbers include what the session used before. The file keeps the newest 500 events. A run's `claude.json` has the same
numbers for as long as its log is kept, and `state/metrics.db` keeps them for good.

### What a run may reach

`[egress] mode` in `config.toml`:

| Mode | What happens |
|---|---|
| `"off"`, or not set | The agent's container has an ordinary network. |
| `"log"` | The container's only way out is a proxy, `cq-gate.py` in a second container. It **refuses nothing**. It writes down each address that a run asks for, and whether the list has it. |
| `"block"` | The same proxy, and it refuses what isn't on the list, at once and with the reason. It refuses private addresses too (your home network), also when a name on the list points to one. A chat reply may read every website on the internet, but nothing at home. In a research task, only Claude's own page reader and web search may: see below. |

Start with `"log"`, and look at the Metrics page after about a week. Add what the repos need, then switch to `"block"`.
To undo it, set `"log"` again. An agent is told in its instructions that there is a list. It names an address that it
missed in its result, or asks you if the task can't go on without it.

**Allowing an address while a task runs:** with `"block"`, the task's page lists what its runs were refused.

| Button | What it does |
|---|---|
| Allow for this task | The run that is going on can use it within seconds. So can later runs of the task, their tests, and the review and follow-ups of its PR. If the task is blocked, it is queued again. If you had pressed **Run now** on it, it also starts again at once, or when a pause ends. |
| Allow only this page | The same, but only for the path of one request, and what is under it. |
| Always for this repo, Always for all repos | The same, and it opens a pull request on your settings repo. |
| Ignore | It stays refused, and the page stops asking. |

In a research task, the page also shows the full addresses of the newest requests. Read them before you allow one: a script
can hide data in a long address, most often after the `?`. A rule for one page allows anything after the `?`.

Only you can do this, and *Undo* takes it back for the task. An address on a private network can't be allowed here. It
needs [tasks on the server](#where-tasks-live).

**Research tasks** have two ways out with `"block"`:

| What | May read |
|---|---|
| Claude's web search and page reader (WebFetch) | Every public website, nothing at home |
| Commands, scripts and MCP servers | Only the list, as in a code task. What is refused is on the task's page. |

- **How they are kept apart:** Claude writes down each page that it is about to fetch, in output that the programs it
  starts can't write to. The runner passes the address on to the proxy, which lets a request through only if it asks for
  exactly that page. The proxy sends a request of its own, so nothing that a script adds goes along.
- **What the proxy sees:** it decrypts all traffic of a research task, except that of hosts that the list has as a whole.
- **The other CLIs** have only the list in a research task, for their page reader too.

This covers the runs on tasks, the chat replies, and the part of the clean test re-run that has a network. Two short
calls to Claude that have no tools (the usage check, and the check whether your words ask to start work) don't go through
it.

- **The list of a run:** a built-in part (npm, PyPI, GitHub and Playwright's browsers: `BUILTIN` in
  `runner/bin/egress.py`), the AI service of its CLI, the MCP servers it gets, `[egress] allow` in `config.toml`, and
  `egress` of the repo in `repos.toml`.
- **A rule** is a host (`"api.example.com"`), a domain with its subdomains (`".example.com"`), either with a port
  (`"example.com:8443"`), or a regular expression for the whole host name (`'re:cdn[0-9]+\.example\.com'`, in single
  quotes). IP addresses are refused, so that those of your home network stay out of git.
- **A rule for a part of a host:**

  | Rule | Allows |
  |---|---|
  | `"example.com/docs"` | That path and what is under it. |
  | `"github:octo-owner/webapp"` | One repo, wherever GitHub serves it: clones, the API, archives, single files, release downloads. |
  | `"github:octo-owner"` | All repos of that owner. |
  | `"read:example.com"` | Only reading (`GET`, and `git fetch`). `read:` also goes before the other forms. |
  | `'re:cdn[0-9]+\.example\.com/v[0-9]+/.*'` | A regular expression for the host, and after the first `/` one for the whole path. |

  A rule for the whole host wins over these. `read:` stops changes, not leaks: an address that is only read can still
  carry data out.
- **Not all of GitHub:** the built-in list allows all of it. `builtin = ["packages", "playwright"]` under `[egress]`
  leaves its `"github"` part out. Then allow what the runs need, such as `"github:octo-owner"`. A run can always read its
  own repo.
- **What it saw** is in `egress.json` in the run's log folder: host, port, how often, whether it is on the list, and
  whether it is on a private network (`lan`). The [Metrics](#metrics) page adds them up. `runner.log` gets one line per
  run with the addresses that aren't on the list.
- **What the proxy can see:** host names only, not what is sent. There are two exceptions: a host that has only rules for
  a part of it, and in a research task every host that isn't on the list. It decrypts the traffic of those, and of no
  others: never that of the AI service, which is always allowed as a whole. Of a request that isn't on the list, it writes
  down the start of the path, and in a research task the full address, up to 2000 characters. Nothing needs setting up:
  each run gets a certificate authority of its own, which only its container trusts. The key never leaves the proxy's
  container, and is gone when the run ends.
- **What doesn't work with a host that is decrypted:** WebSockets, gRPC, and programs that bring their own list of
  certificates (Java, some Rust programs). They count as `failed` in the run's `egress.json`. Use a rule for the
  whole host instead.
- **To add an address,** open *Addresses agents asked for* on the dashboard's Metrics page:
  - *Add to config* opens a pull request on your settings repo, for one repo or for all. Rules you add before you merge
    it go into the same one. It changes the settings, so only you can merge it, on GitHub. It needs
    [tasks on the server](#where-tasks-live).
  - *Copy as TOML* gives the lines for all addresses that aren't on the list, to paste them yourself.
  - Addresses on a private network can't be added there. An agent can be tricked into asking for an address, so add only
    what the repo needs.
- **Something at home:** the MCP servers of the Settings page are always allowed. For anything else, put its name in
  `lan = ["nas.example.lan:8443"]` under `[egress]`: one host at a time, for every repo. A name in `allow` isn't enough
  for `"block"`, so that a harmless name that points to your router gets an agent nowhere.
- **What `"block"` doesn't stop:** an agent can still put data in what it sends to an allowed address. In chat, and with
  the page reader of a research task, it can put data in the address of any website: a planted instruction can ask it to.
  Give a research task no repo that it doesn't need.
- **Programs that ignore `HTTP_PROXY` and `HTTPS_PROXY` have no network**, such as `git` over SSH or a database client.
  If a repo needs one, set the mode to `"off"`.
- **If the proxy can't start:** with `"log"` the run goes on with an ordinary network, and `runner.log` says why
  (`runs without the egress gate`). With `"block"` it is tried once more. Then the task is blocked, with the reason. Podman needs `netavark` and `aardvark-dns` for it.

### Metrics

The dashboard's **Metrics** page (the chart icon at the top) shows the last 7, 30, 90 or 365 days:

| Part | What it shows |
|---|---|
| Totals | Finished tasks, opened PRs, agent time and estimated cost, compared with the same number of days before once those are recorded |
| Problem points | The tasks that stopped before they were done (failed, or waiting for you), by why: how many, how many in the period before, the time and cost of their runs, and the newest one. Stops by a usage limit, or because a runner went away, don't count. |
| Tools agents couldn't use | Commands that the permission rules refused, or that aren't in the image: in how many runs, how often, in which repos, and the newest one. See below. |
| Addresses agents asked for | What runs reached for on the network, those not on the list first: in how many runs, how often, in which repos, and the newest one. See [What a run may reach](#what-a-run-may-reach). |
| Results over time | How tasks ended, per day (per week from 90 days on) |
| Weekly usage | How much of the weekly limit was used, from reset to reset, with the burn window shaded. If Claude Code doesn't report that limit: the estimated cost per week. |
| Tasks per session | Tasks finished in each 5-hour session in which Claude ran |
| Models | Estimated cost, output tokens or runs, per day (per week from 90 days on) |
| Results per model | Tasks, how many stopped, and time and cost per task, by the main model of the task's last run |
| Time per run | How long one start of Claude took, per kind of work: the median, and in the table what 9 of 10 stay under, the longest, the total and the median turns |
| What became of PRs | The bot's PRs opened in the period: merged, closed without merging or still open, by what they were for |
| Why PRs needed more work | The reasons for the bot's follow-ups on its PRs, and how many merged PRs needed none |
| Independent reviews | The reviews by their worst finding |
| From proposal to merge | How many of the bot's proposals from the period were run, got a PR and were merged, with the median wait before each step |
| How tasks ended, Repos, Runners, Session burns | Results per kind of work; time and cost per repo; tasks and their time per [runner](#more-runners), once there are several; what each burn got done |

- Costs are Claude Code's estimates of what the tokens would cost at Anthropic's
  [API list prices](https://platform.claude.com/docs/en/about-claude/pricing). A subscription has a fixed price, so this
  isn't what you pay.
- **Tools agents couldn't use** has two problems, each with its own fix:
  - *Not allowed*: no rule allows the command. If an agent may run it with nobody watching, add it to the repo's
    `allowed_tools` in `repos.toml`, such as `"Bash(docker compose *)"`. A refused command never starts, so it may
    also be missing from the image. Commands that a `deny` rule refuses (`git push`, `gh`, `curl`) aren't listed.
  - *Not installed*: the shell didn't find it. It has to go into the image (`runner/container/Containerfile`), unless
    one of the [extras](#updating-claude-code-or-the-image) has it. `repos.toml` can't add a program.
  - Only the start of a command is kept (`uvx actionlint`), and it is a good guess: a refusal of a long command doesn't
    say which part was the reason. "Not clear which" is often a path outside `/work`. Chat isn't counted.
- Proposals that only you can carry out (`needs-user`) aren't in the path to a merge. One bundled into another task's
  run counts with that run and PR.
- "Refused by a check" is for tasks without a record of which check it was.
- A resumed session can report its earlier runs again. The page leaves those out when no number is lower than before.
- A task that a usage limit stopped, or whose runner went away, counts once it is finished, in the session in which it finished.

`state/metrics.db` (SQLite, `runner/bin/metrics.py`) keeps one row for:

| Table | A row is |
|---|---|
| `calls`, `call_models` | One start of Claude, chat and usage checks included: kind, repo, model asked for, time, outcome, estimated cost, the session burn it ran for, when its 5-hour and weekly limits reset; and the tokens per model that ran. `resumed`: the numbers can include the session's earlier runs. |
| `tasks` | One finished task: kind, repo, outcome, link and time |
| `call_ends` | How Claude Code said a run ended, and its number of turns |
| `call_tools` | One command that a run couldn't use, why (`refused` or `missing`), and how many times |
| `run_hosts` | One address that a run asked for: host, port, whether its list had it, how many times, and how many of those failed |
| `causes` | Why the runner refused what a task made, or couldn't clone its repo |
| `limits` | How much of a usage limit was used, each time a run reported a change |
| `burns` | One [session burn](#burning-one-session) |
| `prs`, `proposals` | One PR of the bot, or one task it proposed, and how it ended. The runner reads them from GitHub and the task list at most once an hour: all of them the first time, then those that changed. |

- The first run with this version reads the older runs from `logs/` and `RUN_LOG.md`. Limits are there for the last 30
  days only, as they come from `stream.jsonl`. Older session burns, and the usage of runs that timed out, aren't known.
- The commands that older runs couldn't use are read from their logs once, with the permission rules of now.
- It doesn't need the task database, and it isn't backed up. If you delete it, the next run starts a new one and reads
  the logs again.
- If it can't be written, the runner logs a warning and goes on.

### MCP servers

MCP servers give the agent more tools, for example to search a documentation site or read an issue tracker. They are
in the dashboard under **Settings**. A change counts from the next task or reply on. The connectors of your claude.ai
account don't reach the runner.

**Built in**, on from the start, free and without a login:

| Server | What for | Who gets it |
|---|---|---|
| `context7` | Current documentation of libraries. Library names and the agent's questions go to Context7. The agent is told to leave out private code and names. | Tasks and chat replies |
| `playwright` | A browser in the agent's container, to look at an app after changing it. It comes with the image, and the tools that run the agent's own code in the page or upload files are left out. | Tasks |

You can turn them off, choose their repos, kinds of run and tools, and give them headers or variables. Their address or
command comes with the runner, and they can't be removed. A server of your own that already had one of these names stays
as it is.

**When Context7's limit is reached,** the runner leaves it out of runs for an hour, then tries it again. Each time the
limit is still there, the pause is twice as long, up to a day. Settings shows until when. Without a key the limit is low;
a free account's key allows 1,000 calls a month: edit the server and add it as the header `CONTEXT7_API_KEY`. Any change
to the server ends the pause. Servers that you add yourself are never paused.

| Setting | Meaning |
|---|---|
| Type | **Remote**: an `http(s)` address. **Local**: a command that starts the server inside the agent's container, which has `npx`, `uvx`, `node` and `python3`. No shell runs it, so `&&`, `|` and `~` don't work. |
| Headers or environment variables | For keys and other secrets, such as `Authorization` = `Bearer …`. The page shows which ones are set, never their values. The address and the command are shown, so keep secrets out of them. |
| Who gets it | Tasks and chat replies, both on at first, with the same settings and sign-in. A reply is told to only look things up, but nothing enforces that for a server's tools: name the harmless ones under Tools, or turn replies off. A reply knows which servers a run on the task gets, also when it has none itself. |
| Repos | All, or the chosen ones. With chosen repos, a task without a repo doesn't get it. |
| Tools | All, or only the named ones. The agent can't call the others. |

The list says how each server started in the last run that had it. One that doesn't start is left out, and the task goes
on without it. Claude Code waits up to a minute for the servers at the start of a run, as `npx` and `uvx` download a
local one each time.

**Signing in.** Services such as Notion, Linear, Sentry and Atlassian want a sign-in in the browser (OAuth). Save the
server without an `Authorization` header, then press **Sign in**:

1. Look at the permissions, untick what the agent doesn't need, and open the link.
2. After you approve, the browser goes to a page on `localhost` that **doesn't load**. That is expected: services send
   you back only to HTTPS or to your own machine, and the dashboard is neither.
3. Copy the whole address of that page into the dashboard and press **Finish**, within 10 minutes of getting the link.

The runner renews the login by itself, also during a long task. When the service ends it, the server is left out of
runs, Settings says **sign in again**, and you get one [notification](#notifications). A new address for the server
ends its login. **Sign out** forgets the login, and revokes it if the service can do that. A service that doesn't
register apps by itself, such as GitHub, asks for a client ID; an access token in a header is simpler there. Gmail,
Google Calendar and Microsoft 365 at Anthropic's addresses work only through claude.ai.

**How secrets are stored.** Header values, variables and logins are in `secrets/mcp.cred` and `secrets/mcp-oauth.cred`,
encrypted by `systemd-creds --user` (systemd 256 or newer) for this user on this server. Without working encryption,
nothing is saved.

- This protects copies of the files, such as a backup of `/srv/claude-runner`. The key is in `/var/lib/systemd/`, so a stolen
  disk or a backup of the whole disk is covered only if systemd can also use a TPM chip: `systemd-creds has-tpm2` must
  say `yes`, not `partial`.
- It doesn't protect against someone who controls the `claude-runner` account or root: the runner has to decrypt them
  without you.
- The files can't move to another machine. After a reinstall, Settings says that they can't be read: clear them there,
  enter the keys and sign in again.

**Before you add one:**

- **A local server is third-party code.** It runs as the same user as the agent, next to its Claude token and the
  checkout, and has network access. Use only ones you trust, and pin the version (`npx -y some-server@1.2.3`), so that a
  hijacked update doesn't reach you.
- **The agent can use every secret you give a server, and read it.** That includes a login's current access token, but not
  its refresh token. Planted text in a web page could make it leak one. Use a key or permissions that can do as little as
  possible: read-only, one project, with an expiry date. A local server
  can read the secrets of every other server in the same run too.
- **A server's answers are untrusted text**, and can carry planted instructions. The prompts say so, but that isn't a
  guarantee. A server that can change or send things makes a successful injection worse, so name only the tools you need.

The dashboard hides stored values of 8 characters or more wherever it would show them, such as in the activity of a run.
It no longer hides a value that you replaced or removed, so revoke old keys where they were made. The log files on the
server are not changed.

Not supported: servers that come as a Docker image. The other settings are in `state/mcp-servers.json`; none of this is
in git.

## Where tasks live

`[tasks] store` in `config.toml` picks one place. Only that one is read, never both. The
example config uses `"local"`. A config without the setting means `"github"`, so nobody is switched by accident.

| | `"github"` | `"local"` (set in `config.toml`) |
|---|---|---|
| Tasks | Issues in your queue repo | A database on the server, `state/tasks.db` |
| What needs you | The digest issue and GitHub notifications | The dashboard's [task pages](#the-task-pages). There is no digest issue. |
| PRs, `RUN_LOG.md`, `PAUSE`, settings | GitHub | GitHub |

Labels, approvals and everything else in this manual work the same in both. Local tasks are numbered from 10001, and a
PR names one as "queue task 10001", without a link, because project repos can be public.

**To switch:** a script moves all tasks once. It is not a sync: afterwards only the new place is used. It needs `gh`
2.50.0 or newer on the server (`gh --version`). The package that comes with Debian or Ubuntu can be older: use
[GitHub's own](https://github.com/cli/cli/blob/trunk/docs/install_linux.md).

1. Run the script for your direction as `claude-runner`. It shows what would move and what is in the way, and changes nothing.
2. Change the setting on `main`. No task starts from here until the move is done.
3. Run the script again and answer `y`. An interrupted move can be run again. If GitHub's rate limit is reached, it says
   until when it waits and then carries on.

| Script in `app/runner/bin/` | What it does |
|---|---|
| `migrate-to-local.sh` | Copies every issue, with its comments and label history, under the same number. GitHub isn't changed. Add `--close-moved` to also close the open issues there, with a comment. That can be done later too. |
| `migrate-to-github.sh` | Backs up the database, updates the issues that came from GitHub and files the other open tasks as new `proposed` issues. Tasks that were filed and closed on the server stay in its database only. The bot can't approve, so it lists the ones you had approved, and you add `ready` again. It refuses while a task is in progress, or a task filed on the server has an open PR or a held workflow commit, or a PR button you pressed isn't done yet. |

**Backups** (local only): a daily copy in `state/backups/` (14 kept), and all tasks as text in `tasks.jsonl` on the
`runner-data` branch. To restore, press **Stop everything** and don't press **Run now**, wait until no task runs, delete
`state/tasks.db-wal` and `state/tasks.db-shm`, and copy a backup over `state/tasks.db`.

---

## Operating it

### Check, update, roll back

Run these as the runner's user.

| Command | What it does |
|---|---|
| `agentdiner doctor` | Checks the server, the settings, access to GitHub, the logins, the image, the databases and the services, and says what to do about each problem. It changes nothing. Exit code 1 if something fails. |
| `agentdiner doctor --public` | The same for a public bug report: accounts, repos and addresses from your settings are replaced. Read it before you post it. |
| `agentdiner update` | Updates now instead of before the next run, rebuilds the image if needed, and installs changed systemd units. `--then-hold` stays at that version afterwards. |
| `agentdiner rollback` | Goes back to the version that ran before, or to a tag or commit you name, and holds the code there (`state/app-pin`). Your settings still update. `agentdiner update` ends the hold. |
| `agentdiner runner add <name>`, `runner list`, `runner remove <name>` | Other machines that do this server's work: see [More runners](#more-runners). |
| `agentdiner rollback --old-install` | Only for a server that ran claude-queue before: turns its old services on again and the new ones off. |

Update and rollback refuse while a run is in progress. A rollback also refuses a version that can't read the databases,
because a newer version has changed them since.

### More runners

Another Linux machine, a Windows PC with WSL2 or a Mac can work on your tasks too. It may be off at times. The server stays the
**hub**: it picks the tasks, checks the results and does everything on GitHub. The other machine, the **worker**, only
runs the agent and the tests. It connects to the hub over HTTPS in your own network, and nothing connects to it.

Each runner does one task at a time, and two never work on the same repo at once. All of them share the usage limits, the
burn window, the pause and `max_open_prs`, so a second runner gets more done at once but gives you no more usage.

**What the worker can do.** It gets the code of the repos it works on, and it has its own login for each CLI. It never gets
a GitHub token. It runs the code that the hub sends it, so **whoever controls the hub controls the worker's user**: give
that user nothing else, as on the server.

**1. Prepare the machine.** Do [step 1 of the server setup](#server-setup-one-time) there, without the GitHub CLI, and as
the new user clone agentdiner into `app`, but don't run `setup`. On Windows, do [this](#windows-with-wsl2) first. On a Mac,
do [this](#macos) instead. Keep the machine's clock right. If you use the [firewall rules](#server-setup-one-time), add this line to the worker's, above `limit`:
```
ip daddr HUB_IP tcp dport 18090 accept
```
If the server has a firewall for incoming connections, it must let the worker in on TCP port 18090. If one of the two is
missing, joining says that the hub doesn't answer.

**2. On the server:** in the dashboard, Settings → Runners → Add a runner. Or as the runner's user:
```
agentdiner runner add big-pc
```
The first time, this writes `[hub]` with `host` and `port` into `local.toml` and starts `agent-hub.service`. The address is
that of the dashboard, or what you give the command with `--host`. It has to stay the same: after a change, every worker has to
be removed, added and joined again. You get a join code that works once, for 15 minutes.

**3. On the worker**, as its user, in the folder that has `app`:
```
app/agentdiner worker join <code>
```
It checks the machine, joins, and starts `agentdiner-worker.service`, which builds the agent's image. Then put the login there
as it says: run `claude setup-token` again for this machine, with the same account. Every other CLI that `config.toml`
turns on needs its login here too: `app/agentdiner login <name>`.

**Every CLI works on every runner**, once it is logged in there. If one isn't, that runner does the tasks of the other CLIs
meanwhile, and the dashboard shows the command to run there. It uses a new login by itself, within a few minutes.
To see that each CLI really works there, [test it](#testing-a-cli).

**4. See whether it is ready:** `agentdiner runner list` on the server, `agentdiner doctor` on the worker.

| `runner list` says | What it means |
|---|---|
| `ready`, `working on a task` | It gets work at the next run, or at once when it comes online. |
| `offline` | Nothing heard for a minute. It gets no new tasks; the others go on. |
| `paused` | You paused it. |
| `updating` | It is getting the hub's version or building the image. This goes by itself. |
| `can't update: …` | It tries again every 10 minutes. The reason is in `journalctl --user -u agentdiner-worker` there. |
| `… isn't ready: …` | The machine can't run containers now. It tries again by itself. |
| `on another version` | It is too old or too new to work with this hub. It should update by itself; if not, look at the same log. |

#### Problems of a runner

Every runner checks itself: a worker when it starts, every 5 minutes while it has nothing to do, and after a job that failed
because of the machine. What it finds is in the dashboard under **Settings → Runners**, each problem with its fix and, where
there is one, a command to copy. Run that on the machine it is about. The home page says "Runner big-pc needs you", you get
one [notification](#notifications) for each new problem, and `agentdiner runner list` shows the same. It goes away by itself
once it is fixed. The checks are those of `agentdiner doctor`, which you can run there for the full list. The server checks
itself too.

A machine that is off can't say why. For that one you see when it was last heard of, and the commands that restart the worker
and show its log.

#### Working with several runners

- **Versions:** the worker always has the hub's code and image settings, also after a rollback. `agentdiner update` is only
  for the hub.
- **When it goes away during a task:** if it is back within 10 minutes, as after a short sleep, the task goes on.
  Otherwise the task goes back to `ready`, and starts from the beginning.
- **Who gets a task:** each free runner takes the next one it may do. If several are free, the one that gives a task the
  most CPUs and memory picks first, and the others wait for it, 2 minutes at most. Another order: move
  them in Settings → Runners, or set `order` under `[runners]` in `config.toml`. The one from Settings counts.
- **CPUs, memory and time per task:** under `[runners.big-pc]` in `config.toml`. Without it, `[container]` and `[limits]`
  count for every runner. Tests on the worker get the same.
- **A certain runner for a task:** choose it under New task, or later on the task's page under More. With tasks on GitHub,
  that is the label `runner:big-pc`, or `runner:local` for the server. For a whole repo: `runner = "big-pc"` or a list in
  `repos.toml`. For a kind of task: `kinds` under `[runners]` in `config.toml`. The first of these that is set counts.
- **If that runner is off,** the task waits. Its page says so and has a button **Run on any runner**. Nothing moves to
  another runner by itself.
- **To stop one for a while:** Settings → Runners → Pause. A task it is working on finishes first. You can pause the
  server too: it still syncs, merges and answers in the chat.
- **To remove one:** Settings → Runners → Remove, or `agentdiner runner remove big-pc` on the server. Then turn its service off
  there, with the command that it shows. On Linux that is `systemctl --user disable --now agentdiner-worker.service`.
- **Logs:** `journalctl --user -u agent-hub` and `-u agentdiner-lane@big-pc` on the server, and `-u agentdiner-worker` on the
  worker.

#### Windows with WSL2

WSL2 runs Linux on Windows. Give the worker a distribution of its own: in one that you also use, the agents' user would be
next to your files.

**1. Make the distribution**, in PowerShell. Choose any user name and password, then leave it with `exit`:
```powershell
wsl --update
wsl --install Debian --name agentdiner
```

**2. Turn on systemd, and turn off Windows' drives and programs.** Open it with `wsl -d agentdiner` and run:
```sh
sudo tee /etc/wsl.conf >/dev/null <<'EOF'
[boot]
systemd=true
[automount]
enabled=false
[interop]
enabled=false
appendWindowsPath=false
EOF
exit
```
Without the last two parts, programs in Linux can read your Windows files and start Windows programs. `agentdiner doctor`
warns about it.

**3. Keep it running, also after a restart of Windows.** WSL stops a distribution in which nothing was started from
Windows, even while the worker runs. In PowerShell, not as administrator:
```powershell
wsl --terminate agentdiner
$keep = 'powershell.exe -WindowStyle Hidden -Command "Start-Process -WindowStyle Hidden wsl.exe ''-d agentdiner --exec sleep infinity''"'
Set-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run -Name agentdiner -Value $keep
Start-Process -WindowStyle Hidden wsl.exe '-d agentdiner --exec sleep infinity'
```
This starts it now and each time you sign in to Windows; a window may flash up. It doesn't start before you sign in, and
it stops when you sign out. After `wsl --shutdown`, or an update of WSL, run the last line again, or sign in again. To undo it:
`Remove-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run -Name agentdiner`.

**4. Install the packages**, in `wsl -d agentdiner --cd ~`:
```sh
sudo apt update
sudo apt install -y git podman systemd-container dbus-user-session nftables curl python3
```
Then go on with the user in [step 1 of the server setup](#server-setup-one-time), and the rest of More runners. The
[firewall rules](#server-setup-one-time) work in WSL too. Set up their service as well: without it, they are gone after
each start of WSL.

**Memory and CPUs.** WSL gets half of the PC's memory and all its CPUs, for all distributions together. To change that, put
this into `%UserProfile%\.wslconfig`, run `wsl --shutdown`, and start the distribution as in step 3:
```ini
[wsl2]
memory=24GB
processors=12
```
Stay below that with what a task gets under `[runners.<name>]` in `config.toml`.

**When the PC sleeps,** the worker is offline. Windows' power settings decide when that is.

#### macOS

Only a worker can run on a Mac, not the server. It was tried on macOS 27 with Apple silicon and Podman 6.2. It needs
[Homebrew](https://brew.sh) and a user that is signed in on the Mac's screen: the worker starts when that user signs in, and
stops when they sign out.

The containers run in a small Linux VM of their own, the Podman machine `agentdiner`. It sees only agentdiner's folder, so
the worker can run as your own user: an agent never sees your files. It also can't reach what runs on the Mac itself.

**1. Install the tools and get agentdiner:**
```sh
brew install podman python git
mkdir ~/agentdiner
git clone https://github.com/AndyG-0/agentdiner ~/agentdiner/app
```
Don't use a folder in Documents, Desktop or iCloud Drive: macOS keeps services out of those.

**2. Make the Podman machine.** Give it more memory than one task gets, and leave enough for the Mac:
```sh
podman machine init --cpus 6 --memory 12288 --disk-size 100 --volume "$HOME/agentdiner:$HOME/agentdiner" agentdiner
```
It doesn't change which machine your own `podman` commands use. To change its size later: `podman machine stop agentdiner`,
then `podman machine set --memory 16384 agentdiner`. The worker starts it again.

**3. Join,** with a code from the server as in step 2 above:
```sh
~/agentdiner/app/agentdiner worker join <code>
```
If macOS asks whether `python3` may find devices on your local network, allow it: that is how it reaches the hub. You find it
later under System Settings → Privacy & Security → Local Network.

What is different from Linux:

- **Network:** the worker blocks the Mac itself, but not the rest of your home network. With `mode = "block"` under `[egress]`
  the proxy refuses private addresses. Without that, agents and tests can reach the devices in your network.
- **Tests run on ARM** on a Mac with Apple silicon. A test that needs x86 programs can fail there and pass on the server. Keep
  such a repo on the server with `runner = "local"` in `repos.toml`. Blender isn't in the ARM image.
- **Files:** the Mac's disk usually treats `File` and `file` as the same name. Keep a repo that has both away from it too.
- **Sleep:** during a task the Mac doesn't go to sleep by itself, unless it is on battery. With the lid closed it does.
- **Logs:** `~/agentdiner/state/worker.log`. To restart the worker: `launchctl kickstart -k gui/$(id -u)/agentdiner-worker`.
- **Registries:** it downloads images without your own logins for them.
- **To remove it:** remove the runner on the server, then run this on the Mac:
  ```sh
  launchctl bootout gui/$(id -u)/agentdiner-worker
  rm ~/Library/LaunchAgents/agentdiner-worker.plist
  podman machine stop agentdiner
  podman machine rm agentdiner
  umount ~/agentdiner/secrets/memory
  rm -rf ~/agentdiner
  ```

### Testing, from safest to real

| Command (as `claude-runner`) | What it does | Writes to GitHub? |
|---|---|---|
| `run-queue.sh --dry-run` | Shows the gate, window, queue, due maintenance, whether the dream is due, and the next pick. Renders the prompt into `logs/dry-run/`. | No. Claude isn't started. |
| `run-queue.sh --dry-run --now 2026-12-20T12:00:00+00:00` | Same, at a pretend time. Useful for checking the window. | No |
| `run-queue.sh --no-publish --task <N> --ignore-window` | Runs Claude on issue N for real. Logs every "would push / would open PR". | No. It does use Claude capacity. |
| `run-queue.sh --once --task <N> --ignore-window` | One real task, end to end. | Yes |
| `run-queue.sh --no-publish --pr <owner/repo#N> --ignore-window` | A follow-up on one open bot PR (if it has feedback, failed CI or conflicts). Logs what it would push and comment. | No. It does use Claude capacity. |
| `systemctl --user enable --now agentdiner.timer` | Turns on the schedule. | Yes |

`run-queue.sh` lives at `/srv/claude-runner/app/runner/bin/run-queue.sh`. Use a throwaway repo for experiments.

Checks you can run on any machine, the same ones CI runs:

```sh
python3 -m unittest discover -s runner/tests -v   # runner and validator unit tests
python3 scripts/validate.py                       # the example instance, settings, prompts, secrets
python3 scripts/validate.py --instance ~/my-queue # the same for your own
shellcheck -S warning runner/bin/*.sh runner/container/*.sh scripts/*.sh
ruff check . && ruff format --check . && mypy    # needs ruff and mypy (see .github/workflows/ci.yml for versions)
```

### Adding a repo

1. Invite `octo-bot` as a **Write** collaborator, then accept the invite while signed in as the bot.
2. Add `[repo."octo-owner/<name>"]` to `repos.toml`:
   - `setup_cmd` and `test_cmd`: copy them from the repo's CI, leaving out anything that needs Docker,
     browsers or services. The runner runs `setup_cmd` with a network, then `test_cmd` and `coverage_cmd` in a second
     container **without** one. That container gets the same checkout and home folder, so installed packages and the
     caches of uv, npm and pnpm are there. Nothing else is kept: no exported variables, no current folder;
   - does `test_cmd` download something itself, such as with `uvx` or `uv run --with`? Fetch it in `setup_cmd` too, with
     the same version (`uvx ruff@0.17.7 --version`, `uv run --with pytest-cov true`);
   - `test_network = true`: only for tests that need the internet. Everything then runs in one container with a network;
   - `egress`: hosts that this repo's runs need and the built-in list doesn't have, see
     [What a run may reach](#what-a-run-may-reach);
   - `allowed_tools`: start from the Python or Node set listed at the top of `repos.toml`. After some runs, the
     [Metrics](#metrics) page lists what agents tried and weren't allowed to use;
   - `priority`: optional, see [Repo priority](#repo-priority).
3. Optional: check the test gate with a `--no-publish` run of a tiny code issue against that repo.

### Updating Claude Code or the image

1. Change `version` in `[cli.claude]` in `config.toml`. An update of agentdiner can also change `runner/container/`.
2. Nothing else to do: `run-queue.sh` rebuilds the image when those change (`state/image.hash`). To force it:
   `/srv/claude-runner/app/runner/bin/build-image.sh`.
3. Do a `--no-publish` test run. New Claude Code versions sometimes change flags or defaults.

**Extras in the image:** `extras` under `[container]` in `config.toml` lists the large parts you want: `"browser"`
(Chromium with Playwright, for UI work and e2e tests) and `"blender"`. Without that line, both are installed. Without
`"browser"`, the built-in `playwright` MCP server isn't started, though the Settings page still lists it.

**Blender:** for repos that make their art with scripts (games), this extra adds Blender's Python package
(`bpy`, about 1 GB, x86 only), `cwebp`, and `runner/container/blender.py`, installed as `blender`. It only runs scripts:
`blender -b --python script.py -- args`. There is no GPU, so building models is quick and rendering is slow. A repo that
wants it needs `Bash(blender *)` in its `allowed_tools`.

### Renewing credentials (put both in your calendar)

| Credential | Lifetime | Renew with |
|---|---|---|
| Claude token (`secrets/claude.env`) | 1 year | Run `claude setup-token` on your own computer, then on the server: `printf 'Token: '; read -rs t && printf 'CLAUDE_CODE_OAUTH_TOKEN=%s\n' "$t" > claude.env && unset t` |
| Bot PAT (`secrets/gh-bot.env`) | As set when created | Signed in as octo-bot: create a new classic PAT with `repo` scope only, and replace `GH_TOKEN=` in the file. Or delete the file and run `agentdiner setup`. |
| Workflow PAT (`secrets/gh-bot-workflow.env`) | As set when created | The same, with `repo` and `workflow` scopes. Give it a short expiry: it is used only for approved workflow pushes. |

### Troubleshooting

| Symptom | Check |
|---|---|
| Anything | `agentdiner doctor` names most problems and how to fix them. |
| Nothing ever runs | `run-queue.sh --dry-run`: the gate line says why (window, PAUSE, cooldown). `systemctl --user list-timers` shows whether the timer is on. |
| An issue is ignored | The dry run lists the reason: not written or relabelled by you, another state label, or the repo isn't in `repos.toml`. |
| Every task fails right away | `claude.stderr`: an expired Claude token or an image problem. Run the smoke test: `podman run --rm --env-file secrets/claude.env localhost/agentdiner-agent:latest claude -p "Reply with just: ok"`. |
| PRs never appear, the issue goes `blocked` | `verify.log` in the task's log dir: the clean test re-run failed. Fix `setup_cmd`/`test_cmd`. If it could not download something: the tests have no network, see [Adding a repo](#adding-a-repo). |
| Claude can't run a command | `permission_denials` in `claude.json`. Add the rule to that repo's `allowed_tools`. |
| "GitHub rate limit: waiting until …" in the log | Nothing to do. The runner waits and tries again: until the reset for the hourly limit, otherwise a minute at first and twice as long each time, for up to 65 minutes (3 for the dashboard's PR buttons). |
| An MCP server didn't connect | Settings in the dashboard shows the last status. For a local one, start its command by hand in the agent's image: `podman run --rm -it localhost/agentdiner-agent:latest <command>`. |
| MCP secrets can't be saved or read | `echo ok \| systemd-creds encrypt --user --name=t - - \| systemd-creds decrypt --user --name=t - -` as `claude-runner` must print `ok`. It needs systemd 256 or newer (`systemctl --version`). |
| Stuck "cooldown" | `cat state/cooldown.json` (another CLI than Claude: `cooldown-<name>.json`). Deleting it is safe. |
| The dashboard doesn't open | `journalctl --user -u agent-dashboard`. No password or address: run `install-dashboard.sh`. Otherwise check the firewall for port 18080. |
| `systemctl --user` errors | Use `sudo machinectl shell claude-runner@`, not `su`. |

---

## Server setup (one time)

`agentdiner setup` does most of this. You need root once, for the user.

**1. Server user** (as root). Install git, the GitHub CLI and Podman first.
```
sudo useradd --create-home --shell /bin/bash agent-runner
sudo loginctl enable-linger agent-runner
sudo install -d -o agent-runner -g agent-runner /srv/agent-runner
sudo machinectl shell agent-runner@
```
Don't add the user to `sudo`, `docker`, `wheel` or any other service group. Do everything after this as that user, and
never use sudo for its files. Any name and folder work; this manual writes `claude-runner` and `/srv/claude-runner`. If
setup says that the user has no range in `/etc/subuid`, it shows the command for that.

**2. Setup** (as that user):
```
cd /srv/agent-runner
git clone --branch stable https://github.com/AndyG-0/agentdiner.git app
app/agentdiner setup
```
It goes through these steps, and you can stop and run it again at any time:

| Step | What you do |
|---|---|
| The server | Fix each line with `FAIL`. |
| The bot | Create a free GitHub account with 2FA for it. Paste a **classic PAT with the `repo` scope only**: fine-grained tokens can't reach repos where the bot is only a collaborator. Don't grant `workflow`, `delete_repo` or `admin:*`. |
| Your queue repo | Create an empty **private** repo and invite the bot with **Write** access. Setup accepts the invitation and fills the repo from [`examples/instance/`](../examples/instance/). If the repo has a `config.toml` already, that one is used. |
| Your repos | Name them and invite the bot to each. Setup accepts the invitations. |
| The agent's login | Run `claude setup-token` on your own computer and put the token on the server with the command that setup shows. Setup never asks for it. |
| The rest | Setup builds the image, installs the units, shows a dry run, and turns on the timer with the queue paused (`<home>/PAUSE`). |

Then work through [Testing](#testing-from-safest-to-real), and press **Resume** in the dashboard last. Setup also links the
command to `~/.local/bin/agentdiner`.

**3. More secrets** (optional, in `<home>/secrets/`, dir mode 700, files mode 600). Setup writes `gh-bot.env`
(`GH_TOKEN=<bot PAT>`), and you write `claude.env` (`CLAUDE_CODE_OAUTH_TOKEN=<token>`, never with an `ANTHROPIC_API_KEY`).
- `claude-api.env`: to pay by API key instead, see [Several agent CLIs](#several-agent-clis).
- `codex/`, `opencode/`, `agy/`: written by `agentdiner login <name>`, see
  [Codex, OpenCode and agy](#codex-opencode-and-agy).
- `ntfy.env`: see [Notifications](#notifications).
- `mcp.cred` and `mcp-oauth.cred`: written by the dashboard and the runner, encrypted, with the keys and logins of the
  [MCP servers](#mcp-servers).
- `gh-bot-workflow.env`: `GH_TOKEN=<second bot PAT>`, a classic PAT with `repo` and `workflow` scopes.
  The runner reads it only to push a workflow commit you approved. Without it, approved pushes fail and the issue
  goes `blocked`. A classic scope covers every repo the bot can reach, so your approval of each commit is what limits it.
  Also, on each repo whose workflows the bot may change: Settings → Actions → General → Workflow permissions
  → **Read repository contents**, and keep deploy secrets in environments restricted to `main`.

**4. Labels**, only if your tasks are [GitHub issues](#where-tasks-live): `scripts/create-labels.sh octo-owner/my-queue`
(from anywhere `gh` is logged in as you). It is safe to re-run.

**5. Keep the runner off your network** (optional, as root). An agent, and the `setup_cmd` of the clean test re-run, can
reach the internet and every device on your network. These firewall rules leave the internet open and block the private
addresses. They cover everything that the runner's user starts, containers included, because rootless Podman's traffic leaves through
processes of that user. Other users aren't affected: the rules are in a table of their own, which only looks at new
connections made by this user, so the dashboard still answers on your network.

Install `nftables` first. If your user isn't `agent-runner`, change the name in the two `skuid` lines. Save this as
`/etc/nftables.d/agent-runner.nft` (`sudo mkdir -p /etc/nftables.d` makes the folder):

```nft
table inet agent_runner
delete table inet agent_runner
table inet agent_runner {
  chain output {
    type filter hook output priority 0; policy accept;
    meta skuid "agent-runner" ip daddr { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 } ct state new jump lan
    meta skuid "agent-runner" ip6 daddr { fc00::/7, fe80::/10 } ct state new jump lan
  }
  chain lan {
    udp dport 53 accept
    tcp dport 53 accept
    # ip daddr DEVICE_IP tcp dport PORT accept   # something on your network that the runner needs
    limit rate 10/minute log prefix "agent-runner drop: " level info
    counter drop
  }
}
```

The first two lines remove an older copy of the table, so the file can be loaded again after a change. The runner needs an
`accept` line for each [MCP server](#mcp-servers) on your network, for your own [ntfy](#notifications) server there, and for
[your own model server](#your-own-model-server).

Check the file, then load it. Paste one command at a time:

```sh
sudo nft -c -f /etc/nftables.d/agent-runner.nft
sudo nft -f /etc/nftables.d/agent-runner.nft
```

If something stops working, `sudo nft delete table inet agent_runner` takes the rules away at once.

Now check that they work. Use something on your network that serves a web page, such as the router. From your own account
it must answer, or the next check proves nothing:

```sh
curl -sS -m 3 -o /dev/null http://ROUTER_IP/
echo $?
```

That prints 0. Then log in as the runner's user (`sudo machinectl shell agent-runner@`) and run:

```sh
curl -sS -m 3 -o /dev/null http://ROUTER_IP/
echo $?
curl -sS -m 5 -o /dev/null https://api.github.com
echo $?
podman run --rm docker.io/library/alpine nc -zv -w 3 host.containers.internal 22
echo $?
```

| Check | Must print |
|---|---|
| The router | 28 (timeout). 0 or 7 (refused): not blocked. |
| GitHub | 0 |
| A port of the server itself, from a container | Anything but 0. Use a port the server listens on (`ss -ltn`); 22 is SSH. |

`sudo nft list chain inet agent_runner lan` shows how much was dropped, and `sudo journalctl -k -g "agent-runner drop"`
the addresses.

To load the rules at every boot, save this as `/etc/systemd/system/agent-runner-firewall.service`. Don't enable
`nftables.service` for it: on Debian and Ubuntu its default file first deletes the rules of all other software.

```ini
[Unit]
Description=Keep the agent runner off the local network
After=network-pre.target
Before=systemd-user-sessions.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/nftables.d/agent-runner.nft
ExecStop=/usr/sbin/nft delete table inet agent_runner

[Install]
WantedBy=multi-user.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now agent-runner-firewall
```

After the next reboot, `systemctl status agent-runner-firewall` says "active (exited)". Check the router once more.

**What the rules don't cover:** devices on your network that have a public IPv6 address, and the internet. Code that an
agent runs can still send what it can read to any public address.

---

## New project repos

File a **New project** issue. The repo you name decides who creates it:

| Repo line | What happens |
|---|---|
| `octo-bot/<name>` | The **runner** (not Claude) creates a private repo in the bot's own account, invites you, comments on the issue, and Claude scaffolds the project in a PR. Good for trying ideas. |
| `octo-owner/<name>` | You create it. If it doesn't exist yet, the runner comments with the steps (create it with a README, invite the bot, add it to `repos.toml`, relabel `ready`). |

Why this is safe enough: the bot's token can create repos only in its own account and can't delete anything,
and only issues you wrote (or relabelled `ready`) can trigger it. Repos in the bot's account need no
`repos.toml` entry; they use the `[new_repos]` settings in `config.toml`. Their PRs are marked "untested" until
you add the repo to `repos.toml` with a `test_cmd`. Maintenance never runs on them.

**Keeping one** (moving it to your account): sign in as octo-bot → the repo's Settings → Transfer ownership →
`octo-owner`, and accept the email. Then invite the bot back as a collaborator and add the repo to `repos.toml`.
Throwaway ones can stay where they are; the bot can't delete them, so delete them yourself as octo-bot.

A small throwaway repo in `repos.toml` is also useful for testing the runner itself, such as a prompt change or a new label.

## Changes to agentdiner itself

Two repos decide what the runner does: agentdiner (or your fork of it) and your queue repo. Put either in `repos.toml`
to queue changes to it like any other: file a Code task with `repo: octo-owner/agentdiner`. The tests of agentdiner are
the runner unit tests and `scripts/validate.py`.

Merging such a PR **deploys it**: the server pulls your queue repo's `main` before every run, and agentdiner's `main` or
[release channel](#release-channels). So every PR of the bot in either repo carries a warning banner, and names any changed file under `runner/`, `.github/`, `prompts/system.md`, `config.toml`, `repos.toml` or
`scripts/validate.py`, the files that define what the bot may do. Review those diffs as you would a change to a sudoers file.

The runner knows which repo its code comes from by the `origin` of `/srv/claude-runner/app`. If that isn't a GitHub repo,
set `[self] repo` in `config.toml`. If neither is known, the log says so at every start, because PRs there would then be
handled like those of any other repo.

What deploys by itself after a merge:

| Change | Deployed |
|---|---|
| `runner.py`, prompts, `MAINTENANCE.md`, `config.toml`, `repos.toml`, `settings.json` | At the next run (within 15 min) |
| `runner/container/` or the version of Claude Code | `run-queue.sh` rebuilds the image before the next run (takes a few minutes; a failed build keeps the old image) |
| `runner/bin/dashboard.py`, `runner/bin/api.py`, `runner/bin/mcp_servers.py`, `runner/bin/mcp_oauth.py`, `runner/bin/vault.py`, `runner/bin/clis/`, `runner/bin/dashboard-ui/` | Once the server has pulled it (at the next run); the dashboard restarts itself |
| `runner/systemd/*` | **Not automatic**: run `agentdiner update` on the server |

### CI and branch rules

`.github/workflows/ci.yml` runs on every PR, the bot's included, and on pushes to `main`. It uses no secrets and
only reads the repo.

| Check | What it runs |
|---|---|
| `tests (3.11)`, `tests (3.13)` | The unit tests, on the oldest supported Python and a current one, then `scripts/validate.py`. |
| `frontend` | The dashboard's [React app](#changing-the-page): API types, typecheck, lint, tests and build, and that the committed build is current. |
| `secrets` | gitleaks over the whole history. |
| `lint` | `ruff check`, `ruff format --check` and `mypy` for the Python code (pinned, installed in CI only), `bash -n`, shellcheck, actionlint for the workflow, and `systemd-analyze verify` for the units. |

The format check covers every Python file. The type check has a baseline: `mypy.ini` still ignores the errors in
`runner.py`.

`scripts/validate.py` checks the things the unit tests don't see, in the example instance or in yours (`--instance <folder>`):
- `config.toml` and `repos.toml` parse, with the right keys and types. Unknown repo keys are errors, so a typo
  can't silently drop a setting.
- No `allowed_tools` rule, in `repos.toml` or `[new_repos]`, allows `Bash(*)`, `gh`, `git push`, `git config`,
  `curl`, `wget`, `ssh` or `sudo`.
- The container's deny list still has its core rules.
- Every `{{placeholder}}` in `prompts/` is filled by `runner.py`.
- Maintenance ids in `repos.toml` exist in `MAINTENANCE.md`.
- `STANDARDS.md` parses (unique ids, a `fix:` kind, `after:` pointing at an earlier item), and every
  `standards_na` id exists in it.
- Issue forms are valid.
- No committed file looks like a secret or a token.

The bot's own agentdiner PRs run the same checks as their clean test gate (`test_cmd` in `repos.toml`).

**Making CI required.** This is for agentdiner's own repo, or your fork of it. GitHub enforces these rules on a public
repo, and on a private one only with a paid plan. Without them, CI still runs and shows on every PR, but nothing stops a
red merge. Run `scripts/apply-rulesets.sh <owner>/agentdiner` once, as yourself, to apply `.github/rulesets/`:
- `main`: changes go through an approved PR whose checks pass. Deletion and force pushes are blocked.
  Admins (you) can bypass the rule, so you can still merge a red PR or push directly. The bot is a write
  collaborator, so it can't bypass; that makes "never on `main`" a server-side rule as well.
- Release tags (`v*`): once made, they can't be moved or deleted, not even by you. The tags `edge`, `test`
  and `stable` move.

## Spikes (things the docs don't settle)

| | Question | Status |
|---|---|---|
| S1 | What a usage-limit failure looks like in `-p` JSON. Does `CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS=0` make it fail fast? | Open. Check `claude.json` and `claude.stderr` the first time a limit is hit. `classify()` looks for "hit your … limit" or HTTP 429. |
| S2 | Does the status line fire in `-p`, giving the real reset time and usage %? | **Apparently not** (no `state/usage.json` after the first run). The weekly reset comes from `window.reset` in config.toml: keep it in sync with `/usage`. The 5-hour reset and the weekly percentage, which `reserve_pct` needs, do come through, in the agent's output (`rate_limit_event`). |
| S3 | Can a fine-grained PAT reach collaborator repos? | **No.** Use a classic `repo` PAT. |
| S4 | Do denied tool calls get reported, with the run carrying on? | Check after the first real runs: `python3 -c 'import json,sys; [print(f, json.load(open(f)).get("permission_denials")) for f in sys.argv[1:]]' /srv/claude-runner/logs/*/*/claude.json` |
