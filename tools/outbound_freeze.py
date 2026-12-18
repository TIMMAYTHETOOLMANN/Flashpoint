#!/usr/bin/env python3
"""
outbound_freeze.py — Operator kill switch for all outbound email.

An unrequested / duplicated follow-up reached a recruiter inbox on 2026-12-10.
This tool holds every outbound send (automated, agent-driven, or Discord-triggered)
until the operator explicitly lifts it.

The switch is enforced in tools/email_sender.py, the single SMTP chokepoint, and
fails CLOSED: if the freeze file exists for any reason, sends are refused.

Usage:
    python tools/outbound_freeze.py           # show status
    python tools/outbound_freeze.py --engage  # engage freeze (idempotent)
    python tools/outbound_freeze.py --lift    # lift freeze — explicit operator action only
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
FREEZE_FILE = ROOT / "jobagent" / "state" / "OUTBOUND_FREEZE.json"


def status() -> dict:
    if not FREEZE_FILE.exists():
        return {"frozen": False, "path": str(FREEZE_FILE)}
    try:
        rec = json.loads(FREEZE_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        return {"frozen": True, "path": str(FREEZE_FILE), "error": f"unreadable: {e}"}
    return {"frozen": True, "path": str(FREEZE_FILE), **rec}


def engage(reason: str) -> dict:
    FREEZE_FILE.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "active": True,
        "reason": reason,
        "engaged_at": datetime.now(timezone.utc).isoformat(),
        "scope": "ALL outbound email: automated follow-ups, staged reply approvals, "
                 "Discord-triggered sends, and any agent-invoked email_sender call.",
        "lift": "python tools/outbound_freeze.py --lift  (explicit operator approval only)",
    }
    if FREEZE_FILE.exists():
        try:
            prev = json.loads(FREEZE_FILE.read_text(encoding="utf-8"))
            rec.setdefault("history", prev.get("history", []))
        except Exception:
            pass
    FREEZE_FILE.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return {"ok": True, **rec}


def lift(by: str) -> dict:
    if not FREEZE_FILE.exists():
        return {"ok": True, "frozen": False, "note": "already unfrozen"}
    try:
        prev = json.loads(FREEZE_FILE.read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    hist = prev.get("history", [])
    hist.append({"engaged_at": prev.get("engaged_at"), "reason": prev.get("reason"), "lifted_at": datetime.now(timezone.utc).isoformat(), "lifted_by": by})
    ar = FREEZE_FILE.with_suffix(".lifted.json")
    ar.write_text(json.dumps({"history": hist}, indent=2), encoding="utf-8")
    FREEZE_FILE.unlink()
    return {"ok": True, "frozen": False, "lifted_by": by, "archive": str(ar)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Outbound email freeze (kill switch)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--engage", action="store_true", help="engage the freeze")
    g.add_argument("--lift", action="store_true", help="lift the freeze (operator approval only)")
    ap.add_argument("--reason", default="Unrequested duplicate follow-up reached a recruiter inbox.")
    ap.add_argument("--by", default="operator")
    a = ap.parse_args()

    if a.engage:
        print(json.dumps(engage(a.reason), indent=2))
        return 0
    if a.lift:
        print(json.dumps(lift(a.by), indent=2))
        return 0

    st = status()
    print(json.dumps(st, indent=2))
    print("\nOUTBOUND IS FROZEN" if st["frozen"] else "\noutbound is NOT frozen")
    return 0


if __name__ == "__main__":
    sys.exit(main())
