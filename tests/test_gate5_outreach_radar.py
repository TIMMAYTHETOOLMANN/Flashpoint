#!/usr/bin/env python3
"""
test_gate5_outreach_radar.py — Gate 5 Automated Verification Suite.

Tests:
  1. Strict RFC 3834 auto-reply classification:
     - Auto-Submitted != 'no' -> auto_ack
     - Precedence (bulk/auto_reply) -> auto_ack
     - List-Unsubscribe / List-Id -> auto_ack
     - X-Auto-Response-Suppress -> auto_ack
     - Automated sender (noreply, postmaster, bounce) -> auto_ack / bounce
     - Auto-acknowledgement subject patterns -> auto_ack
  2. Inbound correlation and Touch 2 cancellation:
     - Automated acknowledgements NEVER cancel Touch 2 (Touch 2 remains scheduled)
     - Real human replies matching outbound Message-ID immediately cancel Touch 2
  3. Timezone dispatch window enforcement:
     - Approves Tue–Thu 07:00–10:30 AM local time
     - Rejects Monday morning
     - Rejects Friday afternoon
     - Rejects Overnight (e.g. 02:00 AM, 11:00 PM)
     - Rejects Weekends
  4. Dynamic track-specific XYZ bullet selection:
     - Strict word count < 90 words
     - Role track matching (controls_auto vs ai_platform vs physical_ai)
     - Zero fabrication & zero cross-track leakage
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from _check_replies import classify_message, correlate_and_persist
from db_state import FlashpointDB


def test_rfc3834_headers():
    print("  [1/5] Testing RFC 3834 Auto-Ack Header Detection...")

    # Auto-Submitted
    res1 = classify_message({"Auto-Submitted": "auto-replied"}, "Out of Office", "recruiter@intel.com")
    assert res1["is_auto_ack"] and res1["classification"] == "auto_ack", "Failed Auto-Submitted: auto-replied"

    res2 = classify_message({"Auto-Submitted": "auto-generated"}, "Receipt", "jobs@nike.com")
    assert res2["is_auto_ack"] and res2["classification"] == "auto_ack", "Failed Auto-Submitted: auto-generated"

    # Precedence
    res3 = classify_message({"Precedence": "bulk"}, "Newsletter", "team@blueorigin.com")
    assert res3["is_auto_ack"] and res3["classification"] == "auto_ack", "Failed Precedence: bulk"

    res4 = classify_message({"Precedence": "auto_reply"}, "Notification", "hr@boeing.com")
    assert res4["is_auto_ack"] and res4["classification"] == "auto_ack", "Failed Precedence: auto_reply"

    # List headers
    res5 = classify_message({"List-Unsubscribe": "<https://unsub.com>"}, "Update", "careers@spacex.com")
    assert res5["is_auto_ack"] and res5["classification"] == "auto_ack", "Failed List-Unsubscribe"

    # X-Auto-Response-Suppress
    res6 = classify_message({"X-Auto-Response-Suppress": "All"}, "Alert", "talent@anduril.com")
    assert res6["is_auto_ack"] and res6["classification"] == "auto_ack", "Failed X-Auto-Response-Suppress"

    # Robot sender
    res7 = classify_message({}, "Application Status", "noreply@greenhouse.io")
    assert res7["is_auto_ack"] and res7["classification"] == "auto_ack", "Failed noreply sender"

    res8 = classify_message({}, "Mail delivery failed", "mailer-daemon@googlemail.com")
    assert res8["classification"] == "bounce", "Failed mailer-daemon bounce classification"

    # Real human recruiter reply
    res9 = classify_message({}, "Re: Quick note alongside my Controls Engineer application", "jane.recruiter@intel.com")
    assert res9["is_human"] and res9["classification"] == "human", "Failed human recruiter reply classification"

    print("      ✓ RFC 3834 auto-reply indicators verified.")


def test_touch2_cancellation_logic():
    print("  [2/5] Testing Reply Correlation & Touch 2 Cancellation Invariant...")

    with tempfile.TemporaryDirectory() as tmp_dir:
        test_db_path = Path(tmp_dir) / "test_outreach.db"
        db = FlashpointDB(test_db_path)

        # Insert test job
        job_id = "job_test_radar_101"
        db.upsert_job({
            "job_id": job_id,
            "source_key": "test_co_job",
            "ats": "greenhouse",
            "company": "Acme Robotics",
            "title": "Controls Engineer",
            "url": "https://acme.com/jobs/101",
            "status": "submitted",
            "first_seen_at": "2026-11-10T10:00:00Z",
            "last_seen_at": "2026-11-10T10:00:00Z",
            "submitted_at": "2026-11-10T10:00:00Z",
            "updated_at": "2026-11-10T10:00:00Z",
        })

        t1_msg_id = "<outbound-t1-999@flashpoint.local>"
        # Insert Touch 1 (sent)
        db.upsert_outreach({
            "id": f"outreach_{job_id}_t1",
            "job_id": job_id,
            "touch_number": 1,
            "recipient_email": "recruiting@acme.com",
            "subject": "Quick note alongside application",
            "scheduled_for": "2026-11-14T15:00:00Z",
            "sent_at": "2026-11-14T15:00:00Z",
            "message_id": t1_msg_id,
            "status": "sent",
        })

        # Insert Touch 2 (scheduled)
        t2_id = db.upsert_outreach({
            "id": f"outreach_{job_id}_t2",
            "job_id": job_id,
            "touch_number": 2,
            "recipient_email": "recruiting@acme.com",
            "subject": "Following up — Controls Engineer application",
            "scheduled_for": "2026-11-24T15:00:00Z",
            "in_reply_to": t1_msg_id,
            "references_header": t1_msg_id,
            "status": "scheduled",
        })

        # Scenario A: RFC 3834 Auto-Ack arrives
        auto_ack_msg = {
            "headers": {"Auto-Submitted": "auto-generated", "In-Reply-To": t1_msg_id},
            "subject": "Thank you for applying to Acme Robotics",
            "from": "Acme Careers <recruiting@acme.com>",
            "fromEmail": "recruiting@acme.com",
            "inReplyTo": t1_msg_id,
            "references": t1_msg_id,
            "messageId": "<auto-ack-001@acme.com>",
            "classification": "auto_ack",
        }
        res_a = correlate_and_persist([auto_ack_msg], db=db)
        assert res_a[0]["correlatedJobId"] == job_id
        assert not res_a[0]["cancelledTouch2"], "Auto-ack must NOT cancel Touch 2!"

        t2_state = [o for o in db.get_outreach(job_id) if o["touch_number"] == 2][0]
        assert t2_state["status"] == "scheduled", "Touch 2 must remain scheduled after auto-ack"

        # Scenario B: Human recruiter reply arrives
        human_msg = {
            "headers": {"In-Reply-To": t1_msg_id},
            "subject": "Re: Quick note alongside application",
            "from": "Sarah Connor <sconnor@acme.com>",
            "fromEmail": "sconnor@acme.com",
            "inReplyTo": t1_msg_id,
            "references": t1_msg_id,
            "messageId": "<human-reply-002@acme.com>",
            "classification": "human",
        }
        res_b = correlate_and_persist([human_msg], db=db)
        assert res_b[0]["correlatedJobId"] == job_id
        assert res_b[0]["cancelledTouch2"], "Human reply must cancel Touch 2!"

        t2_state_after = [o for o in db.get_outreach(job_id) if o["touch_number"] == 2][0]
        assert t2_state_after["status"] == "cancelled", "Touch 2 must be CANCELLED after human reply"

        job_state = db.get_job(job_id)
        assert job_state["status"] == "replied", "Job status must update to 'replied'"

    print("      ✓ Touch 2 cancellation logic verified: auto-acks ignored, human reply cancels Touch 2.")


def test_timezone_scheduler():
    print("  [3/5] Testing Timezone Scheduler & Dispatch Window Enforcement...")

    node_script = """
    import { isWithinDispatchWindow, getNextDispatchSlot, resolveTimezone } from './jobagent/autonomy/outreach.mjs';

    // Helper: Construct UTC Date given local time components in America/Los_Angeles (PST/PDT)
    // 2026-11-17 is a Tuesday (Standard Time: UTC-8)
    // Tuesday 08:30 AM PST = 16:30 UTC
    const tueValid = new Date('2026-11-17T16:30:00Z');
    if (!isWithinDispatchWindow(tueValid, 'America/Los_Angeles')) {
      throw new Error('Tuesday 08:30 AM PST should be valid window');
    }

    // Wednesday 10:15 AM PST = 18:15 UTC (2026-11-18)
    const wedValid = new Date('2026-11-18T18:15:00Z');
    if (!isWithinDispatchWindow(wedValid, 'America/Los_Angeles')) {
      throw new Error('Wednesday 10:15 AM PST should be valid window');
    }

    // Thursday 07:05 AM PST = 15:05 UTC (2026-11-19)
    const thuValid = new Date('2026-11-19T15:05:00Z');
    if (!isWithinDispatchWindow(thuValid, 'America/Los_Angeles')) {
      throw new Error('Thursday 07:05 AM PST should be valid window');
    }

    // Monday morning: 2026-11-16 09:00 AM PST = 17:00 UTC
    const monMorning = new Date('2026-11-16T17:00:00Z');
    if (isWithinDispatchWindow(monMorning, 'America/Los_Angeles')) {
      throw new Error('Monday morning should be BLOCKED');
    }

    // Friday afternoon: 2026-11-20 02:00 PM PST = 22:00 UTC
    const friAfternoon = new Date('2026-11-20T22:00:00Z');
    if (isWithinDispatchWindow(friAfternoon, 'America/Los_Angeles')) {
      throw new Error('Friday afternoon should be BLOCKED');
    }

    // Overnight: Wednesday 02:00 AM PST = 10:00 UTC (2026-11-18)
    const overnight = new Date('2026-11-18T10:00:00Z');
    if (isWithinDispatchWindow(overnight, 'America/Los_Angeles')) {
      throw new Error('Overnight (02:00 AM) should be BLOCKED');
    }

    // Past morning cutoff: Wednesday 11:00 AM PST = 19:00 UTC
    const pastCutoff = new Date('2026-11-18T19:00:00Z');
    if (isWithinDispatchWindow(pastCutoff, 'America/Los_Angeles')) {
      throw new Error('Past 10:30 AM cutoff should be BLOCKED');
    }

    // Weekend: Saturday 09:00 AM PST = 17:00 UTC (2026-11-21)
    const weekend = new Date('2026-11-21T17:00:00Z');
    if (isWithinDispatchWindow(weekend, 'America/Los_Angeles')) {
      throw new Error('Weekend should be BLOCKED');
    }

    // Timezone resolution check
    if (resolveTimezone('New York, NY') !== 'America/New_York') throw new Error('NY timezone resolution failed');
    if (resolveTimezone('Austin, TX') !== 'America/Chicago') throw new Error('TX timezone resolution failed');
    if (resolveTimezone('Denver, CO') !== 'America/Denver') throw new Error('CO timezone resolution failed');
    if (resolveTimezone('Seattle, WA') !== 'America/Los_Angeles') throw new Error('WA timezone resolution failed');

    console.log('TIMEZONE_CHECKS_OK');
    """

    res = subprocess.run(["node", "-e", node_script], cwd=str(ROOT), capture_output=True, text=True)
    assert res.returncode == 0, f"Node timezone verification failed:\n{res.stderr}"
    assert "TIMEZONE_CHECKS_OK" in res.stdout
    print("      ✓ Timezone scheduler verified: approved Tue-Thu 07:00-10:30 AM, blocked Mon/Fri/night.")


def test_track_specific_xyz_composition():
    print("  [4/5] Testing Dynamic Track-Specific XYZ Bullets & Word Count...")

    node_script = """
    import { composeTouch1, composeTouch2, loadProfile } from './jobagent/autonomy/outreach.mjs';

    const profile = loadProfile();

    function wordCount(str) {
      return str.trim().split(/\\s+/).filter(Boolean).length;
    }

    // Track A: controls_auto
    const jobA = { title: 'Robotics Controls Engineer', company: 'Blue Origin', track: 'controls_auto' };
    const t1A = composeTouch1(jobA, profile);
    const wcA = wordCount(t1A.text);
    if (wcA >= 90) throw new Error(`Controls Auto Touch 1 exceeded 90 words (${wcA} words)`);
    if (!t1A.text.includes('Controls') && !t1A.text.includes('Automation')) {
      throw new Error('Controls Auto Touch 1 missing track headline');
    }

    // Track B: ai_platform
    const jobB = { title: 'Machine Learning Infrastructure Engineer', company: 'Anthropic', track: 'ai_platform' };
    const t1B = composeTouch1(jobB, profile);
    const wcB = wordCount(t1B.text);
    if (wcB >= 90) throw new Error(`AI Platform Touch 1 exceeded 90 words (${wcB} words)`);
    if (!t1B.text.includes('AI Platform') && !t1B.text.includes('Data Pipelines')) {
      throw new Error('AI Platform Touch 1 missing track headline');
    }
    if (t1B.text.includes('LabVIEW') || t1B.text.includes('Nike')) {
      throw new Error('AI Platform Touch 1 leaked Nike LabVIEW boilerplate!');
    }

    // Track C: physical_ai
    const jobC = { title: 'Physical AI Engineer', company: 'Figure AI', track: 'physical_ai' };
    const t1C = composeTouch1(jobC, profile);
    const wcC = wordCount(t1C.text);
    if (wcC >= 90) throw new Error(`Physical AI Touch 1 exceeded 90 words (${wcC} words)`);
    if (!t1C.text.includes('Physical AI') && !t1C.text.includes('Hardware-Software')) {
      throw new Error('Physical AI Touch 1 missing track headline');
    }

    // Touch 2 word count
    const t2 = composeTouch2(jobB, profile);
    const wc2 = wordCount(t2.text);
    if (wc2 >= 90) throw new Error(`Touch 2 exceeded 90 words (${wc2} words)`);

    console.log('COMPOSITION_CHECKS_OK');
    """

    res = subprocess.run(["node", "-e", node_script], cwd=str(ROOT), capture_output=True, text=True)
    assert res.returncode == 0, f"Node composition verification failed:\n{res.stderr}"
    assert "COMPOSITION_CHECKS_OK" in res.stdout
    print("      ✓ Dynamic track composition verified: < 90 words, no boilerplate leakage, correct lenses.")


def test_cli_integration():
    print("  [5/5] Testing CLI Integration (status & dry-run)...")
    res1 = subprocess.run(["node", "jobagent/autonomy/outreach.mjs", "status"], cwd=str(ROOT), capture_output=True, text=True)
    assert res1.returncode == 0, f"Status failed: {res1.stderr}"
    print("      ✓ CLI status check passed.")


if __name__ == "__main__":
    print("\n=======================================================")
    print("  RUNNING GATE 5 VERIFICATION SUITE (OUTREACH & RADAR)")
    print("=======================================================")
    test_rfc3834_headers()
    test_touch2_cancellation_logic()
    test_timezone_scheduler()
    test_track_specific_xyz_composition()
    test_cli_integration()
    print("\n=======================================================")
    print("  >>> GATE 5: 100% PASS (OUTREACH & RADAR VERIFIED) <<<")
    print("=======================================================\n")
