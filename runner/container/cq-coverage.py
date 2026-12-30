#!/usr/bin/env python3
"""Print line coverage from test reports in the form the runner reads.

    cq-coverage backend=backend/coverage.xml frontend=frontend/coverage/lcov.info

Prints one `coverage <name>: <percent>` line per report. It reads Cobertura XML (pytest-cov
`--cov-report=xml`, coverage.py `coverage xml`), LCOV (`lcov.info`: vitest, jest, c8) and Istanbul's
`coverage-summary.json`. It exits 1 if a report is missing or unreadable, so a broken coverage setup
shows as "could not measure" instead of as 0%.
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def cobertura(text: str) -> float:
    root = ET.fromstring(text)
    valid, covered = root.get("lines-valid"), root.get("lines-covered")
    if valid and covered and int(valid) > 0:
        return 100.0 * int(covered) / int(valid)
    return 100.0 * float(root.get("line-rate", "nan"))


def lcov(text: str) -> float:
    found = hit = 0
    for line in text.splitlines():
        if line.startswith("LF:"):
            found += int(line[3:])
        elif line.startswith("LH:"):
            hit += int(line[3:])
    if not found:
        raise ValueError("no LF/LH records")
    return 100.0 * hit / found


def istanbul_summary(text: str) -> float:
    lines = json.loads(text)["total"]["lines"]
    return float(lines["pct"]) if lines.get("total") else 100.0


def read(path: Path) -> float:
    text = path.read_text()
    if path.suffix == ".xml":
        return cobertura(text)
    if path.suffix == ".json":
        return istanbul_summary(text)
    return lcov(text)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    ok = True
    for arg in argv:
        name, _, path = arg.rpartition("=")
        name = name or "total"
        try:
            pct = read(Path(path))
            if pct != pct:  # NaN
                raise ValueError("no line rate")
        except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as e:
            print(f"cq-coverage: {name}: cannot read {path}: {e}", file=sys.stderr)
            ok = False
            continue
        print(f"coverage {name}: {pct:.1f}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
