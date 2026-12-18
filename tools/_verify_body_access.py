#!/usr/bin/env python3
"""
_verify_body_access.py — Prove full message CONTENT (not just headers) is readable.

For the most recent N messages in each monitored account's All Mail, fetch the full
RFC822 body and report: subject, sender, date, and extracted text length + preview.
This validates that the radar can read contents, not merely envelopes.
"""
import email
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from imap_common import (  # noqa
    decode_mime,
    extract_body_text,
    extract_email_addr,
    imap_connect_with_retry,
    load_monitored_accounts,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 35
SAMPLE = int(sys.argv[2]) if len(sys.argv) > 2 else 3

for acc in load_monitored_accounts():
    user = acc["user"]
    print(f"\n{'='*90}\n{acc.get('label')} :: {user}\n{'='*90}")
    try:
        M = imap_connect_with_retry(user, acc["pass"], acc.get("host", "imap.gmail.com"),
                                    int(acc.get("port", 993)), attempts=2, timeout=25)
    except Exception as e:
        print("  CONNECT FAILED:", e)
        continue
    try:
        st, data = M.select('"[Gmail]/All Mail"', readonly=True)
        if st != "OK":
            print("  cannot select")
            continue
        cutoff = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%d-%b-%Y")
        res, sd = M.search(None, f'(SINCE "{cutoff}")')
        ids = sd[0].split() if res == "OK" and sd and sd[0] else []
        print(f"  messages in {DAYS}d window: {len(ids)}")
        for num in reversed(ids[-SAMPLE:]):
            fr, fd = M.fetch(num, "(RFC822)")
            if fr != "OK" or not fd or not isinstance(fd[0], tuple):
                continue
            msg = email.message_from_bytes(fd[0][1])
            subj = decode_mime(msg.get("Subject", ""))
            frm = decode_mime(msg.get("From", ""))
            date = decode_mime(msg.get("Date", ""))
            body = extract_body_text(msg, max_chars=4000)
            print(f"\n  FROM: {frm[:70]}")
            print(f"  SUBJ: {subj[:80]}")
            print(f"  DATE: {date[:40]}")
            print(f"  BODY CHARS EXTRACTED: {len(body)}")
            print(f"  PREVIEW: {body[:200]}")
    finally:
        try:
            M.logout()
        except Exception:
            pass
