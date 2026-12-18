#!/usr/bin/env python3
"""
followup_queue.py — The stale & closed follow-up workspace.

Drafts do NOT belong beside a live next-step. When an employer asks you to book a
time, the right action is a button. A drafted email only makes sense when a pursuit
has gone quiet: silence past the checkpoint, a rejection to acknowledge, a closed
role worth a courtesy note, or a delivery failure to re-route.

This module produces that separate view so the live queue stays about actions and
this one stays about correspondence.

Buckets:
    STALE          submitted, checkpoint passed, no reply   -> optional follow-up
    REJECTED       explicit rejection                       -> archive / optional thanks
    CLOSED         role closed with no decision             -> archive
    BOUNCED        delivery failed                          -> re-route, never re-send blind
    DORMANT        archived by lifecycle policy             -> reference only

Usage:
    python tools/followup_queue.py              # human-readable
    python tools/followup_queue.py --json
"""
import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "jobagent" / "state" / "flashpoint.db"
FORENSIC = ROOT / "jobagent" / "state" / "forensic_status.json"

CHECKPOINT_DAYS = 7
STALE_DAYS = 14


def _db():
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _ts(raw):
    if not raw:
        return None
    try:
        s = str(raw).strip().replace("Z", "+00:00")
        if "T" not in s and " " in s:
            s = s.replace(" ", "T", 1)
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def build() -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    forensic = {}
    try:
        forensic = json.loads(FORENSIC.read_text(encoding="utf-8"))
    except Exception:
        pass

    status_by_job = {j.get("jobId"): j.get("status") for j in forensic.get("jobs", [])}
    title_by_job = {j.get("jobId"): j.get("title") for j in forensic.get("jobs", [])}

    conn = _db()
    try:
        rows = conn.execute(
            "SELECT job_id, company, title, status, submitted_at, applied_at, url, archived_at "
            "FROM jobs ORDER BY submitted_at DESC"
        ).fetchall()
    finally:
        conn.close()

    buckets: Dict[str, List[Dict[str, Any]]] = {
        "STALE": [], "REJECTED": [], "CLOSED": [], "BOUNCED": [], "DORMANT": []
    }

    for r in rows:
        jid = r["job_id"]
        st = (r["status"] or "").lower()
        applied = _ts(r["applied_at"] or r["submitted_at"])
        age = (now - applied).days if applied else None
        live_status = status_by_job.get(jid, "")
        item = {
            "jobId": jid,
            "company": r["company"],
            "title": title_by_job.get(jid) or r["title"],
            "status": st,
            "liveStatus": live_status,
            "daysSinceApplied": age,
            "submittedAt": r["submitted_at"],
            "archivedAt": r["archived_at"],
            "url": r["url"] or "",
        }

        if st == "archived" or r["archived_at"]:
            buckets["DORMANT"].append(item)
        elif st in ("closed", "rejected") or live_status == "REJECTED":
            buckets["REJECTED"].append(item)
        elif st in ("failed", "bounced", "blocked"):
            buckets["BOUNCED"].append(item)
        elif st == "submitted" and age is not None and age >= STALE_DAYS:
            buckets["STALE"].append(item)
        elif st == "submitted" and age is not None and age >= CHECKPOINT_DAYS:
            buckets["STALE"].append(item)

    for k in buckets:
        buckets[k].sort(key=lambda x: -(x["daysSinceApplied"] or 0))

    # Which of these have a contactable address? A follow-up is only possible when
    # we have a reachable, non-relay recipient. Most stale entries do NOT, and the
    # view must say so rather than imply a button exists.
    conn = _db()
    try:
        for k, items in buckets.items():
            for it in items:
                row = conn.execute(
                    "SELECT recipient_email, status FROM outreach WHERE job_id=? LIMIT 1", (it["jobId"],)
                ).fetchone()
                it["outreachEmail"] = row["recipient_email"] if row else ""
                it["outreachStatus"] = row["status"] if row else ""
                it["followupPossible"] = bool(
                    it["outreachEmail"]
                    and it["outreachStatus"] in ("sent", "bounced", "cancelled")
                    and "@" in it["outreachEmail"]
                )
    except Exception:
        pass
    finally:
        conn.close()

    for k, items in buckets.items():
        buckets[k] = items
    contactable = {k: sum(1 for it in v if it.get("followupPossible")) for k, v in buckets.items()}

    return {"ok": True, "buckets": buckets,
            "counts": {k: len(v) for k, v in buckets.items()},
            "contactable": contactable,
            "total": sum(len(v) for v in buckets.values())}


def main() -> int:
    ap = argparse.ArgumentParser(description="Stale & closed follow-up workspace")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--bucket", help="show one bucket only")
    a = ap.parse_args()

    data = build()
    if a.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    order = ["STALE", "REJECTED", "CLOSED", "BOUNCED", "DORMANT"]
    labels = {
        "STALE": "Stale — follow-up checkpoint passed",
        "REJECTED": "Rejected — acknowledge or archive",
        "CLOSED": "Closed with no decision",
        "BOUNCED": "Delivery failed — re-route, do not re-send blind",
        "DORMANT": "Archived by lifecycle policy",
    }
    for k in order:
        items = data["buckets"][k]
        if a.bucket and k != a.bucket.upper():
            continue
        print(f"\n{k}  ({len(items)})  — {labels[k]}")
        print("-" * 88)
        for it in items[:15]:
            mark = "✉" if it.get("followupPossible") else " "
            print(f" {mark} {str(it['daysSinceApplied'] or '-'):>3}d  {str(it['company'])[:22]:<22} "
                  f"{str(it['title'])[:36]:<36} {it['outreachEmail'][:24]}")
        if len(items) > 15:
            print(f"   …and {len(items)-15} more")
    print(f"\ntotal: {data['total']}  (✉ = follow-up possible)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
