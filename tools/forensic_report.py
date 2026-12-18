#!/usr/bin/env python3
"""
forensic_report.py — Executive Forensic Action Report Generator for FLASHPOINT v4.0.

Loads forensic status from jobagent/state/forensic_status.json and generates
a structured, 100% live human-readable executive Markdown report.
"""

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
STATUS_PATH = ROOT / "jobagent" / "state" / "forensic_status.json"
REPORT_OUTPUT_PATH = ROOT / "FORENSIC_ACTION_REPORT.md"


def generate_report(status_data: Dict[str, Any]) -> str:
    kpis = status_data.get("kpis", {})
    jobs = status_data.get("jobs", [])
    scanned_accounts = status_data.get("accountsScanned", [])
    company_summary = status_data.get("companySummary", {})
    unmatched_events = status_data.get("unmatchedEvents", [])
    scan_ts = status_data.get("scanTimestamp", datetime.now(timezone.utc).isoformat())

    try:
        dt = datetime.fromisoformat(scan_ts.replace("Z", "+00:00"))
        formatted_date = dt.strftime("%B %d, %Y at %I:%M %p UTC")
    except Exception:
        formatted_date = scan_ts

    action_required = [j for j in jobs if j.get("status") in ("OFFER_EXTENDED", "INTERVIEW_INVITE", "ASSESSMENT_PENDING")]
    bounced_jobs = [j for j in jobs if j.get("status") == "OUTREACH_BOUNCED"]
    human_contacts = [j for j in jobs if j.get("status") == "RECRUITER_CONTACT"]
    active_churning = [j for j in jobs if j.get("status") in ("APPLICATION_CONFIRMED", "RADIO_SILENCE") and j.get("daysElapsed", 0) < 14]
    stagnant_jobs = [j for j in jobs if j.get("status") in ("APPLICATION_CONFIRMED", "RADIO_SILENCE") and j.get("daysElapsed", 0) >= 14]
    rejected_jobs = [j for j in jobs if j.get("status") == "REJECTED"]

    md: List[str] = []
    md.append("# ⚡ FLASHPOINT v4.0 — Forensic System Status & Action Report")
    md.append("")
    md.append(f"> **Report Generated:** {formatted_date}  ")
    md.append(f"> **Monitored Accounts:** {', '.join(a['user'] for a in scanned_accounts)} (All Mail, Spam, & Trash)  ")
    md.append(f"> **Lookback Window:** Last {status_data.get('daysLookback', 31)} days · **Total Messages Evaluated:** {status_data.get('totalMessagesEvaluated', 0):,} · **Employer Matches:** {status_data.get('totalMatchedMessages', 0):,}  ")
    md.append("")
    md.append("---")
    md.append("")
    md.append("## 1. Executive Summary & Radar Ribbon")
    md.append("")
    md.append("| Metric | Count | Operational Meaning |")
    md.append("| :--- | :---: | :--- |")
    md.append(f"| **Total Submitted Applications** | **{kpis.get('totalSubmitted', len(jobs))}** | Verified submissions in SQLite WAL (`flashpoint.db`) |")
    md.append(f"| **Active Offers** | **{kpis.get('totalOffers', 0)}** | Formal offer letters / compensation packages |")
    md.append(f"| **Live Interview Invites** | **{kpis.get('totalInterviews', 0)}** | Actionable scheduling / HireVue invitations |")
    md.append(f"| **Assessments / References Pending** | **{kpis.get('totalAssessments', 0)}** | Immediate self-serve coding tests or reference requests |")
    md.append(f"| **Direct Human Recruiter Contacts** | **{len(human_contacts)}** | Personal replies from recruiters / trade coordinators |")
    md.append(f"| **Active Churning (< 14 Days)** | **{len(active_churning)}** | Confirmed or awaiting first touch inside 14-day window |")
    md.append(f"| **Stagnant / Follow-Up Due (>= 14 Days)** | **{len(stagnant_jobs)}** | Silence exceeded 14 days; follow-up recommended |")
    md.append(f"| **Confirmed Rejections / Cap Hits** | **{len(rejected_jobs)}** | Non-selection notices & ATS 30-day cap hits |")
    md.append(f"| **Outreach Bounced (Undelivered)** | **{kpis.get('totalBounces', len(bounced_jobs))}** | Delivery failures: employer never received the follow-up |")
    md.append(f"| **Distinct Bounced Addresses** | **{len({a for b in status_data.get('outreachBounces', []) for a in (b.get('failedRecipients') or [])})}** | Unique employer addresses rejecting delivery |")
    md.append("")
    md.append("---")
    md.append("")

    # Section 2: Immediate Attention Required
    md.append("## 2. Immediate Attention & Active Inbound Contacts")
    md.append("")
    if action_required or human_contacts:
        for j in action_required + human_contacts:
            comp = j.get("company", "Unknown")
            title = j.get("title", "Unknown")
            status = j.get("status", "Unknown")
            days = j.get("daysElapsed", 0)
            applied = j.get("appliedDate", "Unknown")
            rec = j.get("recommendedAction", "Review")
            msgs = j.get("messages", [])

            md.append(f"### {comp} — {title}")
            md.append(f"- **Status:** `{status}`")
            md.append(f"- **Applied:** {applied} ({days} days ago)")
            md.append(f"- **Next Action:** **{rec}**")
            md.append("- **Communication History:**")
            for m in msgs[:5]:
                md.append(f"  - **{m.get('date', 'Recent')}** (`{m.get('account', '')}` | `{m.get('folder', '')}`) | From: `{m.get('from', '')}` | Subject: *\"{m.get('subject', '')}\"* [`{m.get('kind', '')}`]")
                if m.get("snippet"):
                    md.append(f"    > {m['snippet']}")
            md.append("")
    else:
        md.append("No urgent pending candidate actions found.")
        md.append("")

    # Section 2b: Undelivered Outreach (bounces are a real outcome, never hidden)
    outreach_bounces = status_data.get("outreachBounces", [])
    if outreach_bounces:
        from collections import OrderedDict
        agg = OrderedDict()
        for b in outreach_bounces:
            for addr in (b.get("failedRecipients") or ["unknown"]):
                rec = agg.setdefault(addr, {"count": 0, "dates": [], "jobId": b.get("matchedJobId")})
                rec["count"] += 1
                rec["dates"].append(b.get("date", ""))
        md.append("## 2b. Undelivered Outreach — Bounces (ACTION REQUIRED)")
        md.append("")
        md.append("These employer addresses **rejected delivery**. The message was never received,")
        md.append("so any follow-up sent there is inert until re-routed through a valid channel.")
        md.append("")
        md.append("| Failed Recipient | Bounce Attempts | Most Recent | Attached Application |")
        md.append("| :--- | :---: | :--- | :--- |")
        for addr, rec in agg.items():
            jid = rec.get("jobId") or "— standalone outreach —"
            md.append(f"| `{addr}` | {rec['count']} | {rec['dates'][-1]} | `{jid}` |")
        md.append("")
        md.append("---")
        md.append("")

    # Unmatched actionable events (e.g. closed/secondary account actions like Cascadia Health references)
    actionable_unmatched = [e for e in unmatched_events if e.get("kind") in ("OFFER", "INTERVIEW", "ASSESSMENT", "HUMAN_OUTREACH")]
    if actionable_unmatched:
        md.append("### Additional Account-Level & External Actionable Emails")
        md.append("")
        for e in actionable_unmatched:
            md.append(f"- **{e.get('date')}** (`{e.get('account')}` | `{e.get('folder')}`) | **{e.get('kind')}** | From: `{e.get('from')}` | Subject: *\"{e.get('subject')}\"*")
            if e.get("snippet"):
                md.append(f"  > {e['snippet']}")
        md.append("")

    md.append("---")
    md.append("")

    # Section 3: Company-Level Cross-Reference Matrix
    md.append("## 3. Full Company-by-Company Cross-Reference Matrix")
    md.append("")
    md.append("| Company | Submitted | Interviews | Assessments | Human Replies | Confirmed Active | Radio Silence | Rejected / Cap |")
    md.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
    for cname, stats in company_summary.items():
        md.append(
            f"| **{cname}** | {stats.get('submitted', 0)} | {stats.get('interviews', 0)} | "
            f"{stats.get('assessments', 0)} | {stats.get('humanOutreach', 0)} | "
            f"{stats.get('confirmations', 0)} | {stats.get('radioSilence', 0)} | {stats.get('rejections', 0)} |"
        )
    md.append("")
    md.append("---")
    md.append("")

    # Section 4: Active Churning (< 14 Days)
    md.append("## 4. Active Churning Applications (< 14 Days Elapsed)")
    md.append("")
    active_by_comp: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for j in active_churning:
        active_by_comp[j.get("company", "Unknown")].append(j)

    md.append("| Company | Active Roles | Confirmed Receipt | Radio Silence | Age Range |")
    md.append("| :--- | :---: | :---: | :---: | :---: |")
    for cname, cjobs in sorted(active_by_comp.items(), key=lambda x: -len(x[1])):
        conf_cnt = sum(1 for j in cjobs if j.get("status") == "APPLICATION_CONFIRMED")
        sil_cnt = sum(1 for j in cjobs if j.get("status") == "RADIO_SILENCE")
        days_list = [j.get("daysElapsed", 0) for j in cjobs]
        age_str = f"{min(days_list)}-{max(days_list)}d" if min(days_list) != max(days_list) else f"{min(days_list)}d"
        md.append(f"| **{cname}** | {len(cjobs)} | {conf_cnt} | {sil_cnt} | {age_str} |")
    md.append("")
    md.append("---")
    md.append("")

    # Section 5: Stagnant Applications (>= 14 Days)
    md.append("## 5. Stagnant Applications (>= 14 Days Silence)")
    md.append("")
    if stagnant_jobs:
        md.append("| Company | Role | Applied | Days Silent | Current Status |")
        md.append("| :--- | :--- | :---: | :---: | :--- |")
        for j in stagnant_jobs[:50]:
            md.append(f"| **{j.get('company', '')}** | {j.get('title', '')} | {j.get('appliedDate', '')} | {j.get('daysElapsed', 0)}d | `{j.get('status', '')}` |")
        if len(stagnant_jobs) > 50:
            md.append(f"| *...* | *+{len(stagnant_jobs) - 50} additional stagnant roles* | ... | ... | See `forensic_status.json` |")
    else:
        md.append("No applications have exceeded 14 days without resolution.")
    md.append("")
    md.append("---")
    md.append("")

    # Section 6: Confirmed Rejections & ATS Cap Hits
    md.append("## 6. Confirmed Rejections & ATS Cap Hits")
    md.append("")
    if rejected_jobs:
        md.append("| Company | Role | Applied | Notification Date | Account |")
        md.append("| :--- | :--- | :---: | :--- | :--- |")
        for j in rejected_jobs:
            rej_msgs = [m for m in j.get("messages", []) if m.get("kind") == "REJECTION"]
            m0 = rej_msgs[0] if rej_msgs else (j.get("messages") or [{}])[0]
            md.append(f"| **{j.get('company', '')}** | {j.get('title', '')} | {j.get('appliedDate', '')} | {m0.get('date', '')[:22]} | `{m0.get('account', '')}` |")
    else:
        md.append("No rejections logged in lookback window.")
    md.append("")
    md.append("---")
    md.append("")

    # Section 7: Monitored Accounts
    md.append("## 7. Monitored Accounts & Coverage")
    md.append("")
    for a in scanned_accounts:
        md.append(f"- **`{a.get('user')}`** (`{a.get('type')}`): Evaluated **{a.get('evaluatedMessages', 0):,}** messages across All Mail, Spam, & Trash ({a.get('flaggedMessages', 0)} employer/ATS messages inspected).")
    md.append("")

    return "\n".join(md)


def main():
    if not STATUS_PATH.exists():
        sys.stderr.write(f"Status file not found at {STATUS_PATH}. Please run forensic_email_scanner.py first.\n")
        sys.exit(1)

    data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    report = generate_report(data)

    REPORT_OUTPUT_PATH.write_text(report, encoding="utf-8")
    print(f"Report written to: {REPORT_OUTPUT_PATH}")

    if "--stdout" in sys.argv:
        print("\n" + report)


if __name__ == "__main__":
    main()
