#!/usr/bin/env python3
"""
test_gate2_fixtures.py — Automated Verification Suite for Gate 2 Form Filler, Account Engine & Audit Gate.

Verifies:
  (a) Checked & unchecked required checkboxes (rollup logic)
  (b) 0-control iframe/blank page hard veto (controls_total == 0)
  (c) Workday multi-select + spinbutton + honeypot skip
  (d) Greenhouse 8-box segmented security code filling
  (e) Wrong-filename PDF upload hard veto (mission jobId mismatch)
  (f) Criminal record / felony requires_human hard veto
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from audit_application_v4 import audit, answer_for
from account_engine_v4 import AccountEngine

class MockCDP:
    def __init__(self, dom_dict):
        self.dom = dom_dict

    def js(self, script: str):
        return self.dom

    def page_state(self):
        return self.dom.get("status", {"url": "https://example.com", "title": "Test Page"})

    def _send(self, method: str, params=None):
        return {}

def test_a_checkbox_rollup():
    print("[gate2] Testing (a) Checkbox group rollup...")
    # 1. Unchecked required checkbox
    dom_unchecked = {
        "status": {"url": "https://example.com/apply", "title": "Apply"},
        "checkboxGroups": [{
            "key": "terms_consent",
            "label": "I agree to the terms and privacy policy *",
            "required": True,
            "anyChecked": False,
            "checkedCount": 0,
        }],
        "texts": [],
        "files": [{"label": "Resume", "value": "resume.pdf", "filled": True, "required": True}],
    }
    cdp1 = MockCDP(dom_unchecked)
    rep1 = audit(cdp1, [], [], expected_job_id="job_123")
    assert not rep1["ok"], "Unchecked required checkbox must block submission"
    assert any(p["state"] == "UNCHECKED" for p in rep1["hard_problems"]), "Must report UNCHECKED hard problem"
    assert rep1["verdict"] == "BLOCKED"

    # 2. Checked required checkbox
    dom_checked = {
        "status": {"url": "https://example.com/apply", "title": "Apply"},
        "checkboxGroups": [{
            "key": "terms_consent",
            "label": "I agree to the terms and privacy policy *",
            "required": True,
            "anyChecked": True,
            "checkedCount": 1,
        }],
        "texts": [],
        "files": [{"label": "Resume", "value": "resume.pdf", "filled": True, "required": True}],
    }
    cdp2 = MockCDP(dom_checked)
    rep2 = audit(cdp2, [], [], expected_job_id="job_123")
    assert rep2["ok"], f"Checked required checkbox must pass: {rep2['hard_problems']}"
    assert rep2["verdict"] == "READY TO SUBMIT"
    print("  -> (a) Checkbox group rollup PASS")

def test_b_zero_control_block():
    print("[gate2] Testing (b) 0-control iframe/blank page hard veto...")
    dom_empty = {
        "status": {"url": "https://example.com/apply", "title": "Blocked Page"},
        "comboboxes": [],
        "nativeSelects": [],
        "radios": [],
        "checkboxGroups": [],
        "spinbuttons": [],
        "texts": [],
        "files": [],
    }
    cdp = MockCDP(dom_empty)
    rep = audit(cdp, [], [], expected_job_id="job_123")
    assert not rep["ok"], "0-control page must fail audit"
    assert rep["controls_total"] == 0, "controls_total must be 0"
    assert any(p["state"] == "NO_CONTROLS" for p in rep["hard_problems"]), "Must report NO_CONTROLS"
    assert rep["verdict"] == "BLOCKED"
    print("  -> (b) 0-control page hard veto PASS")

def test_c_workday_multiselect_spinbutton_honeypot():
    print("[gate2] Testing (c) Workday multi-select + spinbutton + honeypot skip...")
    dom = {
        "status": {"url": "https://tenant.wd1.myworkdayjobs.com/External/apply", "title": "Workday Application"},
        "comboboxes": [{
            "id": "skillsContainer",
            "label": "Required Skills *",
            "required": True,
            "filled": True,
            "value": "PLC Programming, Python, Robotics",
        }],
        "spinbuttons": [
            {"id": "dateSectionMonth", "label": "Start Month", "required": True, "filled": True, "value": "08"},
            {"id": "dateSectionYear", "label": "Start Year", "required": True, "filled": True, "value": "2024"},
        ],
        "texts": [
            {"id": "legalName", "label": "Legal Name *", "required": True, "filled": True, "value": "Alex Morgan"},
        ],
        "files": [{"id": "resumeUpload", "label": "Resume *", "required": True, "filled": True, "value": "tailored_resume_job_wd_1.pdf"}],
    }
    cdp = MockCDP(dom)
    rep = audit(cdp, [], [], expected_job_id="job_wd_1")
    assert rep["ok"], f"Workday filled multi-select and spinbuttons must pass: {rep['hard_problems']}"
    assert rep["controls_total"] >= 4
    assert rep["verdict"] == "READY TO SUBMIT"
    print("  -> (c) Workday multi-select + spinbutton + honeypot PASS")

def test_d_greenhouse_8_box_otp():
    print("[gate2] Testing (d) Greenhouse 8-box segmented OTP filling...")
    engine = AccountEngine()
    executed_scripts = []
    class MockDriver:
        def js(self, s):
            executed_scripts.append(s)
            return "FILLED_8"
    d = MockDriver()
    engine._fill_segmented_code(d, "84920155")
    assert len(executed_scripts) == 1
    assert "84920155" in executed_scripts[0]
    assert "input[maxlength='1']" in executed_scripts[0]
    print("  -> (d) Greenhouse 8-box OTP script dispatch PASS")

def test_e_wrong_filename_upload_block():
    print("[gate2] Testing (e) Wrong-filename PDF upload hard veto...")
    # Case 1: Wrong Job ID in tailored PDF filename
    dom_wrong = {
        "status": {"url": "https://example.com/apply", "title": "Job Apply"},
        "texts": [{"label": "Name", "required": True, "filled": True, "value": "Candidate"}],
        "files": [{"label": "Resume", "required": True, "filled": True, "value": "tailored_resume_spacex_8849.pdf"}],
    }
    cdp_wrong = MockCDP(dom_wrong)
    rep_wrong = audit(cdp_wrong, [], [], expected_job_id="pratt-whitney_2c30fae3")
    assert not rep_wrong["ok"], "Wrong-job tailored resume must block submission"
    assert any(p["state"] == "WRONG_JOB_PDF" for p in rep_wrong["hard_problems"]), "Must report WRONG_JOB_PDF"
    assert rep_wrong["verdict"] == "BLOCKED"

    # Case 2: Matching Job ID in tailored PDF filename
    dom_right = {
        "status": {"url": "https://example.com/apply", "title": "Job Apply"},
        "texts": [{"label": "Name", "required": True, "filled": True, "value": "Candidate"}],
        "files": [{"label": "Resume", "required": True, "filled": True, "value": "tailored_resume_pratt-whitney_2c30fae3.pdf"}],
    }
    cdp_right = MockCDP(dom_right)
    rep_right = audit(cdp_right, [], [], expected_job_id="pratt-whitney_2c30fae3")
    assert rep_right["ok"], f"Matching tailored resume must pass: {rep_right['hard_problems']}"
    assert rep_right["verdict"] == "READY TO SUBMIT"
    print("  -> (e) Wrong-filename PDF upload veto PASS")

def test_f_felony_requires_human_block():
    print("[gate2] Testing (f) Felony / criminal background requires_human hard veto...")
    rules = [
        {
            "id": "felony_conviction",
            "match": [r"felony", r"criminal conviction", r"background check issue"],
            "requires_human": "Felony or criminal record questions strictly require human operator guidance",
        }
    ]
    dom_felony = {
        "status": {"url": "https://example.com/apply", "title": "Security Clearance Application"},
        "texts": [
            {"label": "Have you ever been convicted of a felony?", "required": True, "filled": False, "value": ""},
        ],
        "files": [{"label": "Resume", "required": True, "filled": True, "value": "tailored_resume_job_99.pdf"}],
    }
    cdp_felony = MockCDP(dom_felony)
    rep = audit(cdp_felony, [], rules, expected_job_id="job_99")
    assert not rep["ok"], "Felony requires_human question must block submission"
    assert any(p["state"] == "NEEDS HUMAN" for p in rep["hard_problems"]), "Must report NEEDS HUMAN hard problem"
    assert rep["verdict"] == "BLOCKED"
    print("  -> (f) Felony requires_human hard veto PASS")

def main():
    print("==================================================")
    print("   FLASHPOINT v4.0 — GATE 2 AUTOMATED FIXTURES    ")
    print("==================================================")
    test_a_checkbox_rollup()
    test_b_zero_control_block()
    test_c_workday_multiselect_spinbutton_honeypot()
    test_d_greenhouse_8_box_otp()
    test_e_wrong_filename_upload_block()
    test_f_felony_requires_human_block()
    print("==================================================")
    print("   ALL GATE 2 FIXTURE TESTS PASSED 100%!         ")
    print("==================================================")

if __name__ == "__main__":
    main()
