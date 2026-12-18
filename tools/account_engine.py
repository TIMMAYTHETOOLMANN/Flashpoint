#!/usr/bin/env python3
"""
account_engine_v4.py — Autonomous Account Creation & Verification Engine (FLASHPOINT v4.0).

Resolves every v3 defect:
  - Enforces hard domain policy (blocks LinkedIn/Indeed/Glassdoor/ZipRecruiter)
  - Uses DPAPI + AES-256-GCM encrypted vault with unique per-tenant 20-char passwords
  - Tracks verified tenant accounts in SQLite WAL (`db_state.py`)
  - Fixes unreachable Workday Create Account branch & createAccountSubmitButton typo
  - Eliminates JS + CDP double-click race; adds honeypot filtering + blur validation
  - Handles single-input OTP, 4-8 box segmented security codes, AND email activation links
  - Verifies post-submit gate clearance before recording any account status
"""
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from db_state import FlashpointDB  # noqa: E402
from otp_resolver import OTPResolver  # noqa: E402
from vault_dpapi import (  # noqa: E402
    DPAPIVault,
    is_account_creation_allowed,
    normalize_tenant_key,
)

PROFILE_PATH = HERE.parent / "ajaas" / "data" / "profile.json"

def load_applicant_from_profile() -> Dict[str, str]:
    """Load applicant contact identity strictly from canonical profile.json (zero hardcoded PII)."""
    data = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    contact = data.get("identity") or data.get("contact") or data.get("personal") or data
    full_name = str(contact.get("name") or "").strip().split()
    return {
        "email": str(contact.get("email") or "").strip(),
        "first": str(contact.get("first_name") or (full_name[0] if full_name else "")),
        "last": str(contact.get("last_name") or (full_name[-1] if len(full_name) > 1 else "")),
        "phone": str(contact.get("phone") or "").strip(),
    }

class AccountEngineV4:
    def __init__(self, visual_director=None):
        self.visual = visual_director
        self.db = FlashpointDB()
        self.vault = DPAPIVault()
        self.otp_resolver = OTPResolver()

    def get_credentials_for_domain(self, domain: str) -> Dict[str, Any]:
        """Convenience method for retrieving or provisioning tenant credentials for domain."""
        applicant = load_applicant_from_profile()
        return self.vault.get_or_provision_tenant_creds(domain, applicant)

    JS_DETECT_GATE = r"""(function(){
      var txt = (document.body ? document.body.innerText : '').toLowerCase();

      // Early exit if user has already applied for this job
      if (txt.indexOf("already applied for this job") !== -1 || txt.indexOf("you've already applied") !== -1) {
        return JSON.stringify({ gate: "NONE", alreadyApplied: true });
      }

      function isVisible(el){
        if (!el) return false;
        var cs = window.getComputedStyle(el);
        if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
        var r = el.getBoundingClientRect();
        return r.width > 1 && r.height > 1;
      }

      // 0. CAPTCHA / Cloudflare Turnstile / WAF Challenge Gate -> NO-CAP HITL
      var captchaFrame = document.querySelector(
        "iframe[src*='challenges.cloudflare.com'], iframe[src*='turnstile'], iframe[src*='hcaptcha'], iframe[src*='recaptcha'], .cf-turnstile, [data-sitekey]"
      );
      if (isVisible(captchaFrame) || /verify you are human|checking your browser/i.test(txt)) {
        return JSON.stringify({ gate: "CAPTCHA_HITL" });
      }

      // 1. Workday / Enterprise Email Activation Link Notice
      if (/verify your email|check your email|activation link|confirm your email address/i.test(txt) &&
          !Array.from(document.querySelectorAll("input[type='password']")).some(isVisible)) {
        return JSON.stringify({ gate: "VERIFY_EMAIL_LINK" });
      }

      // 2. Segmented 4-8 Box Security Code (Greenhouse / Ashby) or Single OTP Input
      var segInputs = Array.from(document.querySelectorAll("input[maxlength='1']")).filter(isVisible);
      if (segInputs.length >= 4 && segInputs.length <= 10) {
        return JSON.stringify({ gate: "VERIFY_CODE_SEGMENTED", count: segInputs.length });
      }
      var verifyCodeInput = document.querySelector(
        "input[data-automation-id='verificationCode'], input[name*='verificationCode' i], input[id*='verificationCode' i], input[name*='passcode' i], input[aria-label*='verification code' i], input[aria-label*='security code' i]"
      );
      if (isVisible(verifyCodeInput)) {
        return JSON.stringify({ gate: "VERIFY_CODE_SINGLE" });
      }

      // 3. Workday Choice Page
      var wdApplyManually = document.querySelector("[data-automation-id='applyManually']");
      var wdAutofill = document.querySelector("[data-automation-id='autofillWithResume']");
      var wdUseLast = document.querySelector("[data-automation-id='useMyLastApplication']");
      if (isVisible(wdApplyManually) || isVisible(wdAutofill) || isVisible(wdUseLast)) {
        return JSON.stringify({ gate: "WORKDAY_CHOICE", hasApplyManually: isVisible(wdApplyManually), hasUseLast: isVisible(wdUseLast) });
      }

      // 4. Workday Create Account Form
      var wdEmail = document.querySelector("input[data-automation-id='email']");
      var wdPass = document.querySelector("input[data-automation-id='password']");
      var wdVerify = document.querySelector("input[data-automation-id='verifyPassword']");
      if (isVisible(wdEmail) && isVisible(wdPass) && isVisible(wdVerify)) {
        return JSON.stringify({ gate: "WORKDAY_CREATE_ACCOUNT" });
      }

      // 5. Workday Sign In Form
      var wdCreateLink = document.querySelector("[data-automation-id='createAccountLink'], [data-automation-id='createAccount']");
      var wdSignInBtn = document.querySelector("[data-automation-id='signInSubmitButton']");
      if ((isVisible(wdCreateLink) || isVisible(wdSignInBtn)) && isVisible(wdPass) && !isVisible(wdVerify)) {
        var authErr = /invalid email|incorrect|unable to sign in|not found/i.test(txt);
        return JSON.stringify({ gate: "WORKDAY_SIGN_IN", hasCreateLink: isVisible(wdCreateLink), hasAuthError: authErr });
      }

      // 6. Generic Dual-Password Registration
      var pwFields = Array.from(document.querySelectorAll("input[type='password']")).filter(isVisible);
      if (pwFields.length >= 2) {
        return JSON.stringify({ gate: "GENERIC_CREATE_ACCOUNT", pwCount: pwFields.length });
      }

      // 7. Generic Sign In with Create Account Link
      if (pwFields.length === 1) {
        var createLink = Array.from(document.querySelectorAll("a, button")).find(function(el){
          if (!isVisible(el)) return false;
          return /^(create account|register|sign up|new candidate)/i.test((el.innerText || '').trim());
        });
        if (createLink) return JSON.stringify({ gate: "GENERIC_SIGN_IN", hasCreateLink: true });
      }

      return JSON.stringify({ gate: "NONE" });
    })()"""

    def detect_gate(self, d) -> Dict[str, Any]:
        try:
            raw = d.js(self.JS_DETECT_GATE)
            return json.loads(raw) if isinstance(raw, str) else (raw or {"gate": "NONE"})
        except Exception:
            return {"gate": "NONE"}

    def handle_account_gate(
        self, d, url: str, applicant: Optional[Dict[str, str]] = None, max_steps: int = 6
    ) -> Dict[str, Any]:
        allowed, policy_reason = is_account_creation_allowed(url)
        if not allowed:
            return {"outcome": "policy_held", "reason": policy_reason}

        app_info = applicant or load_applicant_from_profile()
        creds = self.vault.get_or_provision_tenant_creds(url, app_info)
        tenant_key, host, site_slug = normalize_tenant_key(url)
        existing_acc = self.db.get_account(tenant_key) or self.db.get_account(host)
        tried_signin = False

        for step in range(max_steps):
            info = self.detect_gate(d)
            gate = info.get("gate", "NONE")
            if self.visual:
                self.visual.hud(f"AUTH GATE: {gate}", f"Step {step + 1}/{max_steps} on {host}")

            if gate == "NONE":
                return {"outcome": "resolved", "detail": "No active auth gate"}

            if gate == "CAPTCHA_HITL":
                return {"outcome": "hitl_captcha", "reason": f"CAPTCHA/Turnstile perimeter active on {host}"}

            if gate == "WORKDAY_CHOICE":
                href = d.js(r"""(function(){
                  var btn = document.querySelector("[data-automation-id='applyManually']") ||
                            document.querySelector("[data-automation-id='autofillWithResume']");
                  if (btn) {
                    var h = btn.getAttribute('href') || btn.href;
                    if (h && h.indexOf('http') !== -1) return h;
                    btn.scrollIntoView({block:'center'});
                    btn.click();
                    return 'CLICKED';
                  }
                  return 'NOT_FOUND';
                })()""")
                if href and str(href).startswith("http"):
                    d.navigate(href, wait=4)
                else:
                    time.sleep(3.5)

            elif gate == "WORKDAY_SIGN_IN":
                if (existing_acc or creds.get("password")) and not tried_signin and not info.get("hasAuthError"):
                    tried_signin = True
                    self._fill_workday_signin(d, creds)
                    time.sleep(4.0)
                    post = self.detect_gate(d)
                    if post.get("gate") == "NONE":
                        self.db.upsert_account(tenant_key, host, "workday", creds["email"], "signed_in", site_slug)
                        return {"outcome": "resolved", "detail": f"Signed in on {tenant_key}"}
                elif info.get("hasCreateLink"):
                    d.js(r"""(function(){
                      var link = document.querySelector("[data-automation-id='createAccountLink'], [data-automation-id='createAccount']");
                      if (link) { link.scrollIntoView({block:'center'}); link.click(); }
                    })()""")
                    time.sleep(2.5)
                else:
                    return {"outcome": "manual", "reason": f"Workday sign-in failed and no Create Account link visible on {host}"}

            elif gate == "WORKDAY_CREATE_ACCOUNT":
                if (existing_acc or creds.get("password")) and not tried_signin:
                    has_signin = d.js("!!document.querySelector('[data-automation-id=\"signInLink\"], a[href*=\"signIn\"]')")
                    if has_signin:
                        self._click_once_via_cdp(d, "[data-automation-id='signInLink'], a[href*='signIn']")
                        time.sleep(3.0)
                        continue
                t_submit = time.time()
                self._fill_workday_create_account(d, creds)
                time.sleep(4.0)
                post = self.detect_gate(d)
                if post.get("gate") == "NONE":
                    self.db.upsert_account(tenant_key, host, "workday", creds["email"], "verified", site_slug)
                    return {"outcome": "resolved", "detail": f"Workday account created on {tenant_key}"}
                if post.get("gate") == "VERIFY_EMAIL_LINK":
                    self.db.upsert_account(tenant_key, host, "workday", creds["email"], "pending_email_verify", site_slug)
                    link_res = self._resolve_email_activation_link(d, host, t_submit)
                    if not link_res.get("ok"):
                        return {"outcome": "manual", "reason": link_res.get("reason", "Email activation required")}
                    self.db.upsert_account(tenant_key, host, "workday", creds["email"], "verified", site_slug)
                    existing_acc = self.db.get_account(tenant_key)
                    continue

                already_exists = d.js(r"""(function(){
                  var t = (document.body ? document.body.innerText : '').toLowerCase();
                  return t.indexOf('already exists') !== -1 || t.indexOf('already have an account') !== -1 || t.indexOf('sign in instead') !== -1;
                })()""")
                if already_exists:
                    self.db.upsert_account(tenant_key, host, "workday", creds["email"], "existing", site_slug)
                    existing_acc = self.db.get_account(tenant_key)
                    d.js(r"""(function(){
                      var l = document.querySelector("[data-automation-id='signInLink'], a[href*='signIn']");
                      if (l) l.click();
                    })()""")
                    time.sleep(2.0)

            elif gate == "VERIFY_EMAIL_LINK":
                link_res = self._resolve_email_activation_link(d, host, time.time() - 60)
                if not link_res.get("ok"):
                    return {"outcome": "manual", "reason": link_res.get("reason", "Email activation link not found")}

            elif gate in ("VERIFY_CODE_SINGLE", "VERIFY_CODE_SEGMENTED"):
                otp_res = self.otp_resolver.fetch_recent_code(sender_hint=host, timeout_seconds=45)
                if not (otp_res.get("found") and otp_res.get("code")):
                    return {"outcome": "manual", "reason": f"Verification code required: {otp_res.get('reason')}"}
                code = str(otp_res["code"]).strip()
                if gate == "VERIFY_CODE_SEGMENTED":
                    self._fill_segmented_code(d, code)
                else:
                    self._fill_single_code(d, code)
                time.sleep(3.0)

            elif gate == "GENERIC_CREATE_ACCOUNT":
                self._fill_generic_create_account(d, creds)
                time.sleep(3.5)
                if self.detect_gate(d).get("gate") == "NONE":
                    self.db.upsert_account(tenant_key, host, "generic", creds["email"], "verified", site_slug)
                    return {"outcome": "resolved", "detail": f"Account verified on {tenant_key}"}

            elif gate == "GENERIC_SIGN_IN":
                d.js(r"""(function(){
                  var btn = Array.from(document.querySelectorAll('a,button')).find(function(e){
                    return /^(create account|register|sign up|new candidate)/i.test((e.innerText||'').trim());
                  });
                  if (btn) btn.click();
                })()""")
                time.sleep(2.5)

        return {"outcome": "manual", "reason": f"Auth gate remained unresolved after {max_steps} steps"}

    def _resolve_email_activation_link(self, d, host: str, since_ts: float) -> Dict[str, Any]:
        fetch_link = getattr(self.otp_resolver, "fetch_verification_link", None)
        if not callable(fetch_link):
            return {"ok": False, "reason": "otp_resolver.fetch_verification_link not yet implemented"}
        res = fetch_link(sender_hint=host, since_timestamp=since_ts, timeout_seconds=60)
        if not (res and res.get("found") and res.get("url")):
            return {"ok": False, "reason": f"No activation email from {host} within 60s"}
        d.navigate(res["url"])
        time.sleep(4.0)
        return {"ok": True, "url": res["url"]}

    def _fill_segmented_code(self, d, code: str) -> None:
        script = r"""(function(code){
          var boxes = Array.from(document.querySelectorAll("input[maxlength='1']")).filter(function(el){
            var r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1;
          });
          var desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
          for (var i = 0; i < Math.min(boxes.length, code.length); i++) {
            var b = boxes[i];
            b.focus();
            if (desc && desc.set) desc.set.call(b, code[i]); else b.value = code[i];
            b.dispatchEvent(new Event('input', {bubbles: true}));
            b.dispatchEvent(new Event('change', {bubbles: true}));
            b.dispatchEvent(new Event('blur', {bubbles: true}));
          }
          return 'FILLED_' + Math.min(boxes.length, code.length);
        })(%s)""" % json.dumps(code)
        d.js(script)

    def _fill_single_code(self, d, code: str) -> None:
        script = r"""(function(code){
          var input = document.querySelector("input[data-automation-id='verificationCode'], input[name*='verification' i], input[aria-label*='code' i]");
          if (!input) return 'NO_INPUT';
          input.focus();
          var desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
          if (desc && desc.set) desc.set.call(input, code); else input.value = code;
          input.dispatchEvent(new Event('input', {bubbles: true}));
          input.dispatchEvent(new Event('change', {bubbles: true}));
          input.dispatchEvent(new Event('blur', {bubbles: true}));
          var submit = document.querySelector("button[data-automation-id='verifyCodeSubmitButton'], button[type='submit']");
          if (submit) { submit.scrollIntoView({block:'center'}); submit.click(); return 'SUBMITTED'; }
          return 'FILLED';
        })(%s)""" % json.dumps(code)
        d.js(script)

    def _click_once_via_cdp(self, d, selector: str) -> str:
        """Compute button center and execute a single physical CDP click (no JS+CDP double-click)."""
        pt = d.js(r"""(function(sel){
          var b = document.querySelector(sel);
          if (!b) return null;
          b.scrollIntoView({block: 'center'});
          var r = b.getBoundingClientRect();
          return {x: r.left + r.width / 2, y: r.top + r.height / 2};
        })(%s)""" % json.dumps(selector))
        if isinstance(pt, dict) and "x" in pt:
            if hasattr(d, "click_point"):
                try:
                    d.click_point(pt["x"], pt["y"])
                    return "CLICKED_CDP"
                except Exception:
                    pass
            d.js("(function(){ var b = document.querySelector(%s); if (b) b.click(); })()" % json.dumps(selector))
            return "CLICKED_FALLBACK"
        return "SUBMIT_NOT_FOUND"

    def _fill_workday_create_account(self, d, creds: Dict[str, Any]) -> str:
        """Fill Workday Create Account with blur validation, safe checkbox toggle, and FIXED submit selector."""
        script = r"""(function(email, pw){
          function setInput(sel, val){
            var el = document.querySelector(sel);
            if (!el) return false;
            el.focus();
            var desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
            if (desc && desc.set) desc.set.call(el, val); else el.value = val;
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            el.dispatchEvent(new Event('blur', {bubbles: true}));
            return true;
          }
          setInput("input[data-automation-id='email']", email);
          setInput("input[data-automation-id='password']", pw);
          setInput("input[data-automation-id='verifyPassword']", pw);

          var cb = document.querySelector("input[data-automation-id='createAccountCheckbox'], form input[type='checkbox']");
          if (cb && !cb.checked) {
            cb.scrollIntoView({block: 'center'});
            cb.click();
          }
          return 'READY';
        })(%s, %s)""" % (json.dumps(creds["email"]), json.dumps(creds["password"]))
        d.js(script)
        time.sleep(0.4)
        return self._click_once_via_cdp(
            d, "button[data-automation-id='createAccountSubmitButton'], [data-automation-id='createAccountSubmitButton']"
        )

    def _fill_workday_signin(self, d, creds: Dict[str, Any]) -> str:
        script = r"""(function(email, pw){
          function setInput(sel, val){
            var el = document.querySelector(sel);
            if (!el) return false;
            el.focus();
            var desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
            if (desc && desc.set) desc.set.call(el, val); else el.value = val;
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            el.dispatchEvent(new Event('blur', {bubbles: true}));
            return true;
          }
          setInput("input[data-automation-id='email']", email);
          setInput("input[data-automation-id='password']", pw);
          return 'READY';
        })(%s, %s)""" % (json.dumps(creds["email"]), json.dumps(creds["password"]))
        d.js(script)
        time.sleep(0.4)
        return self._click_once_via_cdp(
            d, "button[data-automation-id='signInSubmitButton'], [data-automation-id='signInSubmitButton']"
        )

    def _fill_generic_create_account(self, d, creds: Dict[str, Any]) -> str:
        script = r"""(function(first, last, email, pw){
          function isSafe(el){
            if (!el || el.disabled) return false;
            var r = el.getBoundingClientRect();
            if (r.width <= 1 || r.height <= 1) return false;
            var s = ((el.name||'') + ' ' + (el.id||'') + ' ' + (el.placeholder||'')).toLowerCase();
            return !/robots?\s*only|do not (enter|fill)|honeypot/.test(s);
          }
          function setEl(el, val){
            if (!isSafe(el)) return;
            el.focus();
            var desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
            if (desc && desc.set) desc.set.call(el, val); else el.value = val;
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            el.dispatchEvent(new Event('blur', {bubbles: true}));
          }
          setEl(document.querySelector("input[type='email'], input[name*='email' i]"), email);
          setEl(document.querySelector("input[name*='first' i], input[id*='first' i]"), first);
          setEl(document.querySelector("input[name*='last' i], input[id*='last' i]"), last);
          var pws = Array.from(document.querySelectorAll("input[type='password']")).filter(isSafe);
          if (pws.length >= 2) { setEl(pws[0], pw); setEl(pws[1], pw); }
          var cb = document.querySelector("input[type='checkbox']");
          if (cb && isSafe(cb) && !cb.checked) cb.click();
          var submit = document.querySelector("button[type='submit'], input[type='submit']");
          if (submit && isSafe(submit)) { submit.scrollIntoView({block:'center'}); submit.click(); return 'SUBMITTED'; }
          return 'SUBMIT_NOT_FOUND';
        })(%s, %s, %s, %s)""" % (
            json.dumps(creds["first_name"]),
            json.dumps(creds["last_name"]),
            json.dumps(creds["email"]),
            json.dumps(creds["password"]),
        )
        return d.js(script)


AccountEngine = AccountEngineV4
