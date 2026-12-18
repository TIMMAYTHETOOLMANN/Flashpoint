#!/usr/bin/env python3
"""
verify_submission.py — Real-time automated host receipt verification via IMAP SSL.

Polls the candidate's DPAPI-protected target inbox accounts (Primary + Secondary)
for genuine confirmation emails from employers following an application submission.
Filters out OTP/security-code emails and enforces a submission timestamp floor
so prior receipts from the same company never trigger false positives.
"""
import email
from email.header import decode_header
import email.utils
import imaplib
import json
import re
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from imap_common import extract_body_text, load_monitored_accounts

CONFIRMATION_PATTERNS = [
    r"thank you for (?:applying|your application|submitting)",
    r"thanks for (?:applying|your application|submitting)",
    r"(?:we(?:'ve| have) received|received) your application",
    r"application (?:received|submitted|confirmation)",
    r"confirmation of your application",
    r"your application (?:to|for|with)\s+",
    r"application successfully submitted",
    r"thank you for your interest in\s+",
]
COMPILED_CONFIRM = [re.compile(p, re.I) for p in CONFIRMATION_PATTERNS]

OTP_OR_NOISE_PATTERNS = [
    r"security code",
    r"verification code",
    r"one-time (?:passcode|code)",
    r"verify your email",
    r"reset your password",
]
COMPILED_NOISE = [re.compile(p, re.I) for p in OTP_OR_NOISE_PATTERNS]

KNOWN_EMPLOYER_GUARD = [
    "spacex", "anthropic", "anduril", "openai", "together", "hadrian", "skydio",
    "coreweave", "scale", "figure", "databricks", "relativity", "stoke",
    "oklo", "waymo", "zipline", "xai", "crusoe", "saronic", "perplexity",
    "cursor", "verkada", "tenstorrent", "psiquantum", "ionq", "nuro", "epirus",
    "vast", "zoox", "redwood", "agility", "palantir", "speechify", "clenera",
]


def decode_str(s):
    if not s:
        return ""
    decoded_list = decode_header(s)
    parts = []
    for text, encoding in decoded_list:
        if isinstance(text, bytes):
            try:
                parts.append(text.decode(encoding or "utf-8", errors="replace"))
            except Exception:
                parts.append(text.decode("latin1", errors="replace"))
        else:
            parts.append(str(text))
    return "".join(parts)


def _select_accounts(account_email=None):
    accounts = load_monitored_accounts()
    if not accounts:
        raise ValueError("No monitored email accounts available in DPAPI vault or email.json")
    if account_email:
        target = account_email.strip().lower()
        matched = [a for a in accounts if a["user"].strip().lower() == target]
        if matched:
            return matched
    # Check primary account first, then secondary accounts
    return sorted(accounts, key=lambda a: (0 if a.get("is_primary") else 1))


def _message_epoch(date_hdr: str) -> float | None:
    if not date_hdr:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(date_hdr)
        if dt is None:
            return None
        return dt.timestamp()
    except Exception:
        return None


def verify_application(
    company="",
    title="",
    job_id="",
    wait_seconds=60,
    interval=5,
    notify=True,
    account_email=None,
    min_epoch=None,
):
    """
    Polls configured target inbox(es) for an automated employer confirmation email
    received at or after `min_epoch` (defaults to current time - 120s).
    """
    start_time = time.time()
    floor_epoch = float(min_epoch) if min_epoch is not None else (start_time - 120.0)
    company_clean = (company or "").strip().lower()

    if not account_email and ("nike" in company_clean or "nke" in company_clean):
        account_email = "gsxrrwolf@gmail.com"

    accounts = _select_accounts(account_email=account_email)
    stop_words = {"inc", "llc", "corp", "the", "technologies", "industries", "space", "labs", "ai", "robotics", "systems", "group", "solutions"}
    company_words = [w for w in re.split(r"\W+", company_clean) if len(w) >= 3 and w not in stop_words]
    if not company_words and company_clean:
        company_words = [w for w in re.split(r"\W+", company_clean) if len(w) >= 2]
    if company_clean in ("xai", "x.ai"):
        company_words.extend(["xai", "x.ai", "spacexsi"])
    company_compact = re.sub(r"[^a-z0-9]+", "", company_clean)

    print(
        f"[VERIFY-SUBMISSION] Polling target account(s) ({', '.join(a['user'] for a in accounts)}) "
        f"for confirmation email from '{company}' (max {wait_seconds}s)..."
    )

    while time.time() - start_time < wait_seconds:
        for acc in accounts:
            client = None
            try:
                client = imaplib.IMAP4_SSL(acc.get("host", "imap.gmail.com"), int(acc.get("port", 993)), timeout=25)
                client.login(acc["user"], acc["pass"])
                sel_count = None
                for folder in ("INBOX", '"[Gmail]/All Mail"'):
                    try:
                        st, sdata = client.select(folder, readonly=True)
                        if st == "OK" and sdata and sdata[0]:
                            sel_count = int(sdata[0])
                            break
                    except (imaplib.IMAP4.error, ValueError, TypeError):
                        continue

                if not sel_count or sel_count <= 0:
                    continue

                start_seq = max(1, sel_count - 29)
                res_fetch, fetched = client.fetch(
                    f"{start_seq}:{sel_count}",
                    "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])",
                )
                if res_fetch != "OK" or not fetched:
                    continue

                header_items = []
                for item in fetched:
                    if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                        m_seq = re.match(rb"^(\d+)\s+", item[0] or b"")
                        seq_id = m_seq.group(1) if m_seq else b"0"
                        header_items.append((seq_id, item[1]))

                for msg_id, hdr_bytes in reversed(header_items):
                    msg = email.message_from_bytes(hdr_bytes)
                    from_hdr = decode_str(msg.get("From", ""))
                    subject_hdr = decode_str(msg.get("Subject", ""))
                    date_hdr = msg.get("Date", "")
                    from_low = from_hdr.lower()
                    subj_low = subject_hdr.lower()

                    # Ignore self-sent debrief emails
                    if acc["user"].lower() in from_low or "flashpoint" in subj_low:
                        continue

                    # Ignore OTP / verification code / password reset messages
                    if any(np.search(subj_low) for np in COMPILED_NOISE):
                        continue

                    # Enforce timestamp floor so prior applications' receipts do not falsely match
                    msg_ts = _message_epoch(date_hdr)
                    if msg_ts is not None and msg_ts < floor_epoch:
                        continue

                    # Cross-employer collision guard (xAI confirmation emails arrive from x.ai / SpaceXSI)
                    belongs_to_other = False
                    for other_comp in KNOWN_EMPLOYER_GUARD:
                        if other_comp in subj_low or other_comp in from_low:
                            if company_clean in ("xai", "x.ai") and other_comp == "spacex" and ("x.ai" in from_low or "spacexsi" in subj_low):
                                continue
                            if other_comp not in company_clean and not any(other_comp in w for w in company_words):
                                belongs_to_other = True
                                break
                    if belongs_to_other:
                        continue

                    header_blob = f"{from_low} {subj_low}"
                    title_words = [
                        w for w in re.split(r"\W+", str(title or "").lower())
                        if len(w) >= 4 and w not in {"senior", "staff", "lead", "engineer", "engineering", "associate", "principal", "manager", "systems", "software", "united", "states"}
                    ]
                    is_ats_relay = any(r in from_low for r in ("greenhouse", "lever.co", "ashbyhq", "myworkday", "smartrecruiters", "icims"))
                    title_match = (
                        is_ats_relay
                        and len(title_words) >= 2
                        and sum(1 for w in title_words if re.search(rf"\b{re.escape(w)}\b", subj_low)) >= 2
                    )
                    company_match = (
                        (company_clean and company_clean in header_blob)
                        or (len(company_compact) >= 4 and company_compact in from_low)
                        or any(w in header_blob for w in ("x.ai", "spacexsi") if w in company_words)
                        or any(
                            re.search(rf"(?:^|[^a-z0-9]){re.escape(w)}(?:[^a-z0-9]|$)", header_blob)
                            for w in company_words
                        )
                        or title_match
                    )
                    if not company_match:
                        continue

                    has_confirm_subject = any(p.search(subj_low) for p in COMPILED_CONFIRM)
                    has_confirm_body = False
                    if not has_confirm_subject:
                        # Check body text in case subject is just "Anduril Industries - <Role>" or "Application Update"
                        bres, bdata = client.fetch(msg_id, "(RFC822)")
                        if bres == "OK" and bdata and isinstance(bdata[0], tuple):
                            full_msg = email.message_from_bytes(bdata[0][1])
                            body_low = extract_body_text(full_msg, max_chars=2500).lower()
                            if not any(np.search(body_low) for np in COMPILED_NOISE):
                                has_confirm_body = any(p.search(body_low) for p in COMPILED_CONFIRM)

                    if has_confirm_subject or has_confirm_body:
                        elapsed = round(time.time() - start_time, 2)
                        email_info = {
                            "id": msg_id.decode("utf-8", errors="replace"),
                            "account": acc["user"],
                            "from": from_hdr,
                            "subject": subject_hdr,
                            "date": date_hdr,
                            "messageId": decode_str(msg.get("Message-ID", "")),
                        }
                        print(
                            f"[VERIFY-SUBMISSION] ✓ Verified employer receipt in {acc['user']}: "
                            f"'{email_info['subject']}' from {email_info['from']} ({elapsed}s)"
                        )
                        try:
                            client.logout()
                        except Exception:
                            pass
                        return {
                            "confirmed": True,
                            "elapsedSeconds": elapsed,
                            "email": email_info,
                        }
            except Exception as e:
                print(f"[VERIFY-SUBMISSION] Polling check warning ({acc.get('user')}): {e}")
            finally:
                if client is not None:
                    try:
                        client.logout()
                    except Exception:
                        pass

        time.sleep(interval)

    elapsed = round(time.time() - start_time, 2)
    print(f"[VERIFY-SUBMISSION] No matching employer confirmation email detected after {elapsed}s.")
    return {
        "confirmed": False,
        "elapsedSeconds": elapsed,
        "email": None,
    }


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Verify application confirmation email from host.")
    parser.add_argument("--company", default="Anthropic", help="Company name to look for")
    parser.add_argument("--title", default="", help="Job title")
    parser.add_argument("--wait", type=int, default=10, help="Wait seconds")
    parser.add_argument("--since-hours", type=float, default=24.0, help="Lookback hours for manual CLI check")
    args = parser.parse_args()

    res = verify_application(
        company=args.company,
        title=args.title,
        wait_seconds=args.wait,
        min_epoch=time.time() - args.since_hours * 3600.0,
    )
    print(json.dumps(res, indent=2))
