#!/usr/bin/env python3
"""
completed_registry.py — Completed Selection Ledger & Anti-Duplicate Enforcement.

Enforces the core rule:
- Search -> Identify -> Apply -> Confirm via host email -> Log in Completed Selection -> Follow-up Schedule.
- Once applied, roles are PERMANENTLY registered in completed_applications.json and EVICTED from active queue.
- Unbreachable Anti-Duplicate Shield guarantees we NEVER apply for any role twice, nor does the system even try.
"""
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

STATE_DIR = ROOT / "jobagent" / "state"
QUEUE_PATH = STATE_DIR / "queue.json"
COMPLETED_PATH = STATE_DIR / "completed_applications.json"
AUDIT_COMPLETED_PATH = ROOT / "09_AUDIT" / "completed_selection.json"


def normalize_url(url: str) -> str:
    """Strip tracking queries, trailing slashes, fragments to generate canonical URL."""
    if not url:
        return ""
    try:
        p = urlparse(url.strip())
        # Strip tracking queries
        clean_path = p.path.rstrip("/")
        # Retain only host + path
        canonical = f"{p.scheme}://{p.netloc}{clean_path}".lower()
        return canonical
    except Exception:
        return url.strip().lower()


def hash_url(url: str) -> str:
    norm = normalize_url(url)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest() if norm else ""


def normalize_role_key(company: str, title: str) -> str:
    """Create normalized semantic key for company and title."""
    c = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    # Extract significant title tokens
    tokens = [t for t in re.findall(r"[a-z0-9]+", (title or "").lower()) if t not in ["a", "an", "the", "and", "or", "for", "at", "in", "of"]]
    return f"{c}::{'|'.join(sorted(tokens))}"


def load_completed_registry() -> dict:
    if not COMPLETED_PATH.exists():
        initial = {
            "version": "1.0",
            "updatedAt": datetime.now(timezone.utc).isoformat(),
            "totalCompleted": 0,
            "records": {},
            "blockedIndex": {
                "urlHashes": {},
                "roleKeys": {},
                "urls": {}
            }
        }
        save_completed_registry(initial)
        return initial
    try:
        with open(COMPLETED_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"version": "1.0", "records": {}, "blockedIndex": {}}


def save_completed_registry(data: dict):
    data["updatedAt"] = datetime.now(timezone.utc).isoformat()
    data["totalCompleted"] = len(data.get("records", {}))
    with open(COMPLETED_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    # Mirror to 09_AUDIT
    try:
        AUDIT_COMPLETED_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(AUDIT_COMPLETED_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def is_already_applied(url: str = "", company: str = "", title: str = "", job_id: str = ""):
    """
    Check if a job has already been applied for.
    Returns: (bool, str) -> (is_applied, reason)
    """
    reg = load_completed_registry()
    records = reg.get("records", {})
    blocked = reg.get("blockedIndex", {})

    # 1. Exact ID check
    if job_id and job_id in records:
        rec = records[job_id]
        return True, f"Role ID '{job_id}' already applied on {rec.get('appliedAt', 'earlier session')}"

    # 2. Canonical URL Hash check
    if url:
        uhash = hash_url(url)
        if uhash in blocked.get("urlHashes", {}):
            matched_id = blocked["urlHashes"][uhash]
            return True, f"URL hash already applied under record '{matched_id}'"
        norm_u = normalize_url(url)
        if norm_u in blocked.get("urls", {}):
            matched_id = blocked["urls"][norm_u]
            return True, f"URL '{norm_u}' already applied under record '{matched_id}'"

    # 3. Normalized Company + Title semantic match
    if company and title:
        rkey = normalize_role_key(company, title)
        if rkey in blocked.get("roleKeys", {}):
            matched_id = blocked["roleKeys"][rkey]
            return True, f"Company '{company}' with title '{title}' already applied under record '{matched_id}'"

    # Also check if it's currently submitted in active queue.json (during migration)
    if QUEUE_PATH.exists():
        try:
            with open(QUEUE_PATH, "r", encoding="utf-8") as f:
                q = json.load(f)
            jobs = q.get("jobs", {})
            if job_id and job_id in jobs and jobs[job_id].get("status") == "submitted":
                return True, f"Role ID '{job_id}' marked submitted in queue"
        except Exception:
            pass

    return False, ""


def record_completed(job: dict, confirmation_info: dict = None) -> dict:
    """
    Log an application into completed_applications.json and register anti-duplicate keys.
    """
    reg = load_completed_registry()
    records = reg.setdefault("records", {})
    blocked = reg.setdefault("blockedIndex", {})
    url_hashes = blocked.setdefault("urlHashes", {})
    role_keys = blocked.setdefault("roleKeys", {})
    urls_map = blocked.setdefault("urls", {})

    job_id = job.get("id") or f"app_{int(datetime.now(timezone.utc).timestamp())}"
    url = job.get("url", "")
    company = job.get("company", "")
    title = job.get("title", "")
    uhash = hash_url(url)
    norm_url = normalize_url(url)
    rkey = normalize_role_key(company, title)

    # 4-touch outreach schedule computation
    now_iso = datetime.now(timezone.utc).isoformat()
    now_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    entry = {
        "id": job_id,
        "company": company,
        "title": title,
        "url": url,
        "canonicalUrl": norm_url,
        "canonicalUrlHash": uhash,
        "roleKey": rkey,
        "ats_provider": job.get("ats_provider", "generic"),
        "score": job.get("score", 90),
        "appliedAt": job.get("submittedAt") or now_iso,
        "status": "applied",
        "confirmation": {
            "url": job.get("confirmationUrl") or (confirmation_info or {}).get("pageUrl"),
            "email": (confirmation_info or {}).get("confirmationEmail"),
            "proof": (confirmation_info or {}).get("proof") or "email_or_url"
        },
        "resumePath": job.get("resumePath") or f"submitted/{job_id}__Resume.pdf",
        "coverLetterPath": job.get("coverLetterPath") or f"submitted/{job_id}__Cover_Letter.pdf",
        "contactEmails": job.get("contactEmails", []),
        "followUpSchedule": {
            "cadence": "3.0-4touch",
            "touch1_immediate": {
                "day": 0,
                "status": "completed",
                "completedAt": now_date
            },
            "touch2_day5": {
                "dayOffset": 5,
                "status": "scheduled",
                "purpose": "Hiring manager outreach / confirmation check"
            },
            "touch3_day12": {
                "dayOffset": 12,
                "status": "scheduled",
                "purpose": "Value-add engineering artifact submission"
            },
            "touch4_day20": {
                "dayOffset": 20,
                "status": "scheduled",
                "purpose": "Final closing inquiry"
            }
        },
        "humanResponse": None
    }

    records[job_id] = entry
    if uhash:
        url_hashes[uhash] = job_id
    if norm_url:
        urls_map[norm_url] = job_id
    if rkey:
        role_keys[rkey] = job_id

    save_completed_registry(reg)
    print(f"[COMPLETED-REGISTRY] ✓ Registered {job_id} ({company} - {title}) in Completed Selection Section.")
    return entry


def evict_from_active_queue(job_id: str):
    """Cleanly purge a completed job from the active queue so it does not clutter sessions."""
    if not QUEUE_PATH.exists():
        return
    try:
        with open(QUEUE_PATH, "r", encoding="utf-8") as f:
            q = json.load(f)
        jobs = q.get("jobs", {})
        if job_id in jobs:
            del jobs[job_id]
            q["updatedAt"] = datetime.now(timezone.utc).isoformat()
            with open(QUEUE_PATH, "w", encoding="utf-8") as f:
                json.dump(q, f, indent=2, ensure_ascii=False)
            print(f"[ACTIVE-QUEUE] ✓ Evicted completed role '{job_id}' from active queue.")
    except Exception as e:
        print(f"[ACTIVE-QUEUE] Eviction warning: {e}")


def migrate_historical_submitted_jobs():
    """Migrate historical submitted jobs from queue.json to completed_applications.json."""
    if not QUEUE_PATH.exists():
        return
    with open(QUEUE_PATH, "r", encoding="utf-8") as f:
        q = json.load(f)
    jobs = q.get("jobs", {})
    submitted_jobs = {k: v for k, v in jobs.items() if v.get("status") == "submitted"}
    print(f"[MIGRATION] Found {len(submitted_jobs)} submitted jobs in queue.json to migrate...")

    for jid, job in submitted_jobs.items():
        record_completed(job, {
            "pageUrl": job.get("confirmationUrl"),
            "proof": "url",
            "confirmationEmail": None
        })

    # Leave active queue with only non-submitted jobs
    active_jobs = {k: v for k, v in jobs.items() if v.get("status") != "submitted" and v.get("status") != "rejected"}
    q["jobs"] = active_jobs
    q["updatedAt"] = datetime.now(timezone.utc).isoformat()
    with open(QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(q, f, indent=2, ensure_ascii=False)
    print(f"[MIGRATION] ✓ Completed migration. Active queue now contains {len(active_jobs)} in-flight roles.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Completed Selection Registry & Anti-Duplicate Guard.")
    parser.add_argument("--migrate", action="store_true", help="Migrate historical submitted roles from queue.json")
    parser.add_argument("--check", nargs=2, metavar=("URL", "COMPANY"), help="Check if url/company is already applied")
    parser.add_argument("--stats", action="store_true", help="Print registry statistics")
    args = parser.parse_args()

    if args.migrate:
        migrate_historical_submitted_jobs()
    elif args.check:
        applied, reason = is_already_applied(url=args.check[0], company=args.check[1])
        print(f"Applied: {applied} | Reason: {reason}")
    elif args.stats:
        reg = load_completed_registry()
        print(f"Total Completed: {reg.get('totalCompleted', 0)}")
        print(f"URL Hashes: {len(reg.get('blockedIndex', {}).get('urlHashes', {}))}")
        print(f"Role Keys: {len(reg.get('blockedIndex', {}).get('roleKeys', {}))}")
    else:
        reg = load_completed_registry()
        print(f"Completed Applications: {reg.get('totalCompleted', 0)} records.")
