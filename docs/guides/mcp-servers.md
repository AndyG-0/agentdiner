# MCP servers

MCP servers give the agent more tools, for example to search a documentation site or read an issue tracker. They are
in the dashboard under **Settings**. A change counts from the next task or reply on. The connectors of your claude.ai
account don't reach the runner.

**Built in**, on from the start, free and without a login:

| Server | What for | Who gets it |
|---|---|---|
| `context7` | Current documentation of libraries. Library names and the agent's questions go to Context7. The agent is told to leave out private code and names. | Tasks and chat replies |
| `playwright` | A browser in the agent's container, to look at an app after changing it. It comes with the image, and the tools that run the agent's own code in the page or upload files are left out. | Tasks |

You can turn them off, choose their repos, kinds of run and tools, and give them headers or variables. Their address or
command comes with the runner, and they can't be removed. A server of your own that already had one of these names stays
as it is.

**When Context7's limit is reached,** the runner leaves it out of runs for an hour, then tries it again. Each time the
limit is still there, the pause is twice as long, up to a day. Settings shows until when. Without a key the limit is low;
a free account's key allows 1,000 calls a month: edit the server and add it as the header `CONTEXT7_API_KEY`. Any change
to the server ends the pause. Servers that you add yourself are never paused.

| Setting | Meaning |
|---|---|
| Type | **Remote**: an `http(s)` address. **Local**: a command that starts the server inside the agent's container, which has `npx`, `uvx`, `node` and `python3`. No shell runs it, so `&&`, `|` and `~` don't work. |
| Headers or environment variables | For keys and other secrets, such as `Authorization` = `Bearer …`. The page shows which ones are set, never their values. The address and the command are shown, so keep secrets out of them. |
| Who gets it | Tasks and chat replies, both on at first, with the same settings and sign-in. A reply is told to only look things up, but nothing enforces that for a server's tools: name the harmless ones under Tools, or turn replies off. A reply knows which servers a run on the task gets, also when it has none itself. |
| Repos | All, or the chosen ones. With chosen repos, a task without a repo doesn't get it. |
| Tools | All, or only the named ones. The agent can't call the others. |

The list says how each server started in the last run that had it. One that doesn't start is left out, and the task goes
on without it. Claude Code waits up to a minute for the servers at the start of a run, as `npx` and `uvx` download a
local one each time.

**Signing in.** Services such as Notion, Linear, Sentry and Atlassian want a sign-in in the browser (OAuth). Save the
server without an `Authorization` header, then press **Sign in**:

1. Look at the permissions, untick what the agent doesn't need, and open the link.
2. After you approve, the browser goes to a page on `localhost` that **doesn't load**. That is expected: services send
   you back only to HTTPS or to your own machine, and the dashboard is neither.
3. Copy the whole address of that page into the dashboard and press **Finish**, within 10 minutes of getting the link.

The runner renews the login by itself, also during a long task. When the service ends it, the server is left out of
runs, Settings says **sign in again**, and you get one [notification](dashboard.md#notifications). A new address for the server
ends its login. **Sign out** forgets the login, and revokes it if the service can do that. A service that doesn't
register apps by itself, such as GitHub, asks for a client ID; an access token in a header is simpler there. Gmail,
Google Calendar and Microsoft 365 at Anthropic's addresses work only through claude.ai.

**How secrets are stored.** Header values, variables and logins are in `secrets/mcp.cred` and `secrets/mcp-oauth.cred`,
encrypted by `systemd-creds --user` (systemd 256 or newer) for this user on this server. Without working encryption,
nothing is saved.

- This protects copies of the files, such as a backup of `/srv/claude-runner`. The key is in `/var/lib/systemd/`, so a stolen
  disk or a backup of the whole disk is covered only if systemd can also use a TPM chip: `systemd-creds has-tpm2` must
  say `yes`, not `partial`.
- It doesn't protect against someone who controls the `claude-runner` account or root: the runner has to decrypt them
  without you.
- The files can't move to another machine. After a reinstall, Settings says that they can't be read: clear them there,
  enter the keys and sign in again.

**Before you add one:**

- **A local server is third-party code.** It runs as the same user as the agent, next to its Claude token and the
  checkout, and has network access. Use only ones you trust, and pin the version (`npx -y some-server@1.2.3`), so that a
  hijacked update doesn't reach you.
- **The agent can use every secret you give a server, and read it.** That includes a login's current access token, but not
  its refresh token. Planted text in a web page could make it leak one. Use a key or permissions that can do as little as
  possible: read-only, one project, with an expiry date. A local server
  can read the secrets of every other server in the same run too.
- **A server's answers are untrusted text**, and can carry planted instructions. The prompts say so, but that isn't a
  guarantee. A server that can change or send things makes a successful injection worse, so name only the tools you need.

The dashboard hides stored values of 8 characters or more wherever it would show them, such as in the activity of a run.
It no longer hides a value that you replaced or removed, so revoke old keys where they were made. The log files on the
server are not changed.

Not supported: servers that come as a Docker image. The other settings are in `state/mcp-servers.json`; none of this is
in git.
