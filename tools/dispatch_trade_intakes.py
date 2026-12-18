#!/usr/bin/env python3
"""
dispatch_trade_intakes.py — Dispatches verified, fact-anchored intake responses to trade contacts.
Records full audit receipts into flashpoint.db (outreach and events tables).
"""
import sys
import os
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from email_sender import send_email_payload

INTAKE_DISPATCHES = [
    {
        "job_id": "ibew_local_280_cjatc_electrical_intake",
        "to": "Sara Collins <Sara@cjatc.org>",
        "recipient_email": "Sara@cjatc.org",
        "company_domain": "cjatc.org",
        "subject": "RE: Application & Intake Credentials — Electrician Apprentice / Trade Intake: Timothy Roessel",
        "inReplyTo": "<DS0PR12MB7925E35FB936499C697AEDF3D0722@DS0PR12MB7925.namprd12.prod.outlook.com>",
        "references": "<DS0PR12MB7925E35FB936499C697AEDF3D0722@DS0PR12MB7925.namprd12.prod.outlook.com>",
        "text": """Good morning Sara,

Thank you for the prompt follow-up and the clear timeline.

I have thoroughly reviewed the qualification steps and required documentation on cjatc.org. All required documentation—including my official Oregon State University transcripts (verifying college algebra and calculus engineering coursework) and verified employment documentation detailing my 8 years of industrial machinery, electrical troubleshooting, and controls experience at Nike Air MI—is compiled and ready for submission.

I will monitor cjatc.org starting in December for the formal opening announcement and submit my full application packet immediately when the January intake period opens.

Thank you again for your time and guidance.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
    },
    {
        "job_id": "ibew_local_48_electrical_intake",
        "to": "Aaron Barber-Strong <AaronBarber-Strong@ibew48.com>",
        "recipient_email": "AaronBarber-Strong@ibew48.com",
        "company_domain": "ibew48.com",
        "subject": "RE: IBEW Local 48",
        "inReplyTo": "<CY4PR1001MB2246ABBDFE4253BF951D0C85E9722@CY4PR1001MB2246.namprd10.prod.outlook.com>",
        "references": "<CY4PR1001MB2246ABBDFE4253BF951D0C85E9722@CY4PR1001MB2246.namprd10.prod.outlook.com>",
        "text": """Good morning Aaron,

Thank you for the helpful information and dispatch report directions.

To clarify my application pathway: I am pursuing the Inside Electrical Apprenticeship intake through the NECA-IBEW Electrical Training Center (NIETC). With 8 years of hands-on industrial machinery, controls, and manufacturing experience at Nike Air MI and a B.S. in Mechanical Engineering from Oregon State University, I am preparing my application and committee intake packet through the training center pipeline.

I appreciate your guidance and look forward to coordinating with Local 48 and the Training Center.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
    },
    {
        "job_id": "smart_local_16_sheet_metal_intake",
        "to": "Tiffany Grinke <tiffany@sheetmetalinstitute.org>",
        "recipient_email": "tiffany@sheetmetalinstitute.org",
        "company_domain": "sheetmetalinstitute.org",
        "subject": "Re: Apprenticeship Application & Intake Documents — Sheet Metal / Trade Intake: Timothy Roessel",
        "inReplyTo": "<SA1PR16MB69802E23C7EA0F7ED564583DA27C2@SA1PR16MB6980.namprd16.prod.outlook.com>",
        "references": "<SA1PR16MB69802E23C7EA0F7ED564583DA27C2@SA1PR16MB6980.namprd16.prod.outlook.com>",
        "text": """Good morning Tiffany,

Thank you for following up and providing the timeline for the 2027 application cycle.

I have reviewed the application steps and requirements at sheetmetalinstitute.org/apply/. All required documentation—including Oregon State University transcripts verifying math competency and documentation of my 8 years operating automated industrial equipment, pneumatic/hydraulic systems, and fabrication tooling at Nike Air MI—is organized and ready for submission.

I will monitor the portal closely heading into January and submit my application as soon as the window opens.

Thank you again for your assistance.

Best regards,

Timothy Roessel
(503) 484-0864 · timothyroessel@gmail.com
Beaverton, OR"""
    }
]

def main():
    db_path = ROOT / "jobagent" / "state" / "flashpoint.db"
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    
    results = []
    now_iso = datetime.now(timezone.utc).isoformat()
    
    for item in INTAKE_DISPATCHES:
        print(f"[*] Preparing dispatch to {item['to']} ({item['job_id']})...")
        html_body = "".join(f"<p>{p.strip()}</p>" for p in item["text"].split("\n\n"))
        payload = {
            "to": item["to"],
            "from": "Timothy Roessel <timothyroessel@gmail.com>",
            "subject": item["subject"],
            "text": item["text"],
            "html": html_body,
            "inReplyTo": item["inReplyTo"],
            "references": item["references"]
        }
        
        send_res = send_email_payload(payload)
        print(f"    Result: {send_res}")
        if not send_res.get("ok"):
            print(f"[-] FAILED to send to {item['to']}: {send_res.get('error')}")
            sys.exit(1)
            
        msg_id = send_res.get("messageId")
        
        # Insert audit into outreach
        cur.execute("""
            INSERT INTO outreach (
                job_id, touch_number, recipient_email, recipient_source,
                company_domain, subject, body_text, message_id,
                in_reply_to, references_header, scheduled_for, sent_at,
                status, reply_detected_at, reply_classification,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            item["job_id"],
            1,
            item["recipient_email"],
            "human_inbound_reply",
            item["company_domain"],
            item["subject"],
            item["text"],
            msg_id,
            item["inReplyTo"],
            item["references"],
            now_iso,
            now_iso,
            "sent",
            now_iso,
            "human_reply_responded",
            now_iso,
            now_iso
        ))
        
        # Insert event log
        event_detail = json.dumps({
            "action": "trade_intake_response_sent",
            "recipient": item["to"],
            "message_id": msg_id,
            "in_reply_to": item["inReplyTo"],
            "subject": item["subject"]
        })
        cur.execute("""
            INSERT INTO events (ts, actor, event_type, job_id, detail_json)
            VALUES (?, ?, ?, ?, ?)
        """, (
            now_iso,
            "email_sender",
            "OUTREACH_SENT",
            item["job_id"],
            event_detail
        ))
        
        conn.commit()
        results.append({
            "job_id": item["job_id"],
            "recipient": item["to"],
            "message_id": msg_id,
            "status": "sent"
        })
        
    conn.close()
    print("[+] All trade intake communications successfully dispatched and audited.")
    print(json.dumps(results, indent=2))

if __name__ == "__main__":
    main()
