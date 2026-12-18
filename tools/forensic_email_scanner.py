#!/usr/bin/env python3
"""
forensic_email_scanner.py — High-Performance Forensic Email Radar for FLASHPOINT v4.0.

Scans all configured primary and secondary email accounts ([Gmail]/All Mail, [Gmail]/Spam,
and [Gmail]/Trash) over IMAP for messages received within the lookback window.
Decodes full email bodies and correlates accurately against all submitted/active jobs
in SQLite (flashpoint.db) by Req ID, exact role title in subject/body, or timestamp proximity.

Classifies:
  - OFFER: Formal employment offers / compensation packages
  - INTERVIEW: Live interview scheduling invites, phone screens, HireVue invites
  - ASSESSMENT: Technical challenges, coding assessments, reference requests, questionnaires
  - REJECTION: Explicit rejections, position closed/filled, or ATS cap notifications
  - HUMAN_OUTREACH: Direct personal recruiter / coordinator replies
  - CONFIRMATION: Automated application acknowledgements
  - SECURITY_OTP: 2FA / verification codes & password resets (tracked, excluded from comms count)

Outputs:
  - JSON payload (with @@FORENSIC_RESULT@@ marker)
  - Persists jobagent/state/forensic_status.json
"""

import argparse
import email
from email.header import decode_header
import email.utils
import html
import imaplib
import json
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"
CONFIG_PATH = ROOT / "jobagent" / "config" / "runtime.json"
EMAIL_CONFIG_PATH = STATE_DIR / "email.json"
FORENSIC_STATUS_PATH = STATE_DIR / "forensic_status.json"
DB_PATH = STATE_DIR / "flashpoint.db"

sys.path.insert(0, str(ROOT / "tools"))
try:
    from vault_dpapi import DPAPIVault
except ImportError:
    DPAPIVault = None

# RFC 3834 & Automation Headers
PRECEDENCE_AUTO_REGEX = re.compile(r"^(bulk|junk|list|auto_reply)", re.I)
NOREPLY_SENDER_REGEX = re.compile(
    r"^(no-?reply|donotreply|do-not-reply|donotemail|bounces?|bounce|mailer-?daemon|notifications?|alerts?|newsletters?|marketing|postmaster|auto-?responder)",
    re.I,
)

# High-signal classification regexes evaluated over subject + decoded plain body
OFFER_REGEX = re.compile(
    r"\b(offer of employment|job offer|formal offer|offer letter|pleased to offer|congratulations on your offer|contingent offer|compensation package)\b",
    re.I,
)

INTERVIEW_REGEX = re.compile(
    r"(schedule your interview|scheduling link|requesting that you schedule|invite you to (?:an? )?interview|invitation to interview|invite you to complete an on-demand hirevue|interview with nike|would like to discuss your application in more detail|like to schedule (?:a |an )?(?:call|chat|phone|interview|screen)|schedule a (?:15|30|45|60)[- ]?min|book a time on my calendar|reminder about your upcoming interview|your upcoming interviews|your interviews on|screening interview|calendly\.com|goodtime\.io|mail\d*\.guide\.co)",
    re.I,
)

ASSESSMENT_REGEX = re.compile(
    r"(first step is a coding assessment|start right away.*assessment|pick a time slot for your assessment|hackerrank|codesignal|testgorilla|coderpad|take-home (?:assignment|challenge|project)|request to add references|add the reference information requested|cascadia health - initial questionnaire)",
    re.I,
)

REJECTION_REGEX = re.compile(
    r"(decision to not move forward|we'?ve made the decision to not|not moving forward|will not be moving forward|decided not to move forward|decided to move forward with other|decided not to proceed|not be proceeding|chosen to proceed with other|decided to pursue (?:other|a different) candidate|pursuing other candidates|move forward with other applicants|exceeded our limit of \d+ job applications|not be able to consider your application|regret to inform|unable to offer you|position has been (?:filled|closed)|job opening has been closed|not hiring outside of the apprenticeship|will not be advancing|chosen not to advance)",
    re.I,
)

OTP_REGEX = re.compile(
    r"(security code for your application|one-time verification code|workday login passcode|reset your password|please verify your email to complete your application|your verification code|your secure link to verification portal|candidate home account deactivated)",
    re.I,
)

AUTO_ACK_REGEX = re.compile(
    r"(thank you for applying|thanks for applying|we(?:'ve| have) received your application|your application has been (?:submitted|received)|you have successfully applied|we wanted to let you know we received your application|we received your application|application to .{2,60} has been received|your online application for the position of .{2,80} has been received|thank you for submitting your application|we've received your resume|hello from temporal! we have your application)",
    re.I,
)

# Consumer / marketing / non-employer noise exclusions
NON_EMPLOYER_DOMAINS = {
    "linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com",
    "monster.com", "dice.com", "google.com", "googlemail.com",
    "crypto.com", "coingecko.com", "nwnaturalemail.com", "rumble.com",
    "canva.com", "yitechnology.com", "ollama.com", "deeplearning.ai",
    "creditkarma.com", "xfinity.com", "tiktok.com", "tiktokshop.com",
    "mcluck.com", "playfame.com", "megabonanza.com", "newegg.com",
    "mailchimp.com", "substack.com", "medium.com", "temuemail.com",
    "temuofficial.com", "mo.modo.us", "health-solutions.kp.org",
    "massive.com", "capitalone.com", "chase.com", "citi.com",
    "wellsfargo.com", "bankofamerica.com", "nextdoor.com", "stripe.com",
    "vercel.com", "alibabacloud.com", "jetbrains.com", "amd.com",
    "github.com", "kaggle.com", "tradingview.com", "replit.com",
    "overwolf.com", "coinbase.com", "klarna.com", "microsoft.com",
    "aspendental.com", "stake.com", "corsair.com", "metamail.com",
    "napaautoparts.com", "nongambles.com", "goldmachine.com",
    "composer.trade", "johnanthonylifestyle.com", "roulettingo.com",
    "narniabonus.com", "immerion.com", "sheerid.com", "playbet.io",
    "hellomillions.com", "researchpurposelabs.shop", "dataimpulse.io",
    "northflank.com", "railway.app", "abliteration.ai", "yandex.ru",
    "canvastw.com", "owdnjkbzovenlk.com", "hirevuesupport.zendesk.com",
    "email.openai.com", "tm.openai.com", "jobs.amazon.com", "wildapricot.org",
}

MARKETING_EXACT_SENDERS = {
    "marketing@lambda.ai",
    "welcome@cerebras.net",
    "info@cerebras.net",
    "datanerd@newrelic.com",
    "cameron@newrelic.com",
}

# Canonical explicit aliases / domain patterns for known employers
COMPANY_DOMAIN_ALIASES: Dict[str, List[str]] = {
    "anduril": ["anduril.com", "recruiting.anduril.com", "anduril"],
    "spacex": ["spacex.com", "no-reply-recruiting@spacex.com", "spacex"],
    "openai": ["no-reply@openai.com", "openai hiring team", "openai"],
    "anthropic": ["anthropic.com", "anthropic"],
    "xai": ["no-reply@x.ai", "spacexsi", "x.ai", "xai"],
    "figure": ["figure.ai", "applying to figure", "figure"],
    "scale": ["scale.com", "scale ai", "scaleai"],
    "hadrian": ["hadrian.co", "hadrian automation", "hadrian"],
    "skydio": ["skydiohq.com", "skydio.com", "skydio"],
    "zoox": ["zoox.com", "application to zoox", "zoox"],
    "ramp": ["ramp.com", "applying to ramp", "ramp"],
    "temporal": ["temporal.io", "hello from temporal", "temporal"],
    "langchain": ["langchain.dev", "langchain.com", "applying to langchain", "langchain"],
    "apptronik": ["apptronik.com", "apptronik"],
    "cerebras": ["cerebras systems hiring team", "cerebras systems", "cerebras.net", "cerebras.ai"],
    "coreweave": ["coreweave.com", "coreweave"],
    "databricks": ["databricks.com", "databricks"],
    "fictiv": ["fictiv.com", "applying to fictiv", "fictiv"],
    "intel": ["intel@myworkday.com", "intel.com", "job at intel", "interest in intel"],
    "kodiak": ["kodiak.ai", "applying to kodiak", "kodiak"],
    "lambda": ["lambda recruiting team", "applying to lambda"],
    "oklo": ["oklo.com", "applying to oklo", "oklo"],
    "physical intelligence": ["physical intelligence", "interest in π"],
    "redwood": ["redwoodmaterials.com", "redwood materials"],
    "relativity": ["relativityspace.com", "relativity space"],
    "rivian": ["rivianvw.tech", "rivian.com", "rivian and volkswagen"],
    "stoke": ["stokespace.com", "stoke space"],
    "tenstorrent": ["tenstorrent.com", "tenstorrent"],
    "together": ["together ai", "together recruiting", "together.ai"],
    "twist": ["twist bioscience", "twistbioscience.com"],
    "vast": ["vastspace.com", "interest in vast", "thanks for your interest in vast"],
    "verkada": ["verkada.com", "applying to verkada", "verkada"],
    "vynyl": ["vynyl.com", "applying to vynl", "applying to vynyl", "vynyl"],
    "speechify": ["speechify.website", "applying to speechify", "talent team @ speechify", "speechify"],
    "new relic": ["no-reply@newrelic.com", "at new relic", "new relic"],
    "ntt": ["globaldatacenters.ntt", "ntt global"],
    "nike": ["nike@myworkday.com", "nike@otp.workday.com", "nike.com", "applying to nike", "applied to nike", "nike, inc."],
    "precision castparts": ["pcctalentacquisitionportal.tal.net", "precast.com", "precision castparts"],
    "benchmade": ["benchmade@myworkday.com", "benchmade.com", "benchmade"],
    "columbia": ["columbiasportswearcompany@myworkday.com", "columbia sportswear"],
    "lacrosse": ["lacrossefootwear.com", "lacrosse footwear", "danner"],
    "ovhcloud": ["ovhcloud.com", "employment at ovhcloud"],
    "brook": ["brook + whittle", "brookandwhittle.com"],
    "cascadia": ["cascadia@myworkday.com", "cascadiahealth.org", "cascadia health"],
    "western states": ["wsfp.us", "western states fire"],
    "rosendin": ["rosendin.com", "rosendin"],
    "cupertino": ["cei.com", "cupertino electric"],
    "smart local 16": ["sheetmetalinstitute.org", "smart local 16", "sheet metal institute"],
    "ibew local 280": ["cjatc.org", "ibew local 280", "ibew 280"],
    "ibew local 48": ["ibew48.com", "nietc.org", "ibew local 48", "ibew 48"],
    "ua local 290": ["ua290.org", "290tech.edu", "ua local 290", "ua 290"],
}


def decode_mime(s: Optional[str]) -> str:
    if not s:
        return ""
    try:
        parts = decode_header(s)
        res = []
        for part, enc in parts:
            if isinstance(part, bytes):
                res.append(part.decode(enc or "utf-8", errors="replace"))
            else:
                res.append(str(part))
        return " ".join(res).strip()
    except Exception:
        return str(s).strip()


def extract_clean_email(raw: str) -> str:
    if not raw:
        return ""
    _, addr = email.utils.parseaddr(raw)
    return addr.strip().lower()


# ── Sender-reputation guards (anti-false-positive for HUMAN_OUTREACH) ────────
# Ephemeral / disposable TLDs routinely appear in spam and never in employer mail.
DISPOSABLE_TLDS = {
    ".cfd", ".icu", ".top", ".xyz", ".buzz", ".click", ".link", ".work",
    ".loan", ".men", ".gq", ".tk", ".ml", ".ga", ".cf", ".rest", ".monster",
    ".sbs", ".cyou", ".beauty", ".quest", ".lol", ".autos", ".bond",
}

# Consumer webmail: a "human" reply from these is not an employer domain.
CONSUMER_MAIL_DOMAINS = re.compile(
    r"(?:gmail|googlemail|yahoo|hotmail|outlook|live|msn|aol|icloud|me|proton|protonmail|gmx|mail|zoho)\.(?:com|net|org|me|co\.uk)$",
    re.I,
)

# Random-looking local parts are a strong spam signal (e.g. vrr1hzj3).
RANDOM_LOCALPART_REGEX = re.compile(r"^[a-z]{1,4}\d[a-z0-9]{5,}$", re.I)

# Marketing / promotional subject lines that never indicate a real recruiter contact.
PROMO_SUBJECT_REGEX = re.compile(
    r"(meet women|singles|dating|closer than you think|you'?re closer|"
    r"limited time|act now|congratulations,? you(?:'ve| have)? won|"
    r"claim your|exclusive offer|unsubscribe|free trial|"
    r"\d+%\s*off|sale ends|last chance|don'?t miss)",
    re.I,
)

# Known-good ATS / hiring-platform domains: mail from these IS employer mail.
ATS_SENDER_DOMAINS = (
    "myworkday.com", "myworkdayjobs.com", "myworkdaysite.com",
    "greenhouse-mail.io", "greenhouse.io", "lever.co", "ashbyhq.com",
    "brighthire.ai", "guide.co", "modernhire.com", "hirevue.com",
    "icims.com", "taleo.net", "successfactors.com", "smartrecruiters.com",
    "workable.com", "dover.com", "recruitee.com", "jobvite.com",
    "bamboohr.com", "applicantpro.com", "paylocity.com", "kforce.com",
    "calendly.com", "goodtime.io", "rippling-ats.com", "gem.com",
    "hire.lever.co", "eightfold.ai",
)


def is_ats_sender(sender_domain: str) -> bool:
    d = (sender_domain or "").lower()
    return any(d == a or d.endswith("." + a) for a in ATS_SENDER_DOMAINS)


# Verified trade-intake / apprenticeship program domains that legitimately represent
# employer and union intakes whose names do not share a token with the job's company.
TRADE_INTAKE_PARTNER_DOMAINS = (
    "nietc.org",          # NECA-IBEW Electrical Training Center (IBEW Locals 48/280 intake)
    "ibew.org",
    "neca.org",
    "sheetmetal-iti.org",
    "smwia.org",
    "cjajd.org",
    "cjatc.org",          # construction JATC apprenticeship committees
)

# Words that name an industry or a legal form, not an employer. Matching a sender on
# one of these is a false positive (e.g. "Tuya Smart" matching "SMART Local 16").
GENERIC_COMPANY_TOKENS = {
    "jobs", "careers", "corp", "corporation", "inc", "llc", "company",
    "group", "systems", "local", "national", "health", "tech", "data",
    "smart", "advance", "advanced", "global", "solution", "solutions",
    "services", "service", "staffing", "talent", "people", "team",
    "industries", "industrial", "energy", "power", "works", "world",
    "american", "united", "security", "defense", "physical", "robotics",
    "automotive", "aerospace", "manufacturing", "laboratory", "labs",
    "institute", "center", "council", "association", "foundation",
}


BOUNCE_SENDER_REGEX = re.compile(
    r"^(mailer-?daemon|postmaster|no-?reply-?dsn|bounce[sd]?|mdaemon)",
    re.I,
)
BOUNCE_SUBJECT_REGEX = re.compile(
    r"(delivery status notification|undeliver(?:ed|able)|delivery has failed|"
    r"mail delivery (?:failed|subsystem)|returned mail|failure notice|"
    r"address not found|message not delivered|delivery report)",
    re.I,
)


def is_bounce_notification(sender_email: str, subject: str, body_text: str = "", headers=None) -> bool:
    addr = (sender_email or "").lower()
    local = addr.split("@")[0] if "@" in addr else addr
    if BOUNCE_SENDER_REGEX.match(local):
        return True
    hdrs = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    ctype = (hdrs.get("content-type") or "").lower()
    if "multipart/report" in ctype and "delivery-status" in ctype:
        return True
    if (hdrs.get("x-failed-recipients") or "").strip():
        return True
    if BOUNCE_SUBJECT_REGEX.search(subject or ""):
        return True
    # Body-level DSN signature (only when the body actually looks like a report)
    head = (body_text or "")[:800]
    if BOUNCE_SUBJECT_REGEX.search(head) and re.search(
        r"(the following address(?:es)? failed|final-?recipient|diagnostic-code|"
        r"550|551|552|553|554)", head, re.I
    ):
        return True
    return False


EMAIL_ADDR_REGEX = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
SELF_ADDR_TOKENS = ("timothyroessel", "roesseltimothy", "timothyrosell", "gsxrrwolf")


def extract_failed_recipients(blob: str) -> List[str]:
    """Pull the addresses a bounce refers to, excluding our own mailboxes."""
    found: List[str] = []
    for raw in EMAIL_ADDR_REGEX.findall(blob or ""):
        addr = raw.strip().lower().strip(".,;:<>")
        if not addr or any(t in addr for t in SELF_ADDR_TOKENS):
            continue
        if any(addr.endswith(x) for x in ("googlemail.com", "google.com", "mailer-daemon")):
            continue
        if addr not in found:
            found.append(addr)
    return found[:8]


def build_outreach_recipient_index(all_jobs: List[Dict[str, Any]], outreach_rows: List[Dict[str, Any]]) -> Dict[str, str]:
    """Map known outreach recipient addresses (and their domains) to job_id."""
    idx: Dict[str, str] = {}
    for r in outreach_rows or []:
        jid = r.get("job_id")
        rec = (r.get("recipient_email") or "").strip().lower()
        if jid and rec:
            idx[rec] = jid
            dom = r.get("company_domain") or rec.split("@")[-1]
            if dom:
                idx.setdefault("@" + dom.strip().lower(), jid)
    return idx


def _job_for_recipient(failed: List[str], index: Dict[str, str]) -> Optional[str]:
    for addr in failed or []:
        if addr in index:
            return index[addr]
        dom = addr.split("@")[-1]
        if "@" + dom in index:
            return index["@" + dom]
    return None


def is_low_trust_sender(sender_email: str) -> bool:
    if not sender_email or "@" not in sender_email:
        return True
    local, domain = sender_email.rsplit("@", 1)
    domain = domain.lower().strip().strip(".")

    # Employer ATS platforms always win.
    if is_ats_sender(domain):
        return False

    for tld in DISPOSABLE_TLDS:
        if domain.endswith(tld):
            return True
    if CONSUMER_MAIL_DOMAINS.search(domain):
        return True
    if RANDOM_LOCALPART_REGEX.match(local):
        return True
    return False


def sender_belongs_to_company(sender_email: str, sender_domain: str, company: str) -> bool:
    """Verify the sender is plausibly affiliated with the matched employer."""
    if is_ats_sender(sender_domain):
        return True
    # Trade-intake partners legitimately speak for union/employer programs whose names
    # share no token with theirs (e.g. NIETC applications handle IBEW Local 48 intake).
    d = (sender_domain or "").lower()
    if any(d == p or d.endswith("." + p) for p in TRADE_INTAKE_PARTNER_DOMAINS):
        return True
    comp_tokens = [
        re.sub(r"[^a-z0-9]", "", w)
        for w in re.split(r"[\s/(),\-]+", (company or "").lower())
    ]
    comp_tokens = [t for t in comp_tokens if len(t) >= 5 and t not in GENERIC_COMPANY_TOKENS]
    hay = f"{sender_email} {sender_domain}".lower()
    return any(t in re.sub(r"[^a-z0-9]", "", hay) for t in comp_tokens)


def extract_text_body(msg: email.message.Message) -> str:
    plain_parts: List[str] = []
    html_parts: List[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            cdisp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in cdisp:
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        text = "\n".join(plain_parts)
    elif html_parts:
        raw_html = "\n".join(html_parts)
        raw_html = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
        raw_html = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", raw_html, flags=re.I)
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw_html))
    else:
        text = ""
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def get_configured_accounts() -> List[Dict[str, Any]]:
    accounts: List[Dict[str, Any]] = []
    seen_users: Set[str] = set()

    if DPAPIVault:
        try:
            vault = DPAPIVault()
            v_data = vault.load()
            email_vault = v_data.get("email", {})
            user = email_vault.get("smtp", {}).get("user", "")
            passwd = email_vault.get("smtp", {}).get("pass", "")
            if user and passwd and passwd != "[REDACTED_DPAPI_VAULT]":
                accounts.append({
                    "user": user,
                    "pass": passwd,
                    "host": email_vault.get("imap", {}).get("host", "imap.gmail.com"),
                    "port": int(email_vault.get("imap", {}).get("port", 993)),
                    "type": "primary",
                })
                seen_users.add(user.lower())
        except Exception:
            pass

    if EMAIL_CONFIG_PATH.exists():
        try:
            cfg = json.loads(EMAIL_CONFIG_PATH.read_text(encoding="utf-8"))
            user = cfg.get("smtp", {}).get("user", "")
            passwd = cfg.get("smtp", {}).get("pass", "")
            if user and passwd and user.lower() not in seen_users and passwd != "[REDACTED_DPAPI_VAULT]":
                accounts.append({
                    "user": user,
                    "pass": passwd,
                    "host": cfg.get("imap", {}).get("host", "imap.gmail.com"),
                    "port": int(cfg.get("imap", {}).get("port", 993)),
                    "type": "primary" if not accounts else "secondary",
                })
                seen_users.add(user.lower())

            for sec in cfg.get("secondary_accounts", []):
                sec_user = sec.get("user")
                sec_pass = sec.get("pass")
                if sec_user and sec_pass and sec_user.lower() not in seen_users and sec_pass != "[REDACTED_DPAPI_VAULT]":
                    accounts.append({
                        "user": sec_user,
                        "pass": sec_pass,
                        "host": sec.get("host", "imap.gmail.com"),
                        "port": int(sec.get("port", 993)),
                        "type": "secondary",
                    })
                    seen_users.add(sec_user.lower())
        except Exception:
            pass

    return accounts


def build_company_token_map(all_jobs: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    companies = sorted({j.get("company", "").strip() for j in all_jobs if j.get("company")})
    token_map: Dict[str, List[str]] = {}
    for comp in companies:
        low = comp.lower()
        toks: Set[str] = {low}
        for w in re.split(r"[\s/(),\-]+", low):
            w_clean = re.sub(r"[^a-z0-9]", "", w)
            if len(w_clean) >= 4 and w_clean not in (
                "jobs", "careers", "corp", "corporation", "inc", "llc",
                "local", "space", "global", "tech", "data", "group",
                "systems", "materials", "automation", "bioscience", "electric",
                "protection", "health", "intelligence", "oregon", "tool",
                "western", "states", "fire", "pacific", "national", "physical",
            ):
                toks.add(w_clean)
        for alias_key, alias_pats in COMPANY_DOMAIN_ALIASES.items():
            if alias_key in low:
                toks.update(alias_pats)
        token_map[comp] = sorted(toks, key=len, reverse=True)
    return token_map


def classify_email(
    headers: Dict[str, str],
    subject: str,
    sender: str,
    body_text: str = "",
    company: str = "",
) -> Tuple[str, List[str], bool]:
    reasons: List[str] = []
    norm_headers = {k.lower(): v for k, v in headers.items()}
    clean_sender = extract_clean_email(sender or norm_headers.get("from", ""))
    sender_local = clean_sender.split("@")[0] if "@" in clean_sender else clean_sender
    sender_domain = clean_sender.split("@")[1] if "@" in clean_sender else ""

    text = f"{subject}\n{body_text[:2500]}".strip()

    is_auto = False
    auto_sub = norm_headers.get("auto-submitted", "").strip().lower()
    if auto_sub and auto_sub != "no":
        is_auto = True
        reasons.append(f"Auto-Submitted: {auto_sub}")

    prec = norm_headers.get("precedence", "").strip().lower()
    if prec and PRECEDENCE_AUTO_REGEX.match(prec):
        is_auto = True
        reasons.append(f"Precedence: {prec}")

    if "list-unsubscribe" in norm_headers:
        is_auto = True
        reasons.append("List-Unsubscribe header")

    if NOREPLY_SENDER_REGEX.match(sender_local):
        is_auto = True
        reasons.append(f"Automated sender: {sender_local}")

    # 0. Delivery failures must be classified BEFORE any auto-ack/OTP logic and are
    #    exempt from the employer-domain blocklist. A bounced outreach email is a real
    #    operational event: it means the employer never received the message.
    if is_bounce_notification(clean_sender, subject, body_text, headers):
        reasons.append("Delivery failure / bounce notification (DSN)")
        return "BOUNCE", reasons, False

    # 1. Security / OTP / Account emails (must be checked before confirmations/rejections)
    if OTP_REGEX.search(subject) or (
        OTP_REGEX.search(body_text[:500]) and not AUTO_ACK_REGEX.search(text) and not INTERVIEW_REGEX.search(text)
    ):
        reasons.append("Security code / account authentication message")
        return "SECURITY_OTP", reasons, False

    # 2. Formal Offers
    if OFFER_REGEX.search(text):
        reasons.append("Matched formal employment offer keywords")
        return "OFFER", reasons, not is_auto

    # 3. Genuine Interviews / Scheduling Invites
    if INTERVIEW_REGEX.search(text):
        reasons.append("Matched live interview / scheduling invitation keywords")
        return "INTERVIEW", reasons, True if ("guide.co" in sender_domain or "calendly" in body_text.lower() or not is_auto) else False

    # 4. Technical Assessments / Reference Checks / Intake Questionnaires
    if ASSESSMENT_REGEX.search(text):
        reasons.append("Matched technical assessment / reference / questionnaire keywords")
        return "ASSESSMENT", reasons, not is_auto

    # 5. Rejections / Position Filled / App Cap
    if REJECTION_REGEX.search(text):
        reasons.append("Matched candidate rejection / non-selection / cap keywords")
        return "REJECTION", reasons, not is_auto

    # 6. Automated Confirmations
    if AUTO_ACK_REGEX.search(text):
        reasons.append("Application receipt / automated confirmation")
        return "CONFIRMATION", reasons, False

    # 7. Direct human replies from company / recruiter domains.
    #    Guarded: a reply only counts as a human recruiter contact when the sender is
    #    not spam/disposable/consumer mail AND is plausibly affiliated with the matched
    #    employer (or is a known ATS platform). This prevents random marketing mail that
    #    happens to match a job's timestamp from being scored as recruiter contact.
    if not is_auto and sender_domain and not is_low_trust_sender(clean_sender):
        if PROMO_SUBJECT_REGEX.search(subject or ""):
            reasons.append("Promotional/marketing subject line — not a recruiter contact")
        elif sender_belongs_to_company(clean_sender, sender_domain, company or ""):
            reasons.append("Direct human recruiter / talent communication")
            return "HUMAN_OUTREACH", reasons, True
        else:
            reasons.append(
                f"Sender {sender_domain} is not affiliated with '{company}' — ignored as recruiter contact"
            )
    elif is_low_trust_sender(clean_sender):
        reasons.append(f"Low-trust/spam sender ignored: {clean_sender}")

    reasons.append("Automated employer update / confirmation")
    return "CONFIRMATION", reasons, False


def _match_company_names(blob: str, company_token_map: Dict[str, List[str]]) -> List[str]:
    matched: List[str] = []
    for comp, toks in company_token_map.items():
        for t in toks:
            if len(t) < 3:
                continue
            if "@" in t or "." in t:
                if t in blob:
                    matched.append(comp)
                    break
            elif re.search(r"(?:^|[^a-z0-9])" + re.escape(t) + r"(?:$|[^a-z0-9])", blob):
                matched.append(comp)
                break
    return matched


def parse_email_dt(date_str: str) -> Optional[datetime]:
    if not date_str:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def parse_iso_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        clean = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def match_message_to_job(
    msg: Dict[str, Any],
    candidate_jobs: List[Dict[str, Any]],
) -> Optional[str]:
    """Match an employer message to the most exact job_id in candidate_jobs."""
    if not candidate_jobs:
        return None
    if len(candidate_jobs) == 1:
        return candidate_jobs[0]["job_id"]

    subj = msg.get("subject", "")
    body = msg.get("body", "")
    full_blob = f"{subj}\n{body}".lower()

    # 1. Exact Req Code match (e.g., R-96002, JR0284432, or Greenhouse numeric ID)
    req_matches = re.findall(r"\b(?:R-\d{4,6}|JR\d{6,8})\b", f"{subj}\n{body}", re.I)
    for rm in req_matches:
        rm_norm = rm.lower().replace("-", "_")
        for j in candidate_jobs:
            if rm_norm in j["job_id"].lower() or rm.lower() in (j.get("url") or "").lower() or rm.lower() in j.get("title", "").lower():
                return j["job_id"]

    # 2. Extract exact role substring from common ATS phrasing in subject or body
    role_phrases = []
    for pat in (
        r"(?:your application for(?: the)?|applying to(?: the)?|applying for(?: the)?|application for|position of|interest in(?: the)?|update on your)\s+([^\n.!?]{4,95}?)(?:\s+(?:position|role|opening|opportunity|at\s+[A-Z]|application)|\s*[.!?\n]|$)",
        r"Position:\s*([^\n]{4,90})",
    ):
        for m in re.finditer(pat, f"{subj}\n{body[:1500]}", re.I):
            rp = re.sub(r"\s+", " ", m.group(1)).strip(" ,:-()\"")
            if len(rp) >= 4:
                role_phrases.append(rp.lower())

    best_jid = None
    best_score = 0.0
    msg_dt = parse_email_dt(msg.get("date", ""))

    for j in candidate_jobs:
        title_l = re.sub(r"\s+", " ", j.get("title", "")).strip().lower()
        title_clean = re.sub(r"[^\w\s]", " ", title_l)
        title_words = [w for w in title_clean.split() if len(w) >= 3 and w not in ("the", "and", "for", "with", "engineer", "senior")]

        # Timestamp tie-breaker bonus (up to +1.0 for closest submission timestamp)
        ts_bonus = 0.0
        if msg_dt:
            sub_dt = parse_iso_dt(j.get("submitted_at") or j.get("updated_at"))
            if sub_dt:
                diff_sec = abs((msg_dt - sub_dt).total_seconds())
                ts_bonus = 1.0 / (1.0 + diff_sec / 60.0)

        # Exact full title substring in subject or body
        if title_l and title_l in full_blob:
            score = 100.0 + len(title_l) + ts_bonus
            if score > best_score:
                best_score = score
                best_jid = j["job_id"]
            continue

        # Extracted role phrase comparison
        for rp in role_phrases:
            if rp == title_l:
                score = 95.0 + ts_bonus
            elif rp in title_l or title_l in rp:
                score = 70.0 + min(len(rp), len(title_l)) * 0.1 + ts_bonus
            else:
                rp_words = set(re.sub(r"[^\w\s]", " ", rp).split())
                t_all_words = set(title_clean.split())
                overlap = len(rp_words & t_all_words)
                union = len(rp_words | t_all_words) or 1
                score = (overlap / union) * 50.0 + ts_bonus
            if score > best_score and score >= 25.0:
                best_score = score
                best_jid = j["job_id"]

        # Token overlap in subject/first 600 chars of body
        if title_words:
            head_blob = f"{subj}\n{body[:600]}".lower()
            hits = sum(1 for w in title_words if w in head_blob)
            ratio = hits / len(title_words)
            if ratio >= 0.75:
                score = 30.0 + hits * 3.0 + ratio * 10.0 + ts_bonus
                if score > best_score:
                    best_score = score
                    best_jid = j["job_id"]

    if best_jid:
        return best_jid

    # 3. Fallback for generic company confirmations (OpenAI, Figure AI, Oklo, Tenstorrent, etc.):
    # Pick job whose submitted_at timestamp is closest to email Date!
    if msg_dt:
        closest_jid = None
        min_diff = float("inf")
        for j in candidate_jobs:
            sub_dt = parse_iso_dt(j.get("submitted_at") or j.get("updated_at"))
            if sub_dt:
                diff = abs((msg_dt - sub_dt).total_seconds())
                if diff < min_diff:
                    min_diff = diff
                    closest_jid = j["job_id"]
        if closest_jid:
            return closest_jid

    return candidate_jobs[0]["job_id"]


def scan_mailbox_for_account(
    account: Dict[str, Any],
    company_token_map: Dict[str, List[str]],
    days: int = 31,
    batch_size: int = 150,
) -> Tuple[List[Dict[str, Any]], int]:
    user = account["user"]
    passwd = account["pass"]
    host = account.get("host", "imap.gmail.com")
    port = account.get("port", 993)

    messages: List[Dict[str, Any]] = []
    evaluated_count = 0

    try:
        mail = imaplib.IMAP4_SSL(host, port, timeout=30)
        mail.login(user, passwd)
    except Exception as e:
        sys.stderr.write(f"[forensic_scanner] IMAP login failed for {user}: {e}\n")
        return [], 0

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%d-%b-%Y")
    folders = ['"[Gmail]/All Mail"', '"[Gmail]/Spam"', '"[Gmail]/Trash"']

    ats_indicators = (
        "greenhouse", "lever.co", "ashbyhq", "myworkday", "icims", "smartrecruiters",
        "rippling", "jobvite", "gem.com", "calendly", "goodtime.io", "guide.co",
        "hackerrank", "codesignal", "hirevue", "karat", "testgorilla", "coderpad",
        "applytojob", "applicantemails", "obrajobs", "paylocity", "tal.net",
        "recruiting", "talent", "application", "interview",
    )

    for folder in folders:
        try:
            status, _ = mail.select(folder, readonly=True)
            if status != "OK":
                continue

            res, data = mail.search(None, f'(SINCE "{cutoff_date}")')
            if res != "OK" or not data or not data[0]:
                continue

            ids = data[0].split()
            if not ids:
                continue
            evaluated_count += len(ids)

            suspects: List[Dict[str, Any]] = []
            for i in range(0, len(ids), batch_size):
                chunk = ids[i : i + batch_size]
                chunk_str = b",".join(chunk)
                fetch_res, fetch_data = mail.fetch(
                    chunk_str,
                    "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM TO REPLY-TO SENDER DATE MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED PRECEDENCE LIST-UNSUBSCRIBE)])",
                )
                if fetch_res != "OK" or not fetch_data:
                    continue

                for item in fetch_data:
                    if not isinstance(item, tuple) or len(item) < 2:
                        continue
                    seq_num = item[0].split()[0].decode("ascii", errors="ignore")
                    raw_header = item[1]
                    try:
                        hdr_msg = email.message_from_bytes(raw_header)
                        headers = {k: decode_mime(v) for k, v in hdr_msg.items()}
                        subj = decode_mime(hdr_msg.get("Subject", ""))
                        sender = decode_mime(hdr_msg.get("From", ""))
                        sender_email = extract_clean_email(sender)
                        date_str = decode_mime(hdr_msg.get("Date", ""))

                        if any(s in sender_email for s in ("timothyroessel", "roesseltimothy", "timothyrosell", "gsxrrwolf")):
                            continue
                        # Bounce/DSN notices are exempt from every noise filter below:
                        # a delivery failure is a real outreach outcome we must record.
                        if is_bounce_notification(sender_email, subj, "", headers):
                            suspects.append({
                                "seqNum": seq_num,
                                "account": user,
                                "folder": folder.replace('"', ""),
                                "subject": subj,
                                "from": sender,
                                "fromEmail": sender_email,
                                "replyTo": decode_mime(hdr_msg.get("Reply-To", "")),
                                "replyToEmail": extract_clean_email(decode_mime(hdr_msg.get("Reply-To", ""))),
                                "date": date_str,
                                "messageId": decode_mime(hdr_msg.get("Message-ID", "")),
                                "inReplyTo": decode_mime(hdr_msg.get("In-Reply-To", "")),
                                "references": decode_mime(hdr_msg.get("References", "")),
                                "headers": headers,
                                "matchedCompanies": [],
                                "body": "",
                                "isBounce": True,
                            })
                            continue
                        if sender_email in MARKETING_EXACT_SENDERS:
                            continue
                        if any(nd in sender_email for nd in NON_EMPLOYER_DOMAINS):
                            continue

                        blob = f"{subj} {sender} {sender_email}".lower()
                        matched_comps = _match_company_names(blob, company_token_map)
                        ats_hit = any(ind in blob for ind in ats_indicators)

                        is_auto_hdr = bool(
                            hdr_msg.get("Auto-Submitted")
                            or hdr_msg.get("List-Unsubscribe")
                            or (hdr_msg.get("Precedence") or "").lower() in ("bulk", "list", "junk")
                        )
                        is_direct_human = (not is_auto_hdr) and not NOREPLY_SENDER_REGEX.match(
                            sender_email.split("@")[0] if "@" in sender_email else sender_email
                        )

                        if matched_comps or ats_hit or (is_direct_human and re.search(r"\b(job|role|position|career|hiring|recruit|resume|candidate|interview|application|applied|apprentice|trade)\b", blob)):
                            suspects.append({
                                "seqNum": seq_num,
                                "account": user,
                                "folder": folder.replace('"', ""),
                                "subject": subj,
                                "from": sender,
                                "fromEmail": sender_email,
                                "replyTo": decode_mime(hdr_msg.get("Reply-To", "")),
                                "replyToEmail": extract_clean_email(decode_mime(hdr_msg.get("Reply-To", ""))),
                                "date": date_str,
                                "messageId": decode_mime(hdr_msg.get("Message-ID", "")),
                                "inReplyTo": decode_mime(hdr_msg.get("In-Reply-To", "")),
                                "references": decode_mime(hdr_msg.get("References", "")),
                                "headers": headers,
                                "matchedCompanies": matched_comps,
                                "body": "",
                            })
                    except Exception:
                        pass

            # Fetch full decoded body for all employer/ATS/candidate suspects
            if suspects:
                for idx_m in range(0, len(suspects), 25):
                    sub_chunk = suspects[idx_m : idx_m + 25]
                    c_bytes = ",".join(m["seqNum"] for m in sub_chunk).encode("ascii")
                    seq_to_msg = {m["seqNum"]: m for m in sub_chunk}
                    try:
                        f_res, f_data = mail.fetch(c_bytes, "(BODY.PEEK[])")
                        if f_res == "OK" and f_data:
                            for item in f_data:
                                if isinstance(item, tuple) and len(item) >= 2:
                                    s_id = item[0].split()[0].decode("ascii", errors="ignore")
                                    if s_id in seq_to_msg:
                                        full_msg = email.message_from_bytes(item[1])
                                        seq_to_msg[s_id]["body"] = extract_text_body(full_msg)[:4000]
                    except Exception:
                        pass

            messages.extend(suspects)
        except Exception as e:
            sys.stderr.write(f"[forensic_scanner] Folder {folder} scan error for {user}: {e}\n")

    try:
        mail.logout()
    except Exception:
        pass

    return messages, evaluated_count


def run_forensic_analysis(days: int = 31) -> Dict[str, Any]:
    t_start = time.time()

    if not DB_PATH.exists():
        return {"ok": False, "error": f"Database not found at {DB_PATH}"}

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM jobs ORDER BY submitted_at DESC, first_seen_at DESC")
    all_jobs = [dict(r) for r in c.fetchall()]
    submitted_jobs = [
        j for j in all_jobs
        if j.get("status") in ("submitted", "archived_confirmed", "replied", "following_up", "interviewing", "offered", "rejected")
    ]
    conn.close()

    company_token_map = build_company_token_map(all_jobs)
    accounts = get_configured_accounts()

    all_raw_messages: List[Dict[str, Any]] = []
    scanned_accounts: List[Dict[str, Any]] = []
    total_evaluated = 0

    for acc in accounts:
        acc_user = acc["user"]
        raw_msgs, eval_cnt = scan_mailbox_for_account(acc, company_token_map=company_token_map, days=days)
        total_evaluated += eval_cnt
        scanned_accounts.append({
            "user": acc_user,
            "type": acc["type"],
            "status": "scanned",
            "evaluatedMessages": eval_cnt,
            "flaggedMessages": len(raw_msgs),
        })
        all_raw_messages.extend(raw_msgs)

    # Deduplicate same Message-ID across folders/aliases if needed
    seen_msg_keys: Set[str] = set()
    deduped_messages: List[Dict[str, Any]] = []
    for m in all_raw_messages:
        mkey = f"{m['account']}|{m.get('messageId') or m['subject']}|{m['date']}"
        if mkey in seen_msg_keys:
            continue
        seen_msg_keys.add(mkey)
        deduped_messages.append(m)

    # Classify & correlate every employer message
    job_communications: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    unmatched_events: List[Dict[str, Any]] = []
    classified_messages: List[Dict[str, Any]] = []
    # Undelivered outreach is its own ledger: these bounces frequently belong to standalone
    # outreach threads (e.g. trade-intake enquiries) whose job_id is not an application row,
    # so they must never be dropped just because they fail to resolve to a submitted job.
    outreach_bounces: List[Dict[str, Any]] = []

    # Index submitted jobs by company
    jobs_by_comp: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for j in submitted_jobs:
        jobs_by_comp[j.get("company", "")].append(j)

    # Index for attributing bounces by failed-recipient address
    try:
        c2 = conn.cursor()
        c2.execute("SELECT job_id, recipient_email, company_domain FROM outreach")
        outreach_rows = [dict(r) for r in c2.fetchall()]
    except Exception:
        outreach_rows = []
    outreach_recipient_index = build_outreach_recipient_index(all_jobs, outreach_rows)
    job_company_by_id = {j["job_id"]: j.get("company", "") for j in all_jobs}

    for msg in deduped_messages:
        subj = msg["subject"]
        body = msg.get("body", "")
        sender_email = msg.get("fromEmail", "")

        # Skip known consumer noise triggered only by generic keywords
        if any(x in sender_email for x in ("marketing@", "newsletter", "digest", "promo@", "failed-payments")):
            continue

        # Bounces are attributed by the FAILED RECIPIENT address, not by company name.
        if msg.get("isBounce") or is_bounce_notification(sender_email, subj, body, msg.get("headers")):
            failed = extract_failed_recipients(f"{subj}\n{body}")
            bounce_jid = _job_for_recipient(failed, outreach_recipient_index)
            msg["kind"] = "BOUNCE"
            msg["reasons"] = [f"Delivery failure for {', '.join(failed) or 'unknown recipient'}"]
            msg["isHuman"] = False
            msg["failedRecipients"] = failed
            msg["matchedJobId"] = bounce_jid
            msg["matchedCompanies"] = [job_company_by_id.get(bounce_jid, "")] if bounce_jid else []
            outreach_bounces.append({
                "date": msg["date"],
                "account": msg["account"],
                "failedRecipients": failed,
                "matchedJobId": bounce_jid,
                "subject": subj,
                "snippet": re.sub(r"\s+", " ", body)[:300],
            })
            if bounce_jid:
                classified_messages.append(msg)
                job_communications[bounce_jid].append(msg)
            continue
        kind, reasons, is_human = classify_email(
            headers=msg["headers"],
            subject=subj,
            sender=msg["from"],
            body_text=body,
        )

        # Skip pure OTP / verification / deactivation noise from job communication counts
        if kind == "SECURITY_OTP":
            continue

        # Determine matched companies (header match or body check)
        matched_comps = list(msg.get("matchedCompanies") or [])
        if not matched_comps:
            matched_comps = _match_company_names(f"{subj}\n{body[:1000]}".lower(), company_token_map)

        # Resolve company jobs (check company groups like "Anduril Industries" + "Anduril Industries Jobs")
        candidate_jobs: List[Dict[str, Any]] = []
        seen_jids: Set[str] = set()
        for mc in matched_comps:
            for j in jobs_by_comp.get(mc, []):
                if j["job_id"] not in seen_jids:
                    candidate_jobs.append(j)
                    seen_jids.add(j["job_id"])

        matched_jid = match_message_to_job(msg, candidate_jobs) if candidate_jobs else None

        # Re-classify with the resolved employer name so the HUMAN_OUTREACH guard can
        # verify sender affiliation. First pass runs company-unaware (safe default).
        resolved_company = ""
        if matched_jid:
            for j in candidate_jobs:
                if j["job_id"] == matched_jid:
                    resolved_company = j.get("company", "")
                    break
        elif matched_comps:
            resolved_company = matched_comps[0]
        if resolved_company:
            kind, reasons, is_human = classify_email(
                headers=msg["headers"],
                subject=subj,
                sender=msg["from"],
                body_text=body,
                company=resolved_company,
            )

        msg["matchedJobId"] = matched_jid
        msg["matchedCompanies"] = matched_comps
        msg["kind"] = kind
        msg["reasons"] = reasons
        msg["isHuman"] = is_human

        if matched_jid:
            classified_messages.append(msg)
            job_communications[matched_jid].append(msg)
        elif matched_comps or kind in ("OFFER", "INTERVIEW", "ASSESSMENT", "REJECTION", "HUMAN_OUTREACH"):
            # Important! Catch events for closed/external/untracked applications (e.g. Cascadia Health references, Columbia, etc.)
            unmatched_events.append({
                "account": msg["account"],
                "folder": msg.get("folder"),
                "date": msg["date"],
                "from": msg["from"],
                "subject": subj,
                "kind": kind,
                "matchedCompanies": matched_comps,
                "snippet": re.sub(r"\s+", " ", body)[:320],
            })

    now = datetime.now(timezone.utc)
    job_statuses: List[Dict[str, Any]] = []
    company_rollup: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"submitted": 0, "interviews": 0, "assessments": 0, "humanOutreach": 0, "confirmations": 0, "rejections": 0, "radioSilence": 0, "bounces": 0}
    )

    kpis = {
        "totalSubmitted": len(submitted_jobs),
        "totalCommunicated": 0,
        "totalFollowedUpHuman": 0,
        "totalRadioSilence": 0,
        "totalOffers": 0,
        "totalInterviews": 0,
        "totalAssessments": 0,
        "totalConfirmations": 0,
        "totalRejections": 0,
        "staleOver14Days": 0,
        "churningActive": 0,
        "totalBounces": 0,
    }

    for job in submitted_jobs:
        jid = job["job_id"]
        company = job.get("company", "Unknown")
        title = job.get("title", "Unknown")
        sub_at_raw = job.get("submitted_at") or job.get("updated_at") or job.get("first_seen_at")

        days_applied = 0
        formatted_sub_date = "Unknown"
        sub_dt = parse_iso_dt(sub_at_raw)
        if sub_dt:
            days_applied = max(0, (now - sub_dt).days)
            formatted_sub_date = sub_dt.strftime("%Y-%m-%d")

        comms = job_communications.get(jid, [])
        has_communicated = len(comms) > 0

        human_replies = [c for c in comms if c.get("isHuman")]
        offers = [c for c in comms if c.get("kind") == "OFFER"]
        interviews = [c for c in comms if c.get("kind") == "INTERVIEW"]
        assessments = [c for c in comms if c.get("kind") == "ASSESSMENT"]
        rejections = [c for c in comms if c.get("kind") == "REJECTION"]
        confirmations = [c for c in comms if c.get("kind") == "CONFIRMATION"]
        bounces = [c for c in comms if c.get("kind") == "BOUNCE"]

        # Normalize company name for rollup
        comp_group = company.replace(" Jobs", "").replace(" Careers", "").strip()
        company_rollup[comp_group]["submitted"] += 1

        if offers:
            current_status = "OFFER_EXTENDED"
            recommended_action = "IMMEDIATE ACTION: Review offer terms & compensation"
            kpis["totalOffers"] += 1
        elif interviews:
            current_status = "INTERVIEW_INVITE"
            recommended_action = "ACTION REQUIRED: Confirm availability / schedule interview"
            kpis["totalInterviews"] += 1
            company_rollup[comp_group]["interviews"] += 1
        elif assessments:
            current_status = "ASSESSMENT_PENDING"
            recommended_action = "ACTION REQUIRED: Complete technical assessment / references"
            kpis["totalAssessments"] += 1
            company_rollup[comp_group]["assessments"] += 1
        elif rejections:
            current_status = "REJECTED"
            recommended_action = "Archive mission / Log learnings"
            kpis["totalRejections"] += 1
            company_rollup[comp_group]["rejections"] += 1
        elif human_replies:
            current_status = "RECRUITER_CONTACT"
            recommended_action = "Review recruiter note & prepare response"
            kpis["totalFollowedUpHuman"] += 1
            company_rollup[comp_group]["humanOutreach"] += 1
        elif confirmations:
            current_status = "APPLICATION_CONFIRMED"
            kpis["totalConfirmations"] += 1
            company_rollup[comp_group]["confirmations"] += 1
            if days_applied >= 14:
                recommended_action = "Touch 2 follow-up due (14+ days silence)"
            elif days_applied >= 5:
                recommended_action = "Touch 1 cadence check"
            else:
                recommended_action = "Active review window (1-5 days)"
        else:
            current_status = "RADIO_SILENCE"
            kpis["totalRadioSilence"] += 1
            company_rollup[comp_group]["radioSilence"] += 1
            if days_applied >= 14:
                recommended_action = "Stale / Outreach touchpoint recommended"
            else:
                recommended_action = "Awaiting employer first touch"

        if has_communicated:
            kpis["totalCommunicated"] += 1

        # A bounce means the employer never received our outreach: surface it loudly and
        # let it drive the status/action rather than being hidden behind a generic label.
        if bounces:
            kpis["totalBounces"] += 1
            company_rollup[comp_group]["bounces"] += 1
            if current_status in ("RADIO_SILENCE", "APPLICATION_CONFIRMED", "RECRUITER_CONTACT"):
                current_status = "OUTREACH_BOUNCED"
                recommended_action = (
                    "ACTION REQUIRED: Outreach bounced — verify employer address and re-send via a valid channel"
                )

        # Most recent activity for this job = latest of (application, any message).
        # Computed before the staleness test so "stale" reflects real silence, not age.
        last_act_dt = sub_dt
        for c in comms:
            cdt = parse_email_dt(c.get("date", ""))
            if cdt and (last_act_dt is None or cdt > last_act_dt):
                last_act_dt = cdt
        if last_act_dt:
            days_since_activity = max(0, (now - last_act_dt).days)
            last_activity_date = last_act_dt.strftime("%Y-%m-%d")
        else:
            days_since_activity = days_applied
            last_activity_date = formatted_sub_date

        if days_since_activity >= 14 and current_status not in ("OFFER_EXTENDED", "REJECTED"):
            kpis["staleOver14Days"] += 1
        elif current_status in ("APPLICATION_CONFIRMED", "RADIO_SILENCE", "RECRUITER_CONTACT"):
            kpis["churningActive"] += 1

        last_contact_date = "None"
        if comms:
            # Prefer latest communication date
            sorted_comms = sorted(comms, key=lambda x: parse_email_dt(x.get("date", "")) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
            last_contact_date = sorted_comms[0].get("date", "Recent")
            comms = sorted_comms

        job_statuses.append({
            "jobId": jid,
            "company": company,
            "title": title,
            "appliedDate": formatted_sub_date,
            "daysElapsed": days_applied,
            # Days since the most recent event for THIS job (application or any message).
            # daysElapsed alone is misleading for action items: a job applied 14 days ago
            # with an interview invite yesterday is 1 day into its window, not "stale 14d".
            "daysSinceLastActivity": days_since_activity,
            "lastActivityDate": last_activity_date,
            "hasCommunicated": has_communicated,
            "communicationCount": len(comms),
            "humanFollowUpCount": len(human_replies),
            "status": current_status,
            "recommendedAction": recommended_action,
            "lastContact": last_contact_date,
            "messages": [
                {
                    "account": c["account"],
                    "subject": c["subject"],
                    "from": c["from"],
                    "date": c["date"],
                    "kind": c["kind"],
                    "folder": c.get("folder"),
                    "reasons": c["reasons"],
                    "failedRecipients": c.get("failedRecipients") or [],
                    "fromEmail": c.get("fromEmail", ""),
                    "replyTo": c.get("replyTo") or "",
                    "replyToEmail": c.get("replyToEmail") or "",
                    # 900 chars: long enough to retain stated dates/times and interviewers.
                    # At 260 the appointment details were being truncated away.
                    "snippet": re.sub(r"\s+", " ", c.get("body", ""))[:900],
                }
                for c in comms
            ],
            "bounceCount": len(bounces),
        })

    priority_order = {
        "OFFER_EXTENDED": 0,
        "INTERVIEW_INVITE": 1,
        "ASSESSMENT_PENDING": 2,
        "OUTREACH_BOUNCED": 3,
        "RECRUITER_CONTACT": 4,
        "APPLICATION_CONFIRMED": 5,
        "RADIO_SILENCE": 6,
        "REJECTED": 7,
    }
    job_statuses.sort(key=lambda x: (priority_order.get(x["status"], 99), -x["daysElapsed"]))

    elapsed_sec = round(time.time() - t_start, 2)

    # Report undelivered outreach across BOTH sources: bounces attached to a submitted
    # application and bounces belonging to standalone outreach threads.
    kpis["totalBounces"] = len(outreach_bounces)
    kpis["bouncesOnApplications"] = sum(1 for b in outreach_bounces if b.get("matchedJobId"))
    kpis["bouncesStandalone"] = len(outreach_bounces) - kpis["bouncesOnApplications"]

    result = {
        "ok": True,
        "scanTimestamp": datetime.now(timezone.utc).isoformat(),
        "elapsedSeconds": elapsed_sec,
        "daysLookback": days,
        "accountsScanned": scanned_accounts,
        "totalMessagesEvaluated": total_evaluated,
        "totalMatchedMessages": len(classified_messages),
        "kpis": kpis,
        "companySummary": dict(sorted(company_rollup.items(), key=lambda x: -x[1]["submitted"])),
        "unmatchedEvents": unmatched_events,
        "outreachBounces": outreach_bounces,
        "jobs": job_statuses,
    }

    try:
        FORENSIC_STATUS_PATH.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        sys.stderr.write(f"[forensic_scanner] Failed writing forensic_status.json: {e}\n")

    return result


def main():
    parser = argparse.ArgumentParser(description="FLASHPOINT Forensic Email Radar Scanner")
    parser.add_argument("--days", type=int, default=31, help="Lookback window in days (default: 31)")
    parser.add_argument("--json", action="store_true", help="Output raw JSON payload")
    args = parser.parse_args()

    result = run_forensic_analysis(days=args.days)
    json_str = json.dumps(result, ensure_ascii=False)
    print(f"@@FORENSIC_RESULT@@{json_str}")


if __name__ == "__main__":
    main()
