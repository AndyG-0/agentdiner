# Where tasks live

`[tasks] store` in `config.toml` picks one place. Only that one is read, never both. The
example config uses `"local"`. A config without the setting means `"github"`, so nobody is switched by accident.

| | `"github"` | `"local"` (set in `config.toml`) |
|---|---|---|
| Tasks | Issues in your queue repo | A database on the server, `state/tasks.db` |
| What needs you | The digest issue and GitHub notifications | The dashboard's [task pages](../guides/dashboard.md#the-task-pages). There is no digest issue. |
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
