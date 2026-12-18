#!/usr/bin/env python3
"""
inbox_radar.py — Inbound Recruiter Intelligence, Response Radar & Notification Feeder.

Continuously monitors the candidate's inbox via IMAP SSL, matches incoming emails
against active applications in `jobagent/state/queue.json`, classifies employer responses
(Interview Invitations, Coding Assessments, Confirmations, Recruiter Inquiries, Rejections, Offers),
and feeds persistent notifications into `jobagent/state/notifications.json`.

Rule: Notifications NEVER expire on their own; they remain unread until the operator reviews them.
"""
import email
from email.header import decode_header
import imaplib
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# UTF-8 stdout
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

STATE_DIR = ROOT / "jobagent" / "state"
EMAIL_CONFIG_PATH = STATE_DIR / "email.json"
QUEUE_PATH = STATE_DIR / "queue.json"
RADAR_STATE_PATH = STATE_DIR / "radar.json"

try:
    from tools.notification_center import add_notification
except ImportError:
    add_notification = None


def decode_str(s):
    if not s:
        return ""
    decoded_list = decode_header(s)
    parts = []
    for text, encoding in decoded_list:
        if isinstance(text, bytes):
            try:
                parts.append(text.decode(encoding or "utf-8", errors="replace"))
            except Exception:
                parts.append(text.decode("latin-1", errors="replace"))
        else:
            parts.append(str(text))
    return "".join(parts).strip()


def detect_language(text):
    """Detect if text is predominantly Japanese, Spanish, Chinese, Korean, or English."""
    if not text:
        return "en"
    # Japanese (Hiragana, Katakana)
    if re.search(r"[\u3040-\u309f\u30a0-\u30ff]", text):
        return "ja"
    # Korean (Hangul)
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    # Chinese (CJK ideographs without Japanese kana)
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    # Spanish keywords/accents
    if any(w in text.lower() for w in ["gracias por su solicitud", "entrevista", "postulación", "currículum", "vacante", "candidatura"]):
        return "es"
    # German keywords
    if any(w in text.lower() for w in ["bewerbung", "vorstellungsgespräch", "eingangsbestätigung", "unterlagen"]):
        return "de"
    return "en"


def classify_response(subject, body):
    """
    Classify email response into INTERVIEW, ASSESSMENT, CONFIRMATION, OFFER, REJECTION, or INQUIRY.
    Supports English, Japanese, Spanish, Chinese, German, etc.
    """
    text = f"{subject}\n{body}".lower()
    raw_text = f"{subject}\n{body}"
    lang = detect_language(raw_text)

    # 1. Job Offers (Highest Priority)
    offer_patterns = [
        r"(?:offer of employment|job offer|formal offer|congratulations.*offer)",
        r"pleased to offer you",
        r"offer letter",
        r"(?:内定|採用通知|内定通知|oferta de empleo|oferta laboral|录用通知)",
    ]
    if any(re.search(p, text) for p in offer_patterns):
        return "OFFER", None, lang

    # 2. Interview Invitations
    interview_patterns = [
        r"(?:invitation|invite)\s+to\s+interview",
        r"schedule\s+(?:an?\s+)?(?:interview|chat|call|phone\s+screen)",
        r"(?:would\s+like|pleased)\s+to\s+interview",
        r"(?:phone\s+interview|video\s+interview|technical\s+interview)",
        r"calendly\.com",
        r"goodtime\.io",
        r"modernloop\.io",
        r"meet\.google\.com",
        r"zoom\.us/j/",
        r"(?:面接のご案内|面談のご案内|1次選考|cita para entrevista|invitación a entrevista|面试邀请|面试通知|vorstellungsgespräch)",
    ]
    if any(re.search(p, text) for p in interview_patterns):
        link_m = re.search(r"https?://(?:calendly\.com|goodtime\.io|modernloop\.io|meet\.google\.com|zoom\.us/j/)[^\s<>\"']+", text)
        link = link_m.group(0) if link_m else None
        return "INTERVIEW", link, lang

    # 3. Coding Assessments / Take-homes
    assessment_patterns = [
        r"(?:coding|technical|online)\s+assessment",
        r"hackerrank\.com",
        r"codesignal\.com",
        r"codility\.com",
        r"take-?home\s+(?:project|assignment|challenge)",
        r"(?:適性検査|webテスト|prueba técnica|evaluación en línea)",
    ]
    if any(re.search(p, text) for p in assessment_patterns):
        link_m = re.search(r"https?://(?:[^\s<>\"']+\.)?(?:hackerrank|codesignal|codility)\.com[^\s<>\"']+", text)
        link = link_m.group(0) if link_m else None
        return "ASSESSMENT", link, lang

    # 4. Security / Verification Codes (MFA / portal login)
    if any(re.search(p, text) for p in [r"security\s+code", r"verification\s+code", r"one-time\s+passcode", r"one-time\s+code", r"認証コード"]):
        code_m = re.search(r"\b(\d{6,8})\b", text)
        code = code_m.group(1) if code_m else None
        return "SECURITY_CODE", code, lang

    # 5. Confirmations (Application Received)
    confirmation_patterns = [
        r"(?:thank you for applying|application received|we received your application)",
        r"your application to",
        r"application has been received",
        r"confirming your application",
        r"application confirmation",
        r"applied to",
        r"track your.*application",
        r"(?:応募完了|エントリーを受け付け|受信確認|solicitud recibida|gracias por postularte|confirmación de postulación|投递成功|收到您的简历|eingangsbestätigung)",
    ]
    if any(re.search(p, text) for p in confirmation_patterns):
        return "CONFIRMATION", None, lang

    # 6. Rejections
    rejection_patterns = [
        r"not\s+moving\s+forward",
        r"(?:decided\s+to\s+)?(?:move\s+forward\s+with|pursue)\s+other\s+candidates?",
        r"not\s+selected\s+for\s+this\s+position",
        r"careful\s+consideration.*other\s+candidates?",
        r"position\s+has\s+been\s+filled",
        r"will\s+not\s+be\s+moving\s+forward",
        r"unable\s+to\s+offer\s+you\s+an\s+interview",
        r"(?:不採用|お見送り|誠に残念ながら|no continuaremos|proceso concluido|未通过筛选|absage)",
    ]
    if any(re.search(p, text) for p in rejection_patterns):
        return "REJECTION", None, lang

    # 7. Recruiter Inquiries
    if any(w in text for w in ["availability", "salary expectation", "relocation", "portfolio link", "follow up", "希望条件", "disponibilidad"]):
        return "INQUIRY", None, lang

    return "GENERAL", None, lang


class InboxRadar:
    def __init__(self):
        self.config = self._load_json(EMAIL_CONFIG_PATH)
        self.queue = self._load_json(QUEUE_PATH, {"jobs": {}})
        self.radar = self._load_json(RADAR_STATE_PATH, {
            "events": [],
            "stats": {"interviews": 0, "assessments": 0, "confirmations": 0, "rejections": 0, "offers": 0}
        })

    def _load_json(self, path, default=None):
        if not path.exists():
            return default if default is not None else {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default if default is not None else {}

    def _save_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(path))

    def is_configured(self):
        if self.config.get("inboxes"):
            return True
        smtp = self.config.get("smtp", {})
        return bool(smtp.get("user") and smtp.get("pass"))

    def get_inboxes(self):
        """Retrieve all registered inboxes."""
        inboxes = self.config.get("inboxes", [])
        if inboxes:
            return inboxes
        smtp = self.config.get("smtp", {})
        if smtp.get("user") and smtp.get("pass"):
            return [{
                "id": "primary",
                "user": smtp["user"],
                "pass": smtp["pass"],
                "host": smtp.get("host", "smtp.gmail.com").replace("smtp.", "imap."),
                "port": 993,
                "primary": True
            }]
        return []

    def connect_imap(self, inbox=None):
        inbox_cfg = inbox
        if not inbox_cfg:
            inboxes = self.get_inboxes()
            if not inboxes:
                raise ValueError(f"Email credentials not configured in {EMAIL_CONFIG_PATH}")
            inbox_cfg = inboxes[0]

        user = inbox_cfg["user"]
        password = inbox_cfg["pass"]
        host = inbox_cfg.get("host", "imap.gmail.com")
        port = int(inbox_cfg.get("port", 993))

        client = imaplib.IMAP4_SSL(host, port, timeout=15)
        client.login(user, password)
        try:
            client.select('"[Gmail]/All Mail"', readonly=True)
        except imaplib.IMAP4.error:
            client.select("INBOX", readonly=True)
        return client

    def match_company_in_queue(self, text):
        """Find matching job in candidate queue based on email sender and text."""
        text_lower = text.lower()
        jobs = self.queue.get("jobs", {})
        for jid, job in jobs.items():
            co = (job.get("company") or "").lower().strip()
            if co and len(co) > 2:
                clean_co = re.sub(r"[,\.\(\)\'\"]", "", co).replace("inc", "").replace("llc", "").strip()
                first_word = clean_co.split()[0] if clean_co else ""
                if clean_co in text_lower or (len(first_word) >= 4 and first_word in text_lower):
                    return jid, job
        return None, None

    def scan(self, max_messages=50):
        """
        Scan recent inbox messages across all configured inboxes, classify employer interactions,
        and populate notifications.
        """
        if not self.is_configured():
            return {"ok": False, "error": "Email credentials not configured"}

        # Always reload queue and radar from disk before scanning
        self.queue = self._load_json(QUEUE_PATH, {"jobs": {}})
        self.radar = self._load_json(RADAR_STATE_PATH, {"events": [], "stats": {"interviews": 0, "assessments": 0, "confirmations": 0, "rejections": 0, "offers": 0}})

        inboxes = self.get_inboxes()
        events_found = []
        total_scanned = 0
        queue_modified = False

        for ib in inboxes:
            try:
                client = self.connect_imap(inbox=ib)
                try:
                    # Search messages from the last 2 days
                    cutoff = datetime.now(timezone.utc) - timedelta(days=2)
                    cutoff_str = cutoff.strftime("%d-%b-%Y")
                    status, messages = client.search(None, f'(SINCE "{cutoff_str}")')
                    if status != "OK" or not messages[0]:
                        continue

                    msg_ids = messages[0].split()
                    recent_ids = msg_ids[-max_messages:]
                    recent_ids.reverse()
                    total_scanned += len(recent_ids)

                    seen_ids = {str(e.get("messageId")) for e in self.radar.get("events", []) if e.get("messageId")}

                    for mid in recent_ids:
                        mid_str = mid.decode() if isinstance(mid, bytes) else str(mid)
                        if mid_str in seen_ids:
                            continue

                        # 1. Fetch headers first for fast filtering
                        res, hdata = client.fetch(mid_str, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
                        if res != "OK" or not hdata or not isinstance(hdata[0], tuple):
                            continue

                        hmsg = email.message_from_bytes(hdata[0][1])
                        subj = decode_str(hmsg.get("Subject", ""))
                        sender = decode_str(hmsg.get("From", ""))
                        date_str = decode_str(hmsg.get("Date", ""))

                        # Filter out non-job noise (marketing, system test alerts)
                        if "flashpoint" in sender.lower() and "flashpoint" in subj.lower():
                            continue

                        # 2. Check if subject matches candidate companies or keywords
                        combined_hdr = f"{sender} {subj}"
                        jid, job = self.match_company_in_queue(combined_hdr)

                        # Quick pre-filter: if sender or subject has recruiter keywords, fetch body
                        needs_body = bool(jid or any(k in combined_hdr.lower() for k in [
                            "interview", "application", "assessment", "hackerrank", "calendly",
                            "offer", "candidate", "thank you for applying"
                        ]))

                        body = ""
                        if needs_body:
                            res_b, bdata = client.fetch(mid_str, "(RFC822)")
                            if res_b == "OK" and bdata and isinstance(bdata[0], tuple):
                                bmsg = email.message_from_bytes(bdata[0][1])
                                if bmsg.is_multipart():
                                    for part in bmsg.walk():
                                        if part.get_content_type() in ("text/plain", "text/html"):
                                            try:
                                                pl = part.get_payload(decode=True)
                                                if pl:
                                                    body += pl.decode("utf-8", errors="replace") + "\n"
                                            except Exception:
                                                pass
                                else:
                                    try:
                                        pl = bmsg.get_payload(decode=True)
                                        if pl:
                                            body = pl.decode("utf-8", errors="replace")
                                    except Exception:
                                        pass

                        # Fallback check company in body
                        if not jid and body:
                            jid, job = self.match_company_in_queue(f"{sender} {subj} {body[:500]}")

                        kind, link, lang = classify_response(subj, body)

                        # Only process response events (interviews, assessments, confirmations, inquiries, offers, rejections)
                        if kind not in ("GENERAL", "SECURITY_CODE") and (jid or any(k in f"{sender} {subj}".lower() for k in ["application", "interview", "assessment", "offer"])):
                            clean_body = re.sub(r"<[^>]+>", " ", body)
                            clean_body = re.sub(r"\s+", " ", clean_body).strip()
                            clean_body = (
                                clean_body.replace("\u2019", "'")
                                .replace("\u2018", "'")
                                .replace("\u201c", '"')
                                .replace("\u201d", '"')
                                .replace("\u2014", "—")
                                .replace("\u2013", "-")
                            )

                            company_name = job.get("company") if job else sender.split("<")[0].strip().replace('"', "")
                            title_name = job.get("title") if job else "Applied Position"

                            # Role refinement from email body or specific queue match
                            role_m = re.search(r"application for the ([^,\.]+?(?:role|position))", body, re.IGNORECASE)
                            if not role_m:
                                role_m = re.search(r"(?:for the|position of|role:)\s+([^,\.\n\r]+?)(?:\s+role|\s+position|\.|\,)", body, re.IGNORECASE)
                            if role_m and len(role_m.group(1).strip()) > 3:
                                title_name = role_m.group(1).strip()

                            # Check for specific job in queue matching title
                            for c_jid, c_job in self.queue.get("jobs", {}).items():
                                co_match = company_name.lower() in (c_job.get("company") or "").lower() or (c_job.get("company") or "").lower() in company_name.lower()
                                if co_match:
                                    t_kw = (c_job.get("title") or "").split("(")[0].split(",")[0].strip().lower()
                                    if t_kw and t_kw in f"{subj} {body}".lower():
                                        jid = c_jid
                                        job = c_job
                                        title_name = c_job.get("title")
                                        break

                            evt = {
                                "messageId": mid_str,
                                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                "dateHeader": date_str,
                                "sender": sender,
                                "subject": subj,
                                "kind": kind,
                                "link": link,
                                "matchedJobId": jid,
                                "company": company_name,
                                "title": title_name,
                                "snippet": clean_body[:500],
                                "language": lang,
                                "isForeign": lang != "en",
                                "translationAlert": f"Non-English ({lang.upper()}) employer response intercepted. Translation active." if lang != "en" else None
                            }
                            events_found.append(evt)
                            self.radar.setdefault("events", []).append(evt)

                            # Update stats
                            st_key = kind.lower() + "s"
                            if st_key in self.radar.get("stats", {}):
                                self.radar["stats"][st_key] += 1

                            # Register persistent notification
                            if add_notification:
                                try:
                                    add_notification(
                                        notif_type=kind,
                                        company=company_name,
                                        job_title=title_name,
                                        job_id=jid,
                                        sender=sender,
                                        subject=subj,
                                        snippet=clean_body[:500],
                                        action_url=link,
                                        source_message_id=mid_str,
                                    )
                                except Exception as e:
                                    pass

                            # Update queue job status if matched
                            if jid and jid in self.queue.get("jobs", {}):
                                j_record = self.queue["jobs"][jid]
                                if kind in ("INTERVIEW", "OFFER"):
                                    j_record["status"] = "interviewing"
                                    j_record["interviewEvent"] = evt
                                    queue_modified = True
                                elif kind == "CONFIRMATION" and j_record.get("status") in ("pending_external_confirmation", "prepared"):
                                    j_record["status"] = "submitted"
                                    j_record["lastOutcome"] = "submitted"
                                    j_record["lastReason"] = f"Submission externally verified via employer confirmation email: {subj}"
                                    j_record["confirmationEmail"] = evt
                                    queue_modified = True
                                elif kind == "REJECTION" and j_record.get("status") in ("submitted", "prepared", "interviewing"):
                                    j_record["status"] = "rejected"
                                    queue_modified = True

                finally:
                    try:
                        client.close()
                        client.logout()
                    except Exception:
                        pass
            except Exception as e:
                continue

        # Persist updates across all scanned inboxes
        self._save_json(RADAR_STATE_PATH, self.radar)
        if queue_modified:
            # Re-read latest queue from disk before saving to prevent clobbering concurrent additions
            latest_queue = self._load_json(QUEUE_PATH, {"jobs": {}})
            for k, v in self.queue.get("jobs", {}).items():
                if k in latest_queue.get("jobs", {}):
                    latest_queue["jobs"][k].update(v)
            self._save_json(QUEUE_PATH, latest_queue)

        return {
            "ok": True,
            "inboxesScanned": len(inboxes),
            "totalScanned": total_scanned,
            "newEvents": len(events_found),
            "events": events_found,
            "stats": self.radar.get("stats", {})
        }


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="FLASHPOINT Inbound Recruiter Intelligence Radar")
    parser.add_argument("--daemon", action="store_true", help="Run continuously in background daemon mode")
    parser.add_argument("--interval", type=int, default=60, help="Scan interval in seconds (default: 60)")
    parser.add_argument("--max-messages", type=int, default=40, help="Max messages to check per scan (default: 40)")
    args = parser.parse_args()

    radar = InboxRadar()
    if args.daemon:
        print(f"FLASHPOINT Inbound Recruiter Intelligence Radar started in DAEMON mode (interval: {args.interval}s)...")
        while True:
            try:
                t0 = time.strftime("%Y-%m-%d %H:%M:%S")
                res = radar.scan(max_messages=args.max_messages)
                print(f"[{t0}] Scanned: {res.get('totalScanned', 0)} msgs | New events: {res.get('newEvents', 0)} | Confirmations: {res.get('stats', {}).get('confirmations', 0)} | Interviews: {res.get('stats', {}).get('interviews', 0)}")
            except Exception as ex:
                print(f"Error in radar scan cycle: {ex}")
            time.sleep(args.interval)
    else:
        print("FLASHPOINT Inbound Recruiter Intelligence Radar scanning...")
        result = radar.scan(max_messages=args.max_messages)
        print(f"Scan result: {json.dumps(result, indent=2)}")
