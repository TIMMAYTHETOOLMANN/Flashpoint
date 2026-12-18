#!/usr/bin/env python3
"""
init_priority_watchlist.py — Initializes & synchronizes `priority_watchlist` in flashpoint.db.

Safely preserves `response_detected_at` and `last_sweep_at`, backfills `last_contact_at`
from verified `outreach` records, monitors verified portals, and maintains post-Thanksgiving
follow-up flags across trade unions, engineering contractors, and corporate requisitions.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from db_state import FlashpointDB

DB_PATH = ROOT / "jobagent" / "state" / "flashpoint.db"


def sync_watchlist():
    db = FlashpointDB(DB_PATH)

    watchlist_items = [
        {
            "id": "watch_smart_local_16",
            "organization": "SMART Local 16 / Sheet Metal Institute",
            "contact_name": "Tiffany Grinke",
            "primary_email": "tiffany@sheetmetalinstitute.org",
            "domain_patterns": json.dumps(["sheetmetalinstitute.org", "totaltrack.org"]),
            "priority_level": "CRITICAL_TIER_1",
            "category": "trade_union_apprenticeship",
            "outreach_id": "smart_local_16_early_opening_response",
            "notes": "[FOLLOW-UP: Dec 1–8 check] TotalTrack app (df2c5b5b) submitted & verified. Watch for test/ranking invite.",
        },
        {
            "id": "watch_nietc_ibew_48",
            "organization": "NECA-IBEW Electrical Training Center (NIETC Local 48)",
            "contact_name": "Admissions & Support",
            "primary_email": "applications@nietc.org",
            "domain_patterns": json.dumps(["nietc.org", "ibew48.com"]),
            "priority_level": "CRITICAL_TIER_1",
            "category": "trade_union_apprenticeship",
            "outreach_id": "nietc_electrical_timeline_inquiry",
            "notes": "[FOLLOW-UP: Nov 30–Dec 4 portal watch] Replied Nov 25: portal not open yet. Auto-monitoring nietc.org openings page.",
        },
        {
            "id": "watch_ibew_local_48",
            "organization": "IBEW Local 48",
            "contact_name": "Aaron Barber-Strong",
            "primary_email": "AaronBarber-Strong@ibew48.com",
            "domain_patterns": json.dumps(["ibew48.com"]),
            "priority_level": "CRITICAL_TIER_1",
            "category": "trade_union_hall",
            "outreach_id": "ibew_local_48_electrical_intake",
            "notes": "[IN-PERSON AFTER THANKSGIVING: Mon Nov 30, 10am–12pm / 1–4:45pm] Sign Material Handler book at 15937 NE Airport Way + daily 6pm digest.",
        },
        {
            "id": "watch_cjatc_ibew_280",
            "organization": "Central Electrical JATC (IBEW Local 280)",
            "contact_name": "Sara Collins",
            "primary_email": "Sara@cjatc.org",
            "domain_patterns": json.dumps(["cjatc.org"]),
            "priority_level": "CRITICAL_TIER_1",
            "category": "trade_union_apprenticeship",
            "outreach_id": "ibew_local_280_cjatc_electrical_intake",
            "notes": "[FOLLOW-UP: Tue Dec 1] Check cjatc.org for January 2027 intake announcement & confirm with Sara@cjatc.org.",
        },
        {
            "id": "watch_ua_local_290",
            "organization": "UA Local 290 Plumbers & Steamfitters",
            "contact_name": "Haley Thrower",
            "primary_email": "frontdesk@ua290.org",
            "domain_patterns": json.dumps(["ua290.org", "290tech.edu"]),
            "priority_level": "CRITICAL_TIER_1",
            "category": "trade_union_apprenticeship",
            "outreach_id": "ua_local_290_touch2_checkin",
            "notes": "[IN-PERSON/FOLLOW-UP: Mon Nov 30] Clarified 290tech.edu/oregonapplicants closed; awaiting reply on Tualatin helper/pre-apprentice options.",
        },
        {
            "id": "watch_rosendin_electric",
            "organization": "Rosendin Electric",
            "contact_name": "Workday Careers Portal (careers@rosendin.com bounced)",
            "primary_email": "careers@rosendin.com",
            "domain_patterns": json.dumps(["rosendin.com", "myworkday.com"]),
            "priority_level": "HIGH_PRIORITY",
            "category": "electrical_engineering_contractor",
            "outreach_id": "rosendin_electric_controls_touch2",
            "notes": "[PORTAL FOLLOW-UP: Dec 1–3] Email bounced (550 5.1.0). Check Workday ATS status: https://rosendin.wd1.myworkdayjobs.com/en-US/Careers",
        },
        {
            "id": "watch_cupertino_electric",
            "organization": "Cupertino Electric",
            "contact_name": "Jobvite Portal / HQ (careers@cei.com bounced)",
            "primary_email": "careers@cei.com",
            "domain_patterns": json.dumps(["cei.com", "jobvite.com"]),
            "priority_level": "HIGH_PRIORITY",
            "category": "electrical_engineering_contractor",
            "outreach_id": "cupertino_electric_datacenter_touch2",
            "notes": "[PORTAL FOLLOW-UP: Dec 1–3] careers@cei.com blocked (550 5.4.1). Check Jobvite (cei.com/careers/current-openings) or HQ info@cei.com.",
        },
        {
            "id": "watch_cascadia_health",
            "organization": "Cascadia Health",
            "contact_name": "Andrew Lozovoy",
            "primary_email": "andrew.lozovoy@cascadiahealth.org",
            "domain_patterns": json.dumps(["cascadiahealth.org"]),
            "priority_level": "HIGH_PRIORITY",
            "category": "sourcing_analyst",
            "outreach_id": "cascadia_health_sourcing_analyst_touch2",
            "notes": "[FOLLOW-UP: Wed Dec 2 if silent] Touch 2 sent Nov 25; monitoring reply on Sourcing Analyst.",
        },
        {
            "id": "watch_nike_ta_ops",
            "organization": "Nike Talent Acquisition (Workday Candidate Home)",
            "contact_name": "Nike Recruiting / Workday (taops@nike.com bounced)",
            "primary_email": "nike@myworkday.com",
            "domain_patterns": json.dumps(["nike.com", "myworkday.com"]),
            "priority_level": "HIGH_PRIORITY",
            "category": "corporate_internal_mobility",
            "outreach_id": "nike_interview_reuse_consolidation_touch2",
            "notes": "[PORTAL FOLLOW-UP: Dec 1–3] taops@nike.com & careers@nike.com bounced. Check Workday Candidate Home (CAND-85431).",
        },
    ]

    with db.write_tx() as conn:
        for item in watchlist_items:
            conn.execute("""
                INSERT INTO priority_watchlist (
                    id, organization, contact_name, primary_email, domain_patterns,
                    priority_level, category, outreach_id, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE_SURVEILLANCE', ?)
                ON CONFLICT(id) DO UPDATE SET
                    organization=excluded.organization,
                    contact_name=excluded.contact_name,
                    primary_email=excluded.primary_email,
                    priority_level=excluded.priority_level,
                    notes=excluded.notes,
                    domain_patterns=excluded.domain_patterns,
                    status='ACTIVE_SURVEILLANCE',
                    updated_at=datetime('now', 'utc')
            """, (
                item["id"], item["organization"], item["contact_name"],
                item["primary_email"], item["domain_patterns"],
                item["priority_level"], item["category"], item["outreach_id"],
                item["notes"]
            ))

        outreach_rows = conn.execute(
            "SELECT job_id, recipient_email, sent_at FROM outreach WHERE sent_at IS NOT NULL AND sent_at != '' ORDER BY sent_at DESC"
        ).fetchall()
        for w in conn.execute("SELECT id, outreach_id, primary_email, last_contact_at FROM priority_watchlist").fetchall():
            if w["last_contact_at"]:
                continue
            oid = (w["outreach_id"] or "").lower()
            p_email = (w["primary_email"] or "").lower()
            best_ts = None
            for o in outreach_rows:
                if (o["job_id"] or "").lower() == oid or (o["recipient_email"] or "").lower() == p_email:
                    best_ts = o["sent_at"]
                    break
            if best_ts:
                conn.execute(
                    "UPDATE priority_watchlist SET last_contact_at = ? WHERE id = ?",
                    (best_ts, w["id"])
                )

    print(f"[✓] Synchronized priority_watchlist ({len(watchlist_items)} targets) with post-Thanksgiving flags.")


if __name__ == "__main__":
    sync_watchlist()
