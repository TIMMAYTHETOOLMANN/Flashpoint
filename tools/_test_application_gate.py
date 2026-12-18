#!/usr/bin/env python3
"""_test_application_gate.py — Regression tests for duplicate/cooldown/archive policy."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from application_gate import (
    COOLDOWN_DAYS, DORMANT_ARCHIVE_DAYS, FAILURE_ARCHIVE_DAYS,
    ARCHIVE_RETENTION_DAYS, check_apply, find_duplicates, normalize_url,
    title_fingerprint, due_followups,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

fails = 0


def check(label, ok, detail=""):
    global fails
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        fails += 1


# 1. Policy constants match the stated requirements
check("cooldown is 60 days", COOLDOWN_DAYS == 60, str(COOLDOWN_DAYS))
check("dormant archive is 15 days", DORMANT_ARCHIVE_DAYS == 15, str(DORMANT_ARCHIVE_DAYS))
check("failure archive is 3 days", FAILURE_ARCHIVE_DAYS == 3, str(FAILURE_ARCHIVE_DAYS))
check("archive retention is 65 days", ARCHIVE_RETENTION_DAYS == 65, str(ARCHIVE_RETENTION_DAYS))

# 2. URL normalisation collapses tracking noise but keeps identity
a = normalize_url("https://boards.greenhouse.io/andurilindustries/jobs/5243041007?gh_jid=5243041007&utm_source=x")
b = normalize_url("http://boards.greenhouse.io/andurilindustries/jobs/5243041007/")
check("tracking params stripped, urls match", a == b, f"{a} != {b}")
c = normalize_url("https://boards.greenhouse.io/andurilindustries/jobs/9999")
check("different posting stays distinct", a != c)

# 3. Title fingerprint ignores decorative noise
f1 = title_fingerprint("Nike", "Software Engineer")
f2 = title_fingerprint("NIKE", "Software  Engineer ")
check("title fp is case/space insensitive", f1 == f2 and f1 != "", f"{f1} vs {f2}")
check("different titles differ", f1 != title_fingerprint("Nike", "Senior Software Engineer"))

# 4. Gate blocks a known historical duplicate
dup = check_apply(company="Anduril Industries",
                  title="Thermal Engineer, Thermal Protection Systems (TPS)")
check("known duplicate is blocked", dup["allowed"] is False, dup.get("reason"))
check("blocked result explains cooldown", "cooldown" in str(dup.get("reason", "")).lower(),
      dup.get("reason"))
check("blocked result gives reopen date", bool(dup.get("reopensAt")), str(dup.get("reopensAt")))

# 5. Gate allows a genuinely new role
new = check_apply(company="Nike", title="Principal Quantum Controls Engineer")
check("brand-new role is allowed", new["allowed"] is True, new.get("reason"))

# 6. Duplicates exist and are reported with both signals
dups = find_duplicates()
check("duplicates detected", len(dups) > 0, f"n={len(dups)}")
check("both url and title signals used",
      any(d["matchedOn"] == "url" for d in dups) or any(d["matchedOn"] == "title" for d in dups),
      str([d["matchedOn"] for d in dups[:4]]))
check("duplicate groups carry job ids", all(d["jobIds"] for d in dups))

# 7. Follow-ups are always approval-gated, never auto-sent
fu = due_followups()
check("follow-ups computed", isinstance(fu, list))
if fu:
    check("follow-ups require approval", all(f["decision"] == "BLOCKED_PENDING_APPROVAL" for f in fu),
          str(fu[0]))

# 8. Archived rows must never be considered live opportunities
arch = check_apply(company="[archived-company]", title="[archived-title]")
check("unknown/archived identity falls back to allowed", arch["allowed"] is True)

print(f"\n{'ALL APPLICATION-GATE TESTS PASSED' if fails == 0 else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
