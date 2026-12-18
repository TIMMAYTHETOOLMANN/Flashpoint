#!/usr/bin/env python3
"""
hiring_signal_radar.py — Multi-Account Inbound Hiring Signal Daemon for FLASHPOINT v4.2.

Upgrades over v4.0:
  - Scans ALL configured email accounts (Primary DPAPI + email.json secondaries)
    across [Gmail]/All Mail and [Gmail]/Spam using immutable IMAP UIDs + retries.
  - Matches BOTH tech/career pipeline (COMPANY_MAP + flashpoint.db jobs) AND
    `priority_watchlist` trade unions / contractors.
  - Excludes self-sent emails and detects mailer-daemon bounces automatically.
  - Persists every actionable signal directly into SQLite WAL (notifications, events,
    priority_watchlist, outreach) AND hiring_signals.json.
  - Owns `radar_seen_messages.json` cleanly (recovers safely if previously overwritten as list).
  - Supports `--log-file` rotating file logging and single-instance PID guard for Task Scheduler.
"""
import argparse
import email
import email.utils
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import signal
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from db_state import FlashpointDB
from imap_common import (
    IMAPAuthError,
    IMAP_TRANSIENT_ERRORS,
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
from investigate_bounces import parse_ndr_message
from notify_toast import send_toast

try:
    import winsound
except ImportError:
    winsound = None

STATE_DIR = ROOT / "jobagent" / "state"
CONFIG_PATH = STATE_DIR / "notifications.json"
CONFIRMED_PATH = STATE_DIR / "campaign_50_confirmed.json"
SEEN_MESSAGES_PATH = STATE_DIR / "radar_seen_messages.json"
SIGNALS_PATH = STATE_DIR / "hiring_signals.json"
PID_FILE = STATE_DIR / "hiring_radar.pid"

IGNORE_DOMAINS = re.compile(
    r"(?:tiktok\.com|service\.tiktok\.com|facebookmail\.com|twitter\.com|x\.com|redditmail\.com|"
    r"quora\.com|medium\.com|substack\.com|apple\.com|netflix\.com|spotify\.com|"
    r"tm\.openai\.com|email\.openai\.com|news\.openai\.com|"
    r"billing|stripe\.com|paypal\.com|amazon\.com|doordash\.com|ubereats\.com|otp\.workday\.com)",
    re.I,
)

CONSUMER_BILLING_REGEX = re.compile(
    r"(subscription|plus access|payment failed|invoice|receipt for your payment|billing update|membership|"
    r"reset your password|one-time passcode|meet gpt-|introducing gpt-)",
    re.I,
)

ATS_AUTOMATED_DOMAINS = (
    "myworkday.com", "myworkdayjobs.com", "greenhouse-mail.io", "greenhouse.io",
    "ashbyhq.com", "lever.co", "jobvite.com", "icims.com", "modernhire.com",
    "smartrecruiters.com", "totaltrack.org",
)

COMPANY_MAP = {
    "spacex": {"name": "SpaceX", "domains": ["spacex.com", "us.greenhouse-mail.io"]},
    "anduril": {"name": "Anduril Industries", "domains": ["anduril.com", "recruiting.anduril.com"]},
    "anthropic": {"name": "Anthropic", "domains": ["anthropic.com", "us.greenhouse-mail.io"]},
    "coreweave": {"name": "CoreWeave", "domains": ["coreweave.com", "us.greenhouse-mail.io"]},
    "scale": {"name": "Scale AI", "domains": ["scale.com", "scaleai.com", "us.greenhouse-mail.io"]},
    "figure": {"name": "Figure AI", "domains": ["figure.ai", "us.greenhouse-mail.io"]},
    "together": {"name": "Together AI", "domains": ["together.ai"]},
    "relativity": {"name": "Relativity Space", "domains": ["relativityspace.com", "us.greenhouse-mail.io"]},
    "stoke": {"name": "Stoke Space", "domains": ["stokespace.com", "us.greenhouse-mail.io"]},
    "machina": {"name": "Machina Labs", "domains": ["machinalabs.ai", "us.greenhouse-mail.io"]},
    "hadrian": {"name": "Hadrian", "domains": ["hadrian.co", "us.greenhouse-mail.io"]},
    "openai": {"name": "OpenAI", "domains": ["us.greenhouse-mail.io", "ashbyhq.com"]},
    "palantir": {"name": "Palantir", "domains": ["palantir.com", "lever.co"]},
    "databricks": {"name": "Databricks", "domains": ["databricks.com", "us.greenhouse-mail.io"]},
    "nike": {"name": "Nike", "domains": ["nike.com", "myworkday.com"]},
    "intel": {"name": "Intel", "domains": ["intel.com", "myworkday.com"]},
}

AUTO_RECEIPT_REGEX = re.compile(
    r"(thank you for (applying|your application|submitting|your interest)|thank you for your interest|"
    r"we('ve| have) received your application|application (confirmation|received|submitted|update|status: received)|"
    r"position update|security code for your application|confirming your application|your application to\b|"
    r"applied to\b|received your application|application (has been |was )?(submitted|received)|"
    r"please verify your email to complete your application)",
    re.I,
)

INTERVIEW_REGEX = re.compile(
    r"(invitation to interview|schedule (a |an |your )?(interview|phone screen|call|chat|conversation)|"
    r"interview invitation|introductory (call|chat|screen)|speak with (our|the) team|"
    r"availability for (a |an )?(call|interview|chat)|screening call|technical screen|"
    r"calendly\.com|goodtime\.io|hireflix|modernhire|next round of interviews|"
    r"move forward with an interview|interview request)",
    re.I,
)

ASSESSMENT_REGEX = re.compile(
    r"(coding (challenge|assessment|exercise)|technical (assessment|exercise|evaluation|challenge)|"
    r"hackerrank|codesignal|coderpad|karat\.io|take-home (project|assignment|challenge)|"
    r"work sample|online assessment invitation|complete the following assessment|initial questionnaire)",
    re.I,
)

HUMAN_RECRUITER_REGEX = re.compile(
    r"(recruiter|sourcer|talent partner|talent acquisition|hiring manager|head of talent|"
    r"coordinating an interview|quick question regarding your|follow up regarding your application)",
    re.I,
)

REJECTION_REGEX = re.compile(
    r"(not moving forward|pursuing other candidates|decided to move forward with other|"
    r"regret to inform|position has been filled|will not be moving forward|"
    r"chosen to move forward with another|unable to offer you an interview|candidate home account deactivated)",
    re.I,
)


def load_json(p: Path, default: Any) -> Any:
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(p: Path, data: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def setup_logging(log_file: Optional[str]) -> logging.Logger:
    logger = logging.getLogger("hiring_signal_radar")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    if log_file:
        lp = Path(log_file)
        lp.parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(str(lp), maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    return logger


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        if os.name == "nt":
            import subprocess
            out = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}", "/NH"], text=True, stderr=subprocess.DEVNULL)
            return str(pid) in out and "python" in out.lower()
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def acquire_daemon_lock() -> bool:
    """Prevent duplicate hiring_signal_radar daemon processes."""
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if _pid_is_alive(old_pid):
                return False
        except Exception:
            pass
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


def release_daemon_lock() -> None:
    try:
        if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except Exception:
        pass


class HiringSignalRadar:
    def __init__(self, logger: Optional[logging.Logger] = None):
        self.log = logger or logging.getLogger("hiring_signal_radar")
        self.db = FlashpointDB()
        self.config = load_json(CONFIG_PATH, {
            "enabled": True,
            "channels": {
                "desktopToast": True,
                "audioChime": True,
                "mobilePushNtfy": True,
                "googleChat": True,
                "sqliteLedger": True,
            },
            "ntfyTopic": "flashpoint-timothy-alerts",
            "googleChatWebhookUrl": "",
            "pollIntervalSeconds": 900,
            "minAlertTier": "MEDIUM",
        })
        self.confirmed_jobs = load_json(CONFIRMED_PATH, {})
        raw_seen = load_json(SEEN_MESSAGES_PATH, {"messageIds": [], "lastCheck": None})
        # Recover safely if radar_seen_messages.json was previously a list
        if isinstance(raw_seen, dict):
            mids = [normalize_message_id(x) for x in raw_seen.get("messageIds", []) if isinstance(x, str) and "@" in x]
            self.seen_messages = {"messageIds": list(dict.fromkeys(mids)), "lastCheck": raw_seen.get("lastCheck")}
        else:
            mids = [normalize_message_id(x) for x in raw_seen if isinstance(x, str) and "@" in x and ":INBOX:" not in x and "Spam" not in x]
            self.seen_messages = {"messageIds": list(dict.fromkeys(mids)), "lastCheck": None}
            save_json(SEEN_MESSAGES_PATH, self.seen_messages)

        raw_signals = load_json(SIGNALS_PATH, {"history": []})
        self.signals = raw_signals if isinstance(raw_signals, dict) else {"history": []}
        self.self_addrs = get_self_email_addresses()
        self.watchlist = self.db.list_watchlist(status="ACTIVE_SURVEILLANCE")

    def match_company(self, sender: str, subject: str, body: str = "") -> Optional[Dict[str, Any]]:
        sender_email = extract_email_addr(sender)
        if not sender_email or sender_email in self.self_addrs:
            return None
        if "[flashpoint" in subject.lower() or "daily evening dispatch digest" in subject.lower():
            return None

        sender_domain = sender_email.split("@")[1] if "@" in sender_email else ""
        if IGNORE_DOMAINS.search(sender_domain) or CONSUMER_BILLING_REGEX.search(subject):
            return None

        sender_lower = sender.lower()
        text_full = f"{sender} {subject} {body}".lower()

        # 1. Priority Watchlist exact/domain match first
        for w in self.watchlist:
            if (w.get("primary_email_lower") and w["primary_email_lower"] == sender_email) or any(
                d in sender_domain for d in w.get("domains", []) if d not in ("myworkday.com",)
            ):
                return {
                    "company": w["organization"],
                    "key": w["id"],
                    "jobId": w.get("outreach_id") or w["id"],
                    "watch_id": w["id"],
                    "is_watchlist": True,
                }

        # 2. Tech / Aerospace COMPANY_MAP
        for key, info in COMPANY_MAP.items():
            name = info["name"]
            domains = info["domains"]
            if any(d in sender_domain for d in domains if d not in ("us.greenhouse-mail.io", "myworkday.com")):
                return {"company": name, "key": key}
            if re.search(rf"\b{re.escape(key)}\b", text_full) or re.search(rf"\b{re.escape(name.lower())}\b", text_full):
                if "us.greenhouse-mail.io" in sender_domain or "myworkday.com" in sender_domain or any(d in sender_domain for d in domains):
                    return {"company": name, "key": key}
                if any(x in text_full for x in ("application", "interview", "recruiting", "talent", "candidate")):
                    return {"company": name, "key": key}

        # 3. Confirmed campaign jobs fallback
        if isinstance(self.confirmed_jobs, dict):
            for jid, cjob in self.confirmed_jobs.items():
                cname = cjob.get("company", "") if isinstance(cjob, dict) else ""
                if cname and re.search(rf"\b{re.escape(cname.lower())}\b", text_full):
                    if any(x in text_full for x in ("application", "interview", "recruiting", "talent", "candidate")):
                        return {"company": cname, "key": cname.lower(), "jobId": jid, "job": cjob}

        return None

    def classify_signal(self, subject: str, sender: str, body: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        text_to_eval = f"{subject} {body}"
        sender_addr = extract_email_addr(sender)
        sender_domain = sender_addr.split("@")[1] if "@" in sender_addr else ""
        hdrs = {k.lower(): (v or "").lower() for k, v in (headers or {}).items()}
        is_automated_hdr = (
            bool(hdrs.get("list-unsubscribe"))
            or (hdrs.get("auto-submitted", "no") not in ("", "no"))
            or hdrs.get("precedence", "") in ("bulk", "list", "auto_reply", "junk")
        )
        is_ats_system = any(d in sender_domain for d in ATS_AUTOMATED_DOMAINS)
        is_noreply = bool(re.search(r"^(no-?reply|donotreply|do-not-reply|mailer-?daemon|postmaster|notifications?|alerts?)", sender_addr)) or is_ats_system or is_automated_hdr

        if INTERVIEW_REGEX.search(text_to_eval):
            return {"signalType": "INTERVIEW_INVITATION", "tier": "CRITICAL", "priority": 5, "action": "Schedule / Confirm Interview Availability", "isNextStep": True}

        if ASSESSMENT_REGEX.search(text_to_eval):
            return {"signalType": "TECHNICAL_ASSESSMENT", "tier": "HIGH", "priority": 4, "action": "Review Technical Assessment & Complete", "isNextStep": True}

        if AUTO_RECEIPT_REGEX.search(subject):
            return {"signalType": "INITIAL_RECEIPT_ACK", "tier": "LOW", "priority": 1, "action": "Submission receipt verified (no action needed)", "isNextStep": False}

        if REJECTION_REGEX.search(text_to_eval):
            return {"signalType": "APPLICATION_DISPOSITION", "tier": "LOW", "priority": 1, "action": "Status marked closed", "isNextStep": False}

        if not is_noreply and "@" in sender_addr:
            return {"signalType": "RECRUITER_DIRECT_OUTREACH", "tier": "HIGH", "priority": 4, "action": "Respond to Recruiter / Trade Inquiry", "isNextStep": True}

        # Ignore marketing newsletters that merely mention a tracked brand
        if is_automated_hdr and not any(w in text_to_eval.lower() for w in ("application", "interview", "assessment", "candidate", "recruiting")):
            return {"signalType": "MARKETING_OR_NEWSLETTER", "tier": "LOW", "priority": 1, "action": "Filtered automated mail", "isNextStep": False}

        return {"signalType": "APPLICATION_UPDATE", "tier": "MEDIUM", "priority": 3, "action": "Review Application Status Update", "isNextStep": True}

    def dispatch_desktop_toast(self, sig: Dict[str, Any]) -> bool:
        company = sig.get("company", "Employer")
        role = sig.get("role", "Application")
        stype = sig.get("signalType", "Update").replace("_", " ").title()
        action = sig.get("action", "")
        title = f"FLASHPOINT: {stype} ({company})"
        message = f"Role: {role}\nAction: {action}"
        try:
            send_toast(title, message, "hand" if sig.get("tier") == "CRITICAL" else "asterisk")
            return True
        except Exception as exc:
            self.log.warning(f"Toast error: {exc}")
            return False

    def dispatch_audio_chime(self, tier: str):
        if not winsound:
            return
        try:
            if tier == "CRITICAL":
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                time.sleep(0.25)
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            elif tier == "HIGH":
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            else:
                winsound.MessageBeep(winsound.MB_OK)
        except Exception:
            pass

    def dispatch_ntfy_push(self, sig: Dict[str, Any]) -> bool:
        topic = self.config.get("ntfyTopic", "flashpoint-timothy-alerts")
        url = f"https://ntfy.sh/{topic}"
        priority_map = {"CRITICAL": "5", "HIGH": "4", "MEDIUM": "3", "LOW": "2"}
        tier = sig.get("tier", "MEDIUM")
        stype = sig.get("signalType", "").replace("_", " ").title()
        title_clean = f"FLASHPOINT: {stype} - {sig.get('company', 'Employer')}".encode("ascii", "replace").decode("ascii")
        headers = {
            "Title": title_clean,
            "Priority": priority_map.get(tier, "3"),
            "Tags": "briefcase,star,bell" if tier in ("CRITICAL", "HIGH") else "email",
        }
        body = f"Account: {sig.get('account')}\nPosition: {sig.get('role')}\nSubject: {sig.get('subject')}\nFrom: {sig.get('from')}\n\nAction: {sig.get('action')}".encode("utf-8")
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.status == 200
        except Exception as exc:
            self.log.warning(f"ntfy push failed: {exc}")
            return False

    def dispatch_notifications(self, sig: Dict[str, Any]):
        channels = self.config.get("channels", {})
        tier = sig.get("tier", "MEDIUM")

        self.log.info(f"🚨 [NEXT-STEP DETECTED] {sig['signalType']} | {sig['company']} | {sig['subject'][:60]} ({sig['account']})")

        if channels.get("sqliteLedger", True):
            self.db.add_notification(
                title=f"🚨 {sig['signalType'].replace('_', ' ').title()}: {sig['company']}",
                body=f"Account: {sig['account']} | From: {sig['from']} | Subject: {sig['subject']}",
                level="CRITICAL" if tier == "CRITICAL" else "SIGNAL",
                category="hiring_signal",
                job_id=sig.get("jobId") or "",
            )
            self.db.log_event("hiring_signal_radar", "HIRING_SIGNAL_DETECTED", sig, job_id=sig.get("jobId") or "")
            if sig.get("watch_id"):
                self.db.record_watchlist_response(sig["watch_id"])
            if sig.get("in_reply_to"):
                self.db.record_outreach_reply(sig["in_reply_to"], "human")

        if channels.get("desktopToast", True):
            self.dispatch_desktop_toast(sig)
        if channels.get("audioChime", True):
            self.dispatch_audio_chime(tier)
        if channels.get("mobilePushNtfy", True):
            self.dispatch_ntfy_push(sig)

        self.signals.setdefault("history", []).insert(0, sig)
        self.signals["history"] = self.signals["history"][:300]
        save_json(SIGNALS_PATH, self.signals)

    def _scan_single_account(self, acc: Dict[str, Any], since_date: str, seen_ids: Set[str]) -> List[Dict[str, Any]]:
        user = acc["user"]
        found_signals: List[Dict[str, Any]] = []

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
                self.log.error(f"Auth rejected for {user}: {exc}")
                self.db.log_event("hiring_signal_radar", "IMAP_AUTH_FAILURE", {"account": user, "error": str(exc)})
                return found_signals
            except Exception as exc:
                if attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                self.log.error(f"Connection failed for {user}: {exc}")
                self.db.log_event("hiring_signal_radar", "IMAP_CONNECT_FAILURE", {"account": user, "error": str(exc)})
                return found_signals

            try:
                for folder in ('"[Gmail]/All Mail"', '"[Gmail]/Spam"'):
                    try:
                        st, _ = M.select(folder, readonly=True)
                        if st != "OK":
                            continue
                    except IMAP_TRANSIENT_ERRORS:
                        raise
                    except Exception:
                        continue

                    uids = uid_search(M, f'(SINCE "{since_date}")')
                    if not uids:
                        continue

                    scan_uids = uids[-120:]
                    hdr_items = uid_fetch(
                        M,
                        scan_uids,
                        "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE MESSAGE-ID IN-REPLY-TO AUTO-SUBMITTED PRECEDENCE LIST-UNSUBSCRIBE)])",
                        batch_size=25,
                    )
                    for uid_str, raw_hdr in hdr_items:
                        msg = email.message_from_bytes(raw_hdr)
                        mid = normalize_message_id(msg.get("Message-ID", ""))
                        if mid and mid in seen_ids:
                            continue

                        hdrs = {k.lower(): decode_mime(v) for k, v in msg.items()}
                        subj = decode_mime(msg.get("Subject", ""))
                        from_raw = decode_mime(msg.get("From", ""))
                        date_raw = decode_mime(msg.get("Date", ""))
                        in_reply_to = normalize_message_id(msg.get("In-Reply-To", ""))
                        sender_lower = from_raw.lower()

                        if "mailer-daemon" in sender_lower or "postmaster@" in sender_lower:
                            if uid_str and mid not in seen_ids:
                                full_items = uid_fetch(M, [uid_str.encode("ascii")], "(RFC822)", batch_size=1)
                                if full_items:
                                    b = parse_ndr_message(full_items[0][1], uid_str=uid_str, account=user)
                                    if b["failed_to"]:
                                        self.db.mark_outreach_bounced(
                                            b["failed_to"],
                                            b["reason"],
                                            bounce_msg_id=mid or uid_str,
                                            extra={"account": user, "smtp_detail": b["smtp_detail"]},
                                        )
                            if mid:
                                seen_ids.add(mid)
                            continue

                        pre_match = self.match_company(from_raw, subj, "")
                        if not pre_match:
                            if mid:
                                seen_ids.add(mid)
                            continue

                        body_snip = ""
                        if uid_str:
                            full_items = uid_fetch(M, [uid_str.encode("ascii")], "(RFC822)", batch_size=1)
                            if full_items:
                                full_msg = email.message_from_bytes(full_items[0][1])
                                body_snip = extract_body_text(full_msg, max_chars=2500)

                        match = self.match_company(from_raw, subj, body_snip) or pre_match
                        cname = match["company"]
                        classification = self.classify_signal(subj, from_raw, body_snip, headers=hdrs)
                        matched_job = match.get("job")
                        role_title = matched_job.get("title") if isinstance(matched_job, dict) else "Target Opportunity"

                        signal_entry = {
                            "account": user,
                            "folder": folder.replace('"', ""),
                            "messageId": mid,
                            "in_reply_to": in_reply_to,
                            "company": cname,
                            "role": role_title,
                            "jobId": match.get("jobId"),
                            "watch_id": match.get("watch_id"),
                            "subject": subj,
                            "from": from_raw,
                            "date": date_raw,
                            "snippet": body_snip[:300],
                            "signalType": classification["signalType"],
                            "tier": classification["tier"],
                            "priority": classification["priority"],
                            "action": classification["action"],
                            "isNextStep": classification["isNextStep"],
                            "detectedAt": datetime.now(timezone.utc).isoformat(),
                        }

                        if mid:
                            seen_ids.add(mid)

                        if classification["isNextStep"]:
                            self.dispatch_notifications(signal_entry)
                            found_signals.append(signal_entry)
                        else:
                            self.log.info(f"[RADAR] Matched {cname} receipt/status: '{subj[:50]}' (logged silently).")
                return found_signals
            except IMAP_TRANSIENT_ERRORS as exc:
                self.log.warning(f"Transient IMAP drop on {user} (attempt {attempt + 1}/3): {exc}")
                time.sleep(2 ** attempt)
            finally:
                try:
                    M.logout()
                except Exception:
                    pass
        return found_signals

    def scan_inbox(self, days: int = 7) -> List[Dict[str, Any]]:
        """Scan ALL configured accounts over [Gmail]/All Mail and [Gmail]/Spam."""
        accounts = load_monitored_accounts()
        if not accounts:
            self.log.error("No IMAP accounts configured in DPAPI vault or email.json.")
            return []

        self.watchlist = self.db.list_watchlist(status="ACTIVE_SURVEILLANCE")
        since_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
        seen_ids: Set[str] = set(self.seen_messages.get("messageIds", []))
        detected_signals: List[Dict[str, Any]] = []

        for acc in accounts:
            self.log.info(f"Scanning {acc['user']} ({acc['label']}) since {since_date}...")
            detected_signals.extend(self._scan_single_account(acc, since_date, seen_ids))
            self.seen_messages["messageIds"] = list(seen_ids)[-3000:]
            self.seen_messages["lastCheck"] = datetime.now(timezone.utc).isoformat()
            save_json(SEEN_MESSAGES_PATH, self.seen_messages)

        self.db.log_event(
            "hiring_signal_radar",
            "RADAR_SWEEP_OK",
            {"accounts_scanned": len(accounts), "signals_detected": len(detected_signals), "lookback_days": days},
        )
        return detected_signals


def run_test_alert(logger: logging.Logger):
    radar = HiringSignalRadar(logger=logger)
    sample_signal = {
        "account": "timothyroessel@gmail.com",
        "messageId": "<sample-test-msg@spacex.com>",
        "company": "SpaceX",
        "role": "Automation & Controls Engineer (Starlink)",
        "jobId": "spacex_b73c4c61",
        "subject": "SpaceX Interview Invitation — Technical Discussion",
        "from": "SpaceX Recruiting <recruiting@spacex.com>",
        "date": datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000"),
        "snippet": "Test alert.",
        "signalType": "INTERVIEW_INVITATION",
        "tier": "CRITICAL",
        "priority": 5,
        "action": "Schedule Technical Screen",
        "isNextStep": True,
        "detectedAt": datetime.now(timezone.utc).isoformat(),
    }
    radar.dispatch_notifications(sample_signal)


def main():
    parser = argparse.ArgumentParser(description="FLASHPOINT Hiring Signal Radar")
    parser.add_argument("--scan", action="store_true", help="Perform immediate inbox scan")
    parser.add_argument("--days", type=int, default=7, help="Scan lookback days (default: 7)")
    parser.add_argument("--test", action="store_true", help="Dispatch test notification card/toast")
    parser.add_argument("--daemon", action="store_true", help="Run standing radar loop")
    parser.add_argument("--interval", type=int, default=900, help="Daemon interval seconds (default: 900)")
    parser.add_argument("--log-file", default=None, help="Optional rotating log file path")
    args = parser.parse_args()

    logger = setup_logging(args.log_file)

    if args.test:
        run_test_alert(logger)
        return

    if args.daemon:
        if not acquire_daemon_lock():
            logger.info("Another hiring_signal_radar daemon instance is already running. Exiting cleanly.")
            return

        def _handle_sig(*_):
            release_daemon_lock()
            sys.exit(0)

        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)

        logger.info(f"=== FLASHPOINT HIRING RADAR DAEMON STARTED (PID={os.getpid()}, interval={args.interval}s, lookback={args.days}d) ===")
        radar = HiringSignalRadar(logger=logger)
        try:
            while True:
                try:
                    signals = radar.scan_inbox(days=args.days)
                    logger.info(f"Daemon cycle complete: {len(signals)} new signal(s).")
                except Exception as exc:
                    logger.error(f"Daemon loop error: {exc}", exc_info=True)
                    radar.db.log_event("hiring_signal_radar", "RADAR_LOOP_ERROR", {"error": str(exc)})
                time.sleep(max(60, args.interval))
        finally:
            release_daemon_lock()
        return

    radar = HiringSignalRadar(logger=logger)
    signals = radar.scan_inbox(days=args.days)
    print(f"\nScan complete: {len(signals)} next-step hiring signal(s) detected.")


if __name__ == "__main__":
    main()
