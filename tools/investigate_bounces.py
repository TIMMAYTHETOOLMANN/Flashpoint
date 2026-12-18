#!/usr/bin/env python3
"""
investigate_bounces.py — FLASHPOINT Bounce NDR Inspector & Remediation Advisor (v4.2).

Scans monitored accounts (INBOX & Spam) for mailer-daemon / postmaster NDRs,
extracts exact failed-recipient addresses + SMTP error codes + original Message-IDs,
marks matching `outreach` rows as `bounced` in SQLite WAL (`flashpoint.db`),
and reports verified ATS portals / published contact channels instead of guessing generic emails.
"""
import argparse
import email
import json
import re
import socket
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from db_state import FlashpointDB
from imap_common import (
    IMAPAuthError,
    decode_mime,
    extract_body_text,
    imap_connect_with_retry,
    load_monitored_accounts,
    normalize_message_id,
    uid_fetch,
    uid_search,
)
from notify_toast import send_toast

socket.setdefaulttimeout(15)

# Verified remediation guidance (sourced from live website portals / ATS pages — zero guessing)
VERIFIED_REMEDIATION: Dict[str, Dict[str, str]] = {
    "careers@rosendin.com": {
        "organization": "Rosendin Electric",
        "channel": "Workday ATS Portal",
        "url": "https://rosendin.wd1.myworkdayjobs.com/en-US/Careers",
        "guidance": "Rosendin rejects direct email to careers@rosendin.com (550 #5.1.0). Manage/submit applications through Rosendin's Workday portal.",
    },
    "careers@cei.com": {
        "organization": "Cupertino Electric (CEI)",
        "channel": "Jobvite Portal / Published HQ Contact",
        "url": "https://www.cei.com/careers/current-openings",
        "guidance": "careers@cei.com is blocked by M365 policy (550 5.4.1). CEI careers run on Jobvite (cei.com/careers/current-openings); published general email on cei.com/contact is info@cei.com.",
    },
    "taops@nike.com": {
        "organization": "Nike Talent Acquisition",
        "channel": "Workday Candidate Home",
        "url": "https://nike.wd1.myworkdayjobs.com/en-US/nke/userHome",
        "guidance": "taops@nike.com returns 550 5.1.1 User Unknown. Track CAND-85431 and profile status inside Nike Workday Candidate Home.",
    },
    "careers@nike.com": {
        "organization": "Nike Careers",
        "channel": "Workday Candidate Home",
        "url": "https://nike.wd1.myworkdayjobs.com/en-US/nke/userHome",
        "guidance": "careers@nike.com returns 550 5.1.1 User Unknown. Apply/manage status inside Nike Workday Candidate Home.",
    },
}


def parse_ndr_message(raw_bytes: bytes, uid_str: str = "", account: str = "") -> Dict[str, Any]:
    """Extract structured bounce metadata from an RFC822 NDR message."""
    msg = email.message_from_bytes(raw_bytes)
    subj = decode_mime(msg.get("Subject", ""))
    date_str = decode_mime(msg.get("Date", ""))
    bounce_mid = normalize_message_id(msg.get("Message-ID", ""))

    # Collect readable parts + delivery-status + nested original headers
    parts_text: List[str] = []
    orig_subject = ""
    orig_to = ""
    orig_mid = ""

    for part in msg.walk():
        ct = (part.get_content_type() or "").lower()
        if ct in ("text/plain", "message/delivery-status", "text/rfc822-headers"):
            pl = part.get_payload(decode=True)
            if isinstance(pl, bytes):
                parts_text.append(pl.decode(part.get_content_charset() or "utf-8", errors="replace"))
            elif part.get_payload():
                parts_text.append(str(part.get_payload()))
        if ct == "message/rfc822":
            pl = part.get_payload(decode=True)
            if isinstance(pl, bytes):
                try:
                    inner = email.message_from_bytes(pl)
                    orig_subject = orig_subject or decode_mime(inner.get("Subject", ""))
                    orig_to = orig_to or decode_mime(inner.get("To", ""))
                    orig_mid = orig_mid or normalize_message_id(inner.get("Message-ID", ""))
                except Exception:
                    pass

    body_text = "\n".join(parts_text) or extract_body_text(msg, max_chars=4000)

    # Extract failed recipient
    failed_to: Optional[str] = None
    m = re.search(r"Final-Recipient:\s*(?:rfc822|utf-8)\s*;\s*([^\s\r\n<>]+)", body_text, re.I)
    if m:
        failed_to = m.group(1).strip().lower()
    if not failed_to:
        m = re.search(r"X-Failed-Recipients:\s*([^\s\r\n,;]+)", body_text, re.I)
        if m:
            failed_to = m.group(1).strip().lower()
    if not failed_to:
        m = re.search(r"(?:wasn't delivered to|message to)\s+([\w.+-]+@[\w.-]+\.[a-zA-Z]{2,})", body_text, re.I)
        if m:
            failed_to = m.group(1).strip().lower()
    if not failed_to and orig_to:
        m = re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", orig_to)
        if m:
            failed_to = m.group(0).lower()

    # Extract SMTP status code & reason
    smtp_match = re.search(r"(5\d{2}\s+#?\d\.\d\.\d[^\r\n]*)", body_text)
    smtp_code = smtp_match.group(1).strip()[:120] if smtp_match else ""

    lower_body = body_text.lower()
    if "user unknown" in lower_body or "does not exist" in lower_body:
        reason = "550_user_unknown"
    elif "address rejected" in lower_body or "access denied" in lower_body or "blocked" in lower_body:
        reason = "550_address_rejected"
    elif "mailbox full" in lower_body or "over quota" in lower_body:
        reason = "mailbox_full"
    elif "550" in lower_body or "551" in lower_body or "552" in lower_body or "554" in lower_body:
        reason = "smtp_5xx_rejection"
    else:
        reason = "delivery_failure"

    remediation = VERIFIED_REMEDIATION.get(failed_to or "", {})

    return {
        "uid": uid_str,
        "account": account,
        "bounce_message_id": bounce_mid,
        "date": date_str,
        "subject": subj,
        "failed_to": failed_to or "",
        "reason": reason,
        "smtp_detail": smtp_code,
        "orig_subject": orig_subject,
        "orig_message_id": orig_mid,
        "remediation": remediation,
    }


def scan_account_bounces(acc: Dict[str, Any], days: int = 3) -> List[Dict[str, Any]]:
    """Fetch recent mailer-daemon / postmaster NDRs for one account using IMAP UIDs."""
    user = acc["user"]
    since_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
    bounces: List[Dict[str, Any]] = []

    try:
        M = imap_connect_with_retry(
            user=user,
            password=acc["pass"],
            host=acc.get("host", "imap.gmail.com"),
            port=int(acc.get("port", 993)),
            attempts=3,
        )
    except IMAPAuthError as exc:
        print(f"  🔴 AUTH FAILURE for {user}: {exc}")
        return bounces
    except Exception as exc:
        print(f"  [-] IMAP connection failed for {user}: {exc}")
        return bounces

    try:
        for folder in ("INBOX", '"[Gmail]/Spam"'):
            try:
                st, _ = M.select(folder, readonly=True)
                if st != "OK":
                    continue
            except Exception:
                continue

            uids_md = uid_search(M, f'(SINCE "{since_date}" FROM "mailer-daemon")')
            uids_pm = uid_search(M, f'(SINCE "{since_date}" FROM "postmaster")')
            all_uids = list(dict.fromkeys(uids_md + uids_pm))
            if not all_uids:
                continue

            for uid_str, raw_bytes in uid_fetch(M, all_uids[-20:], "(RFC822)", batch_size=10):
                b = parse_ndr_message(raw_bytes, uid_str=uid_str, account=user)
                b["folder"] = folder.replace('"', "")
                bounces.append(b)
    finally:
        try:
            M.logout()
        except Exception:
            pass

    return bounces


def investigate_all_bounces(days: int = 3, notify_new: bool = True, verbose: bool = True) -> List[Dict[str, Any]]:
    """Scan all accounts, record deduplicated bounces in flashpoint.db, and return findings."""
    db = FlashpointDB()
    accounts = load_monitored_accounts()
    all_bounces: List[Dict[str, Any]] = []
    seen_bounce_mids = set()

    if verbose:
        print("=" * 68)
        print(f"⚡ FLASHPOINT Bounce NDR Inspector (lookback: {days}d, {len(accounts)} account(s))")
        print("=" * 68)

    for acc in accounts:
        if verbose:
            print(f"[*] Checking {acc['user']} ({acc.get('label', '')})...")
        found = scan_account_bounces(acc, days=days)
        for b in found:
            bmid = b.get("bounce_message_id")
            if bmid and bmid in seen_bounce_mids:
                continue
            if bmid:
                seen_bounce_mids.add(bmid)
            all_bounces.append(b)

            failed = b["failed_to"]
            newly_recorded = False
            if failed:
                newly_recorded = db.mark_outreach_bounced(
                    recipient_email=failed,
                    reason=b["reason"],
                    bounce_msg_id=bmid or f"{acc['user']}:{b['date']}:{failed}",
                    extra={
                        "account": acc["user"],
                        "smtp_detail": b["smtp_detail"],
                        "remediation": b["remediation"],
                    },
                )
            if newly_recorded and notify_new:
                rem_hint = b["remediation"].get("channel") or "Check portal / verified contact"
                db.add_notification(
                    f"🔴 BOUNCE: {failed}",
                    f"{b['reason']} ({b['smtp_detail']}) — Use {rem_hint}",
                    level="CRITICAL",
                    category="delivery_bounce",
                )
                send_toast(
                    f"🔴 EMAIL BOUNCED: {failed}",
                    f"{b['smtp_detail'] or b['reason']} — {rem_hint}",
                    "hand",
                )

            if verbose:
                tag = "NEW" if newly_recorded else "LOGGED"
                print(f"  🔴 [{tag}] {b['date']} | To: {failed or 'UNKNOWN'} | {b['reason']}")
                if b["smtp_detail"]:
                    print(f"       SMTP: {b['smtp_detail']}")
                if b["remediation"]:
                    r = b["remediation"]
                    print(f"       Verified Alternative ({r['organization']}): {r['channel']} -> {r['url']}")
                    print(f"       Note: {r['guidance']}")

    if verbose:
        print(f"\n[✓] Total NDR bounce(s) inspected: {len(all_bounces)}")
    return all_bounces


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FLASHPOINT Bounce NDR Inspector")
    parser.add_argument("--days", type=int, default=3, help="Lookback window in days (default: 3)")
    parser.add_argument("--quiet", action="store_true", help="Suppress toast notifications")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    args = parser.parse_args()

    res = investigate_all_bounces(days=args.days, notify_new=not args.quiet, verbose=not args.json)
    if args.json:
        print(json.dumps(res, indent=2))
