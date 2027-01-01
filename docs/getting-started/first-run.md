# Testing, from safest to real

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
