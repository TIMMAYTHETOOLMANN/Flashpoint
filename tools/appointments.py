#!/usr/bin/env python3
"""
appointments.py — The appointments ledger. A confirmed booking is a commitment.

WHY THIS EXISTS
    The forensic radar classifies email as INTERVIEW_INVITE, which conflates two very
    different things:
      - an invitation   : a time is OFFERED, we have not committed
      - an appointment  : a time is SET, we are expected to attend
    Twist Bioscience has real appointments (Screening Interview, Thu Dec 10 2:00-2:15PM
    PST with Leasia Wash; Tue Dec 8 3:40-4:00PM PST with Laila King). Those were only
    visible as text inside message snippets. Missing or duplicating one is the single
    most expensive mistake this system can make, so bookings get their own ledger.

DATA MODEL  (SQLite table `appointments`)
    id, job_id, company, title, role_title, starts_utc, ends_utc, duration_min,
    timezone, interviewers, location, modality, source_message_id, source_subject,
    source_date, added_at, status, reminder_sent, notes

    status: SCHEDULED | COMPLETED | MISSED | CANCELLED

USAGE
    python tools/appointments.py --sync            # extract from the latest scan
    python tools/appointments.py --list            # upcoming + recent
    python tools/appointments.py --upcoming        # next N days
    python tools/appointments.py --json
"""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "jobagent" / "state"
DB_PATH = STATE / "flashpoint.db"
FORENSIC = STATE / "forensic_status.json"

sys.path.insert(0, str(ROOT / "tools"))
try:
    from scheduling_intent import extract_dates, extract_time_windows, _safe_tz, TZ_LOCAL, _fmt_local
except Exception:  # pragma: no cover
    extract_dates = extract_time_windows = None


# ── Extraction ──────────────────────────────────────────────────────────────
# ── Qualification: what makes a message an actual APPOINTMENT ────────────────
# A date+time alone is NOT an appointment. Webinars, maintenance windows and
# newsletters all carry schedules. An appointment requires:
#   (a) interview language, AND
#   (b) a role/employer context, AND
#   (c) not marketing/bulk, AND
#   (d) not our own outbound mail.
APPOINTMENT_LANGUAGE = re.compile(
    r"(screening interview|phone screen|phone interview|video interview|"
    r"interview with|your interview|interview day|interviewers?\s*:|"
    r"we are scheduled to meet|scheduled to meet|meet(?:ing)? with you|"
    r"hiring manager|speak with you|technical interview|panel interview|"
    r"on-?demand interview|hirevue)",
    re.I,
)
# Marketing / event / system noise that must never become an appointment.
NOISE_REGEX = re.compile(
    r"(webinar|register now|registration is live|summit|ignite|join (?:us|live)|"
    r"newsletter|maintenance|deleted in \d+ day|issue #\d+|"
    r"explore the next chapter|take real work off)",
    re.I,
)
# Our own mail: never treat self-sent copies as employer appointments.
SELF_SENDERS = re.compile(
    r"(timothyroessel|roesseltimothy|timothyrosell|gsxrrwolf|"
    r"flashpoint job agent)",
    re.I,
)

INTERVIEWER_REGEX = re.compile(
    r"interviewers?\s*:\s*([A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+){0,2})"
    r"(?=\s*(?:$|[·•|<>]|\s{2,}|(?:Reply|View|Best|Thanks|Please|Video|Phone|On-?site)\b))",
    re.I,
)
MODALITY_REGEX = re.compile(
    r"(video\s*conference|video call|phone call|phone screen|on-?site|zoom|teams|hirevue|on-?demand)",
    re.I,
)


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema() -> None:
    conn = _db()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS appointments (
                id                TEXT PRIMARY KEY,
                job_id            TEXT,
                company           TEXT,
                role_title        TEXT,
                starts_utc        TEXT,
                ends_utc          TEXT,
                duration_min      INTEGER,
                timezone          TEXT,
                interviewers      TEXT,
                location          TEXT,
                modality          TEXT,
                source_message_id TEXT,
                source_subject    TEXT,
                source_date       TEXT,
                added_at          TEXT,
                status            TEXT DEFAULT 'SCHEDULED',
                reminder_sent     INTEGER DEFAULT 0,
                notes             TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_appt_start ON appointments(starts_utc)")
        conn.commit()
    finally:
        conn.close()


def _apt_id(job_id: str, starts_utc: str) -> str:
    return "apt_" + hashlib.sha1(f"{job_id}|{starts_utc}".encode()).hexdigest()[:12]


def extract_appointments() -> List[Dict[str, Any]]:
    """
    Pull confirmed bookings out of the latest forensic scan.

    Only messages that actually state a date AND a time produce an appointment;
    an invite with no time is not a booking and must not be invented.
    """
    try:
        forensic = json.loads(FORENSIC.read_text(encoding="utf-8"))
    except Exception:
        return []

    found: List[Dict[str, Any]] = []
    for job in forensic.get("jobs", []):
        if job.get("status") not in ("INTERVIEW_INVITE", "ASSESSMENT_PENDING", "RECRUITER_CONTACT"):
            continue
        for msg in job.get("messages", []) or []:
            body = msg.get("snippet") or ""
            subject = msg.get("subject") or ""
            sender = msg.get("from") or ""
            blob = f"{subject}\n{body}"

            # ── Qualification gates (universal, employer-agnostic) ──────────
            # 1. Our own mail is never an employer appointment.
            if SELF_SENDERS.search(sender):
                continue
            # 2. Marketing / event / maintenance noise is never an appointment.
            if NOISE_REGEX.search(blob):
                continue
            # 3. Must actually be interview-shaped.
            if not APPOINTMENT_LANGUAGE.search(blob):
                continue
            # 4. Must state a concrete date AND time.
            dates = extract_dates(body) if extract_dates else []
            windows = extract_time_windows(body) if extract_time_windows else []
            if not dates or not windows:
                continue

            # Use the FIRST date and FIRST time window (the stated booking)
            d0 = dates[0]
            w0 = windows[0]
            tz_name = w0.get("timezone") or "America/Los_Angeles"
            tz = _safe_tz(tz_name)
            try:
                start_local = datetime(d0["year"], d0["month"], d0["day"],
                                       w0["start"][0], w0["start"][1], tzinfo=tz)
                end_local = datetime(d0["year"], d0["month"], d0["day"],
                                     w0["end"][0], w0["end"][1], tzinfo=tz)
                if end_local <= start_local:
                    end_local = start_local + timedelta(minutes=30)
            except ValueError:
                continue

            starts_utc = start_local.astimezone(timezone.utc)
            ends_utc = end_local.astimezone(timezone.utc)
            duration = int((ends_utc - starts_utc).total_seconds() // 60)

            interviewer = ""
            interviewer_explicit = False
            m = INTERVIEWER_REGEX.search(blob)
            if m:
                interviewer = m.group(1).strip()
                interviewer_explicit = True
            if not interviewer:
                # Calendar-invite mail names the organiser only as an address
                # ("you haven't interacted with lwash@twistbioscience.com").
                m = re.search(r"interact(?:ed)? with ([a-z][a-z0-9'\-]{2,})@", blob, re.I)
                if m:
                    interviewer = m.group(1)
            modality = ""
            m = MODALITY_REGEX.search(blob)
            if m:
                modality = m.group(1).strip()

            # The role's OWN thread participants. If the named interviewer also appears
            # in THIS role's thread, the booking belongs here. A thread that merely
            # inherited a forwarded copy (Equipment Engineer holding both Leasia's and
            # Laila's slots) must not outrank the thread the interviewer actually owns.
            thread_people = set()
            for other in job.get("messages", []) or []:
                raw = other.get("from") or ""
                # Ignore our own relay copies when building participants.
                if SELF_SENDERS.search(raw):
                    continue
                nm = raw.split("<")[0].strip().strip('"').strip().lower()
                for part in re.split(r"\s+", nm):
                    if len(part) >= 3:
                        thread_people.add(part)
                for mm in re.finditer(r"\b([a-z][a-z0-9'\-]{2,})@", raw, re.I):
                    thread_people.add(mm.group(1).lower())

            interviewer_tokens = [t for t in re.split(r"\s+", interviewer.lower()) if len(t) >= 3]
            interviewer_in_thread = bool(interviewer_tokens) and all(
                t in thread_people for t in interviewer_tokens
            )

            found.append({
                "id": _apt_id(job.get("jobId", ""), starts_utc.isoformat()),
                "job_id": job.get("jobId", ""),
                "company": job.get("company", ""),
                "role_title": job.get("title", ""),
                "starts_utc": starts_utc.isoformat(),
                "ends_utc": ends_utc.isoformat(),
                "duration_min": duration,
                "timezone": tz_name,
                "interviewers": interviewer,
                "location": "",
                "modality": modality,
                "source_message_id": msg.get("messageId", "") or "",
                "source_subject": subject,
                "source_date": msg.get("date", ""),
                "source_body": body,
                "from_self": bool(SELF_SENDERS.search(sender)),
                "interviewer_explicit": interviewer_explicit,
                "interviewer_in_thread": interviewer_in_thread,
                "notes": "",
                "display": _fmt_local(starts_utc.astimezone(TZ_LOCAL)) if _fmt_local else starts_utc.isoformat(),
            })

    # Deduplicate: prefer the earliest message that announced a given slot
    seen: Dict[str, Dict[str, Any]] = {}
    for a in found:
        key = a["id"]
        if key not in seen or (a["source_date"] or "") < (seen[key]["source_date"] or ""):
            seen[key] = a
    uniq = sorted(seen.values(), key=lambda x: x["starts_utc"])

    # A single time slot can only belong to ONE role. The radar attributes scheduler
    # emails across roles (the Dec 10 2:00PM Leasia Wash slot surfaced under Equipment
    # Engineer, Characterization AND Kitting). Resolve per-slot deterministically:
    #   1. the interviewer must match the role's own thread participant, else
    #   2. the role title must appear in the source text, else
    #   3. earliest announcement wins.
    by_slot: Dict[str, List[Dict[str, Any]]] = {}
    for a in uniq:
        by_slot.setdefault(a["starts_utc"], []).append(a)

    resolved: List[Dict[str, Any]] = []
    for slot, group in by_slot.items():
        if len(group) == 1:
            resolved.append(group[0])
            continue

        def role_affinity(c: Dict[str, Any]) -> tuple:
            """
            Rank candidates that describe the same slot. Order:
              1. source message is from the EMPLOYER (a forwarded self-copy is weaker)
              2. the message states the interviewer explicitly ("Interviewers: ...")
                 rather than merely naming a calendar organiser address
              3. interviewer is a known participant in this role's own thread
              4. role title text present in the source
              5. earliest announcement wins ties
            """
            blob = f"{c.get('source_subject','')} {c.get('source_body','')}".lower()
            title = c["role_title"].lower()
            title_hits = 100 if (title and title in blob) else sum(
                3 for w in re.split(r"[\s\-/()]+", title)
                if len(w) > 4 and w not in {"manufacturing", "associate", "engineer", "senior", "manager"}
                and w in blob
            )
            return (
                0 if c.get("from_self") else 1,
                1 if c.get("interviewer_explicit") else 0,
                1 if c.get("interviewer_in_thread") else 0,
                title_hits,
                c["source_date"] or "",
            )

        best = max(group, key=role_affinity)
        best["_slot_variants"] = len(group)
        resolved.append(best)
    return sorted(resolved, key=lambda x: x["starts_utc"])


def sync() -> Dict[str, Any]:
    """Persist extracted appointments without duplicating existing rows."""
    ensure_schema()
    found = extract_appointments()
    now = datetime.now(timezone.utc)
    now_iso = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    conn = _db()
    added, updated, marked_missed = 0, 0, 0
    try:
        for a in found:
            existing = conn.execute("SELECT id, status FROM appointments WHERE id=?", (a["id"],)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE appointments SET interviewers=?, modality=?, source_subject=? WHERE id=?",
                    (a["interviewers"], a["modality"], a["source_subject"], a["id"]),
                )
                updated += 1
            else:
                conn.execute(
                    """INSERT INTO appointments
                       (id, job_id, company, role_title, starts_utc, ends_utc, duration_min, timezone,
                        interviewers, location, modality, source_message_id, source_subject, source_date,
                        added_at, status, reminder_sent, notes)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'SCHEDULED',0,?)""",
                    (a["id"], a["job_id"], a["company"], a["role_title"], a["starts_utc"],
                     a["ends_utc"], a["duration_min"], a["timezone"], a["interviewers"],
                     a["location"], a["modality"], a["source_message_id"], a["source_subject"],
                     a["source_date"], now_iso, a["notes"]),
                )
                added += 1

        # Flip past-due scheduled appointments to MISSED
        for row in conn.execute("SELECT id, ends_utc FROM appointments WHERE status='SCHEDULED'").fetchall():
            try:
                end = datetime.fromisoformat(row["ends_utc"])
            except Exception:
                continue
            if end < now:
                conn.execute("UPDATE appointments SET status='MISSED' WHERE id=?", (row["id"],))
                marked_missed += 1
        conn.commit()
    finally:
        conn.close()

    return {"added": added, "updated": updated, "markedMissed": marked_missed,
            "total": len(found), "appointments": found}


def list_appointments(days_ahead: int = 30, include_past_days: int = 14) -> List[Dict[str, Any]]:
    ensure_schema()
    now = datetime.now(timezone.utc)
    lo = (now - timedelta(days=include_past_days)).isoformat()
    hi = (now + timedelta(days=days_ahead)).isoformat()
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT * FROM appointments WHERE starts_utc BETWEEN ? AND ? ORDER BY starts_utc ASC",
            (lo, hi),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                st = datetime.fromisoformat(d["starts_utc"])
                mins = int((st - now).total_seconds() // 60)
                d["minutesUntil"] = mins
                d["isUpcoming"] = mins >= 0
                d["display"] = _fmt_local(st.astimezone(TZ_LOCAL)) if _fmt_local else d["starts_utc"]
            except Exception:
                d["display"] = d["starts_utc"]
            out.append(d)
        return out
    finally:
        conn.close()


def upcoming(days: int = 14) -> List[Dict[str, Any]]:
    now = datetime.now(timezone.utc).isoformat()
    return [a for a in list_appointments(days_ahead=days)
            if a.get("isUpcoming") and a.get("status") == "SCHEDULED"]


def fmt_line(a: Dict[str, Any]) -> str:
    who = a.get("interviewers") or "—"
    mod = a.get("modality") or ""
    return (f"{a['display']:<26} {a['company'][:20]:<20} {a['role_title'][:34]:<34} "
            f"{a['duration_min']:>3}m  {who[:18]:<18} {mod[:14]}")


def main() -> int:
    ap = argparse.ArgumentParser(description="FLASHPOINT appointments ledger")
    ap.add_argument("--sync", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--upcoming", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.sync:
        r = sync()
        print(f"added={r['added']} updated={r['updated']} markedMissed={r['markedMissed']} "
              f"extracted={r['total']}")
        if a.json:
            print(json.dumps(r, indent=2))
        return 0

    if a.upcoming:
        rows = upcoming(a.days)
    else:
        rows = list_appointments(days_ahead=a.days)

    if a.json:
        print(json.dumps(rows, indent=2))
        return 0

    if not rows:
        print("No appointments in range.")
        return 0
    print(f"\n{'WHEN (PT)':<26} {'COMPANY':<20} {'ROLE':<34} {'DUR':>4}  "
          f"{'INTERVIEWER':<18} {'MODALITY':<14}")
    print("-" * 124)
    for r in rows:
        flag = "" if r.get("status") == "SCHEDULED" else f"  <{r.get('status')}>"
        print(fmt_line(r) + flag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
