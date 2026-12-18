#!/usr/bin/env python3
"""_test_sender_guard.py — Regression tests for the HUMAN_OUTREACH sender-attribution guard."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from forensic_email_scanner import classify_email  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CASES = [
    # (label, sender, subject, body, company, expect_is_human, expect_kind)
    ("spam .cfd random local",
     "Evelyn <vrr1hzj3@gable.fiwdojfa.cfd>", "Meet Women Who Enjoy Good Company",
     "Hey there, want to chat tonight?", "Benchmade Knife Company", False, "CONFIRMATION"),

    ("marketing diagwell",
     '" Smart Advance Team@DiagnosticWellLabs.com " <Smart_AdvanceTeam@DiagnosticWellLabs.com>',
     "You're Closer Than You Think to an Answer", "Get matched with a provider today.",
     "SMART Local 16 (Sheet Metal Institute)", False, "CONFIRMATION"),

    ("real recruiter cascadia",
     "Andrew Lozovoy <andrew.lozovoy@cascadiahealth.org>", "Cascadia Health - Reference Check Request",
     "I'm reaching out because we can see that you've entered your reference information.",
     "Cascadia Health", True, "HUMAN_OUTREACH"),

    ("real recruiter ibew",
     "NIETC Applications <applications@nietc.org>",
     "Re: Application & Intake Credentials", "Your intake credentials are enclosed.",
     "IBEW Local 48 (NECA-IBEW)", True, "HUMAN_OUTREACH"),

    ("ats scheduler is employer mail",
     "Twist Bioscience <scheduler@mail3.guide.co>", "Reminder: Your interviews on Thursday, Dec 10",
     "This is a reminder about your upcoming interview.", "Twist Bioscience", True, "INTERVIEW"),

    ("greenhouse autoreply stays confirmation",
     "no-reply@us.greenhouse-mail.io", "Thank you for applying to Twist Bioscience",
     "Thank you for applying, we have received your application.", "Twist Bioscience", False, "CONFIRMATION"),

    ("wrong-company sender rejected",
     "Bob <bob@someothercorp.com>", "Quick question",
     "Are you available for a call?", "Benchmade Knife Company", False, "CONFIRMATION"),
]

fails = 0
for label, sender, subj, body, comp, exp_human, exp_kind in CASES:
    hdrs = {"From": sender, "Subject": subj}
    kind, reasons, is_human = classify_email(hdrs, subj, sender, body, company=comp)
    ok = (is_human == exp_human) and (kind == exp_kind)
    if not ok:
        fails += 1
    print(f"[{'PASS' if ok else 'FAIL'}] {label}")
    print(f"        kind={kind} human={is_human}  (expected {exp_kind}/{exp_human})")
    if not ok:
        print(f"        reasons={reasons}")

print(f"\n{'ALL PASS' if not fails else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)
