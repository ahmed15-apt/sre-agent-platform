#!/usr/bin/env python3
"""Fail only on ZAP alerts at High risk.

Baseline scans of an API produce a long tail of informational and low findings
(missing headers that only matter to browsers, for instance). Blocking on those
teaches a team to ignore the job. High-risk findings block; the rest are
printed so they are still visible in the log and in the uploaded report.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(path: str) -> int:
    data = json.loads(Path(path).read_text())
    alerts = data.get("site", [{}])[0].get("alerts", [])
    high = [a for a in alerts if int(a.get("riskcode", 0)) >= 3]
    for alert in alerts:
        print(f"[{alert.get('riskdesc', '?')}] {alert.get('name')} x{alert.get('count', 1)}")
    if high:
        print(f"\nFAIL: {len(high)} high-risk finding(s).")
        return 1
    print(f"\nOK: {len(alerts)} finding(s), none high risk.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
