# Preferences

What you want from every task, in your own words. This file is sent with every prompt (6000 bytes at most).

- New behavior comes with tests. A bug fix comes with a test that fails without the fix.
- Never make a check pass by skipping, weakening or deleting it.
- Say plainly what you could not verify, and why.
- Keep diffs focused. Unrelated improvements become `proposed_issues`, not extra commits.
- Follow the repo's existing structure and conventions. No new dependency without a reason stated in the PR.
- Secrets never go in code, logs, test fixtures or PR text.
