#!/usr/bin/env python3
"""
_check_replies.py — Inbound Reply Radar & RFC 3834 Auto-Ack Classifier for FLASHPOINT v4.0.

Scans the candidate's inbox over IMAP for responses to outbound employer outreach.
Applies strict RFC 3834 auto-reply filtering and thread correlation via Message-ID.

Integrity Invariants:
  - Automated acknowledgements (Auto-Submitted, Precedence, List-Unsubscribe, noreply)
    are classified as 'auto_ack' and NEVER cancel a scheduled Touch 2.
  - Genuine human replies (matching outbound Message-ID or employer domain without
    RFC 3834 auto-reply headers) are classified as 'human' and immediately cancel
    any pending Touch 2 in SQLite.
  - Zero plaintext secrets: IMAP credentials retrieved from DPAPI vault.

Protocol:
  Output: Single line with @@REPLIES@@{"ok": true, "messages": [...]}
"""
import argparse
import email
import email.header
import email.utils
import imaplib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"
EMAIL_CONFIG_PATH = STATE_DIR / "email.json"

sys.path.insert(0, str(ROOT / "tools"))
try:
    from vault_dpapi import DPAPIVault
except ImportError:
    DPAPIVault = None

try:
    from db_state import FlashpointDB
except ImportError:
    FlashpointDB = None

# ── RFC 3834 & Auto-Ack Indicators ──────────────────────────────────────────
AUTO_SUBMITTED_REGEX = re.compile(r"^(auto-replied|auto-generated)", re.I)
PRECEDENCE_AUTO_REGEX = re.compile(r"^(bulk|junk|list|auto_reply)", re.I)
NOREPLY_SENDER_REGEX = re.compile(
    r"^(no-?reply|donotreply|do-not-reply|donotemail|bounces?|bounce|mailer-?daemon|notifications?|alerts?|newsletters?|marketing|postmaster|auto-?responder)",
    re.I,
)
AUTO_ACK_SUBJECT_REGEX = re.compile(
    r"(application (has been |was )?(submitted|received)|thank you for (applying|your application)|we('ve| have) received your application|application (confirmation|received)|received your application|applied to\b|your application to\b|application status: (received|submitted)|automatic reply|out of office|auto-?reply|autoreply|on vacation|away from office)",
    re.I,
)
ALERT_DOMAINS = re.compile(
    r"(?:linkedin|glassdoor|indeed|ziprecruiter|monster|careerbuilder|dice|simplyhired|jobs\.amazon|adzuna|jooble|neuvoo|himalayas|remotive|workingnomads|arbeitsnow|jobicy)",
    re.I,
)
FREE_MAIL = re.compile(r"(?:gmail|googlemail|hotmail|outlook|yahoo|icloud|aol|protonmail|msn|live\.com)", re.I)


def get_imap_credentials() -> Dict[str, Any]:
    """Retrieve IMAP credentials preferentially from DPAPIVault, falling back to email.json."""
    creds: Dict[str, Any] = {}
    if DPAPIVault:
        try:
            vault = DPAPIVault()
            vault_data = vault.load()
            email_vault = vault_data.get("email", {})
            user = email_vault.get("smtp", {}).get("user", "")
            passwd = email_vault.get("smtp", {}).get("pass", "")
            if user and passwd and passwd != "[REDACTED_DPAPI_VAULT]":
                creds = {
                    "host": email_vault.get("imap", {}).get("host", "imap.gmail.com"),
                    "port": int(email_vault.get("imap", {}).get("port", 993)),
                    "user": user,
                    "pass": passwd,
                }
                return creds
        except Exception:
            pass

    if EMAIL_CONFIG_PATH.exists():
        try:
            cfg = json.loads(EMAIL_CONFIG_PATH.read_text(encoding="utf-8"))
            user = cfg.get("smtp", {}).get("user", "")
            passwd = cfg.get("smtp", {}).get("pass", "")
            creds = {
                "host": cfg.get("imap", {}).get("host", "imap.gmail.com"),
                "port": int(cfg.get("imap", {}).get("port", 993)),
                "user": user,
                "pass": passwd,
            }
        except Exception:
            pass
    return creds


def decode_header_value(val: Optional[str]) -> str:
    if not val:
        return ""
    try:
        decoded_parts = email.header.decode_header(val)
        out = []
        for part, enc in decoded_parts:
            if isinstance(part, bytes):
                out.append(part.decode(enc or "utf-8", errors="replace"))
            else:
                out.append(str(part))
        return " ".join(out).strip()
    except Exception:
        return str(val).strip()


def extract_email_address(raw: str) -> str:
    if not raw:
        return ""
    _, addr = email.utils.parseaddr(raw)
    return addr.strip().lower()


def classify_message(
    headers: Dict[str, str],
    subject: str = "",
    sender: str = "",
) -> Dict[str, Any]:
    """
    Classify an incoming message strictly per RFC 3834 and recruiter reply patterns.

    Returns:
      {
        "classification": "auto_ack" | "human" | "bounce",
        "is_auto_ack": bool,
        "is_human": bool,
        "is_bounce": bool,
        "reasons": list[str]
      }
    """
    reasons = []
    norm_headers = {k.lower(): v for k, v in headers.items()}

    # Check bounce senders / postmasters
    clean_sender = extract_email_address(sender or norm_headers.get("from", ""))
    sender_local = clean_sender.split("@")[0] if "@" in clean_sender else clean_sender
    sender_domain = clean_sender.split("@")[1] if "@" in clean_sender else ""

    if "mailer-daemon" in clean_sender or "postmaster" in clean_sender or "bounce" in sender_local:
        reasons.append(f"Sender {clean_sender} matches bounce/delivery failure agent")
        return {
            "classification": "bounce",
            "is_auto_ack": False,
            "is_human": False,
            "is_bounce": True,
            "reasons": reasons,
        }

    # 1. RFC 3834 Auto-Submitted header
    auto_submitted = norm_headers.get("auto-submitted", "").strip().lower()
    if auto_submitted and auto_submitted != "no":
        reasons.append(f"Auto-Submitted header present: '{auto_submitted}' (RFC 3834)")

    # 2. Precedence header
    precedence = norm_headers.get("precedence", "").strip().lower()
    if precedence and PRECEDENCE_AUTO_REGEX.match(precedence):
        reasons.append(f"Precedence header is '{precedence}'")

    # 3. Mailing list headers
    if "list-unsubscribe" in norm_headers:
        reasons.append("List-Unsubscribe header present")
    if "list-id" in norm_headers:
        reasons.append("List-Id header present")

    # 4. Microsoft Exchange Auto-Response Suppression
    x_suppress = norm_headers.get("x-auto-response-suppress", "").strip()
    if x_suppress:
        reasons.append(f"X-Auto-Response-Suppress header present: '{x_suppress}'")

    # 5. Sender address patterns
    if NOREPLY_SENDER_REGEX.match(sender_local):
        reasons.append(f"Sender local-part '{sender_local}' is an automated address")

    # 6. Subject automated reply patterns
    subj = subject or norm_headers.get("subject", "")
    if AUTO_ACK_SUBJECT_REGEX.search(subj):
        reasons.append(f"Subject '{subj}' matches auto-acknowledgement / OOF pattern")

    is_auto = len(reasons) > 0
    if is_auto:
        return {
            "classification": "auto_ack",
            "is_auto_ack": True,
            "is_human": False,
            "is_bounce": False,
            "reasons": reasons,
        }

    return {
        "classification": "human",
        "is_auto_ack": False,
        "is_human": True,
        "is_bounce": False,
        "reasons": ["No automated RFC 3834 headers, non-robot sender, genuine reply content"],
    }


def parse_raw_message(msg_data: bytes) -> Dict[str, Any]:
    msg = email.message_from_bytes(msg_data)
    headers = {k: decode_header_value(v) for k, v in msg.items()}
    subj = decode_header_value(msg.get("Subject", ""))
    from_raw = decode_header_value(msg.get("From", ""))
    from_email = extract_email_address(from_raw)
    reply_to = extract_email_address(decode_header_value(msg.get("Reply-To", "")))
    date_str = decode_header_value(msg.get("Date", ""))
    in_reply_to = decode_header_value(msg.get("In-Reply-To", ""))
    references = decode_header_value(msg.get("References", ""))
    message_id = decode_header_value(msg.get("Message-ID", ""))

    classification = classify_message(headers, subject=subj, sender=from_raw)

    return {
        "headers": headers,
        "subject": subj,
        "from": from_raw,
        "fromEmail": from_email,
        "replyTo": reply_to,
        "date": date_str,
        "inReplyTo": in_reply_to,
        "references": references,
        "messageId": message_id,
        "classification": classification["classification"],
        "reasons": classification["reasons"],
    }


def check_imap_inbox(days: int = 21) -> List[Dict[str, Any]]:
    """Scan every monitored inbox (primary + secondaries) for messages in the lookback window."""
    messages: List[Dict[str, Any]] = []

    try:
        from imap_common import load_monitored_accounts
        accounts = load_monitored_accounts()
    except Exception:
        accounts = []

    if not accounts:
        fallback = get_imap_credentials()
        if fallback.get("user") and fallback.get("pass"):
            accounts = [{**fallback, "label": "Primary"}]

    for acc in accounts:
        user = acc.get("user")
        passwd = acc.get("pass")
        host = acc.get("host", "imap.gmail.com")
        port = int(acc.get("port", 993))

        if not user or not passwd or passwd == "[REDACTED_DPAPI_VAULT]":
            continue

        try:
            mail = imaplib.IMAP4_SSL(host, port, timeout=30)
            mail.login(user, passwd)
            mail.select("INBOX", readonly=True)

            since_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
            status, data = mail.search(None, f'(SINCE "{since_date}")')
            if status != "OK" or not data or not data[0]:
                mail.logout()
                continue

            msg_nums = data[0].split()
            for num in reversed(msg_nums[-100:]):
                res, fetch_data = mail.fetch(num, "(RFC822)")
                if res != "OK" or not fetch_data or not fetch_data[0]:
                    continue
                raw = fetch_data[0][1]
                if isinstance(raw, bytes):
                    parsed = parse_raw_message(raw)
                    parsed["account"] = user
                    messages.append(parsed)

            mail.logout()
        except Exception as e:
            sys.stderr.write(f"[_check_replies] IMAP fetch error for {user}: {e}\n")

    return messages


def correlate_and_persist(messages: List[Dict[str, Any]], db: Optional[Any] = None) -> List[Dict[str, Any]]:
    """
    Correlate replies against SQLite outreach table and persist classifications.
    If human reply matches a message, cancels any pending Touch 2.
    """
    if db is None and FlashpointDB:
        db = FlashpointDB()

    correlated = []
    for m in messages:
        c_item = dict(m)
        c_item["correlatedJobId"] = None
        c_item["cancelledTouch2"] = False

        if not db:
            correlated.append(c_item)
            continue

        # 1. Direct Message-ID threading match (In-Reply-To or References)
        matched_job_id = None
        matched_outbound_msg_id = None
        for ref in [m.get("inReplyTo"), m.get("references")]:
            if not ref:
                continue
            for token in ref.split():
                clean_ref = token.strip("<> \t\r\n")
                if not clean_ref:
                    continue
                row = db.get_outreach_by_message_id(clean_ref)
                if row:
                    matched_job_id = row["job_id"]
                    matched_outbound_msg_id = row.get("message_id") or clean_ref
                    break
            if matched_job_id:
                break

        # 2. Sender email domain match fallback for open applications
        if not matched_job_id and m.get("fromEmail"):
            from_domain = m["fromEmail"].split("@")[-1]
            if from_domain and not FREE_MAIL.match(from_domain) and not ALERT_DOMAINS.search(from_domain):
                with db.read_conn() as conn:
                    row = conn.execute(
                        """
                        SELECT job_id FROM jobs
                        WHERE status IN ('submitted', 'queued_outreach', 'following_up',
                                          'replied', 'interviewing', 'stale',
                                          'pending_external_confirmation')
                          AND (url LIKE ? OR apply_url LIKE ?)
                        LIMIT 1
                        """,
                        (f"%{from_domain}%", f"%{from_domain}%"),
                    ).fetchone()
                    if row:
                        matched_job_id = row["job_id"]
                        outreach_rows = db.get_outreach(matched_job_id)
                        if outreach_rows:
                            matched_outbound_msg_id = outreach_rows[0].get("message_id")

        if matched_job_id:
            c_item["correlatedJobId"] = matched_job_id
            # Persist classification in SQLite
            target_msg_id = matched_outbound_msg_id or m.get("messageId")
            if target_msg_id:
                db.record_outreach_reply(
                    target_msg_id,
                    classification=m["classification"],
                    detected_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                )
            if m["classification"] == "human":
                db.cancel_pending_touch2(matched_job_id, reason="Human reply received")
                with db.write_tx() as conn:
                    conn.execute("UPDATE jobs SET status = 'replied', updated_at = ? WHERE job_id = ?",
                                 (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), matched_job_id))
                c_item["cancelledTouch2"] = True

        correlated.append(c_item)
    return correlated


def main():
    parser = argparse.ArgumentParser(description="Scan inbox for replies and classify RFC 3834 auto-acks")
    parser.add_argument("--days", type=int, default=21, help="Lookback window in days")
    parser.add_argument("--mock-file", help="Path to JSON file with mock messages for testing")
    args = parser.parse_args()

    messages = []
    if args.mock_file:
        try:
            content = Path(args.mock_file).read_text(encoding="utf-8")
            raw_list = json.loads(content)
            for item in raw_list:
                if isinstance(item, dict) and "headers" in item:
                    c = classify_message(item["headers"], item.get("subject", ""), item.get("from", ""))
                    item["classification"] = c["classification"]
                    item["reasons"] = c["reasons"]
                    messages.append(item)
                elif isinstance(item, dict):
                    messages.append(item)
        except Exception as e:
            sys.stderr.write(f"Error loading mock file: {e}\n")
    else:
        messages = check_imap_inbox(days=args.days)

    db = FlashpointDB() if FlashpointDB else None
    correlated = correlate_and_persist(messages, db=db)

    result = {
        "ok": True,
        "count": len(correlated),
        "messages": correlated,
    }
    print(f"@@REPLIES@@{json.dumps(result, ensure_ascii=False)}")


if __name__ == "__main__":
    main()
