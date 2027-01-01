"""What an agent container may reach: the rules, and the proxy that is its only way out.

A run gets a network of its own without a route to anywhere, and next to it a second container, cq-gate.py, that is also
on an ordinary network. The agent's container gets HTTP(S)_PROXY pointing there. The gate writes down which addresses a
run asks for, and whether the list has them. With `[egress] mode = "log"` in config.toml it refuses nothing; with "block",
what isn't on the list, and every address on a private network. `[egress] lan` and the MCP servers are the exception to
the second. Chat may then still read all of the internet. So may the reader of a research task (Claude's WebFetch), but
not its commands: executor.py tells the gate which pages the agent asked for. What was refused is on the task's page,
where the owner can allow it for the task: executor.py passes that on, also to a gate that is already running.

The list of a run: DEFAULT, what its CLI needs, the owner's MCP servers, `[egress] allow` in config.toml and the repo's
`egress` in repos.toml. A rule is a host (`api.example.com`), a domain with its subdomains (`.example.com`), either with
a port (`example.com:8443`), or a regular expression for the whole host name (`re:cdn[0-9]+\\.example\\.com`).

A rule can also be for a part of a host: `example.com/a/b` for that path and what is under it, `github:owner/repo` for a
repo wherever GitHub serves it, and `read:` before any of these for reading only. The gate decrypts the traffic of the
hosts that have only such rules, with a certificate authority of its own that only this run's container trusts.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import re
import shutil
import subprocess
import tomllib
import urllib.parse
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

log = logging.getLogger("agentdiner")

MODES = ("off", "log", "block")
KEYS = ("mode", "builtin", "allow", "lan")
# The built-in list. `[egress] builtin` in config.toml names the parts that count; without it, all do.
BUILTIN = {
    # npm, PyPI, and the Pythons that uv installs
    "packages": (
        "registry.npmjs.org",
        "pypi.org",
        "files.pythonhosted.org",
        "releases.astral.sh",
    ),
    # clones, the API, archives, single files and release downloads
    "github": (
        "github.com",
        "api.github.com",
        "codeload.github.com",
        "raw.githubusercontent.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    ),
    # Playwright's browsers
    "playwright": (
        "cdn.playwright.dev",
        "playwright.download.prss.microsoft.com",
    ),
}
DEFAULT = tuple(host for part in BUILTIN.values() for host in part)
HOST_RULE = re.compile(r"\.?(?=.*[a-z])[a-z0-9-]+(\.[a-z0-9-]+)+(:[0-9]{1,5})?")
PATH_RULE = re.compile(r"(/(?!\.{1,2}(/|$))[A-Za-z0-9._@~+-]+)+/?")
GITHUB_RULE = re.compile(r"github:([A-Za-z0-9-]+)(/(?!\.{1,2}$)[A-Za-z0-9._-]+)?")
SCRIPT = Path(__file__).with_name("cq-gate.py")
PORT = 3128
GATE = "cq-gate"  # the gate's name on the run's network
LABEL = "agentdiner.egress"
CERTS = "/egress-certs"  # in the agent's container
RECORD = "egress.json"  # in a run's log folder
RECORD_SIZE_MAX = 1_000_000
ALLOWED = "allowed.json"  # next to the gate's record: what the owner allowed for the task
PAGES = "pages.json"  # there too: what the agent's reader is about to fetch
PAGES_MAX = 200  # the newest ones; the gate remembers those it has seen
COMMAND_TIMEOUT_S = 60
# Run once in the agent's image on the run's network: can the CLI's service be reached through the gate?
CHECK = """
import socket, sys, time
for _ in range(20):
    try:
        with socket.create_connection((sys.argv[1], int(sys.argv[2])), 5) as s:
            s.settimeout(25)
            s.sendall(f"CONNECT {sys.argv[3]}:443 HTTP/1.1\\r\\n\\r\\n".encode())
            answer = s.recv(200).decode("latin-1").splitlines()[:1]
        sys.exit(0 if answer and " 200 " in answer[0] else f"the gate answered: {answer}")
    except OSError as e:
        error = e
        time.sleep(0.5)
sys.exit(f"the gate can't be reached: {error}")
"""


class EgressError(RuntimeError):
    """The gate can't be used for this run. The text says why."""


def rule_problem(rule: object) -> str | None:
    """What is wrong with a rule in config.toml or repos.toml. An IP address is refused: those of a home network don't
    belong in git, and the MCP servers of the Settings page are on the list by themselves."""
    own = rule.removeprefix("read:") if isinstance(rule, str) else ""
    host, slash, path = own.partition("/")
    if host.startswith("re:") and host != "re:":
        try:
            for part in (host[3:], path):
                re.compile(part)
        except re.error as e:
            return f"{rule!r} is not a regular expression: {e}"
        return None
    if GITHUB_RULE.fullmatch(own) or (HOST_RULE.fullmatch(host) and (not slash or PATH_RULE.fullmatch(f"/{path}"))):
        return None
    return (
        f"{rule!r} must be a lowercase host name or .domain (optionally :port and a /path), github:owner/repo, or "
        "re:<regular expression>, with or without read: before it"
    )


def lan_problem(rule: object) -> str | None:
    """What is wrong with an entry of `[egress] lan`: only one host at a time, by name."""
    if isinstance(rule, str) and HOST_RULE.fullmatch(rule) and not rule.startswith("."):
        return None
    return f"{rule!r} must be a lowercase host name, optionally with :port"


def expand(rule: str) -> list[str]:
    """The rules that the gate knows, for one of the settings."""
    read = "read:" if rule.startswith("read:") else ""
    if not (found := GITHUB_RULE.fullmatch(rule.removeprefix("read:"))):
        return [rule]
    name = found[1] + (found[2] or "")
    places = [f"github.com/{name}", f"api.github.com/repos/{name}"]
    places += [f"codeload.github.com/{name}", f"raw.githubusercontent.com/{name}"]
    if found[2]:
        places.append(f"github.com/{name.removesuffix('.git')}.git")
    # Where GitHub sends you for a release's files. The address doesn't name the repo, but it is signed: without the
    # page of the release, nobody can make one.
    files = ["read:release-assets.githubusercontent.com", "read:objects.githubusercontent.com"]
    return [*(read + p for p in places), *files]


def looks_inside(rule: str) -> bool:
    """Whether the gate has to decrypt for it."""
    return rule.startswith("read:") or "/" in rule


def add_rule(text: str, repo: str, rule: str) -> str:
    """The text of config.toml (`repo` is empty) or repos.toml with this rule added: `[egress] allow`, or the repo's
    `egress`. The rest stays as it is, with its comments: the places where the rule can go are tried, until the file
    means what it meant plus the rule. The same text if it has the rule. Raises ValueError if there is no such place."""
    table, key = (["repo", repo], "egress") if repo else (["egress"], "allow")
    want = tomllib.loads(text)
    here: Any = want
    for name in table:
        here = here.setdefault(name, {}) if not repo else here.get(name)
        if not isinstance(here, dict):
            raise ValueError(f"it has no table for {repo or 'egress'}")
    rules = here.setdefault(key, [])
    if not isinstance(rules, list):
        raise ValueError(f"`{key}` isn't a list")
    if rule in rules:
        return text
    rules.append(rule)
    for new in _with_rule(text, table, key, json.dumps(rule, ensure_ascii=False)):
        with contextlib.suppress(tomllib.TOMLDecodeError):
            if _sorted(tomllib.loads(new), table, key) == _sorted(want, table, key):
                return new
    raise ValueError("no place found for the rule")


def _sorted(data: dict, table: list[str], key: str) -> dict:
    here = data = copy.deepcopy(data)
    for name in table:
        here = here.get(name, {})
    here[key] = sorted(here.get(key, []), key=str)
    return data


def _with_rule(text: str, table: list[str], key: str, rule: str) -> Iterator[str]:
    """Texts with the rule at a place that looks right, the nicest first. Some may be wrong: a line in a string can look
    like a table."""
    lines = text.splitlines(keepends=True)
    heads = [n for n, line in enumerate(lines) if line.lstrip().startswith("[") and _names(line)]
    for n in heads:
        if _names(lines[n]) != table:
            continue
        end = next((h for h in heads if h > n), len(lines))
        for k in range(n + 1, end):
            if found := re.match(rf"\s*{key}\s*=\s*\[", lines[k]):
                start = sum(map(len, lines[:k])) + found.end()
                yield from _in_list(text, start, rule)
        keys = [k for k in range(n + 1, end) if lines[k].strip() and not lines[k].lstrip().startswith("#")]
        last = next((k for k in range(max(keys, default=n) + 1, end) if not lines[k].strip()), end)
        for place in (last, n + 1):
            before = "".join(lines[:place])
            yield before + ("" if before.endswith("\n") else "\n") + f"{key} = [{rule}]\n" + "".join(lines[place:])
    if len(table) == 1:  # config.toml without the table
        yield text.rstrip("\n") + f"\n\n[{table[0]}]\n{key} = [{rule}]\n"


def _names(line: str) -> list[str]:
    """The parts of a table's name, if this line is the start of one."""
    try:
        here = tomllib.loads(line)
    except tomllib.TOMLDecodeError:
        return []
    out = []
    while isinstance(here, dict) and len(here) == 1:
        ((name, here),) = here.items()
        out.append(name)
    return out


def _in_list(text: str, start: int, rule: str) -> Iterator[str]:
    """`start`: after the `[` of the list."""
    for close in (m.start() for m in re.finditer(r"\]", text[start:])):
        inner, rest = text[start : start + close], text[start + close :]
        try:
            old = tomllib.loads(f"x = [{inner}]")["x"]
        except tomllib.TOMLDecodeError:
            continue  # that bracket is in a string or a comment
        if "\n" not in inner:
            yield text[:start] + (f"{inner.rstrip().rstrip(',')}, {rule}" if old else rule) + rest
        else:
            body, _, tail = inner.rpartition("\n")
            indent = re.match(r"\s*", body.rpartition("\n")[2])
            yield f"{text[:start]}{body}\n{indent[0] if indent else ''}{rule},\n{tail}{rest}"
            yield f"{text[:start]}{rule}, {inner}{rest}"
        return


def address(host: str, port: int) -> str:
    """As people write it. `host` can have a path (cq-gate.py's record): the port goes before that."""
    name, slash, path = host.partition("/")
    return name + ("" if port in (80, 443) else f":{port}") + slash + path


def suggestion(host: str, port: int, lan: bool) -> str:
    """The rule for an address that a run asked for. Empty if it can't have one, or shouldn't: one at home."""
    rule = address(host, port)
    if found := re.fullmatch(
        r"(?:github\.com|codeload\.github\.com|raw\.githubusercontent\.com|api\.github\.com/repos)/([^/]+/[^/]+)", rule
    ):
        rule = f"github:{found[1].removesuffix('.git')}"
    return "" if lan or rule_problem(rule) else rule


def mcp_rules(servers: dict[str, dict]) -> list[str]:
    """The addresses of the MCP servers that are not a program in the container, and of the owner's own model server. These
    may be on the home network."""
    out = []
    for server in servers.values():
        with contextlib.suppress(ValueError):
            url = urllib.parse.urlsplit(str(server.get("url") or ""))
            if url.hostname:
                port = url.port or (80 if url.scheme == "http" else 443)
                out.append(url.hostname if ":" in url.hostname else f"{url.hostname}:{port}")
    return out


def lan_rules(cfg: dict, servers: dict[str, dict]) -> list[str]:
    """What a run may reach, also on a private network."""
    own = []
    for rule in cfg.get("lan", []):
        if problem := lan_problem(rule):
            log.warning("egress rule left out: %s", problem)
        else:
            own.append(rule)
    return list(dict.fromkeys([*mcp_rules(servers), *own]))


def rules(cfg: dict, repo_cfg: dict, cli_hosts: Iterable[str], repo: str = "") -> list[str]:
    """The list of one run, without lan_rules() and the rules of the settings that can't be used. Its own repo can always
    be read."""
    parts = cfg.get("builtin")
    parts = parts if isinstance(parts, list) else list(BUILTIN)
    built_in = [host for name, hosts in BUILTIN.items() if name in parts for host in hosts]
    if repo and "github" not in parts:
        built_in += expand(f"read:github:{repo}")
    own = []
    for rule in [*cfg.get("allow", []), *repo_cfg.get("egress", [])]:
        if problem := rule_problem(rule):
            log.warning("egress rule left out: %s", problem)
        else:
            own += expand(rule)
    return list(dict.fromkeys([*built_in, *cli_hosts, *own]))


def about(cfg: dict, reader: bool, allowed: Iterable[str] = (), asks: bool = False) -> str:
    """For the agent's instructions: what it can't reach. Empty if nothing is refused. `reader`: its WebFetch can read
    every website. `allowed`: by the owner, for this task. `asks`: the owner sees what is refused and can allow it."""
    if cfg.get("mode") != "block":
        return ""
    web = (
        "\n- WebSearch and WebFetch can read every public website. If WebFetch gets a 403, the website itself refused it.\n"
        "  Commands, scripts and MCP servers can't: the next point is about them. So read pages with WebFetch."
        if reader
        else ""
    )
    extra = f"\n  The owner allowed for this task: {', '.join(allowed)}." if allowed else ""
    again = (
        "\n  The owner sees what was refused and can allow it while you work: before you give up on it, try it once more."
        if asks
        else ""
    )
    return (
        f"{web}\n- Your network has a list of allowed addresses: package registries, GitHub and what the owner added. A proxy\n"
        "  refuses the rest with 403 (`cq-gate: … is not on the list`); some programs only say that the proxy or the\n"
        "  connection failed. Don't look for a way around it. Go on without that address if you can, and name it in your\n"
        "  result. If the task can't be done without it, report `needs_input` with the exact address and what it is for."
        f"{again}{extra}"
    )


def proxy_env() -> dict[str, str]:
    """What sends the programs in the container through the gate. Node's own fetch needs the last one."""
    url, direct = f"http://{GATE}:{PORT}", "localhost,127.0.0.1,::1,0.0.0.0,.localhost"
    return {
        **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"), url),
        **dict.fromkeys(("NO_PROXY", "no_proxy"), direct),
        "NODE_USE_ENV_PROXY": "1",
    }


def certs_env() -> dict[str, str]:
    """What makes the programs in the container trust the gate's certificates, next to the usual ones."""
    names = ("SSL_CERT_FILE", "GIT_SSL_CAINFO", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "PIP_CERT")
    return {**dict.fromkeys(names, f"{CERTS}/bundle.crt"), "NODE_EXTRA_CA_CERTS": f"{CERTS}/ca.crt"}


def _podman(env: dict[str, str], *args: str) -> str:
    try:
        p = subprocess.run(["podman", *args], text=True, capture_output=True, timeout=COMMAND_TIMEOUT_S, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise EgressError(f"podman {args[0]}: {type(e).__name__}") from None
    if p.returncode:
        raise EgressError(f"podman {args[0]}: {p.stderr.strip()[-300:]}")
    return p.stdout


@contextlib.contextmanager
def gate(
    name: str,
    image: str,
    allow: list[str],
    folder: Path,
    user: str,
    check: str,
    env: dict[str, str],
    *,
    lan: Iterable[str] = (),
    block: bool = False,
    web: bool = False,
    pages: bool = False,
    allowed: list[str] | None = None,
    label: str = "",
) -> Iterator[list[str]]:
    """The gate for the container `name`, for as long as that runs. Gives podman's options for that container.

    `folder`: for the gate's record. `user`: podman's --userns, so that the record belongs to the runner. `check`: a
    host that has to be reachable. `lan`: rules for hosts that may be on a private network. `block`: refuse what isn't
    on the list; with `web` only what isn't on the internet; with `pages` the web pages that write_pages() names get
    through too. `allowed`: more rules, which write_allowed() can change while the gate runs. `label`: for the gate's
    containers. Their names start with `name`, so that whatever removes a stopped run's containers by their prefix and
    label takes them too."""
    inside, outside, sidecar = f"{name}-in", f"{name}-out", f"{name}-gate"
    base = ["run", "--rm", user, "--security-opt", "no-new-privileges", "--cap-drop", "all", "--read-only"]
    base += ["--label", label] if label else []
    web, pages = web and block, pages and block
    certs = (
        folder.with_name(f"{folder.name}-certs")
        if not web and (pages or any(map(looks_inside, [*allow, *(allowed or [])])))
        else None
    )
    how = ["--public", *(["--open-web"] if web else [])] if block else ["--log-only"]
    limits = ["--memory", "128m", "--cpus", "0.5", "--pids-limit", "64"]

    def remove() -> None:
        for args in (["stop", "--ignore", "-t", "5", sidecar], ["network", "rm", "-f", inside, outside]):
            with contextlib.suppress(EgressError):  # the next run removes what is left
                _podman(env, *args)

    with contextlib.suppress(EgressError):
        _podman(env, "network", "prune", "-f", "--filter", f"label={LABEL}", "--filter", "until=1h")
    for path in filter(None, (folder, certs)):
        shutil.rmtree(path, ignore_errors=True)
        path.mkdir(parents=True)
    if allowed is not None:
        write_allowed(folder, allowed)
        how.append(f"--allow-file=/record/{ALLOWED}")
    if pages:
        write_pages(folder, [])
        how.append(f"--reader-file=/record/{PAGES}")
    remove()  # of a run with this name that was cut off
    try:
        _podman(env, "network", "create", "--internal", "--label", LABEL, inside)
        _podman(env, "network", "create", "--label", LABEL, outside)
        _podman(
            env, *base, *limits, "-d", "--name", sidecar,
            "--network", f"{inside}:alias={GATE}", "--network", outside,
            "-v", f"{SCRIPT}:/cq-gate.py:ro,z", "-v", f"{folder}:/record:Z",
            *(["-v", f"{certs}:/certs:z"] if certs else []), image,
            "python3", "-u", "/cq-gate.py", "--proxy-port", str(PORT), *how, "--record", f"/record/{RECORD}",
            *(["--certs", "/certs"] if certs else []), *(f"--allow={rule}" for rule in allow),
            *(f"--allow-lan={rule}" for rule in lan),
        )  # fmt: skip
        _podman(
            env, *base, *limits, "--name", f"{name}-check", "--network", inside, image,
            "python3", "-c", CHECK, GATE, str(PORT), check,
        )  # fmt: skip
        options, more = ["--network", inside], proxy_env()
        if certs:
            options += ["-v", f"{certs}:{CERTS}:ro,z"]
            more |= certs_env()
        yield [*options, *(a for k, v in more.items() for a in ("-e", f"{k}={v}"))]
    finally:
        remove()
        if certs:
            shutil.rmtree(certs, ignore_errors=True)


def read(path: Path) -> dict | None:
    """The gate's record, or None. The gate makes it, but the agent chose the addresses in it."""
    try:
        if path.stat().st_size > RECORD_SIZE_MAX:
            return None
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) and isinstance(got.get("hosts"), list) else None


def write_allowed(folder: Path, rules: list[str]) -> None:
    _write(folder / ALLOWED, rules)


def write_pages(folder: Path, urls: list[str]) -> None:
    """All pages so far, in the order in which the agent asked for them."""
    _write(folder / PAGES, [{"id": n, "url": url} for n, url in enumerate(urls, 1)][-PAGES_MAX:])


def _write(path: Path, data: object) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


class Ask(NamedTuple):
    """Something that the gate refused, as the owner should see it."""

    address: str  # the rule that would allow it, or its address if there is none
    private: bool  # on a private network
    times: int
    urls: tuple[tuple[str, str, bool], ...] = ()  # the newest: method, full address, and whether that was cut off


def asks(record: dict | None) -> list[Ask]:
    """What the gate refused. A request that it couldn't make sense of isn't there: no rule would help."""
    out: dict[str, Ask] = {}
    for h in (record or {}).get("hosts", []):
        if h.get("refused") and (h["lan"] or not h["listed"]):
            name = suggestion(h["host"], h["port"], h["lan"]) or address(h["host"], h["port"])
            old = out.get(name, Ask(name, False, 0))
            urls = tuple((u["method"], u["url"], bool(u.get("cut"))) for u in h.get("urls", []))
            out[name] = Ask(name, old.private or h["lan"], old.times + h["refused"], old.urls + urls)
    return list(out.values())


def worth_showing(record: dict, unneeded: Iterable[str]) -> dict:
    """The record without what the run's CLI asks for but doesn't need (`unneeded` in clis/base.py). One that is on the list,
    on a private network or on another port stays."""
    skip = set(unneeded)
    hosts = [h for h in record["hosts"] if h["listed"] or h["lan"] or h["port"] != 443 or h["host"] not in skip]
    return {**record, "hosts": hosts}


def page_rule(method: str, url: str) -> str:
    """The rule for one page and what is under it, whatever comes after the `?`. Empty if it can't have one."""
    try:
        parts = urllib.parse.urlsplit(url)
        rule = address(f"{parts.hostname or ''}{parts.path.rstrip('/')}", parts.port or 443)
    except ValueError:
        return ""
    rule = f"read:{rule}" if method in ("GET", "HEAD") else rule
    return "" if parts.path in ("", "/") or rule_problem(rule) else rule


def refused(record: dict | None) -> list[str]:
    """The addresses that the gate refused."""
    return [address(h["host"], h["port"]) for h in (record or {}).get("hosts", []) if h.get("refused")]


def summary(record: dict) -> str:
    """One line for the log."""
    hosts = record["hosts"]
    odd = [
        f"{h['host'] if '/' in h['host'] else h['host'] + ':' + str(h['port'])}{' (private network)' if h['lan'] else ''}"
        for h in hosts
        if not h["listed"]
    ]
    more = f", and {len(odd) - 20} more" if len(odd) > 20 else ""
    no = f", refused: {len(refused(record))}" if refused(record) else ""
    return f"{len(hosts)} addresses{no}, not on the list: {', '.join(odd[:20]) or 'none'}{more}"
