#!/usr/bin/env python3
"""
_verify_mail_access.py — Read-only connectivity probe for every monitored inbox.

Proves, per account:
  1. Credentials resolve (DPAPI vault for primary, email.json for secondaries).
  2. IMAP SSL login succeeds and the mailbox can be selected.
  3. INBOX message counts are readable.

Never prints passwords. Exits non-zero if any account fails.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from imap_common import (  # noqa: E402
    IMAPAuthError,
    imap_connect_with_retry,
    load_monitored_accounts,
    uid_search,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    accounts = load_monitored_accounts()
    if not accounts:
        print("[FAIL] No credentials resolved from DPAPI vault or email.json")
        return 2

    print(f"Resolved {len(accounts)} monitored account(s)\n")
    failures = 0
    report = []

    for acc in accounts:
        user = acc["user"]
        label = acc.get("label", "secondary")
        host = acc.get("host", "imap.gmail.com")
        port = int(acc.get("port", 993))
        entry = {"user": user, "label": label, "host": host, "port": port}

        try:
            M = imap_connect_with_retry(user, acc["pass"], host, port, attempts=2, timeout=25)
        except IMAPAuthError as exc:
            entry.update(ok=False, error=f"AUTH_REJECTED: {exc}")
            print(f"[FAIL] {label:<10} {user}  -> auth rejected")
            failures += 1
            report.append(entry)
            continue
        except Exception as exc:
            entry.update(ok=False, error=f"CONNECT_FAILED: {exc}")
            print(f"[FAIL] {label:<10} {user}  -> connect failed: {exc}")
            failures += 1
            report.append(entry)
            continue

        try:
            st, data = M.select("INBOX", readonly=True)
            inbox_total = int(data[0]) if st == "OK" and data and data[0] else 0
            try:
                st2, data2 = M.status("INBOX", "(MESSAGES UNSEEN)")
                status_raw = data2[0].decode("utf-8", "replace") if st2 == "OK" and data2 else ""
            except Exception:
                status_raw = ""
            recent = len(uid_search(M, '(SINCE "01-Dec-2026")'))
            entry.update(
                ok=True,
                inbox_total=inbox_total,
                inbox_status=status_raw,
                messages_since_dec1=recent,
            )
            print(
                f"[ OK ] {label:<10} {user}  -> INBOX {inbox_total:>6} msgs | "
                f"since 01-Dec-2026: {recent:>4}"
            )
        finally:
            try:
                M.logout()
            except Exception:
                pass
        report.append(entry)

    out = ROOT / "jobagent" / "state" / "mail_access_verification.json"
    out.write_text(json.dumps({"accounts": report}, indent=2), encoding="utf-8")
    print(f"\nArtifact: {out}")

    if failures:
        print(f"\n[FAIL] {failures} account(s) unreachable")
        return 1
    print("\n[PASS] All monitored inboxes reachable")
    return 0


if __name__ == "__main__":
    sys.exit(main())
