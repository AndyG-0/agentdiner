#!/usr/bin/env python3
"""Static security scan of the files a PR changes. Runs in the agent image with no network.

    printf '%s\n' app/x.py web/y.ts | cq-scan > scan.json

Semgrep (with the rules baked into the image at /opt/semgrep-rules) scans every file, and Bandit the Python
ones. The output is JSON: {"tools": {"semgrep": "ok" | "error: ...", "bandit": ...}, "results": [...]},
each result {tool, rule, severity, confidence, subcategory, path, line, message}. The runner keeps the
results on changed lines and decides what they mean; this script only collects them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

SCAN_BIN = os.environ.get("CQ_SCAN_BIN", "/opt/scan/bin")
RULES = os.environ.get("CQ_SEMGREP_RULES", "/opt/semgrep-rules")
TIMEOUT_S = 480


def tool(cmd: list[str]) -> tuple[dict | None, str]:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            env={**os.environ, "SEMGREP_ENABLE_VERSION_CHECK": "0", "SEMGREP_SEND_METRICS": "off"},
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"error: {e}"[:300]
    try:
        return json.loads(p.stdout), "ok"
    except json.JSONDecodeError:
        return None, f"error: exit {p.returncode}: {(p.stderr or p.stdout).strip()[-300:]}"


def semgrep(files: list[str]) -> tuple[list[dict], str]:
    out, status = tool(
        [
            f"{SCAN_BIN}/semgrep",
            "scan",
            "--metrics",
            "off",
            "--disable-version-check",
            "--quiet",
            "--json",
            "--timeout",
            "30",
            "--config",
            RULES,
            "--",
            *files,
        ]
    )
    results = []
    for r in (out or {}).get("results") or []:
        extra = r.get("extra") or {}
        meta = extra.get("metadata") or {}
        sub = meta.get("subcategory") or []
        results.append(
            {
                "tool": "semgrep",
                "rule": str(r.get("check_id", "?")).rsplit(".", 1)[-1],
                "severity": str(extra.get("severity") or "").upper(),
                "confidence": str(meta.get("confidence") or "").upper(),
                "subcategory": [str(s) for s in sub] if isinstance(sub, list) else [str(sub)],
                "path": os.path.normpath(r.get("path") or ""),
                "line": (r.get("start") or {}).get("line") or 0,
                "message": " ".join(str(extra.get("message") or "").split())[:400],
            }
        )
    return results, status


def bandit(files: list[str]) -> tuple[list[dict], str]:
    py = [f for f in files if f.endswith(".py")]
    if not py:
        return [], "ok"
    out, status = tool([f"{SCAN_BIN}/bandit", "-q", "-f", "json", "--", *py])
    results: list[dict] = [
        {
            "tool": "bandit",
            "rule": f"{r.get('test_id')} {r.get('test_name')}",
            "severity": str(r.get("issue_severity") or "").upper(),
            "confidence": str(r.get("issue_confidence") or "").upper(),
            "subcategory": [],
            "path": os.path.normpath(r.get("filename") or ""),
            "line": r.get("line_number") or 0,
            "message": " ".join(str(r.get("issue_text") or "").split())[:400],
        }
        for r in (out or {}).get("results") or []
    ]
    return results, status


def main() -> int:
    files = [f for f in (line.strip() for line in sys.stdin) if f and os.path.isfile(f)][:300]
    report: dict = {"tools": {}, "results": []}
    if files:
        for name, fn in (("semgrep", semgrep), ("bandit", bandit)):
            results, status = fn(files)
            report["tools"][name] = status
            report["results"] += results
    json.dump(report, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
