# Maintenance and dream

When no issue is waiting, the runner works through `MAINTENANCE.md` (`fixed-issues` alone runs before the queue). It always takes the (repo, item) pair
that is due and has waited longest.

| Item | Every | Output |
|---|---|---|
| `fixed-issues` | 1 d | Closes open queue issues that a merged PR already fixed (see [When an issue closes](tasks.md#when-an-issue-closes)). Skipped without a Claude run when nothing was merged. |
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
| `standards-uplift` | at once | Closes every `fix: pr` gap from the standards scorecard in one PR, before the repo's feature work (see [Standards](standards.md)). Not in the weekly rotation: picked whenever a repo has gaps. |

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

## Dream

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
  [Proposals](tasks.md#proposals)).
- **Settings:** `[dream]` in `config.toml` (`enabled`, `cadence_days = 7`, `lookback_days = 14`).
- **Lessons:** the dream's durable lessons go into the memory PR (see [Memory](memory.md)), so applying them is one merge.
