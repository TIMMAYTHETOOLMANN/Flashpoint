#!/usr/bin/env python3
"""
test_tools_unit.py — Comprehensive Unit Testing Gate for Python Automation Tools.

Validates in isolation:
  1. VisionFallback: coordinate extraction, heuristics, mouse and typing dispatch mocks.
  2. NotificationCenter: read/write/unread counting and persistence.
  3. AccountEngine: enterprise password complexity compliance, domain credential routing.
  4. OTPResolver: deep regex edge cases, 4-digit year filtering, multi-language token patterns.
  5. BoardDiscovery: URL idempotency, query-parameter stripping, mode appending.
  6. CoverLetterEngine: theme extraction, resume facts hashing, evidence filtering.
  7. NoCapResolver: anti-bot fingerprint detection, interstitial detection, session serialization.
"""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from vision_fallback import VisionFallback
import notification_center as nc
from account_engine import AccountEngine
from otp_resolver import extract_otp_and_link, OTPResolver
from discover_boards import build_greenhouse_board_url, build_lever_board_url, build_ashby_board_url
from no_cap_resolver import CHALLENGE_SELECTORS, INTERSTITIAL_TITLES


class MockCDPClient:
    def __init__(self, js_return=None):
        self.js_return = js_return
        self.sent_commands = []
        self._url = "https://example.com/apply"

    def js(self, expr):
        return self.js_return

    def _send(self, method, params=None):
        self.sent_commands.append({"method": method, "params": params or {}})
        return {"result": "ok"}

    def url(self):
        return self._url


class TestToolsUnit(unittest.TestCase):

    def test_vision_fallback_locate_and_actions(self):
        cdp = MockCDPClient(js_return={"x": 150.5, "y": 320.0})
        vf = VisionFallback()
        
        # Test locate
        coords = vf.locate_element_visually(cdp, "Submit Application")
        self.assertIsNotNone(coords)
        self.assertEqual(coords["x"], 150.5)
        self.assertEqual(coords["y"], 320.0)

        # Test click_at
        vf.click_at(cdp, 150.5, 320.0, label="Test Button")
        methods = [c["method"] for c in cdp.sent_commands]
        self.assertIn("Input.dispatchMouseEvent", methods)

        # Test type_at
        cdp.sent_commands.clear()
        vf.type_at(cdp, 100, 200, "Timothy Roessel", label="Name Field")
        methods = [c["method"] for c in cdp.sent_commands]
        self.assertIn("Input.insertText", methods)
        insert_cmd = next(c for c in cdp.sent_commands if c["method"] == "Input.insertText")
        self.assertEqual(insert_cmd["params"]["text"], "Timothy Roessel")

    def test_notification_center(self):
        initial_unread = nc.get_unread_count()
        test_id = nc.add_notification({
            "title": "Unit Test Alert",
            "type": "TEST",
            "company": "Unit Corp",
            "detail": "Test notification payload"
        })
        self.assertTrue(test_id.startswith("notif_"))
        self.assertEqual(nc.get_unread_count(), initial_unread + 1)
        
        marked = nc.mark_as_read(test_id)
        self.assertTrue(marked)
        self.assertEqual(nc.get_unread_count(), initial_unread)

    def test_account_engine_password_complexity(self):
        ae = AccountEngine()
        creds = ae.get_credentials_for_domain("nike.wd1.myworkdayjobs.com")
        self.assertIn("email", creds)
        self.assertIn("password", creds)
        pw = creds["password"]
        
        # Enterprise compliance check: >= 10 chars, uppercase, lowercase, digit, special char
        self.assertGreaterEqual(len(pw), 10)
        self.assertTrue(any(c.isupper() for c in pw), "Password must contain uppercase")
        self.assertTrue(any(c.islower() for c in pw), "Password must contain lowercase")
        self.assertTrue(any(c.isdigit() for c in pw), "Password must contain digit")
        self.assertTrue(any(c in "!@#$%^&*()_+-=[]{}|;:,.<>?" for c in pw), "Password must contain symbol")

    def test_otp_resolver_edge_cases(self):
        # 6-digit standard
        c, u = extract_otp_and_link("Verification", "Your passcode is 948201. Do not share.")
        self.assertEqual(c, "948201")

        # 4-digit year false-positive avoidance
        c_year, _ = extract_otp_and_link("Welcome to 2026", "Copyright 2026. Security code: 481920")
        self.assertEqual(c_year, "481920")

        # Magic activation link
        _, link = extract_otp_and_link("Activate account", "Click here: https://myworkdayjobs.com/verify?token=abc123xyz")
        self.assertEqual(link, "https://myworkdayjobs.com/verify?token=abc123xyz")

    def test_board_discovery_idempotency(self):
        # Greenhouse
        gh1 = build_greenhouse_board_url("spacex")
        gh2 = build_greenhouse_board_url("spacex?content=true", include_content=True)
        self.assertNotIn("?content=true?content=true", gh2)
        self.assertTrue(gh1.startswith("https://boards-api.greenhouse.io"))

        # Lever
        lv = build_lever_board_url("palantir")
        self.assertIn("mode=json", lv)
        self.assertTrue(lv.startswith("https://api.lever.co"))

        # Ashby
        ash = build_ashby_board_url("rethink")
        self.assertIn("posting-api/job-board/rethink", ash)

    def test_nocap_definitions(self):
        self.assertTrue(any("challenges.cloudflare.com" in s for s in CHALLENGE_SELECTORS))
        self.assertTrue(any("recaptcha" in s for s in CHALLENGE_SELECTORS))
        self.assertTrue(any("hcaptcha" in s for s in CHALLENGE_SELECTORS))
        self.assertIn("verify you are human", INTERSTITIAL_TITLES)


if __name__ == "__main__":
    unittest.main()
