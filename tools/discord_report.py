#!/usr/bin/env python3
"""
discord_report.py — Post a system-wide forensic status + interactive decision staging
into the Discord control channel.

Reads live state (forensic_status.json, scheduling_requests, application_gate) and
posts a structured report. Decision cards are posted by discord_bridge.mjs --push so
the buttons stay bound to the same approval path as the dashboard.

Usage:
    python tools/discord_report.py            # post the forensic status report
    python tools/discord_report.py --dry-run  # print, do not post
"""
import argparse
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "jobagent" / "state"
sys.path.insert(0, str(ROOT / "tools"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from application_gate import find_duplicates, due_followups, status as gate_status  # noqa: E402
from appointments import upcoming as upcoming_appointments, list_appointments  # noqa: E402


def load_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def build_report() -> dict:
    f = load_json(STATE / "forensic_status.json", {})
    pending = load_json(STATE / "scheduling_requests.json", [])
    jobs = f.get("jobs", [])
    k = f.get("kpis", {})
    accounts = f.get("accountsScanned", [])

    dist = {}
    for j in jobs:
        dist[j.get("status", "?")] = dist.get(j.get("status", "?"), 0) + 1

    scan = f.get("scanTimestamp", "")
    try:
        dt = datetime.fromisoformat(scan.replace("Z", "+00:00"))
        mins = max(0, round((datetime.now(timezone.utc) - dt).total_seconds() / 60))
        age = f"{mins}m ago"
    except Exception:
        age = "unknown"

    dupes = find_duplicates()
    followups = due_followups()
    appts = upcoming_appointments(14)

    fields = [
        {"name": "🎯 Interviews", "value": str(dist.get("INTERVIEW_INVITE", 0)), "inline": True},
        {"name": "📅 Scheduled", "value": str(len(appts)), "inline": True},
        {"name": "📝 Assessments", "value": str(dist.get("ASSESSMENT_PENDING", 0)), "inline": True},
        {"name": "👤 Human Recruiters", "value": str(dist.get("RECRUITER_CONTACT", 0)), "inline": True},
        {"name": "✅ Confirmed", "value": str(dist.get("APPLICATION_CONFIRMED", 0)), "inline": True},
        {"name": "📡 Awaiting", "value": str(dist.get("RADIO_SILENCE", 0)), "inline": True},
        {"name": "🗄️ Rejected", "value": str(dist.get("REJECTED", 0)), "inline": True},
        {"name": "⚠️ Bounces", "value": str(k.get("totalBounces", 0)), "inline": True},
        {"name": "⏰ Follow-ups due", "value": str(len(followups)), "inline": True},
        {"name": "🔁 Duplicate risk", "value": str(len(dupes)), "inline": True},
    ]

    # Confirmed bookings are commitments — surface them first, as their own field
    if appts:
        lines = []
        for a in appts[:5]:
            mins = a.get("minutesUntil", 0)
            h, m = divmod(abs(mins), 60)
            rel = f"in {h}h {m}m" if mins >= 0 else f"{h}h {m}m ago"
            lines.append(f"**{a['display']}** — {a['company']} · {a['role_title'][:40]} ({rel})")
        fields.insert(0, {"name": "📅 Confirmed Appointments", "value": "\n".join(lines), "inline": False})

    emails = "\n".join(
        f"`{a.get('user','?')[:30]}` — {a.get('evaluatedMessages',0)} msgs"
        for a in accounts
    ) or "none"

    return {
        "embeds": [{
            "title": "⚡ FLASHPOINT — Forensic System Status",
            "color": 0xD4A847,
            "description":
                f"**Scan:** {age} · **Evaluated:** {f.get('totalMessagesEvaluated',0):,} · "
                f"**Matched:** {f.get('totalMatchedMessages',0):,}\n"
                f"**Submitted (live):** {k.get('totalSubmitted',0)}\n\n"
                f"**Inboxes**\n{emails}",
            "fields": fields,
            "footer": {"text": "!status · !queue · !scan — nothing sends without approval"},
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }]
    }


def post(payload: dict) -> bool:
    cfg = load_json(STATE / "discord.json", {})
    tok, ch = cfg.get("token", ""), cfg.get("channelId", "")
    if not tok or not ch:
        print("[FAIL] discord.json missing token/channelId")
        return False
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{ch}/messages",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bot {tok}",
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://flashpoint.local, 1.0)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status == 200
    except Exception as e:
        print("[FAIL] post:", e)
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    rep = build_report()
    if a.dry_run:
        print(json.dumps(rep, indent=2)[:2000])
        return 0
    ok = post(rep)
    print("[OK] forensic report posted to Discord" if ok else "[FAIL] could not post")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
