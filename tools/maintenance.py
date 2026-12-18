#!/usr/bin/env python3
"""
maintenance.py — Scheduled lifecycle maintenance for FLASHPOINT.

Runs daily (or on demand):
  1. Archive sweep     — dormant >15d, failures >3d, rejected/closed -> archived
  2. Archive purge     — hard-delete anything archived >65d ago
  3. Follow-up checkpoints — post to Discord for OPERATOR APPROVAL (never sends)
  4. Bloat report      — identifies caches/scratch/logs that are safe to remove

Nothing here sends follow-up email. Checkpoints are notification-only.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

STATE = ROOT / "jobagent" / "state"
DISCORD_CFG = STATE / "discord.json"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from application_gate import due_followups, sweep_archive, status as gate_status  # noqa: E402


def discord_post(text: str) -> bool:
    try:
        cfg = json.loads(DISCORD_CFG.read_text(encoding="utf-8"))
    except Exception:
        return False
    tok, ch = cfg.get("token", ""), cfg.get("channelId", "")
    if not tok or not ch:
        return False
    try:
        body = json.dumps({"content": text[:1900]}).encode()
        req = urllib.request.Request(
            f"https://discord.com/api/v10/channels/{ch}/messages",
            data=body,
            headers={
                "Authorization": f"Bot {tok}",
                "Content-Type": "application/json",
                # Cloudflare in front of Discord rejects urllib's default UA (403/1010).
                "User-Agent": "DiscordBot (https://flashpoint.local, 1.0)",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status == 200
    except Exception:
        return False


def bloat_report() -> list:
    """Identify reclaimable space. Report only; never deletes."""
    findings = []
    targets = [
        ("__pycache__", "bytecode caches (regenerated automatically)"),
        (".pytest_cache", "test cache"),
        ("_chrome_verify_profile", "headless verification profile"),
        ("_chrome_overhaul_profile", "headless verification profile"),
        ("_chrome_timing_profile", "headless verification profile"),
        ("_chrome_sched_profile", "headless verification profile"),
        ("_chrome_discord_profile", "discord setup profile"),
        ("_chrome_t2", "headless profile"),
    ]
    for name, why in targets:
        p = STATE / name
        if p.exists():
            try:
                size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                findings.append({"path": str(p.relative_to(ROOT)), "bytes": size, "why": why})
            except Exception:
                pass
    # stale db backups older than 7 days
    cutoff = time.time() - 7 * 86400
    for p in STATE.glob("_flashpoint_pre_archive_*.db"):
        if p.stat().st_mtime < cutoff:
            findings.append({"path": str(p.relative_to(ROOT)), "bytes": p.stat().st_size,
                             "why": "pre-archive DB backup older than 7 days"})
    # oversized logs
    for p in STATE.glob("*.log"):
        try:
            if p.stat().st_size > 2_000_000:
                findings.append({"path": str(p.relative_to(ROOT)), "bytes": p.stat().st_size,
                                 "why": "log over 2 MB"})
        except Exception:
            pass
    return sorted(findings, key=lambda x: -x["bytes"])


def main() -> int:
    ap = argparse.ArgumentParser(description="FLASHPOINT lifecycle maintenance")
    ap.add_argument("--run", action="store_true", help="archive + purge + notify")
    ap.add_argument("--apply", action="store_true", help="actually write archive changes")
    ap.add_argument("--bloat", action="store_true", help="report reclaimable space only")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    out = {}

    if a.bloat:
        items = bloat_report()
        total = sum(i["bytes"] for i in items)
        if a.json:
            print(json.dumps({"findings": items, "totalBytes": total}, indent=2))
            return 0
        print("\nBLOAT REPORT (nothing deleted)")
        print("=" * 66)
        for i in items:
            print(f"  {i['bytes']/1e6:>7.1f} MB  {i['path']:<46} {i['why']}")
        print("=" * 66)
        print(f"  reclaimable: {total/1e6:.1f} MB")
        return 0

    if not a.run:
        print(json.dumps(gate_status(), indent=2))
        return 0

    # 1+2: archive sweep and purge
    sweep = sweep_archive(apply=a.apply)
    out["archive"] = {"archived": sweep["archiveCount"], "purged": sweep["purgeCount"],
                      "byReason": sweep.get("byReason", {}), "applied": sweep["applied"]}

    # 3: follow-up checkpoints -> operator approval
    fu = due_followups()
    out["dueFollowups"] = len(fu)
    out["followups"] = fu[:25]

    if fu and a.apply:
        lines = ["**FLASHPOINT — follow-up checkpoints due**",
                 "_Nothing has been sent. Approve each before any follow-up goes out._", ""]
        for f in fu[:10]:
            lines.append(f"• **{f['company']}** — {f['title'][:44]}")
            lines.append(f"    applied {f['daysSinceApplied']}d ago · checkpoint {f['checkpoint']}")
        if len(fu) > 10:
            lines.append(f"\n…and {len(fu)-10} more.")
        lines.append("\nReply `!queue` for staged replies, or approve in the dashboard.")
        out["notified"] = discord_post("\n".join(lines))
    else:
        out["notified"] = False

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
