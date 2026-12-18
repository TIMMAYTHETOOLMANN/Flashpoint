#!/usr/bin/env python3
"""_radar_summary.py — Print the actionable slice of the last forensic scan."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATUS = ROOT / "jobagent" / "state" / "forensic_status.json"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

data = json.loads(STATUS.read_text(encoding="utf-8"))
jobs = data.get("jobs", [])
print(f"Scan: {data.get('scanTimestamp')}  lookback={data.get('daysLookback')}d  "
      f"evaluated={data.get('totalMessagesEvaluated')}  matched={data.get('totalMatchedMessages')}")
print(f"Jobs tracked: {len(jobs)}\n")

ACTIONABLE = ("OFFER_EXTENDED", "INTERVIEW_INVITE", "ASSESSMENT_PENDING", "OUTREACH_BOUNCED", "RECRUITER_CONTACT")
counts = {}
for j in jobs:
    counts[j["status"]] = counts.get(j["status"], 0) + 1
print("Status distribution:")
for k, v in sorted(counts.items(), key=lambda x: -x[1]):
    print(f"  {k:<22} {v}")

print("\n" + "=" * 100)
print("ACTIONABLE NOW / RECENT (OFFER, INTERVIEW, ASSESSMENT, RECRUITER CONTACT)")
print("=" * 100)
n = 0
for j in jobs:
    if j["status"] not in ACTIONABLE:
        continue
    n += 1
    if n > 25:
        continue
    msgs = j.get("messages", [])
    latest = msgs[0] if msgs else {}
    print(f"\n[{j['status']}] {j['company'][:48]} — {j['title'][:62]}")
    print(f"   jobId={j['jobId']}  applied={j.get('appliedDate')}  days={j.get('daysElapsed')}  "
          f"status={j['status']}")
    print(f"   action: {j.get('recommendedAction')}")
    if latest:
        print(f"   last: {latest.get('date')} | {str(latest.get('from'))[:60]}")
        print(f"         subj: {str(latest.get('subject'))[:95]}")
print(f"\n(total actionable: {n})")
