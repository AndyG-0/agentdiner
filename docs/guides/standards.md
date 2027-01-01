# Standards: one bar for every repo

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

## Your own standards

To change the list, put a `STANDARDS.md` of your own next to `config.toml` in your private repo.

**It replaces the built-in file as a whole.** Nothing is merged: an item that isn't in yours isn't checked, and later changes
to the built-in file don't reach you. So if you only want to leave something out, use `standards_na` or `[standards]` instead,
and keep the built-in file.

1. Copy the built-in [STANDARDS.md](https://github.com/AndyG-0/agentdiner/blob/main/STANDARDS.md), or start from the short
   [STANDARDS.example.md](https://github.com/AndyG-0/agentdiner/blob/main/examples/instance/STANDARDS.example.md). Under that name it does nothing.
2. Take items out, or change their text, `fix:` or order. The text is what the bot gets to work from.
3. Check it: `python3 scripts/validate.py --instance <your private repo>`, in a checkout of agentdiner.
4. Commit it as `STANDARDS.md`. It counts from the next run.

**Keep the ids of the built-in items.** The check behind each id is part of agentdiner, and your text doesn't change what it
looks for. An item with an id of your own has no check: the scorecard lists it as unknown and leaves it to you, and the bot never
works on it. For work that the bot should do regularly in your repos, add an item to your own
[`MAINTENANCE.md`](maintenance.md) instead.

To go back to the built-in list, delete your file.
