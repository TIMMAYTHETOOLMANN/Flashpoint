#!/usr/bin/env python3
"""
relay_ping.py — FLASHPOINT Jarvis Relay Health & Selective Email Ping Helper.

Usage:
  python tools/relay_ping.py --list-json
  python tools/relay_ping.py --ping <email|ALL>
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from imap_common import load_monitored_accounts


def get_emails() -> list[str]:
    accounts = load_monitored_accounts()
    emails = []
    for acct in accounts:
        addr = str(acct.get("user") or "").strip()
        if addr and addr not in emails:
            emails.append(addr)
    return emails


def send_ping(target_email: str) -> dict:
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    payload = {
        "to": target_email,
        "subject": "FLASHPOINT Jarvis — Operational Integrity & Connectivity Ping",
        "text": (
            f"FLASHPOINT Jarvis Connectivity Confirmation\n\n"
            f"Timestamp: {now_utc}\n"
            f"Recipient: {target_email}\n"
            f"Status: Operational integrity and SMTP/IMAP relay verified.\n\n"
            f"You requested this targeted connectivity ping from Discord."
        ),
        "requireAttachments": False,
    }
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "email_sender.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=str(ROOT),
        timeout=60,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    ok = False
    err_msg = ""
    for line in out.splitlines():
        if "@@SENT@@" in line:
            try:
                parsed = json.loads(line.split("@@SENT@@", 1)[1])
                ok = bool(parsed.get("ok"))
                if not ok and parsed.get("error"):
                    err_msg = str(parsed.get("error"))
            except Exception:
                pass
    if not ok and proc.returncode == 0 and '"ok":true' in out.replace(" ", ""):
        ok = True
    res = {"email": target_email, "ok": ok, "code": proc.returncode}
    if err_msg:
        res["error"] = err_msg
    return res


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list-json", action="store_true")
    parser.add_argument("--ping", type=str, default="")
    args = parser.parse_args()

    emails = get_emails()
    if args.list_json:
        print(json.dumps({"ok": True, "emails": emails}))
        return 0

    if args.ping:
        target = args.ping.strip()
        targets = emails if target.upper() == "ALL" else [e for e in emails if e.lower() == target.lower()]
        if not targets:
            print(json.dumps({"ok": False, "error": f"Unknown monitored email: {target}"}))
            return 1
        results = [send_ping(addr) for addr in targets]
        all_ok = all(r["ok"] for r in results)
        first_err = next((r.get("error") for r in results if r.get("error")), "")
        out_obj = {"ok": all_ok, "results": results}
        if first_err:
            out_obj["error"] = first_err
        print(json.dumps(out_obj))
        return 0 if all_ok else 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
