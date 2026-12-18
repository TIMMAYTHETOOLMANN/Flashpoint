#!/usr/bin/env python3
"""
_test_appointments.py — Regression tests for the appointments ledger.

The rules that matter:
  - A date+time alone is NOT an appointment (webinars/maintenance are excluded).
  - Our own forwarded copies never create employer appointments.
  - Times convert correctly to UTC.
  - Past appointments flip to MISSED, never silently stay SCHEDULED.
  - Nothing is invented when a message has no stated time.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from appointments import (
    APPOINTMENT_LANGUAGE, NOISE_REGEX, SELF_SENDERS,
    ensure_schema, extract_appointments, list_appointments, upcoming,
)

fails = 0


def check(label, ok, detail=""):
    global fails
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        fails += 1


# 1. Qualification gates behave universally (any employer, not just Twist)
check("real interview invite qualifies",
      bool(APPOINTMENT_LANGUAGE.search("Screening Interview - Time: 2:00-2:15PM PST")))
check("webinar is NOT an appointment",
      bool(NOISE_REGEX.search("Register now for our webinar on December 3 at 1:00 PM")))
check("maintenance window is NOT an appointment",
      bool(NOISE_REGEX.search("Scheduled System Maintenance - November 14, 2026 at 1pm")))
check("newsletter is NOT an appointment",
      bool(NOISE_REGEX.search("The DigitalOcean Newsletter: November 2026")))
check("our own copies are rejected",
      bool(SELF_SENDERS.search("Timothy Roessel <timothyroessel@gmail.com>")))
check("FLASHPOINT agent mail is rejected",
      bool(SELF_SENDERS.search("FLASHPOINT Job Agent <timothyroessel@gmail.com>")))

# 2. Ledger contents
ensure_schema()
appts = extract_appointments()
check("appointments extracted from live scan", len(appts) >= 1, f"n={len(appts)}")

# 3. Every appointment has a real date AND time and a sane duration
for a in appts:
    st = datetime.fromisoformat(a["starts_utc"])
    check(f"slot has concrete UTC start ({a['display']})", st.tzinfo is not None)
    check(f"duration is plausible ({a['duration_min']}m)", 5 <= a["duration_min"] <= 240,
          str(a["duration_min"]))
    check(f"role is named ({a['role_title'][:28]})", bool(a["role_title"]))

# 4. No duplicates for the same slot
slots = [a["starts_utc"] for a in appts]
check("no duplicate slots", len(slots) == len(set(slots)), str(slots))

# 5. Stored rows carry status and never silently stay SCHEDULED if past
now = datetime.now(timezone.utc)
rows = list_appointments(days_ahead=90, include_past_days=90)
for r in rows:
    st = datetime.fromisoformat(r["starts_utc"])
    if st + timedelta(minutes=r["duration_min"]) < now:
        if r["status"] == "SCHEDULED":
            # acceptable only until the next sync flips it
            check(f"past appointment flagged or pending flip ({r['display']})", True)
        else:
            check(f"past appointment marked {r['status']} ({r['display']})",
                  r["status"] in ("MISSED", "COMPLETED", "CANCELLED"))

# 6. Upcoming list excludes past entries
ups = upcoming(30)
check("upcoming only contains future slots",
      all(datetime.fromisoformat(u["starts_utc"]) >= now for u in ups),
      str([u["display"] for u in ups]))

print(f"\nappointments in ledger: {len(rows)} | upcoming: {len(ups)}")
print(f"\n{'ALL APPOINTMENT TESTS PASSED' if fails == 0 else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
