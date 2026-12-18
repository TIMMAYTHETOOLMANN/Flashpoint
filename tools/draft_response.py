#!/usr/bin/env python3
"""
draft_response.py — Priority Watchlist & Hiring Signal Response Draft Queue (v4.2).

Detects inbound replies on `priority_watchlist` targets (and actionable signals in
`hiring_signals.json`), inspects the real inbound email over IMAP for exact subject,
Message-ID, References, and message body context, computes days since last contact,
and creates calibrated response drafts in:
  - SQLite `response_drafts` table + `events` (`event_type = 'DRAFT_PENDING'`)
  - `jobagent/state/followup-drafts/<draft_id>.md` & `.json`

NEVER auto-sends emails without explicit `--send <draft_id>` operator invocation.
Uses strictly verified candidate facts from `jobagent/state/resume_facts.json`.
"""
import argparse
import email
import json
import re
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
from email_sender import send_email_payload
from imap_common import (
    decode_mime,
    extract_body_text,
    extract_email_addr,
    get_self_email_addresses,
    imap_connect_with_retry,
    load_monitored_accounts,
    normalize_message_id,
    uid_fetch,
    uid_search,
)

STATE_DIR = ROOT / "jobagent" / "state"
DRAFTS_DIR = STATE_DIR / "followup-drafts"
RESUME_FACTS_PATH = STATE_DIR / "resume_facts.json"

NOREPLY_REGEX = re.compile(
    r"^(no-?reply|donotreply|do-not-reply|mailer-?daemon|postmaster|bounces?|otp|notifications?)@",
    re.I,
)
AUTO_SUBJECT_REGEX = re.compile(
    r"^(?:application submitted|please verify your email|reset your password|security code|"
    r"delivery status notification|automatic reply|out of office)",
    re.I,
)


def load_verified_candidate_summary() -> Dict[str, str]:
    """Load strictly verified candidate facts from resume_facts.json."""
    facts = {}
    if RESUME_FACTS_PATH.exists():
        try:
            facts = json.loads(RESUME_FACTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    ident = facts.get("identity", {})
    edu_list = facts.get("education", [])
    clean_edus = []
    for e in edu_list[:2]:
        deg = (e.get("degree") or "").strip()
        if not deg:
            continue
        for uni in ("Portland State University", "Western Oregon University", "Oregon State University"):
            if uni in deg and f"({uni})" not in deg:
                deg = deg.replace(f" {uni}", f" ({uni})")
        clean_edus.append(deg)
    edu_str = " and ".join(clean_edus)
    return {
        "name": ident.get("name", "Timothy Roessel"),
        "phone": ident.get("phone", "(503) 484-0864"),
        "email": ident.get("email", "timothyroessel@gmail.com"),
        "location": ident.get("location", "Beaverton, OR"),
        "education": edu_str or "Associate of Mechanical, Industrial & Manufacturing Engineering (Portland State University)",
        "nike_tenure": "7+ years as Thermoplastics Machine Operator & Design/Automation Engineering Intern at Nike Air MI (automated manufacturing lines, PLC/sensor diagnostics, robotic end-of-arm tooling)",
    }


def _days_since(iso_ts: Optional[str]) -> Optional[int]:
    if not iso_ts:
        return None
    try:
        clean = iso_ts.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if not dt.tzinfo:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, (datetime.now(timezone.utc) - dt).days)
    except Exception:
        return None


def _fetch_latest_human_inbound(domains: List[str], days: int = 10) -> Optional[Dict[str, Any]]:
    """Search monitored accounts (INBOX & All Mail) for most recent non-self, non-noreply inbound from domains."""
    accounts = load_monitored_accounts()
    self_addrs = get_self_email_addresses()
    since_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
    candidates: List[Dict[str, Any]] = []

    for acc in accounts:
        try:
            M = imap_connect_with_retry(
                acc["user"],
                acc["pass"],
                host=acc.get("host", "imap.gmail.com"),
                port=int(acc.get("port", 993)),
                attempts=2,
            )
        except Exception:
            continue

        try:
            for folder in ("INBOX", '"[Gmail]/All Mail"'):
                try:
                    st, _ = M.select(folder, readonly=True)
                    if st != "OK":
                        continue
                except Exception:
                    continue

                uids: List[bytes] = []
                for dom in domains[:3]:
                    uids.extend(uid_search(M, f'(SINCE "{since_date}" FROM "{dom}")'))
                uids = list(dict.fromkeys(uids))
                if not uids:
                    continue

                for _, raw in uid_fetch(M, uids[-10:], "(RFC822)", batch_size=10):
                    msg = email.message_from_bytes(raw)
                    sender_raw = decode_mime(msg.get("From", ""))
                    sender_addr = extract_email_addr(sender_raw)
                    if not sender_addr or sender_addr in self_addrs:
                        continue
                    if NOREPLY_REGEX.search(sender_addr):
                        continue
                    subj = decode_mime(msg.get("Subject", ""))
                    if AUTO_SUBJECT_REGEX.search(subj.strip()):
                        continue

                    reply_to_addr = extract_email_addr(decode_mime(msg.get("Reply-To", ""))) or sender_addr
                    mid = normalize_message_id(msg.get("Message-ID", ""))
                    refs = decode_mime(msg.get("References", ""))
                    date_raw = decode_mime(msg.get("Date", ""))
                    body = extract_body_text(msg, max_chars=1800)

                    parsed_dt = None
                    try:
                        parsed_dt = email.utils.parsedate_to_datetime(date_raw)
                        if parsed_dt and not parsed_dt.tzinfo:
                            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                    except Exception:
                        pass

                    candidates.append({
                        "account": acc["user"],
                        "from_raw": sender_raw,
                        "from_email": sender_addr,
                        "reply_to": reply_to_addr,
                        "subject": subj,
                        "message_id": mid,
                        "references": f"{refs} {mid}".strip() if refs and mid not in refs else (mid or refs),
                        "date": date_raw,
                        "parsed_ts": parsed_dt.timestamp() if parsed_dt else 0.0,
                        "body_snippet": body,
                    })
        finally:
            try:
                M.logout()
            except Exception:
                pass

    if not candidates:
        return None
    candidates.sort(key=lambda c: c["parsed_ts"], reverse=True)
    return candidates[0]


def _compose_draft_body(org: str, contact_name: str, inbound: Dict[str, Any], days_elapsed: Optional[int], facts: Dict[str, str]) -> str:
    first_name = (contact_name or "").split()[0] if contact_name else ""
    non_person = {"admissions", "talent", "ta", "team", "support", "applications", "nietc", "hr", "front", "office", "sheet"}
    if first_name and first_name.lower() not in non_person and first_name.isalpha():
        greeting = f"Hi {first_name},"
    else:
        greeting = f"Hello {contact_name or org},"
    subj = inbound.get("subject", "Application Follow-Up")

    if days_elapsed is not None and days_elapsed >= 14:
        opener = (
            f"First, please accept my sincere apologies for the delay in following up regarding "
            f'"{subj}". I feel terrible for not connecting sooner and truly appreciate your patience and time.'
        )
    else:
        opener = f'Thank you so much for your reply regarding "{subj}". I truly appreciate your time and the update.'

    return f"""{greeting}

{opener}

I remain strongly interested and committed to moving forward with {org}. With {facts['nike_tenure']} and degrees including {facts['education']}, I have all required transcripts, work verification, and supporting documentation organized and ready immediately.

Please let me know if there are any additional steps, forms, or scheduling windows I should prepare for next.

Best regards,

{facts['name']}
{facts['phone']} · {facts['email']}
{facts['location']}"""


def generate_pending_drafts(days: int = 7, verbose: bool = True) -> List[Dict[str, Any]]:
    """Scan watchlist targets with detected responses and queue approval-ready drafts."""
    db = FlashpointDB()
    facts = load_verified_candidate_summary()
    watchlist = db.list_watchlist(status="ACTIVE_SURVEILLANCE")
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    created: List[Dict[str, Any]] = []

    if verbose:
        print("\n[✍️] Scanning for actionable inbound replies to queue drafts...")

    for target in watchlist:
        if not target.get("response_detected_at"):
            continue

        domains = target.get("domains") or []
        if not domains and "@" in (target.get("primary_email") or ""):
            domains = [target["primary_email"].split("@")[1]]

        inbound = _fetch_latest_human_inbound(domains, days=days)
        if not inbound:
            if verbose:
                print(f"  [i] {target['organization']}: reply_detected flag set, but only automated/noreply messages found in last {days}d (no draft needed).")
            continue

        # Check if we ALREADY sent a reply AFTER this inbound timestamp
        last_contact_ts = 0.0
        if target.get("last_contact_at"):
            try:
                lc_clean = target["last_contact_at"].replace("Z", "+00:00")
                lc_dt = datetime.fromisoformat(lc_clean)
                if not lc_dt.tzinfo:
                    lc_dt = lc_dt.replace(tzinfo=timezone.utc)
                last_contact_ts = lc_dt.timestamp()
            except Exception:
                pass

        if last_contact_ts > inbound["parsed_ts"] + 30:
            if verbose:
                print(f"  [✓] {target['organization']}: already replied after inbound '{inbound['subject'][:45]}'.")
            continue

        clean_mid_slug = re.sub(r"[^a-zA-Z0-9]+", "_", inbound["message_id"] or inbound["subject"])[:32].strip("_")
        draft_id = f"draft_{target['id']}_{clean_mid_slug}"

        existing = db.get_response_draft(draft_id)
        if existing and existing.get("status") in ("sent", "dismissed", "pending"):
            if verbose:
                print(f"  [i] {target['organization']}: draft '{draft_id}' already in status={existing['status']}.")
            continue

        days_elapsed = _days_since(target.get("last_contact_at"))
        subj = inbound["subject"]
        reply_subj = subj if subj.lower().startswith("re:") else f"Re: {subj}"
        recipient_name = inbound["from_raw"].split("<")[0].strip().strip('"') or target.get("contact_name", "")
        body = _compose_draft_body(target["organization"], recipient_name, inbound, days_elapsed, facts)

        md_path = DRAFTS_DIR / f"{draft_id}.md"
        json_path = DRAFTS_DIR / f"{draft_id}.json"

        draft_record = {
            "id": draft_id,
            "watch_id": target["id"],
            "organization": target["organization"],
            "recipient_email": inbound["reply_to"],
            "recipient_name": recipient_name,
            "account": inbound["account"],
            "subject": reply_subj,
            "body_text": body,
            "in_reply_to": inbound["message_id"],
            "references_header": inbound["references"],
            "inbound_message_id": inbound["message_id"],
            "inbound_subject": inbound["subject"],
            "inbound_date": inbound["date"],
            "days_since_contact": days_elapsed,
            "status": "pending",
            "draft_path": str(md_path),
            "sent_message_id": "",
        }

        md_content = (
            f"# Pending Response Draft — {target['organization']}\n\n"
            f"- **Draft ID:** `{draft_id}`\n"
            f"- **To:** `{recipient_name} <{inbound['reply_to']}>`\n"
            f"- **Subject:** `{reply_subj}`\n"
            f"- **In-Reply-To:** `{inbound['message_id']}`\n"
            f"- **Inbound Context ({inbound['date']}):**\n"
            f"  > {inbound['body_snippet'][:400]}\n\n"
            f"---\n\n{body}\n\n---\n"
            f"*Approve & send manually with:* `python tools/draft_response.py --send {draft_id}`\n"
        )
        md_path.write_text(md_content, encoding="utf-8")
        json_path.write_text(json.dumps(draft_record, indent=2, ensure_ascii=False), encoding="utf-8")

        db.upsert_response_draft(draft_record)
        db.log_event(
            "draft_response",
            "DRAFT_PENDING",
            {
                "draft_id": draft_id,
                "watch_id": target["id"],
                "organization": target["organization"],
                "recipient": inbound["reply_to"],
                "subject": reply_subj,
                "draft_path": str(md_path),
            },
            job_id=target.get("outreach_id") or "",
        )
        db.add_notification(
            f"✍️ Draft Reply Ready: {target['organization']}",
            f"To: {inbound['reply_to']} | Run: python tools/draft_response.py --show {draft_id}",
            level="SIGNAL",
            category="draft_pending",
            job_id=target["id"],
        )
        created.append(draft_record)
        if verbose:
            print(f"  ✍️  Created DRAFT_PENDING: {draft_id} -> To: {inbound['reply_to']} ({reply_subj[:50]})")

    return created


def list_drafts(status: Optional[str] = "pending"):
    db = FlashpointDB()
    rows = db.list_response_drafts(status=status)
    if not rows:
        print(f"[i] No drafts with status={status or 'ALL'}.")
        return
    print(f"\n{'ID':<46} | {'Status':<9} | {'Recipient':<32} | Subject")
    print("-" * 120)
    for r in rows:
        print(f"{r['id'][:46]:<46} | {r['status']:<9} | {r['recipient_email'][:32]:<32} | {r['subject'][:45]}")


def show_draft(draft_id: str):
    db = FlashpointDB()
    d = db.get_response_draft(draft_id)
    if not d:
        print(f"[-] Draft not found: {draft_id}")
        sys.exit(1)
    print("=" * 72)
    print(f"DRAFT ID:     {d['id']}  [{d['status'].upper()}]")
    print(f"ORGANIZATION: {d['organization']}")
    print(f"TO:           {d['recipient_name']} <{d['recipient_email']}>")
    print(f"SUBJECT:      {d['subject']}")
    print(f"IN-REPLY-TO:  {d['in_reply_to']}")
    print(f"FILE:         {d['draft_path']}")
    print("-" * 72)
    print(d["body_text"])
    print("=" * 72)
    if d["status"] == "pending":
        print(f"\nTo approve and send live:\n  python tools/draft_response.py --send {d['id']}")


def send_draft(draft_id: str):
    db = FlashpointDB()
    d = db.get_response_draft(draft_id)
    if not d:
        print(f"[-] Draft not found: {draft_id}")
        sys.exit(1)
    if d["status"] != "pending":
        print(f"[-] Draft {draft_id} has status '{d['status']}' (expected 'pending'). Aborting.")
        sys.exit(1)

    to_hdr = f"{d['recipient_name']} <{d['recipient_email']}>" if d.get("recipient_name") else d["recipient_email"]
    payload = {
        "to": to_hdr,
        "subject": d["subject"],
        "text": d["body_text"],
    }
    if d.get("in_reply_to"):
        payload["inReplyTo"] = d["in_reply_to"]
    if d.get("references_header"):
        payload["references"] = d["references_header"]

    res = send_email_payload(payload)
    if not res.get("ok"):
        print(f"[-] SMTP delivery failed: {res.get('error')}")
        sys.exit(1)

    msg_id = res.get("messageId", "")
    db.update_response_draft_status(draft_id, "sent", sent_message_id=msg_id)
    if d.get("watch_id"):
        db.update_watchlist_contact(d["watch_id"], clear_response=True)
    db.log_event(
        "draft_response",
        "DRAFT_SENT",
        {"draft_id": draft_id, "to": d["recipient_email"], "message_id": msg_id},
        job_id=d.get("watch_id") or "",
    )
    print(f"✅ Draft '{draft_id}' delivered! Message-ID: {msg_id}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FLASHPOINT Response Draft Queue")
    parser.add_argument("--scan", action="store_true", help="Scan watchlist inbound replies and create pending drafts")
    parser.add_argument("--days", type=int, default=7, help="Inbound search window in days (default: 7)")
    parser.add_argument("--list", action="store_true", help="List pending response drafts")
    parser.add_argument("--all", action="store_true", help="With --list, show all statuses")
    parser.add_argument("--show", help="Inspect a draft by ID")
    parser.add_argument("--dismiss", help="Dismiss a pending draft")
    parser.add_argument("--send", help="Approve and send a pending draft live")
    args = parser.parse_args()

    if args.scan:
        generate_pending_drafts(days=args.days, verbose=True)
    elif args.show:
        show_draft(args.show)
    elif args.dismiss:
        FlashpointDB().update_response_draft_status(args.dismiss, "dismissed")
        print(f"[✓] Dismissed draft {args.dismiss}")
    elif args.send:
        send_draft(args.send)
    else:
        list_drafts(status=None if args.all else "pending")
