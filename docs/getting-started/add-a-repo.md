# Adding a repo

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
        [What a run may reach](../reference/network.md);
    - `allowed_tools`: start from the Python or Node set listed at the top of `repos.toml`. After some runs, the
        [Metrics](../reference/metrics.md) page lists what agents tried and weren't allowed to use;
    - `priority`: optional, see [Repo priority](../guides/tasks.md#repo-priority).
3. Optional: check the test gate with a `--no-publish` run of a tiny code issue against that repo.

## New project repos

File a **New project** issue. The repo you name decides who creates it:

| Repo line | What happens |
|---|---|
| `octo-bot/<name>` | The **runner** (not Claude) creates a private repo in the bot's own account, invites you, comments on the issue, and Claude scaffolds the project in a PR. Good for trying ideas. |
| `octo-owner/<name>` | You create it. If it doesn't exist yet, the runner comments with the steps (create it with a README, invite the bot, add it to `repos.toml`, relabel `ready`). |

Why this is safe enough: the bot's token can create repos only in its own account and can't delete anything,
and only issues you wrote (or relabelled `ready`) can trigger it. Repos in the bot's account need no
`repos.toml` entry; they use the `[new_repos]` settings in `config.toml`, with `cli` for which
[agent CLIs](../reference/agent-clis.md) work on them. They are private, so an experimental CLI has to be named there. Their PRs are marked "untested" until
you add the repo to `repos.toml` with a `test_cmd`. Maintenance never runs on them.

**Keeping one** (moving it to your account): sign in as octo-bot → the repo's Settings → Transfer ownership →
`octo-owner`, and accept the email. Then invite the bot back as a collaborator and add the repo to `repos.toml`.
Throwaway ones can stay where they are; the bot can't delete them, so delete them yourself as octo-bot.

A small throwaway repo in `repos.toml` is also useful for testing the runner itself, such as a prompt change or a new label.
