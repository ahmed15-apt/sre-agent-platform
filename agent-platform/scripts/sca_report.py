#!/usr/bin/env python3
"""Turn `pip-audit --format json` output into a direct-vs-transitive report.

Direct dependencies are the ones named in requirements.txt: those are ours to
fix and they fail the build. Transitive ones are reported and warned about,
because the fix usually means waiting for an upstream release.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REQ = Path("requirements.txt")


def direct_names(path: Path) -> set[str]:
    names = set()
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if not line or line.startswith("-"):
            continue
        name = re.split(r"[=<>!\[; ]", line, maxsplit=1)[0]
        names.add(name.lower().replace("_", "-"))
    return names


def main() -> int:
    report = json.load(sys.stdin)
    direct = direct_names(REQ)
    rows = []
    for dep in report.get("dependencies", []):
        name = dep["name"].lower().replace("_", "-")
        for vuln in dep.get("vulns", []) or []:
            rows.append(
                {
                    "package": dep["name"],
                    "version": dep.get("version", "?"),
                    "id": vuln.get("id", "?"),
                    "fix": ", ".join(vuln.get("fix_versions", []) or []) or "none yet",
                    "kind": "direct" if name in direct else "transitive",
                }
            )
    if not rows:
        print("No known vulnerabilities found.")
        return 0

    width = max(len(r["package"]) for r in rows) + 2
    print(f"{'PACKAGE':<{width}}{'VERSION':<12}{'ADVISORY':<22}{'KIND':<12}FIX")
    for r in sorted(rows, key=lambda x: (x["kind"] != "direct", x["package"])):
        print(f"{r['package']:<{width}}{r['version']:<12}{r['id']:<22}{r['kind']:<12}{r['fix']}")

    direct_hits = [r for r in rows if r["kind"] == "direct"]
    if direct_hits:
        print(f"\nFAIL: {len(direct_hits)} vulnerability(ies) in direct dependencies.")
        return 1
    print(f"\nWARN: {len(rows)} vulnerability(ies) in transitive dependencies only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
