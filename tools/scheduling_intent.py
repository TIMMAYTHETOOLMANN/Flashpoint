#!/usr/bin/env python3
"""
scheduling_intent.py — Classify what an inbound recruiting email ACTUALLY asks for.

Most "interview invite" mail is not a single thing. This module separates the ask
into a concrete action so the system can stage the right next step instead of
treating every invite identically.

Intent classes:
  - ON_DEMAND      On-demand / recorded video interview (HireVue, async). No slot
                   negotiation: the candidate completes it in a window.
  - CONFIRM_SLOT   A specific date/time is already proposed; reply = yes/no.
  - RESCHEDULE     Recruiter asks whether we can still attend, or to pick new times.
  - PICK_SLOT      Recruiter provides a scheduling link / asks us to select a time.
  - PROVIDE_TIMES  No slots given; we must supply availability.
  - CALENDAR_INVITE A calendar (.ics) invitation attached or embedded.
  - REFERENCE      Reference check / questionnaire (not scheduling).
  - NONE           Not a scheduling request.

Times are parsed conservatively. Anything ambiguous is reported as such rather
than guessed, because a wrong reply goes to a real recruiter.
"""
import calendar as _calendar
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple

# ── Timezone handling ────────────────────────────────────────────────────────
TZ_ALIASES = {
    "PST": "America/Los_Angeles", "PDT": "America/Los_Angeles", "PT": "America/Los_Angeles",
    "MST": "America/Denver", "MDT": "America/Denver", "MT": "America/Denver",
    "CST": "America/Chicago", "CDT": "America/Chicago", "CT": "America/Chicago",
    "EST": "America/New_York", "EDT": "America/New_York", "ET": "America/New_York",
    "UTC": "UTC", "GMT": "UTC", "Z": "UTC",
}

DEFAULT_TZ = "America/Los_Angeles"

MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], start=1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})

WEEKDAYS = {w.lower(): i for i, w in enumerate(
    ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"])}
WEEKDAYS.update({k[:3]: v for k, v in list(WEEKDAYS.items())})


def _safe_tz(name: str):
    """Return a tzinfo for an IANA name or abbreviation, falling back to LA."""
    key = (name or "").strip().upper()
    iana = TZ_ALIASES.get(key, name or DEFAULT_TZ)
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(iana)
    except Exception:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(DEFAULT_TZ)
        except Exception:
            return timezone(timedelta(hours=-8))


TZ_LOCAL = _safe_tz(DEFAULT_TZ)

# ── Intent patterns ──────────────────────────────────────────────────────────
# REPLY TYPE is the operator-facing decision category. It answers "what does this
# email require of me?" and is deliberately distinct from INTENT (the mechanical action).
#
#   CONFIRMATION        We said yes; they acknowledged. Nothing to do.
#   NEW_INVITE          They proposed a date/time. Reply = accept or decline.
#   RESCHEDULE_REQUEST  They ask to move an already-agreed slot. Reply = new times.
#   MISSED_APPOINTMENT  A slot has passed and they are checking on us. Reply = apology.
#
# Getting these wrong is the failure mode that matters: apologising for a slot that
# never lapsed is embarrassing and damages the relationship.
MISSED_APPOINTMENT_REGEX = re.compile(
    r"(are you still able to (?:meet|make it|attend|join)|can you (?:still )?(?:make|attend|join) it|"
    r"we (?:were|are) scheduled to meet|we missed (?:you|our)|sorry we missed|"
    r"did(?:n'?t| not) (?:hear|receive) (?:back )?from you|no longer able to attend|"
    r"you (?:were|are) (?:unable|not able) to (?:attend|join|make)|unable to reach you|"
    r"our scheduled call (?:has|was)|following up on our scheduled)",
    re.I,
)
RESCHEDULE_REQUEST_REGEX = re.compile(
    r"(need(?:s)? to (?:reschedule|move|change)|would like to (?:reschedule|move)|"
    r"reschedul(?:e|ing) (?:the|our|your) (?:interview|call|meeting|conversation)|"
    r"move (?:the|our) (?:interview|call|meeting)|change (?:the|our) (?:time|date)|"
    r"propose (?:a )?(?:new|different) (?:time|date)|different time)",
    re.I,
)
CONFIRMATION_REGEX = re.compile(
    r"(confirmed|you'?re all set|see you (?:then|on)|looking forward to (?:speaking|meeting)|"
    r"thanks for confirming|thank you for confirming|your interview is (?:scheduled|confirmed)|"
    r"calendar invite|invitation\.ics|added to (?:my|your) calendar)",
    re.I,
)
NEW_INVITE_REGEX = re.compile(
    r"(invite you to (?:an? )?(?:interview|chat|call|conversation)|"
    r"(?:would like|like) to (?:discuss|speak|schedule|set up) (?:your application|a time|an interview)|"
    r"schedule (?:a|an|your) (?:phone call|interview|screen|call)|"
    r"pick a time|select a time|scheduling link|book a time|calendly|goodtime)",
    re.I,
)

ON_DEMAND_REGEX = re.compile(
    r"(on[\s-]?demand|recorded (?:video )?interview|hirevue|pre-?recorded|"
    r"asynchronous interview|complete (?:at your convenience|within \d+ (?:hours|days)))",
    re.I,
)
CONFIRM_SLOT_REGEX = re.compile(
    r"(are you (?:still )?able to (?:meet|make it|attend|join)|"
    r"confirm(?:ing)? (?:your|the) (?:interview|slot|appointment)|"
    r"look(?:ing)? forward to (?:speaking|meeting|seeing you)|"
    r"your interview is (?:scheduled|confirmed)|"
    r"see you (?:then|on)|scheduled to meet|we are scheduled|"
    r"reminder:? your interview|your upcoming interview|interview day|"
    r"interviews on (?:mon|tue|wed|thu|fri|sat|sun))",
    re.I,
)
RESCHEDULE_REGEX = re.compile(
    r"(reschedul|if not,? (?:please )?let me know|need(?:s)? to (?:move|change)|"
    r"no longer (?:able|available)|unable to attend|cancel(?:led|ed)? the interview|"
    r"change (?:the )?(?:time|date)|different time)",
    re.I,
)
# "Are you still able to meet?" is a CONFIRM ask, not a reschedule request, even
# though the same sentence often continues with "...if not let me know".
STILL_ABLE_REGEX = re.compile(
    r"(are you (?:still )?able to (?:meet|make it|attend|join)|"
    r"can you (?:still )?(?:make|attend|join) it)",
    re.I,
)
PICK_SLOT_REGEX = re.compile(
    r"(calendly\.com|goodtime\.io|guide\.co|pick a time|select a time|"
    r"choose a (?:time|slot)|book a time|schedule via|scheduling link|"
    r"click (?:the link|here) to (?:schedule|select|pick)|"
    r"available times|availability (?:link|tool)|self-?schedule)",
    re.I,
)
PROVIDE_TIMES_REGEX = re.compile(
    r"(let me know (?:what|when|which)|what times? (?:work|are)|"
    r"send (?:me )?your (?:available|availability)|provide (?:your )?availability|"
    r"share your availability|when (?:would|are) you (?:available|free)|"
    r"work for you|propose (?:a |some )?times?)",
    re.I,
)
REFERENCE_REGEX = re.compile(
    r"(reference check|add (?:the )?reference|requesting your reference|"
    r"questionnaire|complete the (?:assessment|questionnaire|form))",
    re.I,
)
ICS_REGEX = re.compile(r"(\.ics\b|text/calendar|BEGIN:VCALENDAR|calendar invitation)", re.I)

# ── Time extraction ──────────────────────────────────────────────────────────
TIME_RANGE_REGEX = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:-|–|—|to)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b",
    re.I,
)
TIME_SINGLE_REGEX = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.I)
DATE_MONTH_REGEX = re.compile(
    r"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+"
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b"
    r"(?:\s*,?\s*(\d{4}))?",
    re.I,
)
# "Thursday, Dec 10" where the weekday is separate from the month token
DATE_WEEKDAY_MONTH_REGEX = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)[a-z]*\.?,?\s+"
    r"(jan[ua]*|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b"
    r"(?:\s*,?\s*(\d{4}))?",
    re.I,
)
DATE_MONTH_FIRST_REGEX = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b"
    r"(?:\s*,?\s*(\d{4}))?",
    re.I,
)
DATE_NUMERIC_REGEX = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
TZ_TOKEN_REGEX = re.compile(r"\b(PST|PDT|PT|MST|MDT|MT|CST|CDT|CT|EST|EDT|ET|UTC|GMT)\b")


def _to24h(hour: int, minute: int, ampm: str) -> Optional[Tuple[int, int]]:
    ampm = (ampm or "").lower()
    if not ampm:
        return None
    if not (1 <= hour <= 12):
        return None
    if ampm == "am":
        h = 0 if hour == 12 else hour
    else:
        h = 12 if hour == 12 else hour + 12
    return h, minute


def extract_time_windows(text: str) -> List[Dict[str, Any]]:
    """Find explicit clock ranges like '2:00-2:15PM PST'."""
    out = []
    tz_m = TZ_TOKEN_REGEX.search(text or "")
    tz_name = tz_m.group(1) if tz_m else None

    for m in TIME_RANGE_REGEX.finditer(text or ""):
        h1, m1, ap1, h2, m2, ap2 = m.groups()
        # '2:00-2:15PM' => start am/pm inherits from the end token
        ap1_eff = ap1 or ap2
        start = _to24h(int(h1), int(m1 or 0), ap1_eff)
        end = _to24h(int(h2), int(m2 or 0), ap2)
        if not start or not end:
            continue
        out.append({"start": start, "end": end, "timezone": tz_name, "raw": m.group(0)})

    if not out:
        for m in TIME_SINGLE_REGEX.finditer(text or ""):
            h, mi, ap = m.groups()
            t = _to24h(int(h), int(mi or 0), ap)
            if t:
                out.append({"start": t, "end": (t[0], t[1] + 30 if t[1] == 0 else 0),
                            "timezone": tz_name, "raw": m.group(0)})
    return out


def extract_dates(text: str, ref: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Find explicit calendar dates, resolving year when omitted."""
    ref = ref or datetime.now(TZ_LOCAL)
    out: List[Dict[str, Any]] = []
    seen = set()

    def push(y, mo, d, raw):
        try:
            dt = datetime(y, mo, d)
        except ValueError:
            return
        key = dt.date().isoformat()
        if key in seen:
            return
        seen.add(key)
        out.append({"date": key, "year": y, "month": mo, "day": d, "raw": raw})

    for rx in (DATE_MONTH_REGEX, DATE_WEEKDAY_MONTH_REGEX, DATE_MONTH_FIRST_REGEX):
        for m in rx.finditer(text or ""):
            g = [x for x in m.groups() if x is not None]
            # Locate the month token and the day token by content, not position
            mon_s = day_s = year_s = None
            for tok in g:
                tl = str(tok).lower()[:3]
                if mon_s is None and tl in MONTHS:
                    mon_s = tok
                elif mon_s is not None and day_s is None and str(tok).isdigit():
                    day_s = tok
                elif str(tok).isdigit() and len(str(tok)) == 4:
                    year_s = tok
            if not mon_s or not day_s:
                continue
            mo = MONTHS.get(str(mon_s).lower()[:3])
            if not mo:
                continue
            year = int(year_s) if year_s else ref.year
            push(year, mo, int(day_s), m.group(0))

    for m in DATE_NUMERIC_REGEX.finditer(text or ""):
        a, b, y = m.groups()
        year = int(y) + (2000 if len(y) == 2 else 0)
        push(year, int(a), int(b), m.group(0))

    return out


def classify_reply_type(
    subject: str,
    body: str,
    inbound_dt: Optional[datetime] = None,
    has_sent_reply: bool = False,
    proposed_passed: bool = False,
) -> Dict[str, Any]:
    """
    Decide what this email requires of the operator.

    Order is intentional and safety-ordered:
      1. MISSED_APPOINTMENT wins when the wording says a slot already lapsed.
      2. RESCHEDULE_REQUEST only when they explicitly ask to move a time.
      3. CONFIRMATION when they are acknowledging an agreement.
      4. NEW_INVITE otherwise when a fresh interview is proposed.

    `proposed_passed` lets the caller escalate a would-be confirmation into a missed
    appointment when the stated slot is already in the past.
    """
    text = f"{subject or ''}\n{body or ''}"

    if MISSED_APPOINTMENT_REGEX.search(text) or (proposed_passed and has_sent_reply):
        return {
            "reply_type": "MISSED_APPOINTMENT",
            "reply_type_confidence": "high" if MISSED_APPOINTMENT_REGEX.search(text) else "medium",
            "requires_apology": True,
            "operator_label": "Missed appointment — apologise & rebook",
            "evidence": _evidence(MISSED_APPOINTMENT_REGEX, text),
        }

    if RESCHEDULE_REQUEST_REGEX.search(text):
        return {
            "reply_type": "RESCHEDULE_REQUEST",
            "reply_type_confidence": "high",
            "requires_apology": False,
            "operator_label": "They want to move the time — propose new slots",
            "evidence": _evidence(RESCHEDULE_REQUEST_REGEX, text),
        }

    if CONFIRMATION_REGEX.search(text) and not NEW_INVITE_REGEX.search(text):
        return {
            "reply_type": "CONFIRMATION",
            "reply_type_confidence": "high",
            "requires_apology": False,
            "operator_label": "Confirmation only — nothing required",
            "evidence": _evidence(CONFIRMATION_REGEX, text),
        }

    if NEW_INVITE_REGEX.search(text):
        return {
            "reply_type": "NEW_INVITE",
            "reply_type_confidence": "high",
            "requires_apology": False,
            "operator_label": "New interview proposed — accept a slot",
            "evidence": _evidence(NEW_INVITE_REGEX, text),
        }

    return {
        "reply_type": "UNCLASSIFIED",
        "reply_type_confidence": "low",
        "requires_apology": False,
        "operator_label": "Unclassified — review manually",
        "evidence": [],
    }


def infer_intent(subject: str, body: str, from_addr: str = "") -> Dict[str, Any]:
    """
    Return {'intent', 'confidence', 'requires_reply', 'slots', 'evidence'}.

    `slots` carries any date/time the employer already stated, in local time.
    """
    text = f"{subject or ''}\n{body or ''}"
    low = text.lower()

    # Order matters: on-demand video interviews are not slot negotiations.
    if ON_DEMAND_REGEX.search(text):
        return {
            "intent": "ON_DEMAND", "confidence": "high", "requires_reply": False,
            "slots": [], "evidence": _evidence(ON_DEMAND_REGEX, text),
        }

    if ICS_REGEX.search(text):
        return {
            "intent": "CALENDAR_INVITE", "confidence": "high", "requires_reply": False,
            "slots": _build_slots(text), "evidence": _evidence(ICS_REGEX, text),
        }

    wants_new_times = bool(RESCHEDULE_REGEX.search(text))
    still_able = bool(STILL_ABLE_REGEX.search(text))
    has_link = bool(PICK_SLOT_REGEX.search(text))
    asks_times = bool(PROVIDE_TIMES_REGEX.search(text))
    confirmish = bool(CONFIRM_SLOT_REGEX.search(text))
    slots = _build_slots(text)

    # "Are you still able to meet? if not please let me know when to reschedule"
    # The primary ask is to CONFIRM the existing booking; the reschedule clause is
    # only the fallback if we cannot attend. Classify as CONFIRM_SLOT.
    if still_able:
        return {"intent": "CONFIRM_SLOT", "confidence": "high", "requires_reply": True,
                "slots": slots, "evidence": _evidence(STILL_ABLE_REGEX, text)}

    if wants_new_times and slots:
        return {"intent": "RESCHEDULE", "confidence": "high", "requires_reply": True,
                "slots": slots, "evidence": _evidence(RESCHEDULE_REGEX, text)}
    if wants_new_times and has_link:
        return {"intent": "PICK_SLOT", "confidence": "high", "requires_reply": True,
                "slots": [], "evidence": _evidence(PICK_SLOT_REGEX, text)}
    if wants_new_times and asks_times:
        return {"intent": "PROVIDE_TIMES", "confidence": "medium", "requires_reply": True,
                "slots": [], "evidence": _evidence(PROVIDE_TIMES_REGEX, text)}
    if wants_new_times:
        # A reschedule request with no link and no times means we must offer availability.
        return {"intent": "PROVIDE_TIMES", "confidence": "medium", "requires_reply": True,
                "slots": slots, "evidence": _evidence(RESCHEDULE_REGEX, text)}
    if confirmish and slots:
        return {"intent": "CONFIRM_SLOT", "confidence": "high", "requires_reply": True,
                "slots": slots, "evidence": _evidence(CONFIRM_SLOT_REGEX, text)}
    if has_link:
        return {"intent": "PICK_SLOT", "confidence": "high", "requires_reply": True,
                "slots": [], "evidence": _evidence(PICK_SLOT_REGEX, text)}
    if asks_times:
        return {"intent": "PROVIDE_TIMES", "confidence": "medium", "requires_reply": True,
                "slots": [], "evidence": _evidence(PROVIDE_TIMES_REGEX, text)}
    if confirmish:
        return {"intent": "CONFIRM_SLOT", "confidence": "medium", "requires_reply": True,
                "slots": [], "evidence": _evidence(CONFIRM_SLOT_REGEX, text)}
    if REFERENCE_REGEX.search(text):
        return {"intent": "REFERENCE", "confidence": "high", "requires_reply": False,
                "slots": [], "evidence": _evidence(REFERENCE_REGEX, text)}

    return {"intent": "NONE", "confidence": "low", "requires_reply": False,
            "slots": [], "evidence": []}


def _evidence(rx, text: str) -> List[str]:
    return [m.group(0)[:80] for m in rx.finditer(text or "")][:3]


def _fmt_local(dt: datetime) -> str:
    """Cross-platform 'Thu Dec 10, 2:00 PM' (Windows has no %-I)."""
    hour = dt.hour % 12 or 12
    ap = "AM" if dt.hour < 12 else "PM"
    return dt.strftime("%a %b %d") + f", {hour}:{dt.minute:02d} {ap}"





def _build_slots(text: str) -> List[Dict[str, Any]]:
    """Combine extracted dates + time windows into concrete local datetime slots."""
    dates = extract_dates(text)
    windows = extract_time_windows(text)
    slots = []
    if not windows:
        return slots
    for d in dates:
        for w in windows:
            tz = _safe_tz(w.get("timezone") or DEFAULT_TZ)
            sh, sm = w["start"]
            eh, em = w["end"]
            try:
                start_local = datetime(d["year"], d["month"], d["day"], sh, sm, tzinfo=tz)
                end_local = datetime(d["year"], d["month"], d["day"], eh, em, tzinfo=tz)
                if end_local <= start_local:
                    end_local = start_local + timedelta(minutes=30)
            except ValueError:
                continue
            slots.append({
                "start_utc": start_local.astimezone(timezone.utc).isoformat(),
                "end_utc": end_local.astimezone(timezone.utc).isoformat(),
                "start_local": start_local.astimezone(TZ_LOCAL).isoformat(),
                "end_local": end_local.astimezone(TZ_LOCAL).isoformat(),
                "display": _fmt_local(start_local.astimezone(TZ_LOCAL)),
                "source_tz": w.get("timezone") or DEFAULT_TZ,
                "raw": f"{d['raw']} {w['raw']}",
            })
    # If no explicit date, but the message mentions a weekday, try that
    if not dates and windows:
        pass  # deliberately not guessed: ambiguous weekday without date
    return slots


if __name__ == "__main__":
    samples = [
        ("Reminder: Your interviews on Thursday, Dec 10",
         "Screening Interview - Time: 2:00-2:15PM PST. Interviewers: Leasia Wash.", "scheduler@mail3.guide.co"),
        ("Re: Schedule your interview with Twist Bioscience",
         "We are schedule to meet to discuss the Equipment engineer. Are you still able to meet? "
         "if not please let me know when to reschedule the call.", "notifications@mail3.guide.co"),
        ("Interview with NIKE, Inc.",
         "We're excited to invite you to complete an on-demand HireVue video interview.", "nike@myworkday.com"),
    ]
    for s, b, f in samples:
        r = infer_intent(s, b, f)
        print(f"\n{s[:56]}")
        print(f"  intent={r['intent']} conf={r['confidence']} reply={r['requires_reply']}")
        for sl in r["slots"]:
            print(f"    slot: {sl['display']} ({sl['source_tz']}) -> {sl['start_utc']}")
