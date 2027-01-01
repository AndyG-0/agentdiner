# Previews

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
- One-time server setup, operating and troubleshooting: [docs/preview-server-setup.md](../preview-server-setup.md).

## Edge copies

Each repo can also have one long-lived **edge copy** of its default branch, at a fixed link like
`http://<server-ip>:18000/`. A merge reaches it within minutes, with no step from you.

- **How a merge gets there:** the repo's release workflow pushes `ghcr.io/<owner>/<image>:edge` on every push to the
  default branch (the `release` standard, from [docs/templates/edge-release.yml](https://github.com/AndyG-0/agentdiner/blob/main/docs/templates/edge-release.yml)).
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
