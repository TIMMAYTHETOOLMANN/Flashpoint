#!/usr/bin/env python3
"""
execute_tactical_followups.py — Tactical, Staged Follow-Up Dispatcher for FLASHPOINT v4.0.

Integrates with email_sender.py, DPAPI vault credentials, and SQLite state tracking.
Features:
  - Exact RFC 5322 In-Reply-To and References thread nesting.
  - Sincere, tuned follow-up tone reflecting specific elapsed timeframes (e.g. 16-18 days).
  - Verifiable SMTP audit records logged to flashpoint.db.
"""
import sys
import os
import json
import sqlite3
import argparse
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from email_sender import send_email_payload

HEADERS_FILE = ROOT / "jobagent" / "state" / "follow_up_headers.json"

def get_followup_payloads():
    headers = {}
    if HEADERS_FILE.exists():
        headers = json.loads(HEADERS_FILE.read_text(encoding='utf-8'))

    # Parent Message-IDs for thread continuity
    tiffany_mid = headers.get('tiffany_latest', {}).get('message_id', '<SA1PR16MB69802313ED8E0E2334FA76F9A2442@SA1PR16MB6980.namprd16.prod.outlook.com>')
    nietc_mid = headers.get('nietc', {}).get('message_id', '<0EE78020-8E0D-4A8A-B461-0418A6EA6B67@nietc.org>')
    cascadia_mid = headers.get('cascadia', {}).get('message_id', '<PH8PR04MB100060C38D78CF091587CD4EBFE772@PH8PR04MB10006.namprd04.prod.outlook.com>')
    rosendin_mid = headers.get('rosendin', {}).get('message_id', '<6aefefa8.e8094477.1a7fb8.f4b0@mx.google.com>')
    cupertino_mid = headers.get('cupertino', {}).get('message_id', '<6aefefad.12b88220.2406bd.1042@mx.google.com>')
    ua290_mid = headers.get('ua290', {}).get('message_id', '<6aef1ae0.f5ed0543.16766b.1f5b@mx.google.com>')
    nike_mid = headers.get('nike_inquiry', {}).get('message_id', '<179557802931.14040.15657408795164610825@flashpoint.local>')

    payloads = [
        # --- STAGE 1: IMMEDIATE / BREAKING LEAD (TODAY) ---
        {
            "id": "smart_local_16_early_opening_response",
            "tier": "Stage 1: Breaking Inbound (Same-Day Response)",
            "to": "Tiffany Grinke <tiffany@sheetmetalinstitute.org>",
            "recipient_email": "tiffany@sheetmetalinstitute.org",
            "company": "SMART Local 16 (Sheet Metal Institute)",
            "company_domain": "sheetmetalinstitute.org",
            "subject": "Re: Apprenticeship Application & Intake Documents — Sheet Metal / Trade Intake: Timothy Roessel",
            "inReplyTo": tiffany_mid,
            "references": tiffany_mid,
            "text": """Hi Tiffany,

What fantastic news! Thank you so much for following up and letting me know that applications opened early—I truly appreciate your thoughtfulness in keeping me updated.

I am taking action immediately. I have all my qualification records organized and am uploading my documentation (Oregon State University transcripts verifying math competency and 8 years of industrial equipment operation at Nike Air MI) through Step 2 right now, and will proceed directly to Step 3 on TotalTrack to complete the formal application.

Thank you again for your guidance and support throughout this process. I will let you know as soon as the submission is fully processed through the portal.

Wishing you and your team a wonderful Thanksgiving and holiday season!

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
        },

        # --- STAGE 2: 16-18 DAY ELAPSED INTAKE & TRADE RECEPTIONS ---
        {
            "id": "nietc_electrical_timeline_inquiry",
            "tier": "Stage 2: Trade Committee Re-Opening Check-In (16 Days)",
            "to": "NIETC Support Team <applications@nietc.org>",
            "recipient_email": "applications@nietc.org",
            "company": "NIETC (NECA-IBEW Electrical Training Center)",
            "company_domain": "nietc.org",
            "subject": "Re: Application & Intake Credentials — Electrician Apprentice / Trade Intake: Timothy Roessel",
            "inReplyTo": nietc_mid,
            "references": nietc_mid,
            "text": """Dear NIETC Admissions & Training Support Team,

First and foremost, I feel terrible and want to offer my sincere apologies for the delay in following up after your helpful guidance earlier this month. With the recent transition and dedicated preparation of my credential portfolio, I regret not reconnecting sooner.

As we approach the end of November and the anticipated timeline for the 2026/2027 Inside Electrical Apprenticeship re-opening announcement, I am writing to reaffirm my committed candidacy. 

My complete qualification portfolio—including official Oregon State University transcripts verifying higher-level engineering math (calculus and college algebra) and verified employment documentation of my 8 years operating automated industrial equipment, electrical troubleshooting, and sensor/PLC diagnostics at Nike Air MI—is organized and ready for immediate upload.

Could you please advise if the formal committee intake opening dates have been confirmed for the website posting, or if there are any preliminary documents you recommend submitting ahead of time?

Thank you so much for your ongoing guidance and dedication to developing skilled union craftspeople.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
        },

        {
            "id": "ua_local_290_touch2_checkin",
            "tier": "Stage 2: Trade Intake Follow-Up (18 Days Silent)",
            "to": "UA Local 290 Admissions <frontdesk@ua290.org>",
            "recipient_email": "frontdesk@ua290.org",
            "company": "UA Local 290 (290 Tech)",
            "company_domain": "ua290.org",
            "subject": "Follow-Up: Application & Intake Credentials — Mechanical Systems / Trade Intake: Timothy Roessel",
            "inReplyTo": ua290_mid,
            "references": ua290_mid,
            "text": """Dear UA Local 290 & 290 Tech Admissions Committee,

I am writing to follow up on my initial credentials submission from November 7th. First and foremost, please accept my sincere apologies for having not reached out sooner; I feel terrible for the delay in following up after submitting my candidate packet.

I remain deeply committed to pursuing apprenticeship and trade dispatch intake through UA Local 290. With a B.S. in Mechanical Engineering from Oregon State University and 8 years of continuous hands-on experience at Nike Air MI maintaining high-pressure pneumatic/hydraulic systems, industrial chiller/process heating loops, and automated fabrication tooling, I am eager to contribute a disciplined work ethic and rigorous mechanical aptitude to 290 signatory contractors.

Could you please confirm receipt of my initial candidate file and advise on upcoming intake timelines or aptitude testing dates for the Winter 2027 cycle? 

Thank you sincerely for your time, consideration, and leadership in the piping trades.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
        },

        # --- STAGE 3: COMMERCIAL ELECTRICAL & CONTROLS REQUISITIONS (18 DAYS) ---
        {
            "id": "rosendin_electric_controls_touch2",
            "tier": "Stage 3: Commercial Electrical Engineering (18 Days Silent)",
            "to": "Rosendin Electric Talent Acquisition <careers@rosendin.com>",
            "recipient_email": "careers@rosendin.com",
            "company": "Rosendin Electric",
            "company_domain": "rosendin.com",
            "subject": "Follow-Up: Electrical Controls & BIM Project Engineer — Timothy Roessel",
            "inReplyTo": rosendin_mid,
            "references": rosendin_mid,
            "text": """Dear Rosendin Electric Talent Acquisition & Engineering Leadership,

I am writing to follow up regarding my application submitted on November 7th for the Electrical Controls & BIM Project Engineer role supporting semiconductor and mission-critical commercial projects in the Hillsboro and Portland Metro area.

First, I want to express my sincere apologies for the delay in following up on my application. I feel terrible for not reaching out sooner to reaffirm my strong enthusiasm for joining Rosendin’s engineering team.

Having spent the past 8 years operating, maintaining, and troubleshooting complex automated equipment, PLC telemetry, sensor calibration, and electrical distribution systems at Nike Air MI, coupled with my B.S. in Mechanical Engineering from Oregon State University, I am uniquely equipped to bridge the gap between virtual BIM models and physical electrical installation on fast-paced job sites.

I would welcome the opportunity to discuss how my hands-on industrial troubleshooting background and engineering foundation can support Rosendin's ongoing high-tech builds. 

Thank you very much for your time and continued consideration.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
        },

        {
            "id": "cupertino_electric_datacenter_touch2",
            "tier": "Stage 3: Mission-Critical Electrical Engineering (18 Days Silent)",
            "to": "Cupertino Electric Talent Acquisition <careers@cei.com>",
            "recipient_email": "careers@cei.com",
            "company": "Cupertino Electric (CEI)",
            "company_domain": "cei.com",
            "subject": "Follow-Up: Data Center Electrical Systems Project Engineer — Timothy Roessel",
            "inReplyTo": cupertino_mid,
            "references": cupertino_mid,
            "text": """Dear Cupertino Electric (CEI) Talent Acquisition Team,

I am reaching out to follow up on my application submitted on November 7th for the Data Center Electrical Systems Project Engineer position supporting mission-critical infrastructure in the Pacific Northwest.

Please accept my sincere apologies for not reconnecting sooner after submitting my materials. I feel terrible for the delay in following up, and wanted to communicate my continued, high-priority interest directly to your team.

My background combines a B.S. in Mechanical Engineering from Oregon State University with 8 years of intensive, hands-on experience at Nike Air MI managing automated industrial machinery, multi-zone thermal and electrical power distribution, and real-time sensor/PLC diagnostics in a 24/7 manufacturing environment. I have a deep respect for CEI’s leadership in mission-critical data center delivery and would love to contribute to your regional commissioning and project engineering teams.

Could you please provide an update on the interview timeline for this requisition, or let me know if any additional technical project documentation would be helpful?

Thank you for your time, consideration, and leadership in electrical construction.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
        },

        # --- STAGE 4: RECRUITER & INSTITUTIONAL FOLLOW-UPS ---
        {
            "id": "cascadia_health_sourcing_analyst_touch2",
            "tier": "Stage 4: Recruiter Direct Touchpoint (21 Days)",
            "to": "Andrew Lozovoy <andrew.lozovoy@cascadiahealth.org>",
            "recipient_email": "andrew.lozovoy@cascadiahealth.org",
            "company": "Cascadia Health",
            "company_domain": "cascadiahealth.org",
            "subject": "Re: Cascadia Health - Initial Questionnaire — Timothy Roessel",
            "inReplyTo": cascadia_mid,
            "references": cascadia_mid,
            "text": """Hi Andy,

I hope you’re having a wonderful week and gearing up for a restful holiday!

First, please accept my sincere apologies for the delay in following up with you after our exchange earlier this month. I feel terrible for not reaching out sooner, especially after your prompt and generous assistance in clarifying the screening questionnaire.

I wanted to touch base regarding the Sourcing Analyst position. I received an automated system email indicating an update on candidate portal status, and I wanted to check in directly with you to see if the hiring team had any follow-up questions regarding my analytical background, supply chain coursework, or prior vendor coordination at Nike Air MI.

Thank you again for your time and continued support, Andy.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
        },

        {
            "id": "nike_interview_reuse_consolidation_touch2",
            "tier": "Stage 4: Prior Worker Operations & Interview Sync",
            "to": "Nike Talent Acquisition Operations <taops@nike.com>",
            "recipient_email": "taops@nike.com",
            "company": "Nike Air MI",
            "company_domain": "nike.com",
            "subject": "Follow-Up: Candidate Profile Synchronization & Interview Reuse (CAND-85431) — Timothy Roessel",
            "inReplyTo": nike_mid,
            "references": nike_mid,
            "text": """Hello Nike Talent Acquisition & Recruiting Operations Team,

I am writing to follow up on my inquiry regarding candidate profile CAND-85431 (Timothy Roessel II, prior worker at Nike Air MI).

First, please accept my apologies for reaching out during what is surely a very busy holiday week for the talent operations team. 

I am following up to check on the status of synchronizing my active candidate profile and applying the 4-month digital interview recording reuse policy for technical maintenance and automation engineering requisitions at Nike Air MI Beaverton (including Senior Maintenance Technician and Lead Maintenance Technician). 

With 8 years of dedicated on-site manufacturing and equipment operation at Air MI, I remain enthusiastic about continuing to support Beaverton manufacturing operations and look forward to your operational guidance.

Thank you very much for your time and assistance.

Best regards,

Timothy Roessel
Candidate ID: CAND-85431
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
        }
    ]

    return payloads

def execute_dispatches(send_live=False):
    payloads = get_followup_payloads()
    db_path = ROOT / "jobagent" / "state" / "flashpoint.db"
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    print(f"\n=======================================================")
    print(f"FLASHPOINT v4.0 — TACTICAL FOLLOW-UP DISPATCH HARNESS")
    print(f"Mode: {'🔴 LIVE SMTP SEND' if send_live else '🟡 DRY-RUN AUDIT PREVIEW'}")
    print(f"Total Targets: {len(payloads)}")
    print(f"=======================================================\n")

    results = []

    for item in payloads:
        print(f"[*] Processing [{item['tier']}]: {item['company']}")
        print(f"    Recipient: {item['to']}")
        print(f"    Subject:   {item['subject']}")
        print(f"    In-Reply-To: {item.get('inReplyTo')}")

        if not send_live:
            print(f"    [DRY-RUN] Previewing body ({len(item['text'])} chars)... SUCCESS.")
            results.append({"id": item["id"], "status": "prepared", "to": item["recipient_email"]})
            continue

        # Execute Live SMTP Delivery via email_sender
        try:
            payload = {
                "to": item["to"],
                "subject": item["subject"],
                "text": item["text"],
                "inReplyTo": item.get("inReplyTo"),
                "references": item.get("references")
            }
            delivery = send_email_payload(payload)
            if not delivery.get("ok"):
                raise RuntimeError(delivery.get("error", "Unknown delivery error"))

            msg_id = delivery.get("messageId", f"manual_{int(datetime.now().timestamp())}")
            now_iso = datetime.now(timezone.utc).isoformat()

            # Record in SQLite outreach table
            cur.execute("""
                INSERT OR REPLACE INTO outreach (
                    job_id, touch_number, recipient_email, recipient_source,
                    company_domain, subject, body_text, message_id,
                    in_reply_to, references_header, scheduled_for, sent_at,
                    status, reply_detected_at, reply_classification,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                item["id"],
                2,
                item["recipient_email"],
                "tactical_followup",
                item["company_domain"],
                item["subject"],
                item["text"],
                msg_id,
                item.get("inReplyTo"),
                item.get("references"),
                now_iso,
                now_iso,
                "sent",
                None,
                None,
                now_iso,
                now_iso
            ))

            # Record in SQLite events table
            cur.execute("""
                INSERT INTO events (ts, actor, event_type, job_id, detail_json)
                VALUES (?, ?, ?, ?, ?)
            """, (
                now_iso,
                "tactical_followup_sender",
                "OUTREACH_SENT",
                item["id"],
                json.dumps({
                    "action": "tactical_followup_sent",
                    "recipient": item["to"],
                    "message_id": msg_id,
                    "subject": item["subject"]
                })
            ))
            conn.commit()

            print(f"    ✅ SENT SUCCESSFULLY! Message-ID: {msg_id}")
            results.append({"id": item["id"], "status": "sent", "message_id": msg_id})
        except Exception as e:
            print(f"    ❌ FAILED TO SEND: {e}")
            results.append({"id": item["id"], "status": "failed", "error": str(e)})

    conn.close()
    return results

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--send", action="store_true", help="Perform live SMTP delivery")
    args = parser.parse_args()

    res = execute_dispatches(send_live=args.send)
    print("\nSummary of Execution:")
    for r in res:
        print(f"  - {r['id']}: {r['status']}")
