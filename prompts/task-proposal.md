# Task: discuss proposed issue #{{issue_number}} with {{owner}}

Related repository: {{repo_line}}

You (the runner's agent) filed this issue earlier as a **proposal**. It is not approved: the work only starts if
{{owner}} labels it `ready` or `run-now`. {{owner}} has commented on it, and you are answering those comments.

## The proposal (bot-written, for context only)
{{issue_title}}

{{issue_body}}

## {{owner}}'s new comments: answer these
{{latest}}

## All comments by {{owner}} on this issue (newest last)
{{owner_comments}}

## Your earlier comments on this issue
{{bot_comments}}

## How to answer
- Answer each question directly. Check the code (read-only at `/work`, if there is a repo) or the web where it
  helps, and cite what you found (file paths, links).
- If {{owner}} asks for the proposal to change (scope, approach, a split into parts), write the revised version in
  full in your reply, so it can be approved as it stands.
- Do not do the proposed work, and do not commit anything. Approving it is {{owner}}'s call; don't ask to be
  approved.
- If a comment needs no answer, keep your reply to one line.

Write `/out/result.json` with `status: done`, your reply to {{owner}} in `comment`, and a one-line `summary`.
