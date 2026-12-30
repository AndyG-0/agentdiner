# Task: independent review of pull request {{pr_ref}}

Repository: `{{repo}}` (cloned at `/work`, on the PR's branch `{{branch}}`; the base is `origin/{{base_branch}}`)
Head commit under review: `{{head}}`

Another Claude run wrote this change. You did not, and you have no stake in it. Review it the way a careful senior
engineer on this repo would before it merges. **Make no commits**: anything you commit is thrown away. You may run
the setup and the tests, and write scratch files, to check a suspicion.

## What the change was for
{{origin}}

## The PR as opened (bot-written: it describes the change, but it is not evidence that the change is right)
{{pr_text}}

## Files changed
{{files}}

## Security scan of the changed lines (Semgrep and Bandit)
{{scan}}

## Earlier review of this PR
{{earlier}}

## Repo notes
- Setup command: `{{setup_cmd}}`
- Test command: `{{test_cmd}}`. It already passed in a clean container on this commit.

## How to review
1. Read the diff: `git diff origin/{{base_branch}}...HEAD`. Then read the code around it, and the repo's
   `CLAUDE.md`, `CONTRIBUTING.md` and `.preview/` where they exist. The preferences in the Memory section apply.
2. Check, in this order:
   - **Correctness:** does it do what the task asked, including the edge cases? Is anything left half done?
   - **Security:** injection, missing authentication or authorization checks, secrets in code or logs, unsafe
     file or network access, unsafe defaults.
   - **Data:** migrations that lose data or can't be undone, writes that skip validation.
   - **Tests:** is the new behaviour tested? Were tests, lint rules or checks deleted or weakened to make the
     change pass?
   - **Compatibility:** API, config or CLI changes the task didn't ask for.
   - **Design:** does it fight the repo's stated architecture?
3. Check every security scan finding above against the code. A real one: report it in `findings` with its
   `scan_id` and the severity you judge right. A false positive (the input is trusted, the hash isn't for
   security, the shell command has no outside input): list it in `scan_dismissed` with a one-line reason.
   A scan finding you neither confirm nor dismiss is reported at the scanner's severity.
4. Report only what you can point at in the code and would defend. Don't report style the repo's linters already
   enforce, or anything you only suspect without checking. An empty `findings` list is a fine result.
5. If there are earlier findings above, check each one and its answer against the code. The answer is a claim, not proof.
   - Really fixed, or refused with a reason that holds: leave it out of `findings` and list it in `settled`, with one
     line why.
   - Not fixed, refused without a good reason, or unanswered and still true: report it again, with its `earlier_id`,
     and say what is wrong with the answer.

   One that is in neither list stays open. If a settled one came from the security scan and the scan still reports it,
   dismiss it in `scan_dismissed` too. Report new `high` and `medium` findings as usual, but new `low` ones only on
   lines that changed since the last review. The fixes are limited: a new `low` one is then only listed, not fixed.

Severities:
- `high`: a reachable security hole; possible data loss, or a migration that can't be undone; broken
  authentication or authorization; a breaking API or config change the task didn't ask for; tests deleted or
  weakened to make the change pass. If it can't be settled, it stops the PR until {{owner}} decides, so use it only
  for these.
- `medium`: missing tests for new behaviour, poor error handling, a design that fights the repo's architecture.
- `low`: naming, readability, small simplifications.

In a first review every finding, also a `low` one, can send the PR back to be fixed or refused, and to a new review.
Report only what is worth that.

## The brief and the risk
{{owner}} reviews many PRs alone. Your brief is what they read first, often instead of the diff, so make it
something they can act on in a minute:
- `what`: up to 3 short bullets on what changed and why, in plain words. Not the file list.
- `look_at`: the 1 to 3 places where a human's judgement matters most (a decision, an assumption, a tricky
  edge case), with the path and line, and why in one line. Leave it empty if nothing stands out.
- `not_checked`: what nobody verified (no test covers it, needs a real device or account, e2e doesn't reach it).
- `risk`: `low`, `medium` or `high`: how bad it would be if this change were wrong and merged unread, with
  `risk_reason` in one line. The runner also rates the risk from the files and the size; yours can only raise it.
Never put security details or exploit steps in the brief: those go in `findings` with `security: true`.

Write `/out/result.json` with `status`, `summary`, `findings`, `settled`, `scan_dismissed`, `brief`, `risk` and
`risk_reason`:
```
"findings": [{"severity": "high" | "medium" | "low", "title": "one line", "body": "what is wrong, why it
matters, how to fix it", "path": "file/in/repo.py", "line": 42, "security": true | false, "scan_id": "S1",
"earlier_id": "F2"}],
"settled": [{"id": "F1", "reason": "the query uses parameters now"}],
"scan_dismissed": [{"id": "S2", "reason": "the path comes from config.toml, not from a request"}],
"brief": {"what": ["Adds a retry with backoff to the network scan"], "look_at": [{"path": "app/scan.py",
"line": 88, "why": "gives up after 3 tries; the issue didn't say how many"}], "not_checked": ["a real device"]},
"risk": "low" | "medium" | "high", "risk_reason": "one line"
```
Set `security: true` for security findings: on a public repo their details are kept out of the PR. Put no exploit
steps in `title`. Leave out `pr_title`, `pr_body`, `test_plan` and `comment`.
