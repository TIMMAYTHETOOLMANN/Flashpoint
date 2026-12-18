"""
_audit_full_bodies.py — Re-scan the inboxes for appointment-bearing mail using FULL
bodies, not the 260-char forensic snippet, to prove coverage is company-agnostic.

This is a read-only audit: it does not write to the DB.
"""
import imaplib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import email
from imap_common import decode_mime, extract_body_text, imap_connect_with_retry, load_monitored_accounts
from scheduling_intent import extract_dates, extract_time_windows

DAYS = 35
cutoff = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%d-%b-%Y")

# Only look at employer-shaped mail in the window.
EMPLOYER_HINTS = re.compile(
    r"(interview|screening|schedule|calendar invite|meeting|call with|hirevue|"
    r"position|application|opportunity|next step)",
    re.I,
)

hits = []
for acc in load_monitored_accounts():
    print(f"scanning {acc['user']} ...", file=sys.stderr)
    try:
        M = imap_connect_with_retry(acc["user"], acc["pass"], acc.get("host", "imap.gmail.com"),
                                    int(acc.get("port", 993)), attempts=2, timeout=30)
    except Exception as e:
        print("  connect failed:", e, file=sys.stderr)
        continue
    try:
        st, _ = M.select('"[Gmail]/All Mail"', readonly=True)
        if st != "OK":
            continue
        res, data = M.search(None, f'(SINCE "{cutoff}")')
        if res != "OK" or not data or not data[0]:
            continue
        ids = data[0].split()
        for i in range(0, len(ids), 80):
            chunk = b",".join(ids[i:i + 80])
            fr, fd = M.fetch(chunk, "(RFC822)")
            if fr != "OK" or not fd:
                continue
            for item in fd:
                if not isinstance(item, tuple) or len(item) < 2:
                    continue
                msg = email.message_from_bytes(item[1])
                subj = decode_mime(msg.get("Subject", ""))
                frm = decode_mime(msg.get("From", ""))
                body = extract_body_text(msg, max_chars=6000)
                blob = f"{subj}\n{body}"
                if not EMPLOYER_HINTS.search(blob):
                    continue
                dates = extract_dates(body)
                wins = extract_time_windows(body)
                if dates and wins:
                    hits.append({
                        "account": acc["user"],
                        "subject": subj[:90],
                        "from": frm[:70],
                        "date": decode_mime(msg.get("Date", ""))[:31],
                        "dates": [d["date"] for d in dates[:3]],
                        "times": [w["raw"] for w in wins[:3]],
                        "snippet": body[:160].replace("\n", " "),
                    })
    finally:
        try:
            M.logout()
        except Exception:
            pass

print(json.dumps({"found": len(hits), "hits": hits}, indent=2, ensure_ascii=False))
