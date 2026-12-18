#!/usr/bin/env python3
"""
migrate_json_to_sqlite.py — Idempotent Migration from Legacy JSON State to SQLite WAL & DPAPI Vault.

Migrates:
  - queue.json -> jobs table in flashpoint.db
  - accounts.json -> accounts table in flashpoint.db
  - notifications.json -> notifications table in flashpoint.db
  - outreach-recipients.json -> outreach telemetry / events in flashpoint.db
  - credentials.json & email.json -> encrypted vault.enc via vault_dpapi.py
  - Redacts plaintext credentials from JSON files once migrated.
"""
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"

sys.path.insert(0, str(ROOT / "tools"))
from db_state import FlashpointDB, utc_now
from vault_dpapi import DPAPIVault, normalize_tenant_key

def resolve_canonical_ats(record: dict) -> str:
    explicit = str(record.get("ats_provider") or record.get("ats") or "").lower().strip()
    known = {"greenhouse", "ashby", "lever", "workday", "taleo", "icims", "applicantpro", "jazzhr", "smartrecruiters", "bamboohr", "rippling", "jobvite"}
    if explicit in known:
        return explicit

    url = str(record.get("url") or record.get("apply_url") or "").lower()
    if "greenhouse.io" in url:
        return "greenhouse"
    if "ashbyhq.com" in url:
        return "ashby"
    if "lever.co" in url:
        return "lever"
    if "myworkdayjobs.com" in url or "workday" in url:
        return "workday"
    if "tal.net" in url or "taleo.net" in url:
        return "taleo"
    if "icims.com" in url:
        return "icims"
    if "applicantpro.com" in url:
        return "applicantpro"
    if "jazz.co" in url or "applytojob.com" in url:
        return "jazzhr"

    src = str(record.get("source_id") or record.get("source") or "").lower()
    if src.startswith("gh_") or "greenhouse" in src:
        return "greenhouse"
    if src.startswith("ashby_") or "ashby" in src:
        return "ashby"
    if src.startswith("lever_") or "lever" in src:
        return "lever"
    if src.startswith("wd_") or "workday" in src:
        return "workday"

    return "direct"

def make_backup() -> Path:
    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_dir = STATE_DIR / f"_backup_migration_{ts}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for fname in ["queue.json", "accounts.json", "notifications.json", "credentials.json", "email.json", "outreach-recipients.json"]:
        p = STATE_DIR / fname
        if p.exists():
            shutil.copy2(p, backup_dir / fname)
    print(f"[migration] Created safety backup at: {backup_dir}")
    return backup_dir

def migrate_queue(db: FlashpointDB) -> int:
    q_path = STATE_DIR / "queue.json"
    if not q_path.exists():
        return 0
    try:
        data = json.loads(q_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[migration] Error loading queue.json: {exc}")
        return 0

    jobs_data = data.get("jobs", {})
    count = 0
    now = utc_now()

    items = jobs_data.items() if isinstance(jobs_data, dict) else [(j.get("id"), j) for j in jobs_data if isinstance(j, dict)]

    for k, j in items:
        if not isinstance(j, dict):
            continue
        jid = str(j.get("id") or k or f"job_{time.time_ns()}")
        company = str(j.get("company", ""))
        title = str(j.get("title", ""))
        url = str(j.get("url", ""))
        first_seen = str(j.get("first_seen_at") or j.get("discovered_at") or j.get("createdAt") or now)

        job_record = {
            "job_id": jid,
            "source_key": str(j.get("source_id") or j.get("sourceKey") or ""),
            "ats": resolve_canonical_ats(j),
            "company": company,
            "title": title,
            "location": str(j.get("location", "")),
            "url": url,
            "apply_url": str(j.get("apply_url") or j.get("applyUrl") or ""),
            "status": str(j.get("status", "discovered")),
            "reason_code": str(j.get("reason_code") or j.get("reasonCode") or ""),
            "track": str(j.get("track", "controls_auto")),
            "fit_score": float(j.get("fit_score") or j.get("score") or 0.0),
            "lex_score": float(j.get("lex_score", 0.0)),
            "sem_score": float(j.get("sem_score", 0.0)),
            "salary_min": j.get("salary_min"),
            "salary_max": j.get("salary_max"),
            "salary_currency": str(j.get("salary_currency", "USD")),
            "description_text": str(j.get("description", "")),
            "needs_enrichment": bool(j.get("needs_enrichment")),
            "attempts": int(j.get("attempts", 0)),
            "next_retry_at": str(j.get("next_retry_at", "")),
            "first_seen_at": first_seen,
            "last_seen_at": str(j.get("last_seen_at") or now),
            "closed_at": str(j.get("closed_at", "")),
            "submitted_at": str(j.get("submitted_at") or j.get("submittedAt", "")),
            "confirmation_url": str(j.get("confirmation_url") or j.get("confirmationUrl", "")),
            "payload_json": json.dumps(j, ensure_ascii=False),
        }
        db.upsert_job(job_record)
        count += 1

    print(f"[migration] Migrated {count} jobs from queue.json")
    return count

def migrate_completed_applications(db: FlashpointDB) -> int:
    comp_path = STATE_DIR / "completed_applications.json"
    if not comp_path.exists():
        return 0
    try:
        data = json.loads(comp_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[migration] Error loading completed_applications.json: {exc}")
        return 0

    records = data.get("records", {})
    count = 0
    now = utc_now()
    for jid, r in records.items():
        if not isinstance(r, dict):
            continue
        applied_at = str(r.get("appliedAt") or now)
        confirmation_url = ""
        conf = r.get("confirmation")
        if isinstance(conf, dict):
            confirmation_url = str(conf.get("url") or "")

        job_record = {
            "job_id": str(r.get("id") or jid),
            "source_key": str(r.get("ats_provider") or "completed_registry"),
            "ats": resolve_canonical_ats(r),
            "company": str(r.get("company", "")),
            "title": str(r.get("title", "")),
            "location": str(r.get("location", "")),
            "url": str(r.get("url", "")),
            "apply_url": str(r.get("canonicalUrl") or r.get("url") or ""),
            "status": "submitted",
            "reason_code": "AUTHENTIC_SUBMISSION",
            "track": "controls_auto",
            "fit_score": float(r.get("score") or 0.0),
            "lex_score": 0.0,
            "sem_score": 0.0,
            "salary_min": None,
            "salary_max": None,
            "salary_currency": "USD",
            "description_text": "",
            "needs_enrichment": False,
            "attempts": 1,
            "next_retry_at": "",
            "first_seen_at": applied_at,
            "last_seen_at": applied_at,
            "closed_at": "",
            "submitted_at": applied_at,
            "confirmation_url": confirmation_url,
            "payload_json": json.dumps(r, ensure_ascii=False),
        }
        db.upsert_job(job_record)
        count += 1

    print(f"[migration] Migrated {count} completed applications from completed_applications.json")
    return count

def migrate_accounts(db: FlashpointDB) -> int:
    acc_path = STATE_DIR / "accounts.json"
    if not acc_path.exists():
        return 0
    try:
        data = json.loads(acc_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[migration] Error loading accounts.json: {exc}")
        return 0

    acc_dict = data.get("accounts", {})
    count = 0
    # Purge legacy invalid / test rows
    with db.write_tx() as conn:
        conn.execute("DELETE FROM accounts WHERE tenant_key IN ('test-portal.myworkdayjobs.com', 'file', 'file:') OR domain LIKE '%test-portal%' OR domain = 'file'")

    for k, v in acc_dict.items():
        if not isinstance(v, dict):
            continue
        domain = str(v.get("domain", k)).strip()
        if not domain or domain in ("test-portal.myworkdayjobs.com", "file", "file:") or "test-portal" in domain:
            continue

        email = str(v.get("email", "")).strip()
        status = str(v.get("status", "verified"))
        if status in ("authenticated", "created", "active"):
            status = "verified"

        slug = str(v.get("siteSlug", "")).strip()
        if "nike" in domain:
            slug = "nke"
        elif "intel" in domain:
            slug = "External"

        ats = str(v.get("ats", "workday" if "workday" in domain else "portal"))
        tenant_key, host, site_slug = normalize_tenant_key(domain)
        if not slug:
            slug = site_slug
        if tenant_key in ("file", "test-portal.myworkdayjobs.com"):
            continue
        db.upsert_account(tenant_key, host or domain, ats, email, status, slug)
        count += 1

    print(f"[migration] Migrated {count} accounts from accounts.json")
    return count

def migrate_notifications(db: FlashpointDB) -> int:
    n_path = STATE_DIR / "notifications.json"
    if not n_path.exists():
        return 0
    try:
        data = json.loads(n_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[migration] Error loading notifications.json: {exc}")
        return 0

    items = data.get("notifications", [])
    count = 0
    with db.write_tx() as conn:
        for n in items:
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id") or f"notif_{time.time_ns()}")
            level = str(n.get("type", "info"))
            category = str(n.get("category", "system"))
            title = str(n.get("title", ""))
            body = str(n.get("detail", ""))
            jid = str(n.get("jobId", ""))
            read = 1 if n.get("read") else 0
            created_at = str(n.get("createdAt") or utc_now())
            conn.execute(
                """
                INSERT OR IGNORE INTO notifications (id, level, category, title, body, job_id, read, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (nid, level, category, title, body, jid, read, created_at),
            )
            count += 1

    print(f"[migration] Migrated {count} notifications from notifications.json")
    return count

def migrate_secrets(vault: DPAPIVault) -> None:
    vault_data = vault.load()
    tenants = vault_data.setdefault("tenants", {})
    email_sec = vault_data.setdefault("email", {})

    # 1. Migrate credentials.json
    c_path = STATE_DIR / "credentials.json"
    if c_path.exists():
        try:
            creds = json.loads(c_path.read_text(encoding="utf-8"))
            domains = creds.get("domains", {})
            for d_name, d_info in domains.items():
                t_key, host, slug = normalize_tenant_key(d_name)
                existing = tenants.get(t_key, {})
                pw = d_info.get("password") or existing.get("password")
                if pw and pw != "[REDACTED_DPAPI_VAULT]":
                    existing["password"] = pw
                existing["tenant_key"] = t_key
                existing["domain"] = host or d_name
                existing["site_slug"] = slug or d_info.get("tenant", "")
                existing["email"] = d_info.get("email", "")
                existing["ats"] = d_info.get("ats", "workday")
                existing["updated_at"] = d_info.get("lastVerifiedAt") or utc_now()
                tenants[t_key] = existing

            # Redact plaintext password in credentials.json
            for d_info in domains.values():
                if "password" in d_info:
                    d_info["password"] = "[REDACTED_DPAPI_VAULT]"
                d_info["passwordHint"] = "DPAPI-Vault"
            c_path.write_text(json.dumps(creds, indent=2), encoding="utf-8")
            print("[migration] Migrated credentials.json into DPAPI vault and redacted plaintext passwords")
        except Exception as exc:
            print(f"[migration] Error migrating credentials.json: {exc}")

    # 2. Migrate email.json
    e_path = STATE_DIR / "email.json"
    if e_path.exists():
        try:
            e_data = json.loads(e_path.read_text(encoding="utf-8"))
            smtp = e_data.get("smtp", {})
            pw = smtp.get("pass")
            if pw and pw != "[REDACTED_DPAPI_VAULT]":
                email_sec["smtp"] = {
                    "host": smtp.get("host", ""),
                    "port": smtp.get("port", 465),
                    "secure": smtp.get("secure", True),
                    "user": smtp.get("user", ""),
                    "pass": pw,
                }
                email_sec["from"] = e_data.get("from", "")
                email_sec["to"] = e_data.get("to", "")

            # Redact pass in email.json
            if "pass" in smtp:
                smtp["pass"] = "[REDACTED_DPAPI_VAULT]"
            e_path.write_text(json.dumps(e_data, indent=2), encoding="utf-8")
            print("[migration] Migrated email.json into DPAPI vault and redacted password")
        except Exception as exc:
            print(f"[migration] Error migrating email.json: {exc}")

    vault.save(vault_data)

def main():
    print("[migration] Starting idempotent migration to SQLite WAL & DPAPI vault...")
    make_backup()
    db = FlashpointDB()
    vault = DPAPIVault()

    migrate_queue(db)
    migrate_completed_applications(db)
    migrate_accounts(db)
    migrate_notifications(db)
    migrate_secrets(vault)

    # Ensure events table has migration event if empty
    with db.read_conn() as conn:
        ev_count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    if ev_count == 0:
        db.log_event("migration", "SYSTEM_MIGRATION_INITIALIZE", {"status": "ok", "version": "4.0"})

    kpis = db.get_kpis()
    print(f"[migration] COMPLETED! Live Database KPIs: {kpis}")

if __name__ == "__main__":
    main()
