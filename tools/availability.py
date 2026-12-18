#!/usr/bin/env python3
"""
availability.py — Free/busy availability engine with pluggable calendar providers.

Providers (tried in order, first healthy one wins):
  1. GOOGLE  — Google Calendar freeBusy via OAuth (needs credentials; see configure_google_calendar)
  2. ICAL    — a local .ics file/URL (no OAuth needed)
  3. STATED  — no calendar: derive windows from the recruiter's stated times and a
               standard business-hours policy. Always available.

The engine never invents free time. If no provider can answer, it reports
`source="stated"` and `verified=False` so the caller knows the slot was proposed
from policy rather than a checked calendar.

Usage:
    from availability import propose_slots
    res = propose_slots(preferred=[...], duration_min=30, days_ahead=10)
"""
import json
import os
import re
import sys
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"
CAL_CFG_PATH = STATE_DIR / "calendar.json"
GOOGLE_TOKEN_PATH = STATE_DIR / "google_calendar_token.json"

try:
    from zoneinfo import ZoneInfo
    TZ_LOCAL = ZoneInfo("America/Los_Angeles")
except Exception:
    TZ_LOCAL = timezone(timedelta(hours=-8))

# Business-hours policy used when no calendar is connected.
WORK_DAYS = {0, 1, 2, 3, 4}          # Mon-Fri
WORK_START = dtime(9, 0)
WORK_END = dtime(17, 0)
LUNCH = (dtime(12, 0), dtime(13, 0))
MIN_LEAD = timedelta(hours=12)       # never propose a slot sooner than this
SLOT_INCREMENT_MIN = 30


def load_calendar_config() -> Dict[str, Any]:
    if CAL_CFG_PATH.exists():
        try:
            return json.loads(CAL_CFG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"provider": "auto", "icalPath": "", "icalUrl": "", "calendarId": "primary"}


# ── Provider: Google Calendar freeBusy ───────────────────────────────────────
def google_freebusy(start_utc: datetime, end_utc: datetime) -> Optional[List[Tuple[datetime, datetime]]]:
    """Return busy intervals from Google Calendar, or None if unavailable."""
    cfg = load_calendar_config()
    creds_path = STATE_DIR / "google_credentials.json"
    if not (creds_path.exists() and GOOGLE_TOKEN_PATH.exists()):
        return None
    try:
        from google.oauth2.credentials import Credentials          # noqa
        from google.auth.transport.requests import Request         # noqa
        from googleapiclient.discovery import build                # noqa
    except Exception:
        return None

    try:
        scopes = ["https://www.googleapis.com/auth/calendar.readonly"]
        creds = Credentials.from_authorized_user_file(str(GOOGLE_TOKEN_PATH), scopes)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            GOOGLE_TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
        svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
        body = {
            "timeMin": start_utc.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "timeMax": end_utc.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "items": [{"id": cfg.get("calendarId") or "primary"}],
        }
        res = svc.freebusy().query(body=body).execute()
        cals = res.get("calendars", {})
        busy = []
        for _, data in cals.items():
            for b in data.get("busy", []):
                s = datetime.fromisoformat(b["start"].replace("Z", "+00:00"))
                e = datetime.fromisoformat(b["end"].replace("Z", "+00:00"))
                busy.append((s, e))
        return sorted(busy)
    except Exception:
        return None


# ── Provider: local .ics ─────────────────────────────────────────────────────
def parse_ics_busy(path: str) -> Optional[List[Tuple[datetime, datetime]]]:
    p = Path(path)
    if not p.exists():
        return None
    try:
        raw = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None

    # Unfold RFC 5545 continuation lines
    raw = re.sub(r"\r?\n[ \t]", "", raw)
    busy = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", raw, re.S):
        def get(name):
            m = re.search(rf"^{name}[^:]*:(.+)$", block, re.M)
            return m.group(1).strip() if m else ""
        dtstart, dtend = get("DTSTART"), get("DTEND")
        if not dtstart:
            continue
        def parse_dt(v):
            v = v.strip()
            try:
                if v.endswith("Z"):
                    return datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                if "T" in v:
                    return datetime.strptime(v[:15], "%Y%m%dT%H%M%S").replace(tzinfo=TZ_LOCAL)
                return datetime.strptime(v[:8], "%Y%m%d").replace(tzinfo=TZ_LOCAL)
            except Exception:
                return None
        s = parse_dt(dtstart)
        e = parse_dt(dtend) if dtend else (s + timedelta(minutes=30) if s else None)
        if s and e:
            busy.append((s.astimezone(timezone.utc), e.astimezone(timezone.utc)))
    return sorted(busy)


def get_busy(start_utc: datetime, end_utc: datetime) -> Tuple[Optional[List[Tuple[datetime, datetime]]], str]:
    """Return (busy_intervals, provider_name). busy None => no calendar available."""
    cfg = load_calendar_config()
    provider = (cfg.get("provider") or "auto").lower()

    if provider in ("auto", "google"):
        b = google_freebusy(start_utc, end_utc)
        if b is not None:
            return b, "google"
    if provider in ("auto", "ical"):
        target = cfg.get("icalPath") or cfg.get("icalUrl") or ""
        if target and not target.startswith("http"):
            b = parse_ics_busy(target)
            if b is not None:
                return b, "ical"
    return None, "stated"


# ── Slot generation ──────────────────────────────────────────────────────────
def _candidate_slots(days_ahead: int, duration_min: int) -> List[Tuple[datetime, datetime]]:
    now = datetime.now(timezone.utc)
    earliest = now + MIN_LEAD
    out = []
    day = datetime.now(TZ_LOCAL).date()
    for _ in range(days_ahead):
        day = day + timedelta(days=1)
        if day.weekday() not in WORK_DAYS:
            continue
        t = datetime.combine(day, WORK_START, tzinfo=TZ_LOCAL)
        while t.time() < WORK_END:
            end = t + timedelta(minutes=duration_min)
            if end.time() > WORK_END:
                break
            in_lunch = (LUNCH[0] <= t.time() < LUNCH[1]) or (LUNCH[0] < end.time() <= LUNCH[1])
            if not in_lunch and t.astimezone(timezone.utc) >= earliest:
                out.append((t.astimezone(timezone.utc), end.astimezone(timezone.utc)))
            t += timedelta(minutes=SLOT_INCREMENT_MIN)
    return out


def _overlaps(a: Tuple[datetime, datetime], b: Tuple[datetime, datetime]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def propose_slots(
    preferred: Optional[List[Dict[str, Any]]] = None,
    duration_min: int = 30,
    days_ahead: int = 10,
    limit: int = 3,
) -> Dict[str, Any]:
    """
    Propose concrete interview slots.

    If the employer already stated specific times that are free, those are offered
    first (highest conversion). Remaining slots come from checked availability.
    """
    config = load_calendar_config()
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(days=days_ahead)
    busy, provider = get_busy(now, horizon)
    verified = busy is not None

    candidates: List[Dict[str, Any]] = []

    # 1. Employer-stated times that are actually free
    for sl in (preferred or []):
        try:
            s = datetime.fromisoformat(sl["start_utc"])
            e = datetime.fromisoformat(sl["end_utc"])
        except Exception:
            continue
        if s <= now + MIN_LEAD:
            continue
        if verified and any(_overlaps((s, e), b) for b in busy):
            continue
        candidates.append({
            "start_utc": s.isoformat(),
            "end_utc": e.isoformat(),
            "source": "employer_proposed",
            "display": _display(s),
        })

    # 2. Calendar-verified business hours
    for s, e in _candidate_slots(days_ahead, duration_min):
        if len(candidates) >= limit:
            break
        if any(c["start_utc"] == s.isoformat() for c in candidates):
            continue
        if verified and any(_overlaps((s, e), b) for b in busy):
            continue
        candidates.append({
            "start_utc": s.isoformat(),
            "end_utc": e.isoformat(),
            "source": "calendar" if verified else "policy",
            "display": _display(s),
        })

    return {
        "ok": True,
        "provider": provider,
        "verified": verified,
        "durationMin": duration_min,
        "slots": candidates[:limit],
        "note": (
            "Slots checked against calendar."
            if verified
            else "No calendar connected — slots are policy business-hours proposals and may conflict. "
                 "Configure a calendar in jobagent/state/calendar.json to verify."
        ),
    }


def _display(dt_utc: datetime) -> str:
    loc = dt_utc.astimezone(TZ_LOCAL)
    hour = loc.hour % 12 or 12
    ap = "AM" if loc.hour < 12 else "PM"
    return loc.strftime("%a %b %d") + f", {hour}:{loc.minute:02d} {ap} PT"


def configure_google_calendar_client_id() -> Dict[str, Any]:
    """Report what is needed to enable Google Calendar (does not fabricate creds)."""
    creds = STATE_DIR / "google_credentials.json"
    return {
        "credentialsPresent": creds.exists(),
        "tokenPresent": GOOGLE_TOKEN_PATH.exists(),
        "instructions": [
            "1. Create an OAuth client (Desktop app) in Google Cloud Console.",
            "2. Enable the Google Calendar API for the project.",
            "3. Save the downloaded JSON as jobagent/state/google_credentials.json.",
            "4. Run: python tools/availability.py --auth  (completes the browser OAuth flow)",
            "5. Re-run the scheduling sweep; provider will flip to 'google'.",
        ],
    }


def run_oauth_flow() -> int:
    """Interactive OAuth to mint jobagent/state/google_calendar_token.json."""
    creds_path = STATE_DIR / "google_credentials.json"
    if not creds_path.exists():
        print("[calendar] Missing " + str(creds_path))
        for line in configure_google_calendar_client_id()["instructions"]:
            print("  " + line)
        return 2
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow  # noqa
    except Exception:
        print("[calendar] pip install google-auth google-auth-oauthlib google-api-python-client")
        return 2
    scopes = ["https://www.googleapis.com/auth/calendar.readonly"]
    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), scopes)
    creds = flow.run_local_server(port=0)
    GOOGLE_TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
    print(f"[calendar] Token written to {GOOGLE_TOKEN_PATH}")
    return 0


if __name__ == "__main__":
    if "--auth" in sys.argv:
        sys.exit(run_oauth_flow())
    if "--status" in sys.argv:
        print(json.dumps(configure_google_calendar_client_id(), indent=2))
        now = datetime.now(timezone.utc)
        busy, prov = get_busy(now, now + timedelta(days=10))
        print(f"active provider: {prov} (verified={busy is not None})")
        sys.exit(0)
    res = propose_slots()
    print(json.dumps(res, indent=2))
