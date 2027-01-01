#!/usr/bin/env python3
"""Check a repo's preview contract the way the runner will: python3 scripts/preview-lint.py <path-to-repo>

Reads <repo>/.preview/preview.toml and <repo>/.preview/compose.yaml, and prints every problem the runner would
refuse the preview for. Needs PyYAML (`pip install pyyaml`, or `uv run --with pyyaml`). Exit code 1 on problems.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 2
    try:
        import yaml  # type: ignore
    except ImportError:
        print("PyYAML is required: pip install pyyaml", file=sys.stderr)
        return 2
    spec = importlib.util.spec_from_file_location("cq_contract", ROOT / "runner" / "bin" / "cq_contract.py")
    assert spec and spec.loader
    cq_contract = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cq_contract)

    d = Path(argv[1]) / cq_contract.PREVIEW_DIR
    toml_p, compose_p = d / "preview.toml", d / "compose.yaml"
    missing = [str(p) for p in (toml_p, compose_p) if not p.is_file()]
    if missing:
        print("missing: " + ", ".join(missing))
        return 1
    contract, problems = cq_contract.parse_preview_contract(toml_p.read_text())
    try:
        compose = yaml.safe_load(compose_p.read_text())
    except yaml.YAMLError as e:
        problems.append(f"compose.yaml: {e}")
    else:
        problems += cq_contract.lint_preview(compose, contract)
    for p in problems:
        print(f"ERROR {p}")
    if not problems:
        expose = contract["expose"]
        print(
            f"preview contract: ok (entry `{contract['entry']}`, exposes "
            + ", ".join(f"{s}:{v['port']}" for s, v in expose.items())
            + ")"
        )
        print(
            "the runner sets: PREVIEW_ID, PREVIEW_PROFILE, " + ", ".join(cq_contract.preview_url_var(s) for s in expose)
        )
        if contract.get("seed"):
            print(f"seed (on fresh data, and again when live keys change): {contract['seed']}")
        if contract.get("e2e"):
            print(f"e2e (demo profile, after the seed, {contract.get('e2e_timeout_s', 600)} s max): {contract['e2e']}")
        for svc, names in (contract.get("secrets") or {}).items():
            print(f"live profile: `{svc}` gets /run/secrets/ " + ", ".join(names) + " (each one the server has)")
        for svc, names in (contract.get("generated") or {}).items():
            print(f"both profiles: `{svc}` gets generated /run/secrets/ " + ", ".join(names))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
