#!/usr/bin/env python3
"""
routine_recon_radar.py — High-Performance Routine Recon & Trade Portal Radar for FLASHPOINT v4.2.

Capabilities:
  1. Daily account health self-test across all 3 accounts (via account_health_monitor --daily).
  2. Multi-account IMAP UID surveillance across INBOX, [Gmail]/Spam, and [Gmail]/All Mail
     with exponential-backoff retries, self-email filtering, and Message-ID deduplication.
  3. Automatic real-time mailer-daemon NDR bounce detection & DB status marking.
  4. Verified Sent Mail cross-check (on sender account only, eliminating false positives).
  5. Trade union web portal monitoring (NIETC, CJATC Local 280, SMART Local 16, UA Local 290)
     with Cloudflare/HTTP failure reporting (zero silent portal errors).
  6. Priority watchlist tracking & automatic pending-draft queueing via draft_response.py.
"""
import argparse
import email
import hashlib
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

socket.setdefaulttimeout(30)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from db_state import FlashpointDB
from imap_common import (
    IMAPAuthError,
    IMAP_TRANSIENT_ERRORS,
    decode_mime,
    extract_email_addr,
    get_self_email_addresses,
    imap_connect_with_retry,
    load_monitored_accounts,
    normalize_message_id,
    uid_fetch,
    uid_search,
)
from investigate_bounces import parse_ndr_message
from notify_toast import send_toast

STATE_DIR = ROOT / "jobagent" / "state"
RECON_SEEN_FILE = STATE_DIR / "recon_seen_messages.json"
PORTAL_STATUS_FILE = STATE_DIR / "portal_status.json"
DB_PATH = STATE_DIR / "flashpoint.db"

IGNORE_SENDERS = [
    "capitalone", "spotify", "googleplay", "youtube", "crypto.com",
    "uber", "lyft", "doordash", "venmo", "paypal", "discord", "steam",
    "reddit", "twitter", "x.com", "facebook", "instagram", "tiktok",
    "chase", "wellsfargo", "bankofamerica", "att.com", "verizon", "t-mobile",
    "mintmobile", "geico", "progressive", "statefarm", "allstate", "linkedin news",
    "aspen dental", "playfame", "mcluck", "rumble", "composer", "otp.workday.com",
    "messages-noreply@linkedin.com", "jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com",
]

PRIORITY_KEYWORDS = [
    "ibew", "cjatc", "nietc", "sheetmetalinstitute", "sheet metal",
    "smart local", "ua 290", "ua290", "290tech", "rosendin", "cupertino",
    "cascadia", "interview", "assessment", "questionnaire",
    "next step", "intake", "apprentice", "dispatch", "job offer", "offer letter",
]

PORTALS = [
    {
        "id": "nietc",
        "name": "NIETC Current Application Openings",
        "url": "https://nietc.org/applicants/preparing-to-apply/current-application-openings/",
    },
    {
        "id": "cjatc",
        "name": "Central Electrical JATC (IBEW Local 280)",
        "url": "https://www.cjatc.org/",
    },
    {
        "id": "smart16",
        "name": "Sheet Metal Institute (SMART Local 16)",
        "url": "https://sheetmetalinstitute.org/apply/",
    },
    {
        "id": "ua290",
        "name": "UA Local 290 / 290 Tech (Oregon Applicants)",
        "url": "https://www.290tech.edu/oregonapplicants",
    },
]

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
]


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _load_seen_state() -> tuple[Dict[str, Any], bool]:
    """Load dedicated recon state file; returns (state_dict, is_first_run)."""
    if not RECON_SEEN_FILE.exists():
        return {"uids": [], "message_ids": [], "last_sweep": None}, True
    try:
        data = json.loads(RECON_SEEN_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("uids", [])
            data.setdefault("message_ids", [])
            return data, False
    except Exception:
        pass
    return {"uids": [], "message_ids": [], "last_sweep": None}, True


def check_web_portals(db: FlashpointDB) -> List[Dict[str, Any]]:
    """Monitor trade union web portals with retry & explicit error reporting."""
    print("\n[🌐] Scanning Trade Union Web Portals for Status Changes...")
    portal_alerts: List[Dict[str, Any]] = []
    prev_state: Dict[str, Any] = {}
    if PORTAL_STATUS_FILE.exists():
        try:
            prev_state = json.loads(PORTAL_STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    new_state: Dict[str, Any] = {}

    for p in PORTALS:
        pid = p["id"]
        name = p["name"]
        url = p["url"]
        html = None
        last_err = None

        for attempt, ua in enumerate(USER_AGENTS):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "text/html"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    html = resp.read().decode("utf-8", errors="replace")
                    break
            except urllib.error.HTTPError as exc:
                last_err = f"HTTP {exc.code}"
                if exc.code in (403, 429) and attempt < len(USER_AGENTS) - 1:
                    time.sleep(1.0)
                    continue
            except Exception as exc:
                last_err = str(exc)
                if attempt < len(USER_AGENTS) - 1:
                    time.sleep(1.0)
                    continue

        if html is None:
            print(f"  ⚠️  {name}: unreachable ({last_err})")
            db.log_event("routine_recon_radar", "PORTAL_CHECK_FAIL", {"portal": name, "url": url, "error": last_err})
            new_state[pid] = {"status": "ERROR", "error": last_err, "checked_at": datetime.now(timezone.utc).isoformat()}
            continue

        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text_lower = re.sub(r"\s+", " ", text).lower()

        if "just a moment" in text_lower or "cf-turnstile" in html.lower() or "checking your browser" in text_lower:
            print(f"  🛡️  {name}: Cloudflare / anti-bot challenge active (leaving for human if action needed).")
            new_state[pid] = {"status": "CHALLENGE_GATED", "checked_at": datetime.now(timezone.utc).isoformat()}
            continue

        if pid == "nietc":
            is_open = any(k in text_lower for k in ("inside program – open", "inside program - open", "now accepting applications for inside"))
            status_label = "OPEN" if is_open else "CLOSED"
            if is_open:
                msg = "🚨 NIETC PORTAL STATUS CHANGE: Inside Electrical Applications are now OPEN!"
                print(f"  {msg}")
                portal_alerts.append({"portal": name, "alert": msg, "severity": "CRITICAL"})
            else:
                print(f"  [✓] NIETC portal active (Inside Program currently Closed).")
            new_state[pid] = {"status": status_label, "checked_at": datetime.now(timezone.utc).isoformat()}

        elif pid == "cjatc":
            is_open = any(k in text_lower for k in ("opening announcement", "january 2027 intake", "now accepting applications"))
            status_label = "ANNOUNCED" if is_open else "PENDING"
            if is_open:
                msg = "🚨 CJATC Local 280 ANNOUNCEMENT DETECTED on cjatc.org!"
                print(f"  {msg}")
                portal_alerts.append({"portal": name, "alert": msg, "severity": "CRITICAL"})
            else:
                print(f"  [✓] CJATC Local 280 monitored (January opening announcement pending).")
            new_state[pid] = {"status": status_label, "checked_at": datetime.now(timezone.utc).isoformat()}

        elif pid == "smart16":
            portal_hash = hashlib.sha256(text_lower[:8000].encode("utf-8", errors="ignore")).hexdigest()[:12]
            print(f"  [✓] {name} portal reachable (digest={portal_hash}).")
            new_state[pid] = {"status": "REACHABLE", "hash": portal_hash, "checked_at": datetime.now(timezone.utc).isoformat()}

        elif pid == "ua290":
            is_closed = "all applications are currently closed" in text_lower
            status_label = "CLOSED" if is_closed else "OPEN_OR_CHANGED"
            if not is_closed:
                msg = "🚨 UA LOCAL 290 / 290 TECH PORTAL CHANGE: Applications may now be OPEN on 290tech.edu/oregonapplicants!"
                print(f"  {msg}")
                portal_alerts.append({"portal": name, "alert": msg, "severity": "CRITICAL"})
            else:
                print(f"  [✓] 290 Tech Oregon portal monitored (All applications currently closed).")
            new_state[pid] = {"status": status_label, "checked_at": datetime.now(timezone.utc).isoformat()}

        else:
            print(f"  [✓] {name} portal reachable.")
            new_state[pid] = {"status": "REACHABLE", "checked_at": datetime.now(timezone.utc).isoformat()}

        prev_status = prev_state.get(pid, {}).get("status")
        if prev_status and prev_status != new_state[pid]["status"] and new_state[pid]["status"] in ("OPEN", "ANNOUNCED", "OPEN_OR_CHANGED"):
            send_toast(f"🚨 PORTAL STATUS CHANGE: {name}", f"Transitioned {prev_status} -> {new_state[pid]['status']}", "hand")

    _atomic_write_json(PORTAL_STATUS_FILE, new_state)
    return portal_alerts


def _match_watchlist(sender_lower: str, watchlist: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for target in watchlist:
        p_email = target.get("primary_email_lower", "")
        domains = target.get("domains", [])
        if (p_email and p_email in sender_lower) or any(d in sender_lower for d in domains):
            return target
    return None


def _process_fetched_headers(
    M,
    user: str,
    folder: str,
    uid_items: List[tuple[str, bytes]],
    seen_uids: Set[str],
    seen_mids: Set[str],
    self_addrs: Set[str],
    watchlist: List[Dict[str, Any]],
    db: FlashpointDB,
) -> tuple[List[Dict[str, Any]], int]:
    """Classify header results, handle mailer-daemon NDRs, deduplicate cleanly by Message-ID."""
    leads: List[Dict[str, Any]] = []
    bounces_found = 0

    for uid_str, raw_hdr in uid_items:
        uid_key = f"{user}:{folder}:{uid_str}"
        if uid_str and uid_key in seen_uids:
            continue

        msg = email.message_from_bytes(raw_hdr)
        subj = decode_mime(msg.get("Subject", ""))
        sender = decode_mime(msg.get("From", ""))
        date_hdr = decode_mime(msg.get("Date", ""))
        msg_rfc_id = normalize_message_id(msg.get("Message-ID", ""))
        dedup_mid = msg_rfc_id or hashlib.sha256(f"{sender}|{subj}|{date_hdr}".encode("utf-8", errors="ignore")).hexdigest()

        if uid_str:
            seen_uids.add(uid_key)

        sender_addr = extract_email_addr(sender)
        sender_lower = sender.lower()
        subj_lower = subj.lower()

        # Real-time Bounce / NDR interception
        if "mailer-daemon" in sender_lower or "postmaster@" in sender_lower:
            if dedup_mid not in seen_mids and uid_str:
                try:
                    full_items = uid_fetch(M, [uid_str.encode("ascii")], "(RFC822)", batch_size=1)
                    if full_items:
                        b = parse_ndr_message(full_items[0][1], uid_str=uid_str, account=user)
                        if b["failed_to"]:
                            is_new = db.mark_outreach_bounced(
                                recipient_email=b["failed_to"],
                                reason=b["reason"],
                                bounce_msg_id=dedup_mid,
                                extra={"account": user, "smtp_detail": b["smtp_detail"], "remediation": b["remediation"]},
                            )
                            bounces_found += 1
                            if is_new:
                                rem = b["remediation"].get("channel") or "Check portal"
                                print(f"  🔴 [NEW BOUNCE NDR] To: {b['failed_to']} ({b['reason']}) -> {rem}")
                                db.add_notification(
                                    f"🔴 BOUNCE DETECTED: {b['failed_to']}",
                                    f"{b['smtp_detail'] or b['reason']} — {rem}",
                                    level="CRITICAL",
                                    category="delivery_bounce",
                                )
                                send_toast(f"🔴 BOUNCE: {b['failed_to']}", f"{b['reason']} — {rem}", "hand")
                except Exception as exc:
                    print(f"  [-] Bounce inspection error (UID {uid_str}): {exc}")
            seen_mids.add(dedup_mid)
            continue

        # Cross-folder Message-ID deduplication
        if dedup_mid in seen_mids:
            continue
        seen_mids.add(dedup_mid)

        # Skip self-sent emails so our own follow-ups / digests NEVER trigger inbound alerts
        if sender_addr in self_addrs or "[flashpoint" in subj_lower or "daily evening dispatch digest" in subj_lower:
            continue

        # Filter automated Workday status pings / password resets that don't require action
        if "myworkday.com" in sender_lower and not any(
            k in subj_lower for k in ("interview", "assessment", "offer", "schedule", "questionnaire")
        ):
            continue

        # Filter marketing/consumer noise unless explicitly matching watchlist
        w_hit = _match_watchlist(sender_lower, watchlist)
        if not w_hit and (any(ign in sender_lower for ign in IGNORE_SENDERS) or "passcode" in subj_lower):
            continue

        matched_kws = [kw for kw in PRIORITY_KEYWORDS if kw in sender_lower or kw in subj_lower]
        if w_hit or matched_kws:
            hit_type = "PRIORITY WATCHLIST HIT" if w_hit else "SIGNAL FOUND"
            target_info = w_hit["organization"] if w_hit else matched_kws
            print(f"  🎯 [{hit_type}] {date_hdr[:25]} | {sender[:30]} | {subj[:45]} ({target_info})")
            leads.append({
                "account": user,
                "folder": folder,
                "date": date_hdr,
                "from": sender,
                "from_email": sender_addr,
                "subject": subj,
                "message_id": msg_rfc_id,
                "keywords": matched_kws,
                "watchlist_hit": w_hit,
            })

    return leads, bounces_found


def _verify_primary_sent_mail(M, user: str, lookback_days: int, db: FlashpointDB) -> None:
    """Verify recently sent outreach records exist in Primary account's Sent Mail folder."""
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    since_date = cutoff_dt.strftime("%d-%b-%Y")

    try:
        st, _ = M.select('"[Gmail]/Sent Mail"', readonly=True)
        if st != "OK":
            return
        uids = uid_search(M, f'(SINCE "{since_date}")')
        sent_msg_ids: Set[str] = set()
        if uids:
            for _, raw_hdr in uid_fetch(M, uids[-100:], "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])", batch_size=50):
                msg = email.message_from_bytes(raw_hdr)
                mid = normalize_message_id(msg.get("Message-ID", ""))
                if mid:
                    sent_msg_ids.add(mid)

        with db.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, job_id, recipient_email, subject, message_id, sent_at
                FROM outreach
                WHERE status = 'sent' AND sent_at IS NOT NULL AND sent_at != ''
                ORDER BY sent_at DESC LIMIT 25
                """
            ).fetchall()

        checked = 0
        missing = []
        for r in rows:
            sent_at = r["sent_at"]
            try:
                dt = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
                if not dt.tzinfo:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt < cutoff_dt:
                    continue
            except Exception:
                continue

            db_mid = normalize_message_id(r["message_id"])
            if not db_mid:
                continue
            checked += 1
            if db_mid not in sent_msg_ids:
                missing.append({"to": r["recipient_email"], "subject": r["subject"], "message_id": db_mid})

        if missing:
            print(f"  ⚠️  Sent Mail check ({user}): {len(missing)}/{checked} recent outreach record(s) not found in Sent Mail!")
            for m in missing[:3]:
                print(f"      -> {m['to']} | {m['subject'][:45]}")
            db.log_event("routine_recon_radar", "SENT_MAIL_MISMATCH", {"account": user, "missing": missing})
        else:
            print(f"  ✅ Sent Mail ({user}): {checked} recent sent outreach record(s) verified in [Gmail]/Sent Mail.")
    except Exception as exc:
        print(f"  [-] Sent Mail verification error ({user}): {exc}")


def _scan_single_account(
    acc: Dict[str, Any],
    since_date: str,
    effective_lookback: int,
    seen_uids: Set[str],
    seen_mids: Set[str],
    self_addrs: Set[str],
    watchlist: List[Dict[str, Any]],
    db: FlashpointDB,
) -> tuple[List[Dict[str, Any]], int]:
    """Scan all folders for one account with automatic mid-stream EOF/socket recovery."""
    user = acc["user"]
    leads: List[Dict[str, Any]] = []
    bounces = 0

    for attempt in range(3):
        try:
            M = imap_connect_with_retry(
                user=user,
                password=acc["pass"],
                host=acc.get("host", "imap.gmail.com"),
                port=int(acc.get("port", 993)),
                attempts=2,
                timeout=30,
            )
        except IMAPAuthError as exc:
            err_msg = str(exc)
            print(f"  🔴 AUTH FAILURE: {err_msg}")
            db.log_event("routine_recon_radar", "IMAP_AUTH_FAILURE", {"account": user, "error": err_msg})
            db.add_notification(f"🔴 IMAP Auth Failed: {user}", err_msg, level="CRITICAL", category="account_health")
            send_toast(f"🔴 IMAP Auth Failed: {user}", err_msg, "hand")
            return leads, bounces
        except Exception as exc:
            err_msg = str(exc)
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
            print(f"  🔴 CONNECTION FAILURE after retries for {user}: {err_msg}")
            db.log_event("routine_recon_radar", "IMAP_CONNECT_FAILURE", {"account": user, "error": err_msg})
            db.add_notification(f"🔴 IMAP Connect Failed: {user}", err_msg, level="CRITICAL", category="account_health")
            return leads, bounces

        try:
            # 1. INBOX & Spam full UID scan
            for folder in ("INBOX", '"[Gmail]/Spam"'):
                try:
                    st, _ = M.select(folder, readonly=True)
                    if st != "OK":
                        continue
                except IMAP_TRANSIENT_ERRORS:
                    raise
                except Exception as exc:
                    print(f"  [-] Could not select {folder} on {user}: {exc}")
                    continue

                uids = uid_search(M, f'(SINCE "{since_date}")')
                unseen = [u for u in uids if f"{user}:{folder}:{u.decode('ascii', errors='ignore')}" not in seen_uids]
                if unseen:
                    fetched = uid_fetch(M, unseen, "(BODY.PEEK[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)])", batch_size=25)
                    f_leads, b_cnt = _process_fetched_headers(
                        M, user, folder, fetched, seen_uids, seen_mids, self_addrs, watchlist, db
                    )
                    leads.extend(f_leads)
                    bounces += b_cnt

            # 2. [Gmail]/All Mail targeted watchlist domain sweep
            try:
                st, _ = M.select('"[Gmail]/All Mail"', readonly=True)
                if st == "OK":
                    wl_queries: List[str] = []
                    for t in watchlist:
                        if t.get("primary_email_lower"):
                            wl_queries.append(t["primary_email_lower"])
                        for d in t.get("domains", [])[:2]:
                            wl_queries.append(d)
                    wl_queries = list(dict.fromkeys(wl_queries))

                    allmail_uids: List[bytes] = []
                    if wl_queries:
                        # Combine into a single RFC 3501 prefix OR expression (avoids 15+ sequential round-trips)
                        or_expr = ("OR " * (len(wl_queries) - 1)) + " ".join(f'FROM "{q}"' for q in wl_queries)
                        try:
                            allmail_uids = uid_search(M, f'(SINCE "{since_date}" {or_expr})')
                        except IMAP_TRANSIENT_ERRORS:
                            raise
                        except Exception:
                            for q in wl_queries:
                                allmail_uids.extend(uid_search(M, f'(SINCE "{since_date}" FROM "{q}")'))
                    allmail_uids = list(dict.fromkeys(allmail_uids))
                    unseen_am = [
                        u for u in allmail_uids
                        if f"{user}:\"[Gmail]/All Mail\":{u.decode('ascii', errors='ignore')}" not in seen_uids
                    ]
                    if unseen_am:
                        fetched_am = uid_fetch(
                            M, unseen_am[-50:], "(BODY.PEEK[HEADER.FIELDS (DATE FROM TO SUBJECT MESSAGE-ID)])", batch_size=25
                        )
                        leads_am, b_cnt_am = _process_fetched_headers(
                            M, user, '"[Gmail]/All Mail"', fetched_am, seen_uids, seen_mids, self_addrs, watchlist, db
                        )
                        leads.extend(leads_am)
                        bounces += b_cnt_am
            except IMAP_TRANSIENT_ERRORS:
                raise
            except Exception as exc:
                print(f"  [-] All Mail sweep error on {user}: {exc}")

            # 3. Verify Sent Mail ONLY on Primary account
            if acc.get("is_primary"):
                _verify_primary_sent_mail(M, user, effective_lookback, db)

            return leads, bounces
        except IMAP_TRANSIENT_ERRORS as exc:
            print(f"  ⚠️  Transient IMAP drop on {user} (attempt {attempt + 1}/3): {exc} — reconnecting...")
            if attempt == 2:
                db.log_event("routine_recon_radar", "IMAP_CONNECT_FAILURE", {"account": user, "error": str(exc)})
                db.add_notification(f"🔴 IMAP Aborted: {user}", str(exc), level="CRITICAL", category="account_health")
            time.sleep(2 ** attempt)
        finally:
            try:
                M.logout()
            except Exception:
                pass

    return leads, bounces


def poll_inboxes(lookback_days: Optional[int] = None, db: Optional[FlashpointDB] = None) -> tuple[List[Dict[str, Any]], int]:
    """Scan all configured inboxes using IMAP UIDs and exponential retry."""
    db = db or FlashpointDB()
    accounts = load_monitored_accounts()
    self_addrs = get_self_email_addresses()
    watchlist = db.list_watchlist(status="ACTIVE_SURVEILLANCE")

    seen_state, is_first_run = _load_seen_state()
    seen_uids: Set[str] = set(seen_state.get("uids", []))
    seen_mids: Set[str] = set(seen_state.get("message_ids", []))

    effective_lookback = lookback_days if lookback_days is not None else (7 if is_first_run else 3)
    since_date = (datetime.now(timezone.utc) - timedelta(days=effective_lookback)).strftime("%d-%b-%Y")

    print(
        f"\n[📬] Scanning {len(accounts)} account(s) since {since_date} "
        f"({'FIRST RUN 7d' if is_first_run and lookback_days is None else f'{effective_lookback}d'} lookback, "
        f"Watchlist: {len(watchlist)} targets)..."
    )

    discovered_leads: List[Dict[str, Any]] = []
    total_bounces = 0

    for acc in accounts:
        print(f"[*] Checking {acc['user']} ({acc['label']})...")
        a_leads, a_bounces = _scan_single_account(
            acc, since_date, effective_lookback, seen_uids, seen_mids, self_addrs, watchlist, db
        )
        discovered_leads.extend(a_leads)
        total_bounces += a_bounces
        # Persist incremental progress after every account
        _atomic_write_json(RECON_SEEN_FILE, {
            "uids": list(seen_uids)[-4000:],
            "message_ids": list(seen_mids)[-4000:],
            "last_sweep": datetime.now(timezone.utc).isoformat(),
        })

    return discovered_leads, total_bounces


def log_findings(db: FlashpointDB, signals: List[Dict[str, Any]], portal_alerts: List[Dict[str, Any]]) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    db.update_watchlist_sweep(now_iso)

    for s in signals:
        w_hit = s.get("watchlist_hit")
        level = "CRITICAL" if w_hit else "SIGNAL"
        cat = "priority_target_reply" if w_hit else "inbound_lead"
        title = f"🚨 URGENT: {w_hit['organization']} Inbound" if w_hit else f"Hiring/Trade Signal: {s['from'][:40]}"
        body = f"Subject: {s['subject']} | Account: {s['account']} | From: {s['from']}"

        db.add_notification(title=title, body=body, level=level, category=cat, job_id=w_hit["id"] if w_hit else "")
        db.log_event(
            "routine_recon_radar",
            "WATCHLIST_INBOUND_HIT" if w_hit else "INBOUND_SIGNAL_HIT",
            {
                "organization": w_hit["organization"] if w_hit else "",
                "from": s["from"],
                "subject": s["subject"],
                "account": s["account"],
                "message_id": s.get("message_id", ""),
            },
            job_id=w_hit["id"] if w_hit else "",
        )

        if w_hit:
            db.record_watchlist_response(w_hit["id"], now_iso)
            send_toast(
                f"🚨 {w_hit['organization']} INBOUND",
                f"Priority response: {s['subject'][:55]}",
                "hand",
            )

    for p in portal_alerts:
        db.add_notification(title=p["portal"], body=p["alert"], level="CRITICAL", category="portal_status")
        db.log_event("routine_recon_radar", "PORTAL_ALERT", p)


def main():
    parser = argparse.ArgumentParser(description="FLASHPOINT Routine Recon & Trade Portal Radar")
    parser.add_argument("--lookback", type=int, default=None, help="Lookback days (default: 7 on first run, 3 routine)")
    parser.add_argument("--no-health", action="store_true", help="Skip daily account health check")
    args = parser.parse_args()

    print("=" * 68)
    print("⚡ FLASHPOINT v4.2 — ROUTINE RECON & TRADE RADAR SWEEP")
    print("=" * 68)

    db = FlashpointDB()

    if not args.no_health:
        try:
            from account_health_monitor import run_health_check
            run_health_check(verbose=True, daily_only=True)
        except Exception as exc:
            print(f"  ⚠️  Account health check warning: {exc}")

    portal_alerts = check_web_portals(db)
    signals, bounces_found = poll_inboxes(lookback_days=args.lookback, db=db)

    log_findings(db, signals, portal_alerts)

    # Auto-queue approval-ready response drafts whenever any watchlist reply exists
    if any(s.get("watchlist_hit") for s in signals):
        try:
            from draft_response import generate_pending_drafts
            generate_pending_drafts(days=7, verbose=True)
        except Exception as exc:
            print(f"  [-] Draft generation warning: {exc}")

    db.log_event(
        "routine_recon_radar",
        "RECON_SWEEP_SUMMARY",
        {"new_signals": len(signals), "portal_alerts": len(portal_alerts), "new_or_inspected_bounces": bounces_found},
    )

    total_findings = len(signals) + len(portal_alerts)
    print(f"\n[✓] Sweep complete. New signals: {len(signals)}, Portal alerts: {len(portal_alerts)}, Bounces processed: {bounces_found}")

    if total_findings > 0:
        send_toast(
            "⚡ FLASHPOINT Recon Alert",
            f"Detected {len(signals)} new inbound signal(s) & {len(portal_alerts)} portal alert(s)!",
            "asterisk",
        )
    else:
        print("[i] No new inbound signals this sweep. All channels verified.")


if __name__ == "__main__":
    main()
