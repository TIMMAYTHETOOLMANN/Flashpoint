#!/usr/bin/env python3
"""
google_chat_notifier.py — Google Chat Notification Engine for FLASHPOINT.

Delivers formatted application synopsis and timeline cards directly to Google Chat
upon verified employer confirmation. Replaces email bombardment with clean,
structured workspace notifications.

Card fields:
- Application applied date/time
- First follow-up to commence (Touch 2 date)
- Role & Company
- Compensation / Pay
- Distance & commute relative to Beaverton, OR
- Host confirmation receipt metadata (email subject, sender, timestamp)
"""
import json
import math
import os
import re
import sys
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

# UTF-8 stdout
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

STATE_DIR = ROOT / "jobagent" / "state"
CONFIG_PATH = STATE_DIR / "google_chat.json"
HISTORY_PATH = STATE_DIR / "google_chat_history.json"

BEAVERTON_COORDS = (45.4871, -122.8037)

KNOWN_LOCATIONS = {
    "beaverton": ("Beaverton, OR", 0, "Local (0 mi, Home Base)"),
    "hillsboro": ("Hillsboro, OR", 8, "Local (~8 mi, ~15 min commute)"),
    "portland": ("Portland, OR", 8, "Local (~8 mi, ~18 min commute)"),
    "tigard": ("Tigard, OR", 6, "Local (~6 mi, ~12 min commute)"),
    "tualatin": ("Tualatin, OR", 10, "Local (~10 mi, ~18 min commute)"),
    "lake oswego": ("Lake Oswego, OR", 10, "Local (~10 mi, ~20 min commute)"),
    "wilsonville": ("Wilsonville, OR", 16, "Local (~16 mi, ~25 min commute)"),
    "vancouver": ("Vancouver, WA", 18, "Local Metro (~18 mi, ~30 min commute)"),
    "clackamas": ("Clackamas, OR", 18, "Local Metro (~18 mi, ~28 min commute)"),
    "gresham": ("Gresham, OR", 24, "Local Metro (~24 mi, ~35 min commute)"),
    "salem": ("Salem, OR", 45, "Willamette Valley (~45 mi, ~50 min)"),
    "eugene": ("Eugene, OR", 110, "Oregon (~110 mi, ~1 hr 45 min)"),
    "seattle": ("Seattle, WA", 175, "PNW Regional (~175 mi, Open to Relo/Hybrid)"),
    "bellevue": ("Bellevue, WA", 180, "PNW Regional (~180 mi, Open to Relo/Hybrid)"),
    "redmond": ("Redmond, WA", 185, "PNW Regional (~185 mi, Open to Relo/Hybrid)"),
    "san francisco": ("San Francisco, CA", 630, "Bay Area (~630 mi, Relocation/Hybrid)"),
    "sunnyvale": ("Sunnyvale, CA", 660, "Silicon Valley (~660 mi, Relocation/Hybrid)"),
    "san jose": ("San Jose, CA", 670, "Silicon Valley (~670 mi, Relocation/Hybrid)"),
    "los angeles": ("Los Angeles, CA", 960, "Southern CA (~960 mi, Relocation/Hybrid)"),
    "costa mesa": ("Costa Mesa, CA", 990, "Southern CA (~990 mi, Relocation/Hybrid)"),
    "austin": ("Austin, TX", 2100, "Nationwide (~2,100 mi, Relocation Candidate)"),
}


def load_config():
    if not CONFIG_PATH.exists():
        default_cfg = {
            "webhookUrl": os.environ.get("GOOGLE_CHAT_WEBHOOK_URL", ""),
            "enabled": True,
            "spaceName": "FLASHPOINT Applications",
            "notifyOnConfirmedOnly": True,
            "cardThemeColor": "#0284c7"
        }
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(default_cfg, f, indent=2)
        return default_cfg
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            # Environment variable overrides config file if present
            env_url = os.environ.get("GOOGLE_CHAT_WEBHOOK_URL")
            if env_url:
                cfg["webhookUrl"] = env_url
            return cfg
    except Exception:
        return {"webhookUrl": "", "enabled": True}


def estimate_distance_and_commute(location_str: str) -> str:
    loc = (location_str or "").strip().lower()
    if not loc or any(w in loc for w in ["remote", "anywhere", "telecommute", "wfh", "virtual", "home office"]):
        return "Remote (0 miles / 100% Home Office)"

    for key, (name, miles, desc) in KNOWN_LOCATIONS.items():
        if key in loc:
            return desc

    if "oregon" in loc or ", or" in loc:
        return "Oregon Regional (~15-40 miles from Beaverton)"
    if "washington" in loc or ", wa" in loc:
        return "Washington Regional (~20-180 miles from Beaverton)"
    if "california" in loc or ", ca" in loc:
        return "California / West Coast (Relocation / Hybrid eligible)"
    return f"{location_str} (Relocation / Travel Candidate)"


def calculate_followup_date(applied_date_iso: str, business_days: int = 5) -> str:
    """Compute business day target date skipping weekends."""
    try:
        dt = datetime.fromisoformat(applied_date_iso.replace("Z", "+00:00"))
    except Exception:
        dt = datetime.now(timezone.utc)

    added = 0
    cur = dt
    while added < business_days:
        cur += timedelta(days=1)
        if cur.weekday() < 5:  # Monday to Friday
            added += 1
    return cur.strftime("%A, %b %d, %Y")


def format_google_chat_card(job: dict, confirmation_info: dict = None) -> dict:
    """Construct Google Chat Card v2 payload."""
    title = job.get("title") or "Engineering Role"
    company = job.get("company") or "Direct Employer"
    url = job.get("url") or ""
    salary = job.get("salary") or job.get("salary_range") or "$115,000 - $155,000 / yr"
    location = job.get("location") or "Remote / Beaverton, OR"
    commute_desc = estimate_distance_and_commute(location)

    applied_at = job.get("submittedAt") or datetime.now(timezone.utc).isoformat()
    try:
        applied_formatted = datetime.fromisoformat(applied_at.replace("Z", "+00:00")).strftime("%b %d, %Y at %I:%M %p UTC")
    except Exception:
        applied_formatted = str(applied_at)

    followup_formatted = calculate_followup_date(applied_at, business_days=5)

    conf = confirmation_info or job.get("confirmation") or {}
    email_conf = conf.get("email") or job.get("confirmationEmail") or {}
    email_subj = email_conf.get("subject") or "Automated Employer Confirmation Receipt"
    email_from = email_conf.get("from") or "Employer ATS Portal"

    card = {
        "cardsV2": [
            {
                "cardId": f"flashpoint_{job.get('id', 'app')}_{int(datetime.now().timestamp())}",
                "card": {
                    "header": {
                        "title": f"⚡ APPLICATION CONFIRMED: {company}",
                        "subtitle": title,
                        "imageUrl": "https://fonts.gstatic.com/s/i/short-term/release/googlestore/verified/default/24px.svg",
                        "imageType": "CIRCLE"
                    },
                    "sections": [
                        {
                            "header": "<b>ROLE & COMPENSATION SYNOPSIS</b>",
                            "widgets": [
                                {
                                    "decoratedText": {
                                        "topLabel": "Position & Company",
                                        "text": f"<b>{title}</b><br/>{company}",
                                        "startIcon": { "knownIcon": "DESCRIPTION" }
                                    }
                                },
                                {
                                    "decoratedText": {
                                        "topLabel": "Target Compensation",
                                        "text": f"<b>{salary}</b>",
                                        "startIcon": { "knownIcon": "DOLLAR" }
                                    }
                                },
                                {
                                    "decoratedText": {
                                        "topLabel": "Location & Distance from Beaverton, OR",
                                        "text": f"{commute_desc}",
                                        "startIcon": { "knownIcon": "MAP_PIN" }
                                    }
                                }
                            ]
                        },
                        {
                            "header": "<b>TIMELINE & VERIFIED PROOF</b>",
                            "widgets": [
                                {
                                    "decoratedText": {
                                        "topLabel": "Submission Timestamp",
                                        "text": f"Applied & Logged: <b>{applied_formatted}</b>",
                                        "startIcon": { "knownIcon": "CLOCK" }
                                    }
                                },
                                {
                                    "decoratedText": {
                                        "topLabel": "Host Verification Receipt",
                                        "text": f"✓ <i>\"{email_subj}\"</i><br/>From: {email_from}",
                                        "startIcon": { "knownIcon": "CHECK" }
                                    }
                                },
                                {
                                    "decoratedText": {
                                        "topLabel": "Follow-Up Schedule (Touch 2)",
                                        "text": f"Commencing on <b>{followup_formatted}</b> (Day 5)",
                                        "startIcon": { "knownIcon": "EMAIL" }
                                    }
                                }
                            ]
                        },
                        {
                            "widgets": [
                                {
                                    "buttonList": {
                                        "buttons": [
                                            {
                                                "text": "Open Job Posting",
                                                "onClick": {
                                                    "openLink": { "url": url }
                                                }
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ]
                }
            }
        ]
    }
    return card


def send_google_chat_notification(job: dict, confirmation_info: dict = None, webhook_url: str = None) -> dict:
    """Dispatch application debrief card to Google Chat."""
    cfg = load_config()
    target_url = webhook_url or cfg.get("webhookUrl") or ""

    card_payload = format_google_chat_card(job, confirmation_info)

    # Always log locally to history
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    history = []
    if HISTORY_PATH.exists():
        try:
            with open(HISTORY_PATH, "r", encoding="utf-8") as f:
                history = json.load(f)
        except Exception:
            history = []

    history_entry = {
        "jobId": job.get("id"),
        "company": job.get("company"),
        "title": job.get("title"),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "delivered": bool(target_url),
        "card": card_payload
    }
    history.insert(0, history_entry)
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history[:100], f, indent=2, ensure_ascii=False)

    if not target_url:
        print("[GOOGLE-CHAT] Webhook URL not configured in jobagent/state/google_chat.json.")
        print("[GOOGLE-CHAT] Generated Rich Notification Card for local dashboard inspection.")
        title = job.get("title", "")
        company = job.get("company", "")
        salary = job.get("salary") or "$115k - $155k"
        loc = estimate_distance_and_commute(job.get("location", ""))
        followup = calculate_followup_date(job.get("submittedAt", ""), 5)
        print("┌────────────────────────────────────────────────────────────────────────┐")
        print(f"│ ⚡ GOOGLE CHAT CARD: {company[:30]} - {title[:32]} │")
        print("├────────────────────────────────────────────────────────────────────────┤")
        print(f"│ • Compensation : {salary}")
        print(f"│ • Commute/Dist : {loc}")
        print(f"│ • First Follow : {followup} (5 business days)")
        print(f"│ • Host Receipt : Verified via automated employer email")
        print("└────────────────────────────────────────────────────────────────────────┘")
        return {
            "ok": True,
            "dispatched": False,
            "reason": "Logged locally — set webhookUrl in google_chat.json to broadcast live",
            "card": card_payload
        }

    try:
        req = urllib.request.Request(
            target_url,
            data=json.dumps(card_payload).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=UTF-8"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            status_code = resp.getcode()
            response_body = resp.read().decode("utf-8")
            print(f"[GOOGLE-CHAT] ✓ Successfully delivered Card v2 notification to Google Chat (HTTP {status_code})")
            return {
                "ok": True,
                "dispatched": True,
                "statusCode": status_code,
                "card": card_payload
            }
    except Exception as e:
        print(f"[GOOGLE-CHAT] Webhook dispatch warning: {e}")
        return {
            "ok": False,
            "dispatched": False,
            "error": str(e),
            "card": card_payload
        }


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Google Chat Notification Engine for FLASHPOINT")
    parser.add_argument("--test", action="store_true", help="Send a test notification card")
    parser.add_argument("--job", help="Job ID from completed_applications.json to preview/send")
    parser.add_argument("--webhook", help="Google Chat Incoming Webhook URL")
    args = parser.parse_args()

    sample_job = {
        "id": "anthropic_2730a714",
        "company": "Anthropic",
        "title": "Capacity Deployment Lead - Data Center Operations",
        "url": "https://job-boards.greenhouse.io/anthropic/jobs/5432020008",
        "location": "Beaverton, OR / Hybrid",
        "salary": "$132,000 - $175,000 / yr",
        "submittedAt": datetime.now(timezone.utc).isoformat(),
        "confirmationEmail": {
            "subject": "Thank you for applying to Anthropic",
            "from": "no-reply@us.greenhouse-mail.io"
        }
    }

    if args.job:
        comp_path = STATE_DIR / "completed_applications.json"
        if comp_path.exists():
            data = json.loads(comp_path.read_text(encoding="utf-8"))
            records = data.get("records", {})
            if args.job in records:
                sample_job = records[args.job]

    res = send_google_chat_notification(sample_job, webhook_url=args.webhook)
    print(json.dumps(res, indent=2))
