# The API

`http://<server-ip>:18080/api/v1` gives scripts and widgets the same information as the page. `/api/v1/openapi.json`
describes every request and answer. The page uses it too.

**A read-only token** can't change anything, and reads only what its scopes cover:

| Scope | Opens |
|---|---|
| `status:read` | `/status`: what the runner is doing, its limits, and recent results. The titles of the current and recent tasks are in it. The queue and the PRs are only there with the two scopes below. `/metrics`: the numbers of the [Metrics](metrics.md) page, with the names of the repos. |
| `tasks:read` | `/tasks`, `/tasks/{n}`, `/tasks/{n}/messages`, `/forms` |
| `prs:read` | `/prs`, `/prs/{owner}/{repo}/{n}` |
| `logs:read` | `/runs/{date}/{run}/activity` |

Everything else needs a sign-in with the password. Tasks and PRs are only there when
[tasks live on the server](task-storage.md). To make a token, use **Settings** in
the dashboard, or:

```bash
url=http://<server-ip>:18080
read -rs -p "Dashboard password: " pw; echo
session=$(jq -n --arg p "$pw" '{password: $p}' |
  curl -s "$url/api/v1/session" -H "Origin: $url" --json @- | jq -r .token)
curl -s "$url/api/v1/tokens" -H "Origin: $url" -H "Authorization: Bearer $session" \
  --json '{"name": "widget", "scopes": ["status:read"]}'
```

The answer shows the token once. Use it as `Authorization: Bearer cqt_…`. `GET /tokens` lists the tokens and
`DELETE /tokens/{id}` revokes one, both with the session. `/mcp-servers`, `/clis` and `/runners` need the session too. The server keeps only a keyed hash of each, in
`state/api-tokens.json`. A new dashboard password ends all of them.

**Let Claude read the queue.** With the `queue-data` skill (`.claude/skills/queue-data`), Claude Code on a Mac can
answer questions like "why didn't this PR merge?" from the API. It only sends GET requests. Set it up once:

1. In **Settings**, make a token named `claude-code` with all four scopes.
2. Store it in the Keychain. The command asks for it, so it stays out of your shell history:
   `security add-generic-password -a "$USER" -s agentdiner-api -w`
3. Save the address: `mkdir -p ~/.config/agentdiner && echo 'http://<server-ip>:18080' > ~/.config/agentdiner/url`

To end its access, revoke the token in **Settings**.
