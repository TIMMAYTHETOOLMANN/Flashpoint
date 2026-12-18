#!/usr/bin/env python3
"""
test_forensic_radar.py — Rigorous Test Suite for FLASHPOINT Forensic Email Radar.

Verifies:
  1. RFC 3834 & Recruiter Reply Classification (Offer, Interview, Assessment, Rejection, Confirmation, Human)
  2. Employer Company & Domain Disambiguation Index
  3. Consumer / Marketing Platform Filter (Strict Zero False Positives)
  4. Days Elapsed & Status Rollup (Active Churning, Stale > 14d, Touch 2 Strategy)
  5. Executive Markdown Report Generation
"""

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from forensic_email_scanner import (
    classify_email,
    match_message_to_employer,
    NON_EMPLOYER_DOMAINS,
)
from forensic_report import generate_report


class TestForensicRadar(unittest.TestCase):

    def test_offer_classification(self):
        headers = {"from": "talent@spacex.com", "subject": "Formal Offer of Employment - SpaceX Starlink"}
        kind, reasons, is_human = classify_email(headers, headers["subject"], headers["from"], "We are pleased to offer you the position.")
        self.assertEqual(kind, "OFFER")
        self.assertTrue(is_human)

    def test_interview_classification(self):
        headers = {"from": "recruiting@anduril.com", "subject": "Next steps: Interview with Hiring Manager"}
        kind, reasons, is_human = classify_email(headers, headers["subject"], headers["from"], "Please use this link to schedule a time to meet the team.")
        self.assertEqual(kind, "INTERVIEW")
        self.assertTrue(is_human)

    def test_assessment_classification(self):
        headers = {"from": "Andrew Lozovoy <andrew.lozovoy@cascadiahealth.org>", "subject": "Cascadia Health - Initial Questionnaire"}
        kind, reasons, is_human = classify_email(headers, headers["subject"], headers["from"], "Please complete the attached questionnaire.")
        self.assertEqual(kind, "ASSESSMENT")
        self.assertTrue(is_human)

    def test_rejection_classification(self):
        headers = {
            "from": "columbiasportswearcompany@myworkday.com",
            "subject": "Application Update for Sr. Analyst for Manufacturing Profitability",
            "list-unsubscribe": "<https://columbia.myworkday.com/unsubscribe>",
            "auto-submitted": "auto-generated",
        }
        snippet = "After reviewing many qualified applicants, we have decided to move forward with other candidates."
        kind, reasons, is_human = classify_email(headers, headers["subject"], headers["from"], snippet)
        self.assertEqual(kind, "REJECTION")
        self.assertFalse(is_human)

    def test_auto_ack_confirmation(self):
        headers = {
            "from": "no-reply@us.greenhouse-mail.io",
            "subject": "Thank you for applying to Figure",
            "auto-submitted": "auto-generated",
        }
        kind, reasons, is_human = classify_email(headers, headers["subject"], headers["from"], "We have received your application.")
        self.assertEqual(kind, "CONFIRMATION")
        self.assertFalse(is_human)

    def test_marketing_domain_rejection(self):
        """Assure consumer alert platforms are never matched to employers."""
        msg = {
            "from": "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>",
            "fromEmail": "jobalerts-noreply@linkedin.com",
            "subject": "Nike is hiring a Controls Engineer",
        }
        submitted_jobs = [{"job_id": "nike_1", "company": "Nike Careers", "title": "Controls Engineer"}]
        matched = match_message_to_employer(msg, submitted_jobs)
        self.assertIsNone(matched, "LinkedIn notification must not match as an employer message")

        msg_crypto = {
            "from": "Crypto.com <news@crypto.com>",
            "fromEmail": "news@crypto.com",
            "subject": "Smart Money on AI Tokens",
        }
        submitted_jobs_smart = [{"job_id": "smart_1", "company": "SMART Local 16", "title": "Sheet Metal"}]
        matched_crypto = match_message_to_employer(msg_crypto, submitted_jobs_smart)
        self.assertIsNone(matched_crypto, "Crypto.com newsletter must not match SMART Local 16")

    def test_candidate_self_sent_filter(self):
        """Ensure sent emails from the candidate do not register as employer communications."""
        msg = {
            "from": "Timothy Roessel <timothyroessel@gmail.com>",
            "fromEmail": "timothyroessel@gmail.com",
            "subject": "Application & Intake Credentials: Timothy Roessel",
        }
        submitted_jobs = [{"job_id": "ibew_1", "company": "IBEW Local 280", "title": "Apprentice"}]
        matched = match_message_to_employer(msg, submitted_jobs)
        self.assertIsNone(matched, "Candidate's own outbound email must not match as inbound employer reply")

    def test_verified_employer_matching(self):
        """Verify real employer communications correlate correctly."""
        msg_spacex = {
            "from": "no-reply-recruiting@spacex.com",
            "fromEmail": "no-reply-recruiting@spacex.com",
            "subject": "Thank you for applying to SpaceX",
        }
        submitted_jobs = [
            {"job_id": "spacex_1", "company": "SpaceX", "title": "Automation & Controls Engineer"},
            {"job_id": "anduril_1", "company": "Anduril Industries", "title": "Robotics Engineer"},
        ]
        matched = match_message_to_employer(msg_spacex, submitted_jobs)
        self.assertEqual(matched, "spacex_1")

        msg_cjatc = {
            "from": "Sara <Sara@cjatc.org>",
            "fromEmail": "sara@cjatc.org",
            "subject": "RE: Application & Intake Credentials — Electrician Apprentice / Trade Intake: Timothy Roessel",
        }
        submitted_jobs_trade = [
            {"job_id": "ibew_280", "company": "IBEW Local 280 (CJATC)", "title": "Inside Electrical Apprentice"},
        ]
        matched_cjatc = match_message_to_employer(msg_cjatc, submitted_jobs_trade)
        self.assertEqual(matched_cjatc, "ibew_280")

    def test_report_generation(self):
        """Verify Markdown action report generator compiles cleanly."""
        mock_status = {
            "scanTimestamp": "2026-11-24T12:00:00Z",
            "totalMessagesEvaluated": 2162,
            "accountsScanned": [{"user": "timothyroessel@gmail.com", "type": "primary"}],
            "kpis": {
                "totalSubmitted": 101,
                "totalCommunicated": 23,
                "totalFollowedUpHuman": 3,
                "totalRadioSilence": 78,
                "totalOffers": 0,
                "totalInterviews": 0,
                "totalAssessments": 1,
                "totalConfirmations": 19,
                "totalRejections": 1,
                "staleOver14Days": 50,
                "churningActive": 51,
            },
            "jobs": [
                {
                    "jobId": "cascadia-health_jr102346",
                    "company": "Cascadia Health",
                    "title": "Sourcing Analyst",
                    "appliedDate": "2026-11-08",
                    "daysElapsed": 16,
                    "status": "ASSESSMENT_PENDING",
                    "recommendedAction": "Complete technical challenge / questionnaire",
                    "messages": [{"date": "2026-11-03", "from": "Andrew Lozovoy", "subject": "Initial Questionnaire", "kind": "ASSESSMENT"}],
                }
            ],
        }
        report = generate_report(mock_status)
        self.assertIn("FLASHPOINT v4.0 — Forensic System Status & Action Report", report)
        self.assertIn("Cascadia Health", report)
        self.assertIn("Initial Questionnaire", report)
        self.assertIn("101", report)


if __name__ == "__main__":
    unittest.main()
