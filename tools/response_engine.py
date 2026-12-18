#!/usr/bin/env python3
"""
response_engine.py — Second-stage automation: turn employer replies into staged decisions.

Pipeline:
  1. Read the latest human inbound message for every active job (from forensic_status.json).
  2. Classify INTENT (scheduling_intent.py): CONFIRM_SLOT / RESCHEDULE / PICK_SLOT /
     PROVIDE_TIMES / ON_DEMAND / CALENDAR_INVITE / REFERENCE.
  3. Propose concrete slots (availability.py) when the intent needs a time.
  4. Compose a grounded reply draft (no invented claims; verified facts only).
  5. Persist to SQLite `scheduling_requests` as status=PENDING_APPROVAL.
  6. Notify via Google Chat (falls back to a local log when unconfigured).

Nothing is ever sent automatically. Approval is an explicit operator action:
    python tools/response_engine.py --queue           # stage everything
    python tools/response_engine.py --list            # show pending
    python tools/response_engine.py --approve <id>    # send one
    python tools/response_engine.py --approve <id> --slot 1
"""
import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

STATE_DIR = ROOT / "jobagent" / "state"
DB_PATH = STATE_DIR / "flashpoint.db"
FORENSIC_PATH = STATE_DIR / "forensic_status.json"
NOTIFY_LOG = STATE_DIR / "scheduling_notifications.jsonl"

from availability import propose_slots          # noqa: E402
from reply_routing import is_relay, resolve_reply_target  # noqa: E402
from scheduling_intent import classify_reply_type, infer_intent  # noqa: E402

# ── Reply-type policy matrix ────────────────────────────────────────────────
# The single source of truth for what each reply type permits. Guards below are
# enforced in code so the system cannot apologise for a slot that never lapsed,
# nor re-confirm an appointment that was already missed.
REPLY_TYPE_POLICY = {
    "CONFIRMATION": {
        "requires_response": False,
        "requires_apology": False,
        "may_offer_slots": False,
        "autonomy": "INFORM_ONLY",
        "risk": "Sending anything here re-opens a closed loop for no reason.",
    },
    "NEW_INVITE": {
        "requires_response": True,
        "requires_apology": False,
        "may_offer_slots": True,
        "autonomy": "OPERATOR_APPROVES",
        "risk": "Wrong slot accepted without the operator seeing it.",
    },
    "RESCHEDULE_REQUEST": {
        "requires_response": True,
        "requires_apology": False,
        "may_offer_slots": True,
        "autonomy": "OPERATOR_APPROVES",
        "risk": "They are moving the time; do not apologise as if we caused it.",
    },
    "MISSED_APPOINTMENT": {
        "requires_response": True,
        "requires_apology": True,
        "may_offer_slots": True,
        "autonomy": "OPERATOR_APPROVES",
        "risk": "Highest-stakes reply. Apology expected. Never sent unattended.",
    },
    "UNCLASSIFIED": {
        "requires_response": None,
        "requires_apology": False,
        "may_offer_slots": False,
        "autonomy": "MANUAL_REVIEW",
        "risk": "Unknown intent; guessing would be worse than asking.",
    },
}


def resolve_reply_type(
    subject: str,
    body: str,
    intent: str,
    reply_type_hint: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Reconcile the mechanical intent with the operator-facing reply type.

    Guard: an ON_DEMAND video interview is never an apology case even if the wording
    echoes 'still able to meet'. And a bare acknowledgement stays CONFIRMATION.
    """
    rt = reply_type_hint or classify_reply_type(subject, body)

    if intent == "ON_DEMAND":
        rt = {"reply_type": "NEW_INVITE", "reply_type_confidence": "medium",
              "requires_apology": False,
              "operator_label": "On-demand video — complete when ready",
              "evidence": rt.get("evidence", [])}
    elif reply_type_hint is None and re.search(
        r"(reference check|add the reference|requesting your reference|questionnaire)", f"{subject}\n{body}", re.I
    ):
        rt = {"reply_type": "CONFIRMATION", "reply_type_confidence": "high",
              "requires_apology": False,
              "operator_label": "Reference / questionnaire — action in portal, no email reply",
              "evidence": rt.get("evidence", [])}
    elif rt["reply_type"] == "UNCLASSIFIED" and intent in ("CONFIRM_SLOT", "PICK_SLOT", "PROVIDE_TIMES"):
        rt = {"reply_type": "NEW_INVITE", "reply_type_confidence": "medium",
              "requires_apology": False,
              "operator_label": "Interview proposed — accept a slot",
              "evidence": rt.get("evidence", [])}

    policy = REPLY_TYPE_POLICY.get(rt["reply_type"], REPLY_TYPE_POLICY["UNCLASSIFIED"])
    rt["policy"] = policy
    return rt

# Intents that need the operator to choose a time / decide whether to proceed.
DECISION_INTENTS = {"CONFIRM_SLOT", "RESCHEDULE", "PICK_SLOT", "PROVIDE_TIMES"}
# Intents we surface but never auto-reply to.
INFORM_INTENTS = {"ON_DEMAND", "CALENDAR_INVITE", "REFERENCE"}


# ── Schema ───────────────────────────────────────────────────────────────────
def ensure_schema() -> None:
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scheduling_requests (
                id                TEXT PRIMARY KEY,
                job_id            TEXT,
                company           TEXT,
                title             TEXT,
                contact_email     TEXT,
                contact_name      TEXT,
                account           TEXT,
                inbound_subject   TEXT,
                inbound_date      TEXT,
                inbound_message_id TEXT,
                references_header TEXT,
                intent            TEXT,
                intent_confidence TEXT,
                decision_kind     TEXT,
                proposed_slots    TEXT,
                selected_slot     TEXT,
                availability_provider TEXT,
                availability_verified INTEGER,
                draft_subject     TEXT,
                draft_body        TEXT,
                scheduling_link   TEXT,
                reply_type        TEXT,
                reply_type_confidence TEXT,
                requires_apology  INTEGER,
                route             TEXT,
                route_reason      TEXT,
                send_blocked      INTEGER,
                block_reason      TEXT,
                status            TEXT,
                created_at        TEXT,
                updated_at        TEXT,
                sent_at           TEXT,
                sent_message_id   TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


# ── Draft composition ────────────────────────────────────────────────────────
def _fmt_slot_line(slot: Dict[str, Any]) -> str:
    return slot.get("display") or slot.get("start_local", "")


def compose_reply(
    intent: str,
    company: str,
    contact_name: str,
    slots: List[Dict[str, Any]],
    selected_index: int = 0,
    duration_min: int = 30,
    reply_type: str = "",
) -> Dict[str, str]:
    """
    Compose a short, grounded reply. Deliberately restrained: no invented
    experience claims, no fabricated availability beyond proposed slots.

    The apology branch only opens for MISSED_APPOINTMENT. Apologising in a
    confirmation or a recruiter-initiated reschedule reads as careless.
    """
    greet = f"Hi {contact_name.split()[0]}," if contact_name.strip() else "Hello,"
    lines: List[str] = [greet, ""]

    if reply_type == "MISSED_APPOINTMENT":
        # Highest-stakes branch: we failed to attend. Apologise, do not thank them
        # for "confirming" something we never showed up to.
        lines.append(
            "I want to apologise for missing our scheduled call -- that is entirely on me, "
            "and I am sorry for the disruption to your day."
        )
        lines.append("")
        lines.append(
            f"I remain genuinely excited about the role at {company} and would very much like "
            "to continue the conversation. My schedule is open, so please choose whatever time "
            "works best for you and I will make it work."
        )
        if slots:
            lines.append("")
            lines.append("If it helps, any of these would suit me:")
            for s in slots[:3]:
                lines.append(f"  - {_fmt_slot_line(s)}")
    elif reply_type == "RESCHEDULE_REQUEST":
        lines.append(
            f"Thank you for the note -- happy to move things around. I am still very interested "
            f"in the role with {company} and will work to your timing."
        )
        if slots:
            lines.append("")
            lines.append("Would any of the following work on your side?")
            for s in slots[:3]:
                lines.append(f"  - {_fmt_slot_line(s)}")
    elif intent == "CONFIRM_SLOT" and slots:
        chosen = slots[min(selected_index, len(slots) - 1)]
        lines.append(
            f"Thank you for the confirmation. I have {_fmt_slot_line(chosen)} held on my calendar "
            f"for the interview with {company} and I look forward to it."
        )
        lines.append("")
        lines.append("If anything shifts on your end, just let me know and I will accommodate.")
    elif intent == "RESCHEDULE":
        lines.append(
            f"Thank you for following up. I am still very interested in the role with {company}. "
            "I do need to move our originally scheduled time."
        )
        if slots:
            lines.append("")
            lines.append("Would any of the following work instead?")
            for s in slots[:3]:
                lines.append(f"  - {_fmt_slot_line(s)}")
    elif intent in ("PICK_SLOT", "PROVIDE_TIMES"):
        if slots:
            lines.append(
                f"Thank you for reaching out about next steps for {company}. "
                "The following times work well on my end:"
            )
            lines.append("")
            for s in slots[:3]:
                lines.append(f"  - {_fmt_slot_line(s)}")
            lines.append("")
            lines.append(
                "I have also reviewed the scheduling link you sent. Please let me know if any of "
                "the times above are easier on your side, otherwise I will book directly."
            )
        else:
            lines.append(
                f"Thank you for reaching out about next steps for {company}. "
                "I will use the scheduling link provided to book a time that works."
            )
    else:
        lines.append(
            f"Thank you for the update regarding {company}. I will follow up on the next step shortly."
        )

    lines.append("")
    lines.append("Best regards,")
    lines.append("Timothy Roessel")
    lines.append(_contact_phone())
    return {"body": "\n".join(lines), "greeting": greet}


def _contact_phone() -> str:
    """Read the verified phone from the candidate profile; never hardcode."""
    try:
        prof = json.loads((ROOT / "ajaas" / "data" / "profile.json").read_text(encoding="utf-8"))
    except Exception:
        return ""
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k.lower() in ("phone", "telephone", "mobile") and isinstance(v, str) and v.strip():
                    return v.strip()
                r = walk(v)
                if r:
                    return r
        elif isinstance(o, list):
            for i in o:
                r = walk(i)
                if r:
                    return r
        return ""
    return walk(prof)


def _reply_subject(subject: str) -> str:
    s = (subject or "").strip()
    if not s:
        return "Re: Interview scheduling"
    return s if s.lower().startswith("re:") else f"Re: {s}"


def _contact_name(from_raw: str) -> str:
    name = (from_raw or "").split("<")[0].strip().strip('"').strip()
    return name


def _contact_email(from_raw: str) -> str:
    m = re.search(r"<([^>]+)>", from_raw or "")
    if m:
        return m.group(1).strip().lower()
    if "@" in (from_raw or ""):
        return from_raw.strip().lower()
    return ""


def _extract_link(body: str) -> str:
    """Pull the employer's own scheduling anchor out of the message body, if present."""
    if not body:
        return ""
    candidates = re.findall(r"https?://[^\s<>\"']+", body)
    priority = ("calendly", "goodtime", "guide.co", "schedule", "book", "interview", "hirevue")
    for p in priority:
        for u in candidates:
            if p in u.lower():
                return u.split(")")[0].rstrip(".,;")
    return candidates[0].rstrip(".,;") if candidates else ""


# ── Staging ──────────────────────────────────────────────────────────────────
def stage_pending(verbose: bool = True) -> List[Dict[str, Any]]:
    """Classify every actionable job's latest inbound and stage a decision record."""
    ensure_schema()
    if not FORENSIC_PATH.exists():
        print("[response_engine] No forensic_status.json; run the radar scan first.")
        return []

    forensic = json.loads(FORENSIC_PATH.read_text(encoding="utf-8"))
    jobs = forensic.get("jobs", [])
    staged: List[Dict[str, Any]] = []

    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row

    try:
        for job in jobs:
            if job.get("status") not in ("INTERVIEW_INVITE", "ASSESSMENT_PENDING", "RECRUITER_CONTACT"):
                continue
            msgs = [m for m in (job.get("messages") or []) if m.get("kind") in ("INTERVIEW", "ASSESSMENT", "HUMAN_OUTREACH")]
            if not msgs:
                continue
            # Newest inbound only: never respond to a superseded thread
            msg = sorted(msgs, key=lambda m: m.get("date") or "", reverse=True)[0]

            intent_info = infer_intent(msg.get("subject", ""), msg.get("snippet", ""), msg.get("from", ""))
            intent = intent_info["intent"]
            if intent == "NONE":
                continue

            contact_name = _contact_name(msg.get("from", ""))
            from_email = msg.get("fromEmail", "") or _contact_email(msg.get("from", ""))

            # Resolve the ONLY safe reply route. A platform relay (notifications@,
            # no-reply@) is never valid; the per-thread Reply-To token is preferred.
            routing = resolve_reply_target(
                from_email=from_email,
                from_raw=msg.get("from", ""),
                reply_to_email=msg.get("replyToEmail", ""),
                company_domain="",
            )
            contact_email = routing["target"]

            # Operator-facing reply type: what does this email actually require?
            rt = resolve_reply_type(msg.get("subject", ""), msg.get("snippet", ""), intent)
            reply_type = rt["reply_type"]
            policy = rt["policy"]

            duration = 15 if "screening" in (msg.get("subject", "") + msg.get("snippet", "")).lower() else 30
            if policy["may_offer_slots"] and intent in DECISION_INTENTS:
                slots_res = propose_slots(preferred=intent_info.get("slots") or [], duration_min=duration)
                slots = slots_res.get("slots", [])
            else:
                # Informational intents (on-demand video, calendar invite, references)
                # are not slot negotiations: surfacing proposed times there would be noise.
                slots_res = {"provider": "n/a", "verified": False}
                slots = []
            sched_link = _extract_link(msg.get("snippet", "") or "")

            # Hard send guards, evaluated at stage time so the UI can show them.
            send_blocked = False
            block_reason = ""
            if not routing["ok"]:
                send_blocked = True
                block_reason = routing["reason"]
            elif not policy["requires_response"]:
                send_blocked = True
                block_reason = (
                    f"{reply_type}: no response required. "
                    + REPLY_TYPE_POLICY[reply_type]["risk"]
                )
            elif reply_type == "UNCLASSIFIED":
                send_blocked = True
                block_reason = "Unclassified — operator must review before any reply."

            selected = slots[0] if slots else None
            draft = compose_reply(
                intent=intent,
                company=job.get("company", ""),
                contact_name=contact_name,
                slots=slots,
                duration_min=duration,
                reply_type=reply_type,
            )

            # Stable, readable ID: org slug + short hash of (job, inbound time)
            import hashlib
            org_slug = re.sub(r"[^a-z0-9]+", "-", (job.get("company") or "job").lower()).strip("-")[:24]
            digest = hashlib.sha1(f"{job.get('jobId','')}|{msg.get('date','')}".encode()).hexdigest()[:8]
            rid = f"req_{org_slug}_{digest}"
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            existing = conn.execute("SELECT status FROM scheduling_requests WHERE id = ?", (rid,)).fetchone()
            if existing and existing["status"] in ("SENT", "DISMISSED", "PENDING_APPROVAL"):
                if verbose:
                    print(f"  [i] {job.get('company','')[:34]}: already {existing['status']}")
                continue

            conn.execute(
                """
                INSERT OR REPLACE INTO scheduling_requests (
                    id, job_id, company, title, contact_email, contact_name, account,
                    inbound_subject, inbound_date, inbound_message_id, references_header,
                    intent, intent_confidence, decision_kind, proposed_slots, selected_slot,
                    availability_provider, availability_verified, draft_subject, draft_body,
                    scheduling_link, reply_type, reply_type_confidence, requires_apology,
                    route, route_reason, send_blocked, block_reason,
                    status, created_at, updated_at, sent_at, sent_message_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    rid, job.get("jobId"), job.get("company"), job.get("title"),
                    contact_email, contact_name, msg.get("account", ""),
                    msg.get("subject", ""), msg.get("date", ""), "", "",
                    intent, intent_info["confidence"],
                    "DECISION" if (policy["requires_response"] and not send_blocked) else "INFORM",
                    json.dumps(slots, ensure_ascii=False),
                    json.dumps(selected, ensure_ascii=False) if selected else "",
                    slots_res.get("provider", ""), 1 if slots_res.get("verified") else 0,
                    _reply_subject(msg.get("subject", "")), draft["body"],
                    sched_link, reply_type, rt.get("reply_type_confidence", ""),
                    1 if rt.get("requires_apology") else 0,
                    routing["route"], routing["reason"],
                    1 if send_blocked else 0, block_reason,
                    "PENDING_APPROVAL", now, now, "", "",
                ),
            )
            conn.commit()

            record = {
                "id": rid,
                "company": job.get("company"),
                "title": job.get("title"),
                "intent": intent,
                "confidence": intent_info["confidence"],
                "decision_kind": "DECISION" if intent in DECISION_INTENTS else "INFORM",
                "slots": slots,
                "verified": bool(slots_res.get("verified")),
                "provider": slots_res.get("provider"),
                "contact": f"{contact_name} <{contact_email}>",
                "subject": _reply_subject(msg.get("subject", "")),
                "body": draft["body"],
                "schedulingLink": sched_link,
            }
            staged.append(record)
            if verbose:
                flag = "DECISION" if intent in DECISION_INTENTS else "inform"
                print(f"  [+] {job.get('company','')[:30]:<30} {intent:<14} [{flag}] via {contact_email}")
    finally:
        conn.close()

    _notify(staged)
    return staged


# ── Notification ─────────────────────────────────────────────────────────────
def _notify(records: List[Dict[str, Any]]) -> None:
    """
    Notify the operator about staged decisions.

    Channel order:
      1. Google Chat webhook (if configured)
      2. Email to the operator's own inbox via the existing SMTP relay  <-- default
      3. Local JSONL log

    Email is used because it needs no extra setup: the SMTP relay that sends
    outreach already authenticates as the operator.
    """
    if not records:
        return
    cfg_path = STATE_DIR / "google_chat.json"
    webhook = ""
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        webhook = cfg.get("webhookUrl") or ""
    except Exception:
        webhook = ""

    decisions = [r for r in records if r["decision_kind"] == "DECISION"]
    lines: List[str] = []
    for r in records:
        tag = "ACTION REQUIRED" if r["decision_kind"] == "DECISION" else "FYI"
        lines.append(f"[{tag}] {r['company']} - {r['title'][:60]}")
        lines.append(f"    type    : {r.get('reply_type','')}")
        lines.append(f"    to      : {r.get('contact','')}")
        if r.get("block_reason"):
            lines.append(f"    BLOCKED : {r['block_reason'][:150]}")
        for s in (r["slots"] or [])[:3]:
            lines.append(f"    slot    : {s.get('display')}")
        lines.append("")
    text = "FLASHPOINT - Staged next steps\n\n" + "\n".join(lines)
    subj = f"FLASHPOINT: {len(decisions)} reply decision(s) awaiting approval"

    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "decisions": len(decisions),
        "total": len(records),
        "text": text,
    }

    delivered = False

    if webhook:
        entry["channel"] = "google_chat"
        try:
            import urllib.request
            body = json.dumps({"text": text}).encode("utf-8")
            req = urllib.request.Request(webhook, data=body, headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                delivered = resp.status == 200
            entry["delivered"] = delivered
        except Exception as e:
            entry["delivered"] = False
            entry["error"] = str(e)

    if not delivered:
        # Email fallback: send to the operator's own address, never to a recruiter.
        entry["channel"] = "email"
        try:
            from email_sender import get_smtp_credentials, send_email_payload  # noqa
            me = (get_smtp_credentials().get("user") or "").strip()
            if me:
                res = send_email_payload({"to": me, "subject": subj, "text": text})
                delivered = bool(res.get("ok"))
                entry["delivered"] = delivered
                entry["to"] = me
                if not delivered:
                    entry["error"] = res.get("error", "")
            else:
                entry["delivered"] = False
                entry["error"] = "no operator SMTP user configured"
        except Exception as e:
            entry["delivered"] = False
            entry["error"] = str(e)

    if not delivered:
        entry["channel"] = entry.get("channel", "local")
        entry["note"] = "Not delivered externally - logged locally only."

    try:
        with NOTIFY_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass

    # Operator-facing notification record in SQLite so the dashboard can show it.
    # The live table uses created_at (not ts); match it exactly.
    try:
        conn = sqlite3.connect(str(DB_PATH), timeout=10)
        try:
            conn.execute(
                "INSERT INTO notifications (level, category, title, body, job_id, read, created_at) "
                "VALUES (?,?,?,?,?,0,?)",
                ("SIGNAL", "scheduling_staged", subj,
                 "\n".join(f"{d['company']}: {d.get('reply_type','')}" for d in decisions)[:900],
                 "", entry["ts"]),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


# ── Approval ─────────────────────────────────────────────────────────────────
def list_pending() -> List[Dict[str, Any]]:
    ensure_schema()
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM scheduling_requests WHERE status = 'PENDING_APPROVAL' ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_request(rid: str) -> Optional[Dict[str, Any]]:
    ensure_schema()
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM scheduling_requests WHERE id = ?", (rid,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def approve(rid: str, slot_index: int = 0, dry_run: bool = False) -> Dict[str, Any]:
    """
    Send the staged reply for one request. Operator-initiated only.
    Never auto-invokes; requires an explicit --approve.
    """
    rec = get_request(rid)
    if not rec:
        return {"ok": False, "error": f"unknown request {rid}"}
    if rec["status"] != "PENDING_APPROVAL":
        return {"ok": False, "error": f"status is {rec['status']}, not PENDING_APPROVAL"}
    # Hard guard: never send to a relay address or where policy forbids a response.
    if rec.get("send_blocked"):
        return {"ok": False, "error": "send blocked", "reason": rec.get("block_reason") or ""}
    if not rec.get("contact_email"):
        return {"ok": False, "error": "no safe contact route on record"}
    if is_relay(rec.get("contact_email", "")):
        return {"ok": False, "error": "refusing to send to a platform relay address",
                "reason": "That address receives mail but does not deliver replies to a recruiter."}

    slots = json.loads(rec.get("proposed_slots") or "[]")
    if slots and slot_index >= len(slots):
        return {"ok": False, "error": f"slot index {slot_index} out of range ({len(slots)} slots)"}
    chosen = slots[slot_index] if slots else None

    # Re-render the body with the approved slot baked in
    body = compose_reply(
        intent=rec["intent"],
        company=rec.get("company", ""),
        contact_name=rec.get("contact_name", ""),
        slots=slots,
        selected_index=slot_index,
        reply_type=rec.get("reply_type") or "",
    )["body"]

    if dry_run:
        return {"ok": True, "dryRun": True, "to": rec["contact_email"],
                "subject": rec["draft_subject"], "body": body, "slot": chosen}

    try:
        from email_sender import send_email_payload  # noqa
    except Exception as e:
        return {"ok": False, "error": f"email_sender unavailable: {e}"}

    try:
        # email_sender exposes a payload-based API, not send_email(to, subject, body).
        # Threading headers keep the reply inside the recruiter's existing thread.
        payload: Dict[str, Any] = {
            "to": rec["contact_email"],
            "subject": rec["draft_subject"] or "Re: Interview scheduling",
            "text": body,
        }
        if rec.get("inbound_message_id"):
            payload["inReplyTo"] = rec["inbound_message_id"]
            payload["references"] = rec.get("references_header") or rec["inbound_message_id"]
        res = send_email_payload(payload)
    except Exception as e:
        return {"ok": False, "error": f"send failed: {e}"}

    ok = bool(res.get("ok")) if isinstance(res, dict) else False
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    try:
        conn.execute(
            "UPDATE scheduling_requests SET status=?, selected_slot=?, draft_body=?, sent_at=?, "
            "sent_message_id=?, updated_at=? WHERE id=?",
            ("SENT" if ok else "SEND_FAILED",
             json.dumps(chosen, ensure_ascii=False) if chosen else "",
             body, now if ok else "", (res or {}).get("messageId", "") if ok else "", now, rid),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": ok, "to": rec["contact_email"], "subject": rec["draft_subject"],
            "slot": chosen, "provider": rec.get("availability_provider"),
            "verified": bool(rec.get("availability_verified"))}


def dismiss(rid: str) -> Dict[str, Any]:
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    try:
        conn.execute("UPDATE scheduling_requests SET status='DISMISSED', updated_at=? WHERE id=?",
                     (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), rid))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="FLASHPOINT response follow-up engine")
    ap.add_argument("--queue", action="store_true", help="Stage pending decisions from the latest scan")
    ap.add_argument("--list", action="store_true", help="List pending approvals")
    ap.add_argument("--show", help="Show one request in full")
    ap.add_argument("--approve", metavar="ID", help="Send the staged reply for ID")
    ap.add_argument("--slot", type=int, default=0, help="Slot index to confirm (default 0)")
    ap.add_argument("--dismiss", metavar="ID", help="Dismiss without sending")
    ap.add_argument("--dry-run", action="store_true", help="With --approve: render without sending")
    ap.add_argument("--notify-test", action="store_true",
                    help="Send a test notification to yourself via the active channel")
    args = ap.parse_args()

    if args.notify_test:
        _notify([{
            "id": "test", "company": "FLASHPOINT", "title": "Notification channel test",
            "intent": "TEST", "decision_kind": "DECISION", "confidence": "high",
            "slots": [], "verified": False, "provider": "n/a",
            "contact": "you", "subject": "test", "body": "",
            "reply_type": "TEST", "block_reason": "",
        }])
        last = NOTIFY_LOG.read_text(encoding="utf-8").strip().splitlines()[-1] if NOTIFY_LOG.exists() else "{}"
        e = json.loads(last)
        print(f"channel  : {e.get('channel')}")
        print(f"delivered: {e.get('delivered')}")
        print(f"to       : {e.get('to','-')}")
        if e.get("error"):
            print(f"error    : {e['error']}")
        return 0 if e.get("delivered") else 1

    if args.queue:
        recs = stage_pending()
        print(f"\nStaged {len(recs)} request(s).")
        return 0

    if args.list:
        rows = list_pending()
        if not rows:
            print("No pending approvals.")
            return 0
        print(f"{'ID':<52} {'INTENT':<14} {'CONF':<8} ORG")
        for r in rows:
            print(f"{r['id']:<52} {r['intent']:<14} {r['intent_confidence']:<8} {r['company'][:28]}")
        return 0

    if args.show:
        r = get_request(args.show)
        if not r:
            print("Not found.")
            return 1
        print(json.dumps(r, indent=2, ensure_ascii=False))
        return 0

    if args.approve:
        res = approve(args.approve, slot_index=args.slot, dry_run=args.dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.dismiss:
        print(json.dumps(dismiss(args.dismiss)))
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
