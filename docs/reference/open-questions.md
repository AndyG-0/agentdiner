# Spikes (things the docs don't settle)

| | Question | Status |
|---|---|---|
| S1 | What a usage-limit failure looks like in `-p` JSON. Does `CLAUDE_CODE_RETRY_WATCHDOG_MAX_USAGE_LIMIT_WAIT_MS=0` make it fail fast? | Open. Check `claude.json` and `claude.stderr` the first time a limit is hit. `classify()` looks for "hit your … limit" or HTTP 429. |
| S2 | Does the status line fire in `-p`, giving the real reset time and usage %? | **Apparently not** (no `state/usage.json` after the first run). The weekly reset comes from `window.reset` in config.toml: keep it in sync with `/usage`. The 5-hour reset and the weekly percentage, which `reserve_pct` needs, do come through, in the agent's output (`rate_limit_event`). |
| S3 | Can a fine-grained PAT reach collaborator repos? | **No.** Use a classic `repo` PAT. |
| S4 | Do denied tool calls get reported, with the run carrying on? | Check after the first real runs: `python3 -c 'import json,sys; [print(f, json.load(open(f)).get("permission_denials")) for f in sys.argv[1:]]' /srv/claude-runner/logs/*/*/claude.json` |
