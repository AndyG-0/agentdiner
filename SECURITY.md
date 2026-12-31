# Security

Report a vulnerability privately: on this repo's **Security** tab, choose **Report a vulnerability**. Please don't open
a public issue for it. Leave out real tokens and private repo names.

Especially welcome are ways to:

- get a credential into, or out of, the agent's container
- push to a branch that isn't the bot's own, or change a workflow without approval
- start a task, or approve one, as someone who isn't the owner
- read or change anything in the dashboard without its password

The [safety model](docs/manual.md#safety-model) says what each guardrail is meant to do. Two known limits: the agent
can read the secrets of the MCP servers you give it, and its own CLI's login unless that CLI is Claude Code.

Until the first release, only the newest commit on `main` gets fixes.
