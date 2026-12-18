#!/usr/bin/env python3
"""
_prefilter_audit.py — Quantify how much mail the radar's header prefilter discards.

The radar fetches only headers and drops a message BEFORE classifying it when:
  (a) the sender matches one of our own addresses,
  (b) the sender is in MARKETING_EXACT_SENDERS,
  (c) the sender matches NON_EMPLOYER_DOMAINS,
  (d) the header does not mention a tracked company AND has no ATS indicator AND
      is not a generic human-looking reply.

This script samples the lookback window and buckets every dropped message so we can
see whether real employer mail is being lost. Read-only; no writes to state.
"""
import email
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from imap_common import decode_mime, extract_email_addr, imap_connect_with_retry, load_monitored_accounts  # noqa
from forensic_email_scanner import (  # noqa
    MARKETING_EXACT_SENDERS,
    NON_EMPLOYER_DOMAINS,
    _match_company_names,
    build_company_token_map,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 35
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 0  # 0 = all

ATS_INDICATORS = (
    "greenhouse", "lever.co", "ashbyhq", "myworkday", "icims", "smartrecruiters",
    "rippling", "jobvite", "gem.com", "calendly", "goodtime.io", "guide.co",
    "hackerrank", "codesignal", "hirevue", "karat", "testgorilla", "coderpad",
    "applytojob", "applicantemails", "obrajobs", "paylocity", "tal.net",
    "recruiting", "talent", "application", "interview",
)
SELF_TOKENS = ("timothyroessel", "roesseltimothy", "timothyrosell", "gsxrrwolf")


def main():
    # Rebuild the tracked-company token map from the DB the same way the scanner does.
    import sqlite3
    db = ROOT / "jobagent" / "state" / "flashpoint.db"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    jobs = [dict(r) for r in conn.execute(
        "SELECT job_id, company, title, url FROM jobs WHERE status IN ('submitted','queued_outreach','following_up','replied')"
    )]
    conn.close()
    token_map = build_company_token_map(jobs)
    print(f"Tracked companies: {len(token_map)}  |  window: {DAYS}d\n")

    cutoff = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%d-%b-%Y")
    keep = Counter()
    drop = Counter()
    drop_samples = []

    for acc in load_monitored_accounts():
        user = acc["user"]
        try:
            M = imap_connect_with_retry(user, acc["pass"], acc.get("host", "imap.gmail.com"),
                                        int(acc.get("port", 993)), attempts=2, timeout=25)
        except Exception as e:
            print(f"[skip] {user}: {e}")
            continue
        try:
            st, _ = M.select('"[Gmail]/All Mail"', readonly=True)
            if st != "OK":
                continue
            res, data = M.search(None, f'(SINCE "{cutoff}")')
            if res != "OK" or not data or not data[0]:
                continue
            ids = data[0].split()
            if LIMIT:
                ids = ids[-LIMIT:]
            for i in range(0, len(ids), 100):
                chunk = b",".join(ids[i:i + 100])
                fr, fd = M.fetch(chunk, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])")
                if fr != "OK" or not fd:
                    continue
                for item in fd:
                    if not isinstance(item, tuple) or len(item) < 2:
                        continue
                    h = email.message_from_bytes(item[1])
                    subj = decode_mime(h.get("Subject", ""))
                    sender = decode_mime(h.get("From", ""))
                    addr = extract_email_addr(sender)
                    blob = f"{subj} {sender} {addr}".lower()

                    if any(s in addr for s in SELF_TOKENS):
                        drop["self"] += 1
                        continue
                    if addr in MARKETING_EXACT_SENDERS:
                        drop["marketing_list"] += 1
                        continue
                    if any(nd in addr for nd in NON_EMPLOYER_DOMAINS):
                        drop["domain_blocklist"] += 1
                        if len(drop_samples) < 40:
                            drop_samples.append(("domain_blocklist", addr, subj[:80]))
                        continue
                    comps = _match_company_names(blob, token_map)
                    ats = any(x in blob for x in ATS_INDICATORS)
                    generic = ("job", "role", "position", "career", "hiring", "recruit",
                               "resume", "candidate", "interview", "application", "applied",
                               "apprentice", "trade")
                    if comps or ats or any(g in blob for g in generic):
                        keep["survives_prefilter"] += 1
                    else:
                        drop["no_company_no_ats_no_generic"] += 1
                        if len(drop_samples) < 40:
                            drop_samples.append(("no_signal", addr, subj[:80]))
        finally:
            try:
                M.logout()
            except Exception:
                pass

    total = sum(keep.values()) + sum(drop.values())
    print(f"Messages scanned: {total}")
    print(f"\n{'BUCKET':<34}{'COUNT':>8}{'%':>8}")
    for k, v in keep.most_common() + drop.most_common():
        print(f"{k:<34}{v:>8}{100.0*v/max(total,1):>7.1f}%")

    print("\nSample of dropped messages (are any real employer mail?):")
    for kind, addr, subj in drop_samples[:25]:
        print(f"  [{kind}] {addr[:44]:<44} | {subj}")


if __name__ == "__main__":
    main()
