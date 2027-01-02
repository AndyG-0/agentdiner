# What a run may reach

`[egress] mode` in `config.toml`:

| Mode | What happens |
|---|---|
| `"off"`, or not set | The agent's container has an ordinary network. |
| `"log"` | The container's only way out is a proxy, `cq-gate.py` in a second container. It **refuses nothing**. It writes down each address that a run asks for, and whether the list has it. |
| `"block"` | The same proxy, and it refuses what isn't on the list, at once and with the reason. It refuses private addresses too (your home network), also when a name on the list points to one. A chat reply may read every website on the internet, but nothing at home. In a research task, only Claude's own page reader and web search may: see below. |

Start with `"log"`, and look at the Metrics page after about a week. Add what the repos need, then switch to `"block"`.
To undo it, set `"log"` again. An agent is told in its instructions that there is a list. It names an address that it
missed in its result, or asks you if the task can't go on without it.

**Allowing an address while a task runs:** with `"block"`, the task's page lists what its runs were refused.

| Button | What it does |
|---|---|
| Allow for this task | The run that is going on can use it within seconds. So can later runs of the task, their tests, and the review and follow-ups of its PR. If the task is blocked, it is queued again. If you had pressed **Run now** on it, it also starts again at once, or when a pause ends. |
| Allow only this page | The same, but only for the path of one request, and what is under it. |
| Always for this repo, Always for all repos | The same, and it opens a pull request on your settings repo. |
| Ignore | It stays refused, and the page stops asking. |

In a research task, the page also shows the full addresses of the newest requests. Read them before you allow one: a script
can hide data in a long address, most often after the `?`. A rule for one page allows anything after the `?`.

Only you can do this, and *Undo* takes it back for the task. An address on a private network can't be allowed here. It
needs [tasks on the server](task-storage.md).

**Research tasks** have two ways out with `"block"`:

| What | May read |
|---|---|
| Claude's web search and page reader (WebFetch) | Every public website, nothing at home |
| Commands, scripts and MCP servers | Only the list, as in a code task. What is refused is on the task's page. |

- **How they are kept apart:** Claude writes down each page that it is about to fetch, in output that the programs it
  starts can't write to. The runner passes the address on to the proxy, which lets a request through only if it asks for
  exactly that page. The proxy sends a request of its own, so nothing that a script adds goes along.
- **What the proxy sees:** it decrypts all traffic of a research task, except that of hosts that the list has as a whole.
- **The other CLIs** have only the list in a research task, for their page reader too.

This covers the runs on tasks, the chat replies, and the part of the clean test re-run that has a network. Two short
calls to Claude that have no tools (the usage check, and the check whether your words ask to start work) don't go through
it.

- **The list of a run:** a built-in part (npm, PyPI, GitHub and Playwright's browsers: `BUILTIN` in
  `runner/bin/egress.py`), the AI service of its CLI, the MCP servers it gets, `[egress] allow` in `config.toml`, and
  `egress` of the repo in `repos.toml`.
- **A rule** is a host (`"api.example.com"`), a domain with its subdomains (`".example.com"`), either with a port
  (`"example.com:8443"`), or a regular expression for the whole host name (`'re:cdn[0-9]+\.example\.com'`, in single
  quotes). IP addresses are refused, so that those of your home network stay out of git.
- **A rule for a part of a host:**

    | Rule | Allows |
    |---|---|
    | `"example.com/docs"` | That path and what is under it. |
    | `"github:octo-owner/webapp"` | One repo, wherever GitHub serves it: clones, the API, archives, single files, release downloads. |
    | `"github:octo-owner"` | All repos of that owner. |
    | `"read:example.com"` | Only reading (`GET`, and `git fetch`). `read:` also goes before the other forms. |
    | `'re:cdn[0-9]+\.example\.com/v[0-9]+/.*'` | A regular expression for the host, and after the first `/` one for the whole path. |

    A rule for the whole host wins over these. `read:` stops changes, not leaks: an address that is only read can still
    carry data out.

- **Not all of GitHub:** the built-in list allows all of it. `builtin = ["packages", "playwright"]` under `[egress]`
  leaves its `"github"` part out. Then allow what the runs need, such as `"github:octo-owner"`. A run can always read its
  own repo.
- **What it saw** is in `egress.json` in the run's log folder: host, port, how often, whether it is on the list, and
  whether it is on a private network (`lan`). The [Metrics](metrics.md) page adds them up. `runner.log` gets one line per
  run with the addresses that aren't on the list.
- **What you aren't asked about:** some CLIs ask for addresses that they work without, such as Antigravity for
  `play.googleapis.com` and `lh3.googleusercontent.com`. They stay refused, but the task's page and the Metrics page leave
  them out of that CLI's runs. `egress.json` and `runner.log` still have them, so look there if the CLI stops working after
  an update. If you need one, add it to `[egress] allow` or to `egress` of the repo.
- **What the proxy can see:** host names only, not what is sent. There are two exceptions: a host that has only rules for
  a part of it, and in a research task every host that isn't on the list. It decrypts the traffic of those, and of no
  others: never that of the AI service, which is always allowed as a whole. Of a request that isn't on the list, it writes
  down the start of the path, and in a research task the full address, up to 2000 characters. Nothing needs setting up:
  each run gets a certificate authority of its own, which only its container trusts. The key never leaves the proxy's
  container, and is gone when the run ends.
- **What doesn't work with a host that is decrypted:** WebSockets, gRPC, and programs that bring their own list of
  certificates (Java, some Rust programs). They count as `failed` in the run's `egress.json`. Use a rule for the
  whole host instead.
- **To add an address,** open *Addresses agents asked for* on the dashboard's Metrics page:
    - *Add to config* opens a pull request on your settings repo, for one repo or for all. Rules you add before you merge
        it go into the same one. It changes the settings, so only you can merge it, on GitHub. It needs
        [tasks on the server](task-storage.md).
    - *Copy as TOML* gives the lines for all addresses that aren't on the list, to paste them yourself.
    - Addresses on a private network can't be added there. An agent can be tricked into asking for an address, so add only
        what the repo needs.
- **Something at home:** the MCP servers of the Settings page are always allowed. For anything else, put its name in
  `lan = ["nas.example.lan:8443"]` under `[egress]`: one host at a time, for every repo. A name in `allow` isn't enough
  for `"block"`, so that a harmless name that points to your router gets an agent nowhere.
- **What `"block"` doesn't stop:** an agent can still put data in what it sends to an allowed address. In chat, and with
  the page reader of a research task, it can put data in the address of any website: a planted instruction can ask it to.
  Give a research task no repo that it doesn't need.
- **Programs that ignore `HTTP_PROXY` and `HTTPS_PROXY` have no network**, such as `git` over SSH or a database client.
  If a repo needs one, set the mode to `"off"`.
- **If the proxy can't start:** with `"log"` the run goes on with an ordinary network, and `runner.log` says why
  (`runs without the egress gate`). With `"block"` it is tried once more. Then the task is blocked, with the reason. Podman needs `netavark` and `aardvark-dns` for it.
