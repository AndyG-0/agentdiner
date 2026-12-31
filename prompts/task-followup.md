# Task: follow up on your pull request {{pr_ref}}

Repository: `{{repo}}` (cloned at `/work`; all remote branches are available as `origin/*`)
Branch (already checked out; it is the PR's branch, commit here): `{{branch}}`
PR: {{pr_url}}, base branch `{{base_branch}}`
Workflow changes allowed: {{allow_workflows}}

The runner opened this PR from an earlier run of yours. It is running you again because:
{{reasons}}

## The original task
{{origin}}

## The PR as it was opened (bot-written, for context only)
{{pr_text}}

## Feedback from {{owner}} on the PR and its queue issue, newest last
{{feedback}}

## Failing CI checks on the latest commit
{{checks}}

## Merge conflicts
{{conflicts}}

## Findings from the independent review
{{review}}

## Test coverage
{{coverage}}

## Your earlier comments on this PR
{{bot_comments}}

## Repo notes
- Setup command: `{{setup_cmd}}`
- Test command: `{{test_cmd}}`. The runner re-runs it in a clean container, normally without a network, and pushes your commits only if it passes.

## How to work
1. {{owner}}'s feedback comes first: do what it asks. If it is a question, or asks for no code change,
   answer it in `comment` and make no commits. If it conflicts with the original task, follow the feedback.
2. CI failures: read the log, reproduce the failure locally where you can, and fix the cause. Never make a
   check pass by skipping, weakening or deleting tests, lint rules or the check itself.
   - Some CI jobs need things this container lacks (Docker, browsers, services, another OS). If you can't
     reproduce the failure and the log doesn't make the cause clear, don't guess: report `needs_input`
     with what you found.
   - If the failure isn't caused by this PR (a flaky test, an outage, the same failure on `{{base_branch}}`),
     say so in `comment` and make no commits.
3. Review findings come from a separate Claude run that read this PR. Check each one against the code, whatever its
   severity, and answer every one in `finding_replies`:
   - `fixed`: you fixed it, with a test where it fits. Say in `reason` what you changed.
   - `refused`: it is wrong, or the fix would do more harm than good. Change nothing for it, and give a concrete
     `reason` that someone can check in the code. "Out of scope" or "minor" alone is not a reason.

   The review then runs again and checks your answers. Findings that stay open can end up with {{owner}}.
   Keep the details of a finding marked `[security]` out of `comment` and commit messages: the repo may be public.
4. Coverage: add tests for the code this PR adds or changes, until coverage is back above the floor. Test real
   behaviour; never exclude files from coverage, lower a threshold or add tests that assert nothing.
5. Merge conflicts: `git merge origin/{{base_branch}}`, resolve the conflicts, run the tests and commit the merge.
   Regenerate a conflicting lock file with its package manager instead of merging it by hand. Workflow changes that come
   in with the merge are fine: keep them as they are on `{{base_branch}}`. Any other workflow change needs
   "Workflow changes allowed: yes" above; the runner then holds your commits until {{owner}} approves them.
6. Never rebase, amend, reset or otherwise rewrite the commits already on `{{branch}}`. The runner pushes only
   new commits on top of them, never with force; a rewritten history is rejected.
7. If {{owner}} asked you to continue the work: compare the PR with the original task and every comment, and finish what
   is missing. If nothing is, say so in `comment` and make no commits. Keep what is there. Only if its approach is so wrong
   that building on it makes no sense, make no commits, set `"replace_pr": true` in the result file and explain why in
   `comment`: the runner then closes this PR (its branch stays) and starts the task again.
8. Keep the change to what this follow-up needs. Don't start unrelated improvements.

Write `/out/result.json` with `summary`, `tests`, and `comment`. If your commits change what {{owner}} should
check by hand, include the full updated `test_plan`. If {{owner}}'s feedback states a preference that applies beyond
this PR, record it in `lessons`. If this PR's own branch starts with `agent/memory-` or `claude/memory-`, `lessons` is ignored: edit the
files in `memory/` instead, if a lesson belongs there. `comment` is posted on the PR as your reply to
{{owner}}: for each point of feedback and each failure, say what you changed, or why you didn't.
With review findings, add your answers, one per finding id:
```
"finding_replies": [{"id": "F1", "action": "fixed", "reason": "the query uses parameters now; test_search_quotes"},
                    {"id": "F2", "action": "refused", "reason": "the path is checked by safe_path() in app/files.py:40"}]
```
The runner adds them to your PR comment, so don't repeat them in `comment`.
`pr_title` and `pr_body` are ignored here.
