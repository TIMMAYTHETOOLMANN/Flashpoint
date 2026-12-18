#!/usr/bin/env python3
"""
integration_setup.py — Guided setup for the Chat + Calendar integrations.

Launches the browser pages you need to authorise, and reports exactly what is still
missing. It never asks for secrets in this console and never stores them in plaintext
in chat: it opens the real provider pages and tells you where to save the result.

Commands:
    python tools/integration_setup.py --status    # what is missing, right now
    python tools/integration_setup.py --chat      # open Google Chat webhook setup
    python tools/integration_setup.py --calendar  # open Google Cloud OAuth setup
    python tools/integration_setup.py --auth      # run the local OAuth consent flow
    python tools/integration_setup.py --verify    # prove both are live
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "jobagent" / "state"
CHAT_CFG = STATE / "google_chat.json"
CREDS = STATE / "google_credentials.json"
TOKEN = STATE / "google_calendar_token.json"

CHAT_STEPS_URL = "https://developers.google.com/chat/how-tos/webhooks"
CHAT_SPACE_URL = "https://mail.google.com/chat/u/0/#chat/home"
CLOUD_CONSOLE_URL = "https://console.cloud.google.com/apis/credentials"


def _open(url: str) -> None:
    try:
        subprocess.Popen(["rundll32", "url.dll,FileProtocolHandler", url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"  opened: {url}")
    except Exception as e:
        print(f"  open manually: {url}  ({e})")


def chat_webhook() -> str:
    try:
        return (json.loads(CHAT_CFG.read_text(encoding="utf-8")).get("webhookUrl") or "").strip()
    except Exception:
        return ""


def status() -> dict:
    libs = {}
    for mod in ("googleapiclient", "google.oauth2", "google_auth_oauthlib"):
        try:
            __import__(mod)
            libs[mod] = True
        except Exception:
            libs[mod] = False

    chat_ok = bool(chat_webhook())
    cal_creds = CREDS.exists()
    cal_token = TOKEN.exists()
    cal_ok = cal_creds and cal_token and all(libs.values())

    return {
        "chat": {"ready": chat_ok, "webhookSet": chat_ok},
        "calendar": {
            "ready": cal_ok,
            "credentialsFile": cal_creds,
            "tokenFile": cal_token,
            "libraries": libs,
        },
    }


def print_status() -> int:
    s = status()
    print("\nFLASHPOINT INTEGRATION STATUS")
    print("=" * 62)
    c = s["chat"]
    print(f"Google Chat   : {'READY' if c['ready'] else 'NOT CONFIGURED'}")
    if not c["ready"]:
        print("  -> needs webhookUrl in jobagent/state/google_chat.json")
        print("     run: python tools/integration_setup.py --chat")
    k = s["calendar"]
    print(f"Google Calendar: {'READY' if k['ready'] else 'NOT CONFIGURED'}")
    if not k["ready"]:
        if not all(k["libraries"].values()):
            print("  -> missing libs: pip install google-auth google-auth-oauthlib google-api-python-client")
        if not k["credentialsFile"]:
            print("  -> missing jobagent/state/google_credentials.json")
            print("     run: python tools/integration_setup.py --calendar")
        if k["credentialsFile"] and not k["tokenFile"]:
            print("  -> credentials present but not authorised")
            print("     run: python tools/integration_setup.py --auth")
    print("=" * 62)
    print(f"Full guide: {ROOT / 'INTEGRATION_REQUIREMENTS.md'}")
    return 0


def open_chat() -> int:
    print("\nGOOGLE CHAT WEBHOOK SETUP")
    print("-" * 62)
    print("1. Open the space where you want alerts (or create 'FLASHPOINT Applications').")
    print("2. Space name -> Apps & integrations -> Webhooks -> Add webhook.")
    print("3. Name it FLASHPOINT, Save, then copy the generated URL.")
    print("4. Paste it into jobagent/state/google_chat.json as \"webhookUrl\".")
    print("5. Re-run --verify.")
    print()
    _open(CHAT_SPACE_URL)
    _open(CHAT_STEPS_URL)
    return 0


def open_calendar() -> int:
    print("\nGOOGLE CALENDAR OAUTH SETUP")
    print("-" * 62)
    print("1. In Cloud Console: enable the Google Calendar API.")
    print("2. OAuth consent screen: External, scopes = calendar.readonly.")
    print("3. Credentials -> Create credentials -> OAuth client ID -> Desktop app.")
    print("4. Download the JSON and save it as:")
    print(f"     {CREDS}")
    print("5. Then run: python tools/integration_setup.py --auth")
    print()
    _open(CLOUD_CONSOLE_URL)
    return 0


def run_auth() -> int:
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        from availability import run_oauth_flow
    except Exception as e:
        print(f"[FAIL] availability module unavailable: {e}")
        return 1
    return run_oauth_flow()


def verify() -> int:
    sys.path.insert(0, str(ROOT / "tools"))
    fails = 0
    print("\nVERIFY")
    print("-" * 62)

    # Chat
    hook = chat_webhook()
    if hook:
        try:
            import urllib.request
            body = json.dumps({"text": "FLASHPOINT: integration check — this is a test message."}).encode()
            req = urllib.request.Request(hook, data=body, headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                ok = r.status == 200
            print(f"Google Chat   : {'LIVE' if ok else 'FAILED (' + str(ok) + ')'}")
            fails += 0 if ok else 1
        except Exception as e:
            print(f"Google Chat   : FAILED — {e}")
            fails += 1
    else:
        print("Google Chat   : not configured")
        fails += 1

    # Calendar
    try:
        from availability import get_busy
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        busy, provider = get_busy(now, now + timedelta(days=7))
        ok = busy is not None
        print(f"Calendar      : {provider} (verified={ok})")
        if ok:
            print(f"  busy intervals next 7d: {len(busy)}")
        fails += 0 if ok else 1
    except Exception as e:
        print(f"Calendar      : FAILED — {e}")
        fails += 1

    print("-" * 62)
    print("ALL INTEGRATIONS LIVE" if fails == 0 else f"{fails} integration(s) still pending")
    return 0 if fails == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="FLASHPOINT integration setup")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--chat", action="store_true")
    ap.add_argument("--calendar", action="store_true")
    ap.add_argument("--auth", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()

    if a.chat:
        return open_chat()
    if a.calendar:
        return open_calendar()
    if a.auth:
        return run_auth()
    if a.verify:
        return verify()
    return print_status()


if __name__ == "__main__":
    sys.exit(main())
