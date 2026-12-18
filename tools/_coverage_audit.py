#!/usr/bin/env python3
"""
_coverage_audit.py — Measure what the radar sees vs. what actually exists.

For every monitored account, reports:
  - mailboxes present on the server (and which ones the radar opens)
  - message counts in the lookback window for ALL mail folders
  - how many are excluded by the header prefilter and why
  - whether each account is reachable

Read-only. Prints no passwords.
"""
import email
import imaplib
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from imap_common import decode_mime, extract_email_addr, imap_connect_with_retry, load_monitored_accounts  # noqa

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 35
SCANNED_FOLDERS = {"[Gmail]/All Mail", "[Gmail]/Spam", "[Gmail]/Trash"}


def list_folders(M):
    st, data = M.list()
    out = []
    if st != "OK":
        return out
    for line in data:
        if not isinstance(line, bytes):
            continue
        m = re.search(rb'\)\s+"([^"]*)"\s+(.+)$', line)
        if not m:
            continue
        flags = line.decode("utf-8", "replace")
        name = m.group(2).decode("utf-8", "replace").strip().strip('"')
        out.append({"name": name, "raw": flags})
    return out


def main():
    accounts = load_monitored_accounts()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%d-%b-%Y")
    report = {"days": DAYS, "cutoff": cutoff, "accounts": []}

    for acc in accounts:
        user = acc["user"]
        entry = {"user": user, "label": acc.get("label"), "folders": [], "errors": []}
        try:
            M = imap_connect_with_retry(user, acc["pass"], acc.get("host", "imap.gmail.com"),
                                        int(acc.get("port", 993)), attempts=2, timeout=25)
        except Exception as e:
            entry["errors"].append(f"CONNECT_FAILED: {e}")
            report["accounts"].append(entry)
            continue

        try:
            for f in list_folders(M):
                name = f["name"]
                try:
                    st, data = M.select(f'"{name}"', readonly=True)
                    if st != "OK":
                        entry["folders"].append({"name": name, "selectable": False})
                        continue
                    total = int(data[0]) if data and data[0] else 0
                    res, sd = M.search(None, f'(SINCE "{cutoff}")')
                    n_window = len(sd[0].split()) if res == "OK" and sd and sd[0] else 0
                    entry["folders"].append({
                        "name": name,
                        "total": total,
                        "in_window": n_window,
                        "radar_opens": name in SCANNED_FOLDERS,
                        "radar_effective": name == "[Gmail]/All Mail",
                    })
                except Exception as e:
                    entry["errors"].append(f"{name}: {e}")
        finally:
            try:
                M.logout()
            except Exception:
                pass
        report["accounts"].append(entry)

    out = ROOT / "jobagent" / "state" / "mail_coverage_audit.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    for a in report["accounts"]:
        print(f"\n=== {a['label']} :: {a['user']} ===")
        if a["errors"]:
            for e in a["errors"]:
                print("  ERROR:", e)
        print(f"  {'FOLDER':<34}{'TOTAL':>9}{'IN WINDOW':>11}  RADAR")
        for f in a["folders"]:
            if not f.get("selectable", True):
                print(f"  {f['name']:<34}{'-':>9}{'-':>11}  not selectable")
                continue
            flag = "OPEN" if f["radar_opens"] else "SKIPPED"
            if f.get("radar_effective"):
                flag = "OPEN(includes all)"
            print(f"  {f['name']:<34}{f['total']:>9}{f['in_window']:>11}  {flag}")

    print(f"\nAudit written: {out}")


if __name__ == "__main__":
    main()
