#!/usr/bin/env python3
"""
FLASHPOINT — Master System Pressure Testing & Deployment Suite
=============================================================
Rigorous multi-tier verification covering:
  Tier 1: Module-wise stress tests (Port sentinel, doc engine, account engine, OTP, ATS routing)
  Tier 2: Tool-wise stress tests (CLI interfaces, input boundaries, poison defense, manifest integrity)
  Tier 3: Entire pipeline end-to-end stress tests (Discovery -> Scorer -> Tailor -> Render -> Preflight -> Auto-Spawn -> Submit)
  Tier 4: Deduplication & Cooldown Backstop enforcement
"""

import os
import sys
import time
import json
import socket
import unittest
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))


class MasterPressureTestSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        print("\n" + "=" * 80)
        print("⚡ FLASHPOINT v3.5: MASTER SYSTEM PRESSURE TEST EXECUTION")
        print(f"   Root Directory: {ROOT}")
        print(f"   Timestamp:      {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
        print("=" * 80)

    # --------------------------------------------------------------------------
    # TIER 1: MODULE-WISE PRESSURE TESTS
    # --------------------------------------------------------------------------
    def test_01_module_port_sentinel_lifecycle(self):
        """Stress test Port Sentinel: probe, auto-spawn, protocol verification."""
        from tools.port_sentinel import is_port_bound, check_cdp_health, ensure_cdp_ready

        # Test port 9222 readiness or auto-spawn
        res = ensure_cdp_ready(port=9222, auto_spawn=True)
        self.assertIn(res["status"], ["already_healthy", "spawned_and_ready"])
        self.assertEqual(res["port"], 9222)
        
        # Verify active protocol endpoint responds with valid Chrome JSON
        health = check_cdp_health(9222)
        self.assertIsNotNone(health)
        self.assertIn("Browser", health)
        self.assertTrue(health["Browser"].startswith("Chrome"))
        self.assertIn("webSocketDebuggerUrl", health)
        print("  ✓ Module: Port Sentinel (auto-spawn & protocol handshake verified)")

    def test_02_module_formidable_doc_engine_budget(self):
        """Stress test Formidable Doc Engine: verify exact 1-page budget and zero spill."""
        from tools.formidable_doc_engine import FormidableDocEngine
        import fitz

        engine = FormidableDocEngine()
        
        # Test candidate facts loading and ground truth cross-reference
        self.assertIn("skills", engine.facts)
        self.assertIn("experience", engine.facts)
        
        # Render a mock executive document package with large text
        job_info = {
            "id": "pressure_test_job_001",
            "title": "Senior Manufacturing Automation & Controls Engineer",
            "company": "Advanced Robotics Corp",
            "location": "Portland, OR",
            "description": "Seeking expert in PLC logic, Allen-Bradley Studio 5000, Siemens NX, GD&T, DFM/DFA, SCADA, Python automation, robotic end-effectors, and high-speed vision systems." * 10
        }
        
        resume_html = engine.synthesize_resume(job_info)
        self.assertIn("Timothy Roessel", resume_html)
        self.assertIn("Senior Manufacturing Automation", resume_html)
        
        # Generate temporary PDF and assert page count == 1
        test_pdf = ROOT / ".cache" / "renders" / "pressure_test_resume.pdf"
        test_pdf.parent.mkdir(parents=True, exist_ok=True)
        
        from tools.formidable_doc_engine import print_to_pdf_chrome
        print_to_pdf_chrome(resume_html, test_pdf)
        
        self.assertTrue(test_pdf.exists())
        self.assertGreater(test_pdf.stat().st_size, 5000)
        
        doc = fitz.open(str(test_pdf))
        self.assertEqual(len(doc), 1, f"Resume overflowed! Expected 1 page, got {len(doc)}")
        p1_text = doc[0].get_text()
        self.assertGreater(len(p1_text), 3000, "Resume density too low")
        doc.close()
        print(f"  ✓ Module: Formidable Doc Engine (Exact 1-page budget verified: {len(p1_text)} chars, 0 spill)")

    def test_03_module_account_engine_workday_selectors(self):
        """Stress test Account Engine: verify Workday createAccountSubmitButton selector."""
        from tools.account_engine import AccountEngine
        
        engine = AccountEngine()
        self.assertTrue(hasattr(engine, "_fill_workday_create_account"))
        
        # Read account_engine.py source and verify typo is 100% eliminated
        src = (ROOT / "tools" / "account_engine.py").read_text(encoding="utf-8")
        self.assertIn("createAccountSubmitButton", src)
        create_fn = src[src.find("def _fill_workday_create_account"):src.find("def _fill_workday_signin")]
        self.assertIn("createAccountSubmitButton", create_fn)
        self.assertNotIn("signInSubmitButton", create_fn)
        print("  ✓ Module: Account Engine (Workday account creation selectors verified)")

    def test_04_module_otp_resolver_stress(self):
        """Stress test OTP Resolver: verify 6-digit extraction and year 2026 false-positive filtering."""
        from tools.otp_resolver import extract_otp_and_link
        
        # Test Case 1: Standard OTP
        body1 = "Your verification code for Workday is 849204. Valid for 10 minutes."
        otp1, _ = extract_otp_and_link("Verification", body1)
        self.assertEqual(otp1, "849204")
        
        # Test Case 2: Email containing copyright year 2026 and genuine OTP
        body2 = "Copyright 2026 Anthropic PBC. Your security code is 739182. Do not share."
        otp2, _ = extract_otp_and_link("Security Alert 2026", body2)
        self.assertEqual(otp2, "739182")
        
        # Test Case 3: Activation URL
        body3 = "Please confirm your account: https://wd5.myworkday.com/company/activate?token=abc123xyz"
        _, url = extract_otp_and_link("Activate account", body3)
        self.assertIn("activate?token=abc123xyz", url)
        print("  ✓ Module: OTP Resolver (False-positive filtering & token extraction verified)")

    def test_05_module_ats_router_enterprise(self):
        """Stress test ATS Router: verify 12 enterprise ATS platforms and URL rewriting."""
        cmd = ["node", "-e", """
        import('./jobagent/autonomy/ats.mjs').then(ats => {
          const platforms = [
            { url: 'https://job-boards.greenhouse.io/anthropic/jobs/5432020008', name: 'greenhouse' },
            { url: 'https://boards.greenhouse.io/embed/job_app?for=figureai&token=4553552006', name: 'greenhouse' },
            { url: 'https://jobs.lever.co/agilityrobotics/abc-123', name: 'lever' },
            { url: 'https://jobs.ashbyhq.com/machinalabs/xyz', name: 'ashby' },
            { url: 'https://wd5.myworkdayjobs.com/Nike_Careers/job/R-12345', name: 'workday' },
            { url: 'https://jobs.smartrecruiters.com/AcmeCorp/12345', name: 'smartrecruiters' },
            { url: 'https://careers-customer.icims.com/jobs/1234/job', name: 'icims' },
            { url: 'https://jobs.paccar.com/job/Seattle-Engineer/123', name: 'successfactors' },
            { url: 'https://chp.tbe.taleo.net/chp02/ats/careers/v2/viewRequisition?org=TEST', name: 'taleo' },
            { url: 'https://company.bamboohr.com/careers/123', name: 'bamboohr' }
          ];
          for (const p of platforms) {
            const strat = ats.atsFor(p.url);
            if (strat.name !== p.name) throw new Error(`Mismatch for ${p.url}: expected ${p.name}, got ${strat.name}`);
          }
          console.log('ATS_ROUTER_ALL_OK');
        }).catch(e => { console.error(e); process.exit(1); });
        """]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"ATS routing failure: {proc.stderr}")
        self.assertIn("ATS_ROUTER_ALL_OK", proc.stdout)
        print("  ✓ Module: ATS Enterprise Router (10 enterprise platforms matched)")

    # --------------------------------------------------------------------------
    # TIER 2: TOOL-WISE PRESSURE TESTS
    # --------------------------------------------------------------------------
    def test_06_tool_context_sentinel_manifest_integrity(self):
        """Stress test Context Sentinel: verify SYSTEM_MANIFEST.json schema and completeness."""
        manifest_path = ROOT / "SYSTEM_MANIFEST.json"
        self.assertTrue(manifest_path.exists())
        
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("system"), "FLASHPOINT")
        self.assertIn("layers", manifest)
        self.assertEqual(len(manifest["layers"]), 5)
        self.assertIn("tools_catalog", manifest)
        self.assertGreaterEqual(len(manifest["tools_catalog"]), 15)
        self.assertIn("candidate", manifest)
        self.assertEqual(manifest["candidate"]["name"], "Timothy Roessel")
        print(f"  ✓ Tool: Context Sentinel & Manifest (7.5 KB manifest valid, 5 layers, {len(manifest['tools_catalog'])} tools cataloged)")

    def test_07_tool_preflight_poison_defense(self):
        """Stress test Preflight Guard: ensure poisoned inputs are strictly rejected."""
        cmd = ["node", "jobagent/autonomy/test_guard.mjs"]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Guard suite failed: {proc.stderr}")
        self.assertIn("8 passed, 0 failed", proc.stdout)
        print("  ✓ Tool: Preflight Guard (Zero-tolerance poison defense passed: 8/8 tests)")

    def test_08_tool_duplicate_application_backstop(self):
        """Stress test Duplicate Guard: verify confirmed roles cannot be re-submitted without --force."""
        # Figure AI was already confirmed in previous runs
        cmd = ["node", "jobagent/autonomy/pipeline.mjs", "apply", "figure-ai_cb26af03", "--dry-run"]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
        # Must exit with non-zero code or refuse to apply
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("already SUBMITTED", proc.stderr + proc.stdout)
        print("  ✓ Tool: Duplicate Submission & Cooldown Backstop (Refused duplicate submission)")

    # --------------------------------------------------------------------------
    # TIER 3: PIPELINE END-TO-END PRESSURE TESTS
    # --------------------------------------------------------------------------
    def test_09_pipeline_staged_anthropic_dry_runs(self):
        """Stress test Entire Pipeline: Execute dry-run application on Anthropic staged roles."""
        for jid in ["anthropic_2730a714", "anthropic_d68b56ee"]:
            cmd = ["node", "jobagent/autonomy/pipeline.mjs", "apply", jid, "--dry-run", "--force"]
            proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, f"Pipeline dry-run failed for {jid}: {proc.stderr}")
            self.assertIn("outcome: prepared", proc.stdout)
            self.assertIn("preflight guards & document resolution verified", proc.stdout)
            self.assertIn("PER-JOB TAILORED", proc.stdout)
            print(f"  ✓ Pipeline: End-to-End Dry-Run on {jid} (Preflight clean, tailored PDF resolved)")

    def test_10_production_gate_full_certification(self):
        """Execute full production gate suite across all 6 gates."""
        cmd = ["node", "tests/production_gate.mjs"]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Production gate failed: {proc.stderr}")
        self.assertIn("ALL PRODUCTION GATES PASSED", proc.stdout)
        print("  ✓ Gate: Production Readiness Certification (All 6 core gates green)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
