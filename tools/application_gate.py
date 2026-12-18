#!/usr/bin/env python3
"""
application_gate.py — The single enforcement point for duplicate applications,
follow-up approval, and lifecycle archival.

WHY THIS EXISTS
    The journal already contains duplicate submissions to the same posting:
    Anduril "Thermal Engineer (TPS)" was submitted twice 9 minutes apart, Nike
    "Software Engineer" twice in 5 minutes. Each duplicate burns a bridge with a
    real recruiter. This module makes that impossible going forward by gating at
    one place instead of trusting every caller to remember the rule.

RULES ENFORCED
    1. NEVER-APPLY-TWICE (60-day cooldown)
       A posting may not be applied to again within 60 days of any prior submission.
       Identity is matched on normalised URL, else company+title fingerprint, so a
       reposted requisition with a new job_id is still caught.

    2. FOLLOW-UP NEEDS APPROVAL
       No follow-up is ever sent automatically. Checkpoints are computed, posted to
       Discord, and must be approved by the operator. Nothing in this module sends.

    3. LIFECYCLE ARCHIVAL
       - Rejections and dormant applications (>15 days, no response) -> archive
       - Delivery failures (bounced / blocked / unconfirmed) -> archive after 3 days
       - Archive is hard-deleted 65 days after it was archived

Usage:
    python tools/application_gate.py --status
    python tools/application_gate.py --check --url URL [--company C --title T] [--job-id ID]
    python tools/application_gate.py --sweep          # archive per rules (dry-run unless --apply)
    python tools/application_gate.py --followups      # what is due, for Discord
"""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "jobagent" / "state" / "flashpoint.db"
LOG_PATH = ROOT / "jobagent" / "state" / "application_gate.jsonl"

# ── Policy constants ────────────────────────────────────────────────────────
COOLDOWN_DAYS = 60          # never re-apply to the same posting inside this window
DORMANT_ARCHIVE_DAYS = 15   # applied, no response -> archive
FAILURE_ARCHIVE_DAYS = 3    # bounced / blocked / unconfirmed -> archive
ARCHIVE_RETENTION_DAYS = 65 # hard-delete archive entries after this

# Statuses that represent an application already sent.
APPLIED_STATUSES = (
    "submitted", "pending_external_confirmation", "interviewing", "replied",
    "closed", "archived_confirmed", "stale", "withdrawn", "failed",
)
# Statuses that must never be treated as a live opportunity.
TERMINAL_STATUSES = ("closed", "archived", "archived_confirmed", "withdrawn", "failed")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        s = str(raw).strip().replace("Z", "+00:00")
        if "T" not in s and " " in s:
            s = s.replace(" ", "T", 1)
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


# ── Identity normalisation ──────────────────────────────────────────────────
TRACKING_PARAMS = re.compile(
    r"([?&])(utm_[a-z]+|gh_jid|gh_src|lever-source|source|ref|referrer|trk|trackingId|"
    r"fbclid|gclid|mc_cid|mc_eid)=[^&]*",
    re.I,
)


def normalize_url(url: str) -> str:
    """
    Reduce an apply URL to a stable identity.

    Strips scheme, tracking params, fragments and trailing slashes, and unwraps
    common ATS wrappers so 'the same posting' compares equal across job_ids.
    """
    u = (url or "").strip().lower()
    if not u:
        return ""
    u = re.sub(r"^https?://", "", u)
    u = u.split("#")[0]
    u = TRACKING_PARAMS.sub(r"\1", u)
    u = re.sub(r"[?&]+$", "", u)
    u = re.sub(r"/+$", "", u)
    # collapse duplicate separators introduced by param stripping
    u = re.sub(r"[?&]{2,}", lambda m: m.group(0)[0], u)
    return u


def title_fingerprint(company: str, title: str) -> str:
    """Stable company+title fingerprint for postings that reappear with new IDs."""
    c = re.sub(r"[^a-z0-9]+", "", (company or "").lower())
    t = re.sub(r"[^a-z0-9]+", "", (title or "").lower())
    # Drop noisy tokens that vary between reposts of the same role
    for junk in ("multiplepositions", "remote", "hybrid", "onsite", "urgenthire"):
        t = t.replace(junk, "")
    if not c or not t:
        return ""
    return hashlib.sha1(f"{c}|{t}".encode()).hexdigest()[:16]


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema() -> None:
    """Add cooldown/archive bookkeeping without disturbing the existing schema."""
    conn = _db()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
        additions = {
            "identity_fp": "TEXT",
            "applied_at": "TEXT",
            "archived_at": "TEXT",
            "application_count": "INTEGER DEFAULT 0",
        }
        for name, decl in additions.items():
            if name not in cols:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_fp ON jobs(identity_fp)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_applied ON jobs(applied_at)")
        conn.commit()
    finally:
        conn.close()


def backfill_identities() -> int:
    """Populate identity_fp/applied_at for existing rows so gating works retroactively."""
    ensure_schema()
    conn = _db()
    n = 0
    try:
        rows = conn.execute("SELECT job_id, url, apply_url, company, title, status, submitted_at FROM jobs").fetchall()
        for r in rows:
            fp = identity_fp(r["url"] or r["apply_url"] or "", r["company"] or "", r["title"] or "")
            applied = r["submitted_at"] if r["status"] in APPLIED_STATUSES else None
            cur = conn.execute("SELECT identity_fp, applied_at FROM jobs WHERE job_id=?", (r["job_id"],)).fetchone()
            if cur and cur["identity_fp"] == fp and cur["applied_at"] == applied:
                continue
            conn.execute(
                "UPDATE jobs SET identity_fp=?, applied_at=COALESCE(?, applied_at) WHERE job_id=?",
                (fp, applied, r["job_id"]),
            )
            n += 1
        conn.commit()
    finally:
        conn.close()
    return n


def identity_fp(url: str, company: str, title: str) -> str:
    """Prefer URL identity; fall back to company+title when no URL is known."""
    nu = normalize_url(url)
    if nu:
        return "u:" + hashlib.sha1(nu.encode()).hexdigest()[:16]
    tf = title_fingerprint(company, title)
    return ("t:" + tf) if tf else ""


# ── Rule 1: the 60-day duplicate gate ───────────────────────────────────────
def check_apply(
    url: str = "",
    company: str = "",
    title: str = "",
    job_id: str = "",
    at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Decide whether applying is permitted. This is the only function any
    submission path should consult before filling a form.
    """
    ensure_schema()
    at = at or _now()
    conn = _db()
    try:
        fp_url = identity_fp(url, "", "")
        fp_title = identity_fp("", company, title)
        candidates: List[sqlite3.Row] = []

        if job_id:
            row = conn.execute(
                "SELECT job_id, company, title, url, applied_at, status FROM jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if row:
                candidates.append(row)

        for key in (fp_url, fp_title):
            if not key:
                continue
            for row in conn.execute(
                "SELECT job_id, company, title, url, applied_at, status, identity_fp FROM jobs "
                "WHERE identity_fp=? AND applied_at IS NOT NULL", (key,)
            ):
                candidates.append(row)

        prior = None
        for row in candidates:
            if row["status"] in TERMINAL_STATUSES and row["applied_at"] is None:
                continue
            ts = _parse_ts(row["applied_at"])
            if not ts:
                continue
            if prior is None or ts > prior[0]:
                prior = (ts, row)

        # Title-level prior application: the same role reposted under a new
        # requisition id must still respect the cooldown.
        tfp = title_fingerprint(company, title)
        if tfp:
            for row in conn.execute(
                "SELECT job_id, company, title, applied_at, status FROM jobs "
                "WHERE applied_at IS NOT NULL AND LOWER(company)=LOWER(?)", (company,)
            ):
                if title_fingerprint(row["company"] or "", row["title"] or "") != tfp:
                    continue
                ts = _parse_ts(row["applied_at"])
                if ts and (prior is None or ts > prior[0]):
                    prior = (ts, row)

        if prior is None:
            return {"allowed": True, "reason": "no prior application to this posting",
                    "cooldownDays": COOLDOWN_DAYS, "prior": None}

        prior_ts, prior_row = prior
        days = (at - prior_ts).days
        if days < COOLDOWN_DAYS:
            return {
                "allowed": False,
                "reason": (f"already applied {days}d ago to this posting; "
                           f"{COOLDOWN_DAYS - days}d remaining in {COOLDOWN_DAYS}-day cooldown"),
                "cooldownDays": COOLDOWN_DAYS,
                "daysSinceApplied": days,
                "reopensAt": _iso(prior_ts + timedelta(days=COOLDOWN_DAYS)),
                "prior": {"jobId": prior_row["job_id"], "company": prior_row["company"],
                          "title": prior_row["title"], "appliedAt": prior_row["applied_at"],
                          "status": prior_row["status"]},
            }
        return {
            "allowed": True,
            "reason": f"cooldown elapsed ({days}d >= {COOLDOWN_DAYS}d) — treated as a new opportunity",
            "cooldownDays": COOLDOWN_DAYS,
            "daysSinceApplied": days,
            "prior": {"jobId": prior_row["job_id"], "company": prior_row["company"],
                      "title": prior_row["title"], "appliedAt": prior_row["applied_at"]},
        }
    finally:
        conn.close()


def find_duplicates() -> List[Dict[str, Any]]:
    """
    Report existing duplicate applications.

    Two independent signals, because neither alone is sufficient:
      - URL identity  : same posting, same requisition
      - title identity: same role reposted under a new requisition id
        (Anduril used 5243042007 and 5243041007 for one identical title)
    """
    ensure_schema()
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT job_id, company, title, url, apply_url, applied_at, identity_fp, status "
            "FROM jobs WHERE applied_at IS NOT NULL ORDER BY applied_at"
        ).fetchall()

        def group_by(key_fn):
            g: Dict[str, List[sqlite3.Row]] = {}
            for r in rows:
                k = key_fn(r)
                if k:
                    g.setdefault(k, []).append(r)
            return {k: v for k, v in g.items() if len(v) > 1}

        by_url = group_by(lambda r: r["identity_fp"] or identity_fp(r["url"] or r["apply_url"] or "", "", ""))
        by_title = group_by(lambda r: title_fingerprint(r["company"] or "", r["title"] or ""))

        seen_groups = set()
        out = []
        for label, groups in (("url", by_url), ("title", by_title)):
            for key, members in groups.items():
                sig = frozenset(m["job_id"] for m in members)
                if sig in seen_groups:
                    continue
                seen_groups.add(sig)
                times = [t for t in (_parse_ts(m["applied_at"]) for m in members) if t]
                span_h = (max(times) - min(times)).total_seconds() / 3600 if len(times) > 1 else 0
                out.append({
                    "matchedOn": label,
                    "identity": key,
                    "count": len(members),
                    "company": members[0]["company"],
                    "title": members[0]["title"],
                    "spanHours": round(span_h, 1),
                    "jobIds": [m["job_id"] for m in members],
                    "appliedAt": [m["applied_at"] for m in members],
                })
        return sorted(out, key=lambda x: (-x["count"], x["spanHours"]))
    finally:
        conn.close()


# ── Rule 2: follow-up checkpoints (never sent automatically) ────────────────
FOLLOWUP_CHECKPOINT_DAYS = (7, 14)


def due_followups(at: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """
    Compute follow-up checkpoints that are due. These are surfaced for approval;
    nothing here sends mail.
    """
    ensure_schema()
    at = at or _now()
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT job_id, company, title, applied_at, status FROM jobs "
            "WHERE applied_at IS NOT NULL AND status IN ('submitted','replied','interviewing','stale')"
        ).fetchall()
        due = []
        for r in rows:
            ts = _parse_ts(r["applied_at"])
            if not ts:
                continue
            days = (at - ts).days
            hit = max((c for c in FOLLOWUP_CHECKPOINT_DAYS if days >= c), default=None)
            if hit is None:
                continue
            due.append({
                "jobId": r["job_id"], "company": r["company"], "title": r["title"],
                "status": r["status"], "daysSinceApplied": days,
                "checkpoint": f"{hit}d",
                "decision": "BLOCKED_PENDING_APPROVAL",
                "action": "Recommend follow-up. Operator must approve before anything is sent.",
            })
        return sorted(due, key=lambda x: -x["daysSinceApplied"])
    finally:
        conn.close()


# ── Rule 3: lifecycle archival ──────────────────────────────────────────────
def _tally(items: List[Dict[str, Any]]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for it in items:
        k = it.get("reason", "unknown")
        out[k] = out.get(k, 0) + 1
    return out


def sweep_archive(apply: bool = False, at: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Archive per policy, then hard-delete stale archive entries.

    Archive targets:
      - rejected / closed: immediately eligible
      - dormant: submitted >= 15 days with no inbound response
      - delivery failures: bounced/blocked/unconfirmed >= 3 days
    """
    ensure_schema()
    at = at or _now()
    conn = _db()
    to_archive: List[Dict[str, Any]] = []
    to_purge: List[Dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT job_id, company, title, status, applied_at, archived_at FROM jobs"
        ).fetchall()
        for r in rows:
            archived = _parse_ts(r["archived_at"])
            if archived:
                age = (at - archived).days
                if age >= ARCHIVE_RETENTION_DAYS:
                    to_purge.append({"jobId": r["job_id"], "company": r["company"],
                                     "archivedDaysAgo": age})
                continue

            st = (r["status"] or "").lower()
            applied = _parse_ts(r["applied_at"])
            age = (at - applied).days if applied else None

            reason = None
            # Rejections and closed roles archive immediately: the pursuit is over
            # regardless of whether applied_at was ever recorded.
            if st in ("closed", "rejected", "archived_confirmed"):
                reason = "rejected/closed"
            elif st in ("failed", "bounced", "blocked"):
                if age is not None and age >= FAILURE_ARCHIVE_DAYS:
                    reason = f"delivery failure >= {FAILURE_ARCHIVE_DAYS}d"
            elif st in ("pending_external_confirmation",):
                if age is not None and age >= FAILURE_ARCHIVE_DAYS:
                    reason = f"unconfirmed >= {FAILURE_ARCHIVE_DAYS}d"
            elif st in ("submitted", "stale", "replied"):
                if age is not None and age >= DORMANT_ARCHIVE_DAYS:
                    reason = f"dormant >= {DORMANT_ARCHIVE_DAYS}d"
            elif st == "cancelled":
                reason = "cancelled"

            if reason:
                to_archive.append({"jobId": r["job_id"], "company": r["company"],
                                   "title": r["title"], "status": r["status"],
                                   "ageDays": age, "reason": reason})

        if apply:
            now_iso = _iso(at)
            for item in to_archive:
                conn.execute(
                    "UPDATE jobs SET status='archived', archived_at=?, updated_at=? WHERE job_id=?",
                    (now_iso, now_iso, item["jobId"]),
                )
            for item in to_purge:
                conn.execute("DELETE FROM jobs WHERE job_id=?", (item["jobId"],))
            conn.commit()
    finally:
        conn.close()

    result = {
        "at": _iso(at),
        "applied": apply,
        "archiveCount": len(to_archive),
        "purgeCount": len(to_purge),
        # Full sets are returned; callers that only want a preview can slice.
        "archive": to_archive,
        "purge": to_purge,
        "byReason": _tally(to_archive),
        "policy": {
            "cooldownDays": COOLDOWN_DAYS,
            "dormantArchiveDays": DORMANT_ARCHIVE_DAYS,
            "failureArchiveDays": FAILURE_ARCHIVE_DAYS,
            "archiveRetentionDays": ARCHIVE_RETENTION_DAYS,
        },
    }
    try:
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": _iso(at), "event": "sweep", "apply": apply,
                                "archived": len(to_archive), "purged": len(to_purge)}) + "\n")
    except Exception:
        pass
    return result


def status() -> Dict[str, Any]:
    ensure_schema()
    conn = _db()
    try:
        by_status = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, count(*) n FROM jobs GROUP BY status ORDER BY n DESC")}
        total = sum(by_status.values())
        archived = by_status.get("archived", 0)
        pending_review = conn.execute(
            "SELECT count(*) c FROM jobs WHERE archived_at IS NOT NULL"
        ).fetchone()["c"]
        return {
            "total": total, "byStatus": by_status,
            "archived": archived, "inArchive": pending_review,
            "duplicates": find_duplicates(),
            "dueFollowups": len(due_followups()),
            "policy": {
                "cooldownDays": COOLDOWN_DAYS,
                "dormantArchiveDays": DORMANT_ARCHIVE_DAYS,
                "failureArchiveDays": FAILURE_ARCHIVE_DAYS,
                "archiveRetentionDays": ARCHIVE_RETENTION_DAYS,
            },
        }
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="FLASHPOINT application gate")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--url", default="")
    ap.add_argument("--company", default="")
    ap.add_argument("--title", default="")
    ap.add_argument("--job-id", default="")
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--apply", action="store_true", help="with --sweep: actually write changes")
    ap.add_argument("--followups", action="store_true")
    ap.add_argument("--duplicates", action="store_true")
    ap.add_argument("--backfill", action="store_true")
    a = ap.parse_args()

    if a.backfill:
        n = backfill_identities()
        print(json.dumps({"updated": n}, indent=2))
        return 0
    if a.check:
        print(json.dumps(check_apply(a.url, a.company, a.title, a.job_id), indent=2))
        return 0
    if a.duplicates:
        print(json.dumps(find_duplicates(), indent=2))
        return 0
    if a.followups:
        print(json.dumps(due_followups(), indent=2))
        return 0
    if a.sweep:
        print(json.dumps(sweep_archive(apply=a.apply), indent=2))
        return 0
    print(json.dumps(status(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
