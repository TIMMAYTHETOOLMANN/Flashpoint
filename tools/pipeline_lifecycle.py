#!/usr/bin/env python3
"""
pipeline_lifecycle.py — Archive confirmed applications and purge stale unapplied missions.

- Archives submitted jobs with verified auto-ack confirmation receipts to 'archived_confirmed'.
- Purges stale unapplied missions ('discovered', 'manual', 'needs_enrichment', 'rendered').
- Purges orphaned audits.
- Emits structured event audits into flashpoint.db events table.
"""
import sys
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "jobagent" / "state" / "flashpoint.db"
FORENSIC_PATH = ROOT / "jobagent" / "state" / "forensic_status.json"

def main():
    if not DB_PATH.exists():
        print(f"[-] Database not found at {DB_PATH}")
        sys.exit(1)
        
    conn = sqlite3.connect(str(DB_PATH))
    cur = conn.cursor()
    now_iso = datetime.now(timezone.utc).isoformat()
    
    # 1. Archive confirmed applications
    archived_ids = []
    if FORENSIC_PATH.exists():
        forensic_data = json.loads(FORENSIC_PATH.read_text(encoding="utf-8"))
        for j in forensic_data.get("jobs", []):
            if j.get("status") == "APPLICATION_CONFIRMED":
                archived_ids.append(j["jobId"])
                
    if archived_ids:
        cur.executemany(
            "UPDATE jobs SET status = 'archived_confirmed', updated_at = ? WHERE job_id = ? AND status = 'submitted'",
            [(now_iso, jid) for jid in archived_ids]
        )
        print(f"[+] Archived {len(archived_ids)} submitted applications with verified confirmation receipts.")
        
        cur.execute(
            "INSERT INTO events (ts, actor, event_type, job_id, detail_json) VALUES (?, ?, ?, ?, ?)",
            (
                now_iso,
                "pipeline_lifecycle",
                "APPLICATIONS_ARCHIVED",
                "",
                json.dumps({"count": len(archived_ids), "job_ids": archived_ids})
            )
        )
    
    # 2. Purge stale unapplied backlog
    cur.execute("SELECT count(*) FROM jobs WHERE status IN ('discovered', 'manual', 'needs_enrichment', 'rendered')")
    unapplied_count = cur.fetchone()[0]
    
    cur.execute("DELETE FROM jobs WHERE status IN ('discovered', 'manual', 'needs_enrichment', 'rendered')")
    print(f"[+] Purged {unapplied_count} stale unapplied missions from active pipeline.")
    
    # Clean orphaned audits
    cur.execute("DELETE FROM audits WHERE job_id NOT IN (SELECT job_id FROM jobs)")
    orphaned_audits = cur.rowcount
    print(f"[+] Cleaned {orphaned_audits} orphaned audit records.")
    
    cur.execute(
        "INSERT INTO events (ts, actor, event_type, job_id, detail_json) VALUES (?, ?, ?, ?, ?)",
        (
            now_iso,
            "pipeline_lifecycle",
            "UNAPPLIED_QUEUE_PURGED",
            "",
            json.dumps({"purged_unapplied": unapplied_count, "purged_audits": orphaned_audits})
        )
    )
    
    conn.commit()
    
    # Verify final counts
    cur.execute("SELECT status, count(*) FROM jobs GROUP BY status")
    final_counts = cur.fetchall()
    print("[*] Final database status breakdown:")
    for status, count in final_counts:
        print(f"    - {status}: {count}")
        
    conn.close()

if __name__ == "__main__":
    main()
