import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from scheduling_intent import extract_dates, extract_time_windows

f = json.loads((ROOT / "jobagent/state/forensic_status.json").read_text(encoding="utf-8"))
jobs = f.get("jobs", [])

# How many jobs contain a message that states BOTH a date and a time?
with_both = 0
by_company = Counter()
samples = []
for j in jobs:
    for m in j.get("messages", []) or []:
        body = m.get("snippet") or ""
        d = extract_dates(body)
        w = extract_time_windows(body)
        if d and w:
            with_both += 1
            by_company[j.get("company", "?")] += 1
            if len(samples) < 14:
                samples.append((j.get("company"), j.get("status"), j.get("title", "")[:36],
                                m.get("kind"), body[:150].replace("\n", " ")))
            break

print(f"live jobs: {len(jobs)}")
print(f"jobs with a message stating date+time: {with_both}")
print()
print("by company:")
for c, n in by_company.most_common():
    print(f"  {n:>3}  {c}")
print()
print("samples (to check for false positives):")
for c, st, t, k, b in samples:
    print(f"  [{st}] {c} — {t}")
    print(f"     {k}: {b}")
