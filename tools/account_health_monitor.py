#!/usr/bin/env python3
"""
account_health_monitor.py — FLASHPOINT Account Health & Credential Validation.

Verifies IMAP SSL connectivity across all monitored accounts (Primary DPAPI + Secondary).
Logs results via FlashpointDB (WAL + BEGIN IMMEDIATE) to `events` table,
and triggers a loud CRITICAL toast + notification on auth/connectivity failures.
"""
import argparse
import json
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from db_state import FlashpointDB
from imap_common import IMAPAuthError, imap_connect_with_retry, load_monitored_accounts
from notify_toast import send_toast

socket.setdefaulttimeout(15)


def check_imap_health(acc: Dict[str, Any]) -> Dict[str, Any]:
    """Attempt IMAP login (with retry on transient timeouts) and return health dict."""
    user = acc["user"]
    label = acc.get("label", "secondary")
    result: Dict[str, Any] = {
        "account": user,
        "label": label,
        "status": "UNKNOWN",
        "latency_ms": None,
        "inbox_count": None,
        "error": None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    t0 = time.time()
    try:
        M = imap_connect_with_retry(
            user=user,
            password=acc["pass"],
            host=acc.get("host", "imap.gmail.com"),
            port=int(acc.get("port", 993)),
            attempts=2,
            timeout=15,
        )
        st, data = M.select("INBOX", readonly=True)
        if st == "OK":
            result["status"] = "HEALTHY"
            result["inbox_count"] = int(data[0]) if data and data[0] else 0
        else:
            result["status"] = "SELECT_FAILED"
            result["error"] = f"INBOX select returned {st}"
        try:
            M.logout()
        except Exception:
            pass
    except IMAPAuthError as exc:
        result["status"] = "AUTH_FAILED"
        result["error"] = str(exc)
    except (ConnectionError, socket.timeout, TimeoutError) as exc:
        result["status"] = "TIMEOUT"
        result["error"] = str(exc)
    except Exception as exc:
        result["status"] = "ERROR"
        result["error"] = str(exc)

    result["latency_ms"] = int((time.time() - t0) * 1000)
    return result


def run_health_check(verbose: bool = True, daily_only: bool = False) -> List[Dict[str, Any]]:
    """Run IMAP health self-test across all accounts; skip if `daily_only=True` and checked <24h ago."""
    db = FlashpointDB()

    if daily_only and (
        db.has_recent_event("ACCOUNT_HEALTH_OK", within_hours=24.0)
        or db.has_recent_event("ACCOUNT_HEALTH_FAIL", within_hours=24.0)
    ):
        latest = db.get_latest_account_health()
        all_ok = bool(latest) and all(x.get("status") == "HEALTHY" for x in latest)
        if all_ok:
            if verbose:
                print(f"[🏥] Account Health: verified <24h ago ({len(latest)}/{len(latest)} healthy).")
            return latest

    if verbose:
        print("\n[🏥] FLASHPOINT Account Health Monitor")
        print("-" * 52)

    accounts = load_monitored_accounts()
    if not accounts:
        msg = "No monitored email accounts configured in DPAPI vault or email.json."
        if verbose:
            print(f"  🔴 {msg}")
        db.log_event("account_health_monitor", "ACCOUNT_HEALTH_FAIL", {"error": msg})
        db.add_notification("🔴 EMAIL CONFIG MISSING", msg, level="CRITICAL", category="account_health")
        send_toast("🔴 EMAIL CONFIG MISSING", msg, "hand")
        return []

    results: List[Dict[str, Any]] = []
    for acc in accounts:
        if verbose:
            print(f"  [*] Checking {acc['user']} ({acc['label']})...", end=" ", flush=True)
        r = check_imap_health(acc)
        results.append(r)

        event_type = "ACCOUNT_HEALTH_OK" if r["status"] == "HEALTHY" else "ACCOUNT_HEALTH_FAIL"
        db.log_event("account_health_monitor", event_type, r)

        if r["status"] == "HEALTHY":
            if verbose:
                print(f"✅ HEALTHY ({r['latency_ms']}ms, inbox={r.get('inbox_count', '?')})")
        else:
            if verbose:
                print(f"🔴 {r['status']}: {r.get('error', '')}")
            db.add_notification(
                f"🔴 ACCOUNT HEALTH FAILURE: {r['account']}",
                f"Status: {r['status']} | {r.get('error', '')}",
                level="CRITICAL",
                category="account_health",
            )
            send_toast(
                f"🔴 ACCOUNT HEALTH FAILURE: {r['account']}",
                f"Status: {r['status']} | {r.get('error', '')}",
                "hand",
            )

    healthy = sum(1 for r in results if r["status"] == "HEALTHY")
    if verbose:
        print(f"  [✓] {healthy}/{len(results)} accounts healthy.")

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FLASHPOINT Account Health Monitor")
    parser.add_argument("--daily", action="store_true", help="Skip if already checked healthy within 24h")
    parser.add_argument("--json", action="store_true", help="Print JSON summary")
    args = parser.parse_args()

    res = run_health_check(verbose=not args.json, daily_only=args.daily)
    if args.json:
        print(json.dumps(res, indent=2))
    if res and any(r.get("status") != "HEALTHY" for r in res):
        sys.exit(1)
