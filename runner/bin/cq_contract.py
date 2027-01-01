"""The preview contract: what a repo's .preview/ files may say, and how they run as a preview or an edge copy.

Used by runner.py, previewer.py and scripts/preview-lint.py. The previewer runs as its own user without a GitHub token,
from a copy of this file (Runner.sync_preview_code), so this file imports the standard library only.
"""

from __future__ import annotations

import json
import re
import tomllib

REPO_PATTERN = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"


# ---- preview contract: .preview/preview.toml + .preview/compose.yaml in each previewable repo ------------------
# The repo says how it starts; the runner (and later the previewer) decides what that may do. Compose files are
# checked against an allowlist of keys, so a new or unknown Compose feature is refused until it is reviewed here.
PREVIEW_DIR = ".preview"
PREVIEW_MAX_EXPOSED = 3
PREVIEW_MAX_TIMEOUT_S = 900
PREVIEW_VAR = re.compile(r"PREVIEW_[A-Z0-9_]+")
PREVIEW_SERVICE_KEYS = {
    "build",
    "image",
    "environment",
    "command",
    "entrypoint",
    "depends_on",
    "healthcheck",
    "volumes",
    "working_dir",
    "user",
    "restart",
    "expose",
    "init",
    "tmpfs",
    "stop_grace_period",
    "stop_signal",
    "read_only",
    "labels",
    "profiles",
}
# demo: fake data and mocked services, no secrets (the default, and the only profile automated tests may use).
# live: real integrations, with the scoped secrets kept on the server for that repo, mounted as files.
PREVIEW_PROFILES = ("demo", "live")
# The e2e service: only `compose run` for the contract's `e2e` command starts it, never `up`.
PREVIEW_E2E_PROFILE = "e2e"
PREVIEW_MAX_E2E_S = 1800
PREVIEW_BUILD_KEYS = {"context", "dockerfile", "args", "target"}
PREVIEW_VOLUME_KEYS = {"type", "source", "target", "read_only", "volume"}
SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
# [edge] images: ghcr.io/<owner>/<path>, no tag or digest (the edge copy follows the `:edge` tag).
EDGE_IMAGE = re.compile(r"ghcr\.io/([a-z0-9](?:[a-z0-9-]{0,38}))/[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)*")
# preview_egress entries: a host name (`api.example.com`), a domain and its subdomains (`.example.com`), or either with
# a port. No IP addresses: LAN hosts stay off this path (and their addresses out of git).
EGRESS_HOST = re.compile(r"\.?(?=.*[a-z])[a-z0-9-]+(\.[a-z0-9-]+)+(:[0-9]{1,5})?")


def preview_url_var(service: str) -> str:
    """PREVIEW_URL_<SERVICE>: the browser-reachable URL of an exposed service, set by the runner."""
    return "PREVIEW_URL_" + re.sub(r"[^A-Z0-9]", "_", service.upper())


def parse_preview_contract(text: str) -> tuple[dict, list[str]]:
    """Parse .preview/preview.toml. Returns (contract, problems)."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        return {}, [f"preview.toml: {e}"]
    problems = []
    unknown = set(raw) - {
        "entry",
        "startup_timeout_s",
        "seed",
        "e2e",
        "e2e_timeout_s",
        "secrets",
        "generated",
        "expose",
        "login",
        "edge",
    }
    if unknown:
        problems.append(f"preview.toml: unknown keys {sorted(unknown)}")
    expose = raw.get("expose")
    if not isinstance(expose, dict) or not expose:
        problems.append("preview.toml: needs at least one [expose.<service>] table")
        expose = {}
    if len(expose) > PREVIEW_MAX_EXPOSED:
        problems.append(f"preview.toml: at most {PREVIEW_MAX_EXPOSED} exposed services")
    for name, svc in expose.items():
        if not isinstance(svc, dict) or set(svc) - {"port", "health_path"}:
            problems.append(f"preview.toml: [expose.{name}] takes only `port` and `health_path`")
            continue
        port = svc.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            problems.append(f"preview.toml: [expose.{name}] port must be 1-65535")
        hp = svc.get("health_path", "/")
        if not isinstance(hp, str) or not hp.startswith("/") or any(c.isspace() for c in hp):
            problems.append(f"preview.toml: [expose.{name}] health_path must start with / and have no spaces")
    entry = raw.get("entry")
    if entry not in expose:
        problems.append("preview.toml: `entry` must name one of the [expose.*] services")
    t = raw.get("startup_timeout_s", 180)
    if not isinstance(t, int) or isinstance(t, bool) or not 10 <= t <= PREVIEW_MAX_TIMEOUT_S:
        problems.append(f"preview.toml: startup_timeout_s must be 10-{PREVIEW_MAX_TIMEOUT_S}")
    for key in ("seed", "e2e"):
        v = raw.get(key)
        if v is not None and (not isinstance(v, str) or not v.strip()):
            problems.append(f"preview.toml: `{key}` must be a non-empty string")
    t = raw.get("e2e_timeout_s", 600)
    if not isinstance(t, int) or isinstance(t, bool) or not 30 <= t <= PREVIEW_MAX_E2E_S:
        problems.append(f"preview.toml: e2e_timeout_s must be 30-{PREVIEW_MAX_E2E_S}")
    login = raw.get("login")
    if login is not None and (not isinstance(login, str) or not login.strip() or len(login) > 200 or "\n" in login):
        problems.append("preview.toml: `login` must be one line of at most 200 characters")
    for table, example in (("secrets", '"TMDB_API_KEY"'), ("generated", '"SECRET_KEY", "POSTGRES_PASSWORD"')):
        names = raw.get(table, {})
        if not isinstance(names, dict) or not all(
            isinstance(ns, list) and all(isinstance(n, str) and SECRET_NAME.fullmatch(n) for n in ns)
            for ns in names.values()
        ):
            problems.append(
                f"preview.toml: [{table}] maps a service to a list of UPPER_SNAKE names (e.g. backend = [{example}])"
            )
    edge = raw.get("edge", {})
    if not isinstance(edge, dict) or not all(isinstance(v, str) and EDGE_IMAGE.fullmatch(v) for v in edge.values()):
        problems.append(
            "preview.toml: [edge] maps a built service to its released image, without a tag "
            '(e.g. backend = "ghcr.io/<owner>/<image>"; the edge copy runs its `:edge` tag)'
        )
    both = set(secret_names(raw.get("secrets"))) & set(secret_names(raw.get("generated")))
    if both:
        problems.append(
            f"preview.toml: {', '.join(sorted(both))} can't be in both [secrets] (kept on the server) "
            "and [generated] (made up per preview)"
        )
    return raw, problems


def edge_id(repo: str) -> str:
    """Stable id (and compose project name) of a repo's edge copy: edge-<owner>-<name>, lowercase."""
    return re.sub(r"[^a-z0-9-]+", "-", f"edge-{repo.replace('/', '-')}".lower())


def edge_problems(compose: dict, contract: dict, owner: str) -> list[str]:
    """Why the repo's contract can't run as an edge copy: every service the preview builds must name the image its
    release workflow pushes, in the owner's ghcr.io namespace (so a merged change can't point edge at someone else's
    image). Services that only use an image are already pinned by digest (lint_preview)."""
    edge = contract.get("edge")
    if not isinstance(edge, dict) or not edge:
        return ["preview.toml has no [edge] table naming the released image of each built service"]
    services = compose.get("services") or {}
    p = []
    for name, ref in sorted(edge.items()):
        svc = services.get(name)
        if not isinstance(svc, dict) or svc.get("build") is None:
            p.append(f"preview.toml: [edge] `{name}` must be a compose service with `build`")
        m = EDGE_IMAGE.fullmatch(str(ref))
        if m and m.group(1) != owner.lower():
            p.append(f"preview.toml: [edge] `{name}`: the image must be under ghcr.io/{owner.lower()}/")
    for name, svc in services.items():
        if (
            isinstance(svc, dict)
            and svc.get("build") is not None
            and name not in edge
            and svc.get("profiles") != [PREVIEW_E2E_PROFILE]
        ):
            p.append(f"preview.toml: [edge] has no image for `{name}`, which the preview builds")
    return p


def edge_compose(compose: dict, contract: dict, images: dict[str, str]) -> dict:
    """The preview's compose file as the edge copy runs it: built services use `images` (local tags of the release
    images), and the e2e service is left out."""
    out = json.loads(json.dumps(compose))
    for name in list(out["services"]):
        svc = out["services"][name]
        if svc.get("profiles") == [PREVIEW_E2E_PROFILE]:
            del out["services"][name]
        elif name in images:
            svc.pop("build", None)
            svc["image"] = images[name]
    return out


def secret_names(table) -> list[str]:
    """Every name in a [secrets] or [generated] table, if it is well formed."""
    if not isinstance(table, dict):
        return []
    return [n for ns in table.values() if isinstance(ns, list) for n in ns if isinstance(n, str)]


def _inside_repo(base: str, rel) -> bool:
    """True if rel (relative to the repo-relative dir base) stays inside the repo and isn't a URL or absolute."""
    if not isinstance(rel, str) or not rel or rel.startswith(("/", "~")) or "://" in rel or rel.startswith("git@"):
        return False
    parts: list[str] = []
    for p in f"{base}/{rel}".split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            if not parts:
                return False
            parts.pop()
        else:
            parts.append(p)
    return True


def _compose_vars(node) -> list[str]:
    """Every ${VAR} / $VAR interpolated anywhere in a parsed compose document ($$ is a literal $)."""
    out: list[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            out += _compose_vars(k) + _compose_vars(v)
    elif isinstance(node, list):
        for v in node:
            out += _compose_vars(v)
    elif isinstance(node, str):
        s = node.replace("$$", "")
        out += re.findall(r"\$\{\s*([^}:?+\-\s]+)", s) + re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", s)
    return out


def lint_preview(compose: dict, contract: dict) -> list[str]:
    """Problems with a repo's .preview/compose.yaml (already parsed) under its preview contract. Empty = may run.
    The runner publishes ports, sets resource caps, networks and PREVIEW_* variables itself, so the compose file may
    not do any of that; it may only build from the repo and use named volumes."""
    p: list[str] = []
    if not isinstance(compose, dict):
        return ["compose.yaml: not a mapping"]
    for key in compose:
        if key not in ("services", "volumes") and not str(key).startswith("x-"):
            p.append(f"compose.yaml: top-level `{key}` is not allowed (the runner sets networks, secrets and configs)")
    declared = compose.get("volumes") or {}
    if not isinstance(declared, dict):
        p.append("compose.yaml: top-level `volumes` must be a mapping")
        declared = {}
    for name, spec in declared.items():
        if spec not in (None, {}):
            p.append(f"compose.yaml: volume `{name}` must be a plain named volume (no driver, driver_opts or external)")
    services = compose.get("services")
    if not isinstance(services, dict) or not services:
        return p + ["compose.yaml: needs a `services` mapping"]
    for name, svc in services.items():
        where = f"compose.yaml: service `{name}`"
        if not isinstance(svc, dict):
            p.append(f"{where}: not a mapping")
            continue
        if name == "cq-gate":
            p.append(f"{where}: the name is reserved for the runner's egress gate")
        for key in sorted(set(svc) - PREVIEW_SERVICE_KEYS):
            p.append(
                f"{where}: `{key}` is not allowed in a preview"
                + (" (the runner publishes ports)" if key == "ports" else "")
            )
        build = svc.get("build")
        if build is not None:
            if isinstance(build, str):
                build = {"context": build}
            if not isinstance(build, dict):
                p.append(f"{where}: `build` must be a path or a mapping")
            else:
                for key in sorted(set(build) - PREVIEW_BUILD_KEYS):
                    p.append(f"{where}: build `{key}` is not allowed")
                ctx = build.get("context", ".")
                if not _inside_repo(PREVIEW_DIR, ctx):
                    p.append(f"{where}: build context {ctx!r} must be a path inside the repo")
                elif "dockerfile" in build and not _inside_repo(f"{PREVIEW_DIR}/{ctx}", build["dockerfile"]):
                    p.append(f"{where}: dockerfile {build['dockerfile']!r} must be a path inside the repo")
        else:
            image = svc.get("image")
            if not isinstance(image, str) or not re.search(r"@sha256:[0-9a-f]{64}$", image):
                p.append(f"{where}: an `image` without `build` must be pinned by digest (image@sha256:...)")
        if svc.get("user") in ("root", "0", 0, "0:0", "root:root"):
            p.append(f"{where}: must not run as root")
        for v in svc.get("volumes") or []:
            if isinstance(v, str):
                src = v.split(":", 1)[0] if ":" in v else None
                if src is None:
                    p.append(f"{where}: anonymous volume {v!r}: name it and declare it under top-level `volumes`")
                elif src not in declared:
                    p.append(
                        f"{where}: volume {v!r} must use a named volume declared at the top level "
                        "(host paths are never mounted)"
                    )
            elif isinstance(v, dict):
                if (
                    set(v) - PREVIEW_VOLUME_KEYS
                    or v.get("type", "volume") != "volume"
                    or v.get("source") not in declared
                ):
                    p.append(f"{where}: volume {v!r} must be `type: volume` with a declared named `source`")
            else:
                p.append(f"{where}: unreadable volume entry {v!r}")
        deps = svc.get("depends_on") or []
        for d in deps if isinstance(deps, (list, dict)) else []:
            if d not in services:
                p.append(f"{where}: depends_on unknown service `{d}`")
    for name in contract.get("expose") or {}:
        if name not in services:
            p.append(f"preview.toml: exposed service `{name}` is not in compose.yaml")
    e2e = contract.get("e2e")
    e2e_svc = e2e.split(":", 1)[0].strip() if isinstance(e2e, str) and ":" in e2e else None
    for name, svc in services.items():
        prof = svc.get("profiles") if isinstance(svc, dict) else None
        if name == e2e_svc:
            if prof != [PREVIEW_E2E_PROFILE]:
                p.append(
                    f'compose.yaml: service `{name}` runs the e2e tests, so it needs `profiles: ["e2e"]` '
                    "(`up` must never start it)"
                )
        elif prof == [PREVIEW_E2E_PROFILE]:
            p.append(
                f"compose.yaml: service `{name}`: the `e2e` profile is only for the service named in preview.toml `e2e`"
            )
        elif prof is not None and not (isinstance(prof, list) and len(prof) == 1 and prof[0] in PREVIEW_PROFILES):
            p.append(f'compose.yaml: service `{name}`: `profiles` must be ["demo"] or ["live"] (or left out: both)')
    if isinstance(e2e, str) and (e2e_svc is None or e2e_svc not in services):
        p.append("preview.toml: `e2e` must look like '<service>: <command>' with a compose service")
    seed = contract.get("seed")
    if isinstance(seed, str):
        svc = seed.split(":", 1)[0].strip()
        if ":" not in seed or svc not in services:
            p.append("preview.toml: `seed` must look like '<service>: <command>' with a compose service")
        elif isinstance(services[svc], dict) and services[svc].get("profiles"):
            p.append("preview.toml: the `seed` service must run in every profile (no `profiles` on it)")
    for name in contract.get("expose") or {}:
        if name in services and isinstance(services[name], dict) and services[name].get("profiles"):
            p.append(f"compose.yaml: exposed service `{name}` must run in every profile (no `profiles` on it)")
    for table in ("secrets", "generated"):
        names = contract.get(table)
        for name in names if isinstance(names, dict) else {}:
            if name not in services:
                p.append(f"preview.toml: [{table}] names `{name}`, which is not a compose service")
    for var in sorted(set(_compose_vars(compose))):
        if not PREVIEW_VAR.fullmatch(var):
            p.append(
                f"compose.yaml: variable `${var}` is not allowed; only the runner's PREVIEW_* variables "
                "(write `$$` for a literal `$`)"
            )
    allowed_vars = {"PREVIEW_ID", "PREVIEW_PROFILE"} | {preview_url_var(s) for s in (contract.get("expose") or {})}
    for var in sorted(set(_compose_vars(compose)) - allowed_vars):
        if PREVIEW_VAR.fullmatch(var):
            p.append(f"compose.yaml: `${var}` is not set by the runner (available: {', '.join(sorted(allowed_vars))})")
    return p


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
LOG_TS = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?", re.M)


def log_tail(text: str, max_lines: int = 150, max_chars: int = 12_000) -> str:
    """The part of a GitHub Actions job log worth showing: it ends a few lines after the last ##[error]
    (cleanup steps follow it), with timestamps and colour codes removed."""
    lines = LOG_TS.sub("", ANSI.sub("", text or "")).splitlines()
    errs = [i for i, ln in enumerate(lines) if "##[error]" in ln]
    end = min(len(lines), errs[-1] + 6) if errs else len(lines)
    return "\n".join(lines[max(0, end - max_lines) : end])[-max_chars:]
