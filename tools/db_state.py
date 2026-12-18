#!/usr/bin/env python3
"""
db_state.py — Unified SQLite WAL State Plane for FLASHPOINT v4.0.

Eliminates cross-process JSON lost-update races and Windows WinError 5/32
os.replace collisions across Node.js (gui.mjs, autonomous.mjs, pipeline.mjs)
and Python (submit_driver_direct.py, account_engine_v4.py, visual_director.py).

Guarantees:
  - WAL mode + synchronous=NORMAL + busy_timeout=5000 + foreign_keys=ON
  - Explicit BEGIN IMMEDIATE write transactions (prevents SQLITE_BUSY_SNAPSHOT)
  - Safe online backups via VACUUM INTO + PRAGMA quick_check
"""
import contextlib
import json
import secrets
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"
DB_PATH = STATE_DIR / "flashpoint.db"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    source_key TEXT NOT NULL,
    ats TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT DEFAULT '',
    url TEXT NOT NULL,
    apply_url TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'discovered',
    reason_code TEXT DEFAULT '',
    track TEXT DEFAULT 'controls_auto',
    fit_score REAL DEFAULT 0.0,
    lex_score REAL DEFAULT 0.0,
    sem_score REAL DEFAULT 0.0,
    salary_min REAL,
    salary_max REAL,
    salary_currency TEXT DEFAULT 'USD',
    description_text TEXT DEFAULT '',
    needs_enrichment INTEGER DEFAULT 0,
    attempts INTEGER DEFAULT 0,
    next_retry_at TEXT DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    closed_at TEXT DEFAULT '',
    submitted_at TEXT DEFAULT '',
    confirmation_url TEXT DEFAULT '',
    payload_json TEXT DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(fit_score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at DESC);

CREATE TABLE IF NOT EXISTS accounts (
    tenant_key TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    site_slug TEXT DEFAULT '',
    ats TEXT NOT NULL,
    email TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    last_verified_at TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    url TEXT NOT NULL,
    verdict TEXT NOT NULL,
    controls_total INTEGER NOT NULL,
    controls_ok INTEGER NOT NULL,
    hard_problems_json TEXT NOT NULL,
    soft_problems_json TEXT NOT NULL,
    unmatched_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audits_job ON audits(job_id, created_at DESC);

CREATE TABLE IF NOT EXISTS outreach (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE,
    touch_number INTEGER NOT NULL,
    recipient_email TEXT NOT NULL,
    recipient_source TEXT DEFAULT 'apply-page',
    company_domain TEXT DEFAULT '',
    subject TEXT NOT NULL,
    body_text TEXT DEFAULT '',
    message_id TEXT DEFAULT '',
    in_reply_to TEXT DEFAULT '',
    references_header TEXT DEFAULT '',
    scheduled_for TEXT NOT NULL,
    sent_at TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'scheduled',
    reply_detected_at TEXT DEFAULT '',
    reply_classification TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'utc')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'utc')),
    UNIQUE(job_id, touch_number)
);

CREATE INDEX IF NOT EXISTS idx_outreach_status ON outreach(status, scheduled_for);
CREATE INDEX IF NOT EXISTS idx_outreach_msgid ON outreach(message_id);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    level TEXT NOT NULL DEFAULT 'info',
    category TEXT NOT NULL DEFAULT 'system',
    title TEXT NOT NULL,
    body TEXT DEFAULT '',
    job_id TEXT DEFAULT '',
    read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notif_unread ON notifications(read, created_at DESC);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    job_id TEXT DEFAULT '',
    detail_json TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_type_ts ON events(event_type, ts DESC);

CREATE TABLE IF NOT EXISTS priority_watchlist (
    id TEXT PRIMARY KEY,
    organization TEXT NOT NULL,
    contact_name TEXT,
    primary_email TEXT NOT NULL,
    domain_patterns TEXT NOT NULL,
    priority_level TEXT NOT NULL DEFAULT 'CRITICAL_TIER_1',
    category TEXT NOT NULL,
    outreach_id TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE_SURVEILLANCE',
    last_contact_at TEXT,
    last_sweep_at TEXT,
    response_detected_at TEXT,
    notes TEXT,
    created_at TEXT DEFAULT (datetime('now', 'utc')),
    updated_at TEXT DEFAULT (datetime('now', 'utc'))
);

CREATE TABLE IF NOT EXISTS response_drafts (
    id TEXT PRIMARY KEY,
    watch_id TEXT DEFAULT '',
    organization TEXT NOT NULL,
    recipient_email TEXT NOT NULL,
    recipient_name TEXT DEFAULT '',
    account TEXT DEFAULT 'timothyroessel@gmail.com',
    subject TEXT NOT NULL,
    body_text TEXT NOT NULL,
    in_reply_to TEXT DEFAULT '',
    references_header TEXT DEFAULT '',
    inbound_message_id TEXT DEFAULT '',
    inbound_subject TEXT DEFAULT '',
    inbound_date TEXT DEFAULT '',
    days_since_contact INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    draft_path TEXT DEFAULT '',
    sent_message_id TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drafts_status ON response_drafts(status, created_at DESC);
"""

def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

class FlashpointDB:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        # isolation_level=None enables explicit BEGIN IMMEDIATE write locks
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        return conn

    def _init_schema(self) -> None:
        with self.write_tx() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextlib.contextmanager
    def read_conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def write_tx(self, retries: int = 5) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            for attempt in range(retries):
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" in str(exc).lower() and attempt < retries - 1:
                        time.sleep(0.05 * (2 ** attempt))
                        continue
                    raise
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def get_account(self, tenant_key: str) -> Optional[Dict[str, Any]]:
        with self.read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM accounts WHERE tenant_key = ?", (tenant_key.lower(),)
            ).fetchone()
            return dict(row) if row else None

    def upsert_account(
        self, tenant_key: str, domain: str, ats: str, email: str, status: str, site_slug: str = ""
    ) -> None:
        now = utc_now()
        verified_at = now if status in ("verified", "signed_in") else ""
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO accounts (tenant_key, domain, site_slug, ats, email, status, last_verified_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tenant_key) DO UPDATE SET
                    domain = excluded.domain,
                    site_slug = CASE WHEN excluded.site_slug != '' THEN excluded.site_slug ELSE accounts.site_slug END,
                    ats = CASE WHEN excluded.ats != '' THEN excluded.ats ELSE accounts.ats END,
                    email = excluded.email,
                    status = excluded.status,
                    last_verified_at = CASE WHEN excluded.last_verified_at != '' THEN excluded.last_verified_at ELSE accounts.last_verified_at END,
                    updated_at = excluded.updated_at
                """,
                (tenant_key.lower(), domain.lower(), site_slug, ats, email, status, verified_at, now),
            )

    def record_audit(self, job_id: str, report: Dict[str, Any]) -> None:
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO audits (
                    job_id, url, verdict, controls_total, controls_ok,
                    hard_problems_json, soft_problems_json, unmatched_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id or "focused-tab",
                    str(report.get("url", "")),
                    str(report.get("verdict", "BLOCKED")),
                    int(report.get("controls_total", 0)),
                    int(report.get("controls_ok", 0)),
                    json.dumps(report.get("hard_problems", []), ensure_ascii=False),
                    json.dumps(report.get("soft_problems", []), ensure_ascii=False),
                    json.dumps(report.get("unmatched_questions", []), ensure_ascii=False),
                    utc_now(),
                ),
            )

    def add_notification(
        self, title: str, body: str = "", level: str = "info", category: str = "system", job_id: str = ""
    ) -> str:
        nid = f"notif_{time.time_ns()}_{secrets.token_hex(4)}"
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO notifications (id, level, category, title, body, job_id, read, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (nid, level, category, title, body, job_id, utc_now()),
            )
            conn.execute(
                """
                DELETE FROM notifications
                WHERE id NOT IN (SELECT id FROM notifications ORDER BY created_at DESC LIMIT 500)
                """
            )
        return nid

    def unread_count(self) -> int:
        with self.read_conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM notifications WHERE read = 0").fetchone()
            return int(row["c"]) if row else 0

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self.read_conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def upsert_job(self, job: Dict[str, Any]) -> None:
        now = utc_now()
        first_seen = job.get("first_seen_at") or now
        payload = job.get("payload_json") or job.get("payload", {})
        if not isinstance(payload, str):
            payload = json.dumps(payload, ensure_ascii=False)
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, source_key, ats, company, title, location, url, apply_url,
                    status, reason_code, track, fit_score, lex_score, sem_score,
                    salary_min, salary_max, salary_currency, description_text,
                    needs_enrichment, attempts, next_retry_at, first_seen_at,
                    last_seen_at, closed_at, submitted_at, confirmation_url,
                    payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    source_key = excluded.source_key,
                    ats = excluded.ats,
                    company = excluded.company,
                    title = excluded.title,
                    location = excluded.location,
                    url = excluded.url,
                    apply_url = CASE WHEN excluded.apply_url != '' THEN excluded.apply_url ELSE jobs.apply_url END,
                    status = CASE WHEN jobs.status IN ('submitted', 'queued_outreach', 'outreach_done') THEN jobs.status ELSE excluded.status END,
                    fit_score = CASE WHEN excluded.fit_score > 0 THEN excluded.fit_score ELSE jobs.fit_score END,
                    last_seen_at = excluded.last_seen_at,
                    updated_at = excluded.updated_at
                """,
                (
                    job.get("job_id") or job.get("jobId"),
                    job.get("source_key") or job.get("sourceKey", ""),
                    job.get("ats", ""),
                    job.get("company", ""),
                    job.get("title", ""),
                    job.get("location", ""),
                    job.get("url", ""),
                    job.get("apply_url") or job.get("applyUrl", ""),
                    job.get("status", "discovered"),
                    job.get("reason_code", ""),
                    job.get("track", "controls_auto"),
                    float(job.get("fit_score") or job.get("fitScore", 0.0)),
                    float(job.get("lex_score") or job.get("lexScore", 0.0)),
                    float(job.get("sem_score") or job.get("semScore", 0.0)),
                    job.get("salary_min"),
                    job.get("salary_max"),
                    job.get("salary_currency", "USD"),
                    job.get("description_text") or job.get("description", ""),
                    1 if job.get("needs_enrichment") else 0,
                    int(job.get("attempts", 0)),
                    job.get("next_retry_at", ""),
                    first_seen,
                    job.get("last_seen_at", now),
                    job.get("closed_at", ""),
                    job.get("submitted_at", ""),
                    job.get("confirmation_url", ""),
                    payload,
                    now,
                ),
            )

    def list_jobs(
        self,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        min_score: float = 0.0,
        track: Optional[str] = None,
    ) -> list[Dict[str, Any]]:
        sql = "SELECT * FROM jobs WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if min_score > 0:
            sql += " AND fit_score >= ?"
            params.append(min_score)
        if track:
            sql += " AND track = ?"
            params.append(track)
        sql += " ORDER BY fit_score DESC, first_seen_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self.read_conn() as conn:
            return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

    def update_job_status(
        self,
        job_id: str,
        status: str,
        reason_code: str = "",
        confirmation_url: str = "",
        submitted_at: str = "",
    ) -> None:
        now = utc_now()
        sub_at = (submitted_at or now) if status == "submitted" else ""
        with self.write_tx() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = ?,
                    reason_code = CASE WHEN ? != '' THEN ? ELSE reason_code END,
                    confirmation_url = CASE WHEN ? != '' THEN ? ELSE confirmation_url END,
                    submitted_at = CASE WHEN ? != '' THEN ? ELSE submitted_at END,
                    updated_at = ?
                WHERE job_id = ?
                """,
                (status, reason_code, reason_code, confirmation_url, confirmation_url, sub_at, sub_at, now, job_id),
            )

    def upsert_outreach(self, item: Dict[str, Any]) -> str:
        outreach_id = item.get("id") or f"outreach_{item['job_id']}_t{item['touch_number']}"
        now = utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO outreach (
                    id, job_id, touch_number, recipient_email, recipient_source,
                    company_domain, subject, body_text, message_id, in_reply_to,
                    references_header, scheduled_for, sent_at, status,
                    reply_detected_at, reply_classification, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    recipient_email = excluded.recipient_email,
                    recipient_source = excluded.recipient_source,
                    company_domain = excluded.company_domain,
                    subject = excluded.subject,
                    body_text = excluded.body_text,
                    message_id = CASE WHEN excluded.message_id != '' THEN excluded.message_id ELSE outreach.message_id END,
                    in_reply_to = CASE WHEN excluded.in_reply_to != '' THEN excluded.in_reply_to ELSE outreach.in_reply_to END,
                    references_header = CASE WHEN excluded.references_header != '' THEN excluded.references_header ELSE outreach.references_header END,
                    scheduled_for = excluded.scheduled_for,
                    sent_at = CASE WHEN excluded.sent_at != '' THEN excluded.sent_at ELSE outreach.sent_at END,
                    status = excluded.status,
                    reply_detected_at = CASE WHEN excluded.reply_detected_at != '' THEN excluded.reply_detected_at ELSE outreach.reply_detected_at END,
                    reply_classification = CASE WHEN excluded.reply_classification != '' THEN excluded.reply_classification ELSE outreach.reply_classification END,
                    updated_at = excluded.updated_at
                ON CONFLICT(job_id, touch_number) DO UPDATE SET
                    recipient_email = excluded.recipient_email,
                    subject = excluded.subject,
                    body_text = excluded.body_text,
                    message_id = CASE WHEN excluded.message_id != '' THEN excluded.message_id ELSE outreach.message_id END,
                    in_reply_to = CASE WHEN excluded.in_reply_to != '' THEN excluded.in_reply_to ELSE outreach.in_reply_to END,
                    references_header = CASE WHEN excluded.references_header != '' THEN excluded.references_header ELSE outreach.references_header END,
                    scheduled_for = excluded.scheduled_for,
                    sent_at = CASE WHEN excluded.sent_at != '' THEN excluded.sent_at ELSE outreach.sent_at END,
                    status = excluded.status,
                    reply_detected_at = CASE WHEN excluded.reply_detected_at != '' THEN excluded.reply_detected_at ELSE outreach.reply_detected_at END,
                    reply_classification = CASE WHEN excluded.reply_classification != '' THEN excluded.reply_classification ELSE outreach.reply_classification END,
                    updated_at = excluded.updated_at
                """,
                (
                    outreach_id,
                    item["job_id"],
                    int(item["touch_number"]),
                    item["recipient_email"],
                    item.get("recipient_source", "apply-page"),
                    item.get("company_domain", ""),
                    item["subject"],
                    item.get("body_text", ""),
                    item.get("message_id", ""),
                    item.get("in_reply_to", ""),
                    item.get("references_header", ""),
                    item["scheduled_for"],
                    item.get("sent_at", ""),
                    item.get("status", "scheduled"),
                    item.get("reply_detected_at", ""),
                    item.get("reply_classification", ""),
                    item.get("created_at", now),
                    now,
                ),
            )
        return outreach_id

    def get_outreach(self, job_id: str) -> list[Dict[str, Any]]:
        with self.read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM outreach WHERE job_id = ? ORDER BY touch_number ASC",
                (job_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_outreach_by_message_id(self, message_id: str) -> Optional[Dict[str, Any]]:
        if not message_id:
            return None
        clean_id = message_id.strip("<> \t\r\n")
        with self.read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM outreach WHERE message_id = ? OR message_id = ? LIMIT 1",
                (message_id, f"<{clean_id}>"),
            ).fetchone()
            return dict(row) if row else None

    def list_due_outreach(self, as_of_iso: Optional[str] = None) -> list[Dict[str, Any]]:
        ref_time = as_of_iso or utc_now()
        with self.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT o.*, j.title, j.company, j.location, j.track
                FROM outreach o
                JOIN jobs j ON o.job_id = j.job_id
                WHERE o.status = 'scheduled' AND o.scheduled_for <= ?
                ORDER BY o.scheduled_for ASC
                """,
                (ref_time,),
            ).fetchall()
            return [dict(r) for r in rows]

    def record_outreach_sent(self, outreach_id: str, message_id: str, sent_at: Optional[str] = None) -> None:
        now = sent_at or utc_now()
        with self.write_tx() as conn:
            conn.execute(
                "UPDATE outreach SET status = 'sent', message_id = ?, sent_at = ?, updated_at = ? WHERE id = ?",
                (message_id, now, now, outreach_id),
            )

    def record_outreach_reply(
        self, message_id: str, classification: str, detected_at: Optional[str] = None
    ) -> Optional[str]:
        now = detected_at or utc_now()
        matched = self.get_outreach_by_message_id(message_id)
        if not matched:
            return None
        job_id = matched["job_id"]
        with self.write_tx() as conn:
            conn.execute(
                """
                UPDATE outreach
                SET reply_detected_at = ?,
                    reply_classification = ?,
                    status = CASE WHEN ? = 'human' THEN 'replied' ELSE status END,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, classification, classification, now, matched["id"]),
            )
            if classification == "human":
                # Immediately cancel any pending Touch 2
                conn.execute(
                    """
                    UPDATE outreach
                    SET status = 'cancelled', updated_at = ?
                    WHERE job_id = ? AND touch_number = 2 AND status = 'scheduled'
                    """,
                    (now, job_id),
                )
                conn.execute(
                    "UPDATE jobs SET status = 'replied', updated_at = ? WHERE job_id = ?",
                    (now, job_id),
                )
        return job_id

    def cancel_pending_touch2(self, job_id: str, reason: str = "") -> None:
        now = utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                UPDATE outreach
                SET status = 'cancelled', updated_at = ?
                WHERE job_id = ? AND touch_number = 2 AND status = 'scheduled'
                """,
                (now, job_id),
            )

    def list_notifications(self, limit: int = 50, unread_only: bool = False) -> list[Dict[str, Any]]:
        sql = "SELECT * FROM notifications"
        if unread_only:
            sql += " WHERE read = 0"
        sql += " ORDER BY created_at DESC LIMIT ?"
        with self.read_conn() as conn:
            return [dict(r) for r in conn.execute(sql, (limit,)).fetchall()]

    def mark_notifications_read(self, ids: Optional[list[str]] = None) -> None:
        with self.write_tx() as conn:
            if not ids:
                conn.execute("UPDATE notifications SET read = 1 WHERE read = 0")
            else:
                placeholders = ",".join(["?"] * len(ids))
                conn.execute(f"UPDATE notifications SET read = 1 WHERE id IN ({placeholders})", tuple(ids))

    def get_kpis(self) -> Dict[str, int]:
        with self.read_conn() as conn:
            total_jobs = conn.execute("SELECT COUNT(*) AS c FROM jobs").fetchone()["c"]
            ready_jobs = conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status = 'ready'").fetchone()["c"]
            submitted_jobs = conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status IN ('submitted', 'archived_confirmed')").fetchone()["c"]
            archived_jobs = conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status = 'archived_confirmed'").fetchone()["c"]
            verified_accounts = conn.execute("SELECT COUNT(*) AS c FROM accounts WHERE status = 'verified'").fetchone()["c"]
            unread = conn.execute("SELECT COUNT(*) AS c FROM notifications WHERE read = 0").fetchone()["c"]
            return {
                "totalJobs": int(total_jobs),
                "readyJobs": int(ready_jobs),
                "submittedJobs": int(submitted_jobs),
                "verifiedAccounts": int(verified_accounts),
                "unreadNotifications": int(unread),
            }

    def log_event(self, actor: str, event_type: str, detail: Dict[str, Any], job_id: str = "") -> None:
        with self.write_tx() as conn:
            conn.execute(
                "INSERT INTO events (ts, actor, event_type, job_id, detail_json) VALUES (?, ?, ?, ?, ?)",
                (utc_now(), actor, event_type, job_id, json.dumps(detail, ensure_ascii=False)),
            )

    def has_recent_event(self, event_type: str, within_hours: float = 24.0) -> bool:
        with self.read_conn() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM events
                WHERE event_type = ?
                  AND datetime(replace(substr(ts, 1, 19), 'T', ' ')) >= datetime('now', ?)
                LIMIT 1
                """,
                (event_type, f"-{int(round(within_hours * 3600))} seconds"),
            ).fetchone()
            return row is not None

    def get_latest_account_health(self) -> list[Dict[str, Any]]:
        with self.read_conn() as conn:
            rows = conn.execute(
                """
                SELECT ts, event_type, detail_json
                FROM events
                WHERE event_type IN ('ACCOUNT_HEALTH_OK', 'ACCOUNT_HEALTH_FAIL')
                ORDER BY id DESC LIMIT 30
                """
            ).fetchall()
        latest_by_acc: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            try:
                detail = json.loads(r["detail_json"] or "{}")
            except Exception:
                continue
            acc = (detail.get("account") or "").lower()
            if acc and acc not in latest_by_acc:
                latest_by_acc[acc] = detail
        return list(latest_by_acc.values())

    # ── Priority Watchlist & Bounce Tracking ─────────────────────────────────
    def list_watchlist(self, status: Optional[str] = "ACTIVE_SURVEILLANCE") -> list[Dict[str, Any]]:
        sql = "SELECT * FROM priority_watchlist"
        params: tuple = ()
        if status:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY priority_level ASC, organization ASC"
        with self.read_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["domains"] = [x.lower() for x in json.loads(d.get("domain_patterns") or "[]")]
            except Exception:
                d["domains"] = []
            d["primary_email_lower"] = (d.get("primary_email") or "").lower()
            out.append(d)
        return out

    def update_watchlist_sweep(self, sweep_ts: Optional[str] = None) -> None:
        ts = sweep_ts or utc_now()
        with self.write_tx() as conn:
            conn.execute(
                "UPDATE priority_watchlist SET last_sweep_at = ? WHERE status = 'ACTIVE_SURVEILLANCE'",
                (ts,),
            )

    def record_watchlist_response(self, watch_id: str, detected_at: Optional[str] = None) -> None:
        ts = detected_at or utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                UPDATE priority_watchlist
                SET response_detected_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (ts, ts, watch_id),
            )

    def update_watchlist_contact(self, watch_id: str, contact_at: Optional[str] = None, clear_response: bool = False) -> None:
        ts = contact_at or utc_now()
        with self.write_tx() as conn:
            if clear_response:
                conn.execute(
                    """
                    UPDATE priority_watchlist
                    SET last_contact_at = ?, response_detected_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (ts, ts, watch_id),
                )
            else:
                conn.execute(
                    "UPDATE priority_watchlist SET last_contact_at = ?, updated_at = ? WHERE id = ?",
                    (ts, ts, watch_id),
                )

    def mark_outreach_bounced(self, recipient_email: str, reason: str, bounce_msg_id: str = "", extra: Optional[Dict[str, Any]] = None) -> bool:
        """Mark outreach record bounced and record deduplicated bounce event. Returns True if newly recorded."""
        if not recipient_email:
            return False
        email_lower = recipient_email.strip().lower()
        now = utc_now()
        with self.read_conn() as conn:
            if bounce_msg_id:
                existing = conn.execute(
                    "SELECT 1 FROM events WHERE event_type = 'DELIVERY_BOUNCE' AND detail_json LIKE ? LIMIT 1",
                    (f"%{bounce_msg_id}%",),
                ).fetchone()
                if existing:
                    return False

        with self.write_tx() as conn:
            conn.execute(
                """
                UPDATE outreach SET status = 'bounced', updated_at = ?
                WHERE lower(recipient_email) = ? AND status IN ('sent', 'scheduled')
                """,
                (now, email_lower),
            )
            detail = {"failed_to": email_lower, "reason": reason, "bounce_message_id": bounce_msg_id}
            if extra:
                detail.update(extra)
            conn.execute(
                "INSERT INTO events (ts, actor, event_type, job_id, detail_json) VALUES (?, ?, ?, ?, ?)",
                (now, "bounce_monitor", "DELIVERY_BOUNCE", "", json.dumps(detail, ensure_ascii=False)),
            )
        return True

    # ── Response Draft Queue ─────────────────────────────────────────────────
    def upsert_response_draft(self, draft: Dict[str, Any]) -> str:
        draft_id = draft["id"]
        now = utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO response_drafts (
                    id, watch_id, organization, recipient_email, recipient_name, account,
                    subject, body_text, in_reply_to, references_header,
                    inbound_message_id, inbound_subject, inbound_date,
                    days_since_contact, status, draft_path, sent_message_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    subject = excluded.subject,
                    body_text = excluded.body_text,
                    in_reply_to = excluded.in_reply_to,
                    references_header = excluded.references_header,
                    draft_path = excluded.draft_path,
                    updated_at = excluded.updated_at
                """,
                (
                    draft_id,
                    draft.get("watch_id", ""),
                    draft["organization"],
                    draft["recipient_email"],
                    draft.get("recipient_name", ""),
                    draft.get("account", "timothyroessel@gmail.com"),
                    draft["subject"],
                    draft["body_text"],
                    draft.get("in_reply_to", ""),
                    draft.get("references_header", ""),
                    draft.get("inbound_message_id", ""),
                    draft.get("inbound_subject", ""),
                    draft.get("inbound_date", ""),
                    draft.get("days_since_contact"),
                    draft.get("status", "pending"),
                    draft.get("draft_path", ""),
                    draft.get("sent_message_id", ""),
                    draft.get("created_at", now),
                    now,
                ),
            )
        return draft_id

    def list_response_drafts(self, status: Optional[str] = "pending") -> list[Dict[str, Any]]:
        sql = "SELECT * FROM response_drafts"
        params: tuple = ()
        if status:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY created_at DESC"
        with self.read_conn() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_response_draft(self, draft_id: str) -> Optional[Dict[str, Any]]:
        with self.read_conn() as conn:
            row = conn.execute("SELECT * FROM response_drafts WHERE id = ?", (draft_id,)).fetchone()
            return dict(row) if row else None

    def update_response_draft_status(self, draft_id: str, status: str, sent_message_id: str = "") -> None:
        now = utc_now()
        with self.write_tx() as conn:
            conn.execute(
                """
                UPDATE response_drafts
                SET status = ?,
                    sent_message_id = CASE WHEN ? != '' THEN ? ELSE sent_message_id END,
                    updated_at = ?
                WHERE id = ?
                """,
                (status, sent_message_id, sent_message_id, now, draft_id),
            )

    def backup(self, dest_path: Path) -> bool:
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        with self.read_conn() as conn:
            escaped = str(dest).replace("'", "''")
            conn.execute(f"VACUUM INTO '{escaped}';")
        check_conn = sqlite3.connect(str(dest))
        try:
            res = check_conn.execute("PRAGMA quick_check;").fetchone()
            return bool(res and res[0] == "ok")
        finally:
            check_conn.close()

if __name__ == "__main__":
    if "--self-test" in sys.argv:
        test_db = STATE_DIR / "_selftest_flashpoint.db"
        if test_db.exists():
            test_db.unlink()
        db = FlashpointDB(test_db)
        db.upsert_account(
            "intel.wd1.myworkdayjobs.com/External",
            "intel.wd1.myworkdayjobs.com",
            "workday",
            "candidate@example.com",
            "verified",
            "External",
        )
        acc = db.get_account("intel.wd1.myworkdayjobs.com/External")
        assert acc and acc["status"] == "verified", "Account upsert failed"
        db.add_notification("Self-test OK", "SQLite WAL operational")
        assert db.unread_count() == 1, "Unread count mismatch"
        bak = STATE_DIR / "_selftest_backup.db"
        assert db.backup(bak), "VACUUM INTO backup integrity failed"
        for p in (test_db, Path(str(test_db) + "-wal"), Path(str(test_db) + "-shm"), bak):
            if p.exists():
                p.unlink()
        print("[db_state] SELF-TEST PASSED (WAL + BEGIN IMMEDIATE + VACUUM INTO)")
