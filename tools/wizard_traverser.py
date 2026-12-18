#!/usr/bin/env python3
"""
wizard_traverser.py — Autonomous Multi-Step Application Wizard Traverser.

Handles multi-page enterprise ATS wizards (specifically Workday, Taleo, iCIMS,
and Greenhouse multi-step forms):
  - Progressive step introspection ("My Information" -> "My Experience" ->
    "Application Questions" -> "Voluntary Disclosures" -> "Review")
  - Step-by-step form population with audit verification
  - Dynamic "Save and Continue" / "Next" advancement
  - Final Review attestation and submission
"""
import json
import os
import re
import sys
import time
from pathlib import Path

# UTF-8 stdout
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


class WizardTraverser:
    def __init__(self, visual_director=None):
        self.visual = visual_director

    JS_INSPECT_WIZARD = r"""(function(){
      var out = {
        isWizard: false,
        stepTitle: "",
        stepIndex: -1,
        totalSteps: -1,
        hasNextButton: false,
        isReviewPage: false,
        hasSubmitButton: false
      };

      function isVisible(el) {
        if (!el) return false;
        var r = el.getBoundingClientRect();
        return (el.offsetWidth > 0 || el.offsetHeight > 0 || r.width > 0 || r.height > 0) &&
               window.getComputedStyle(el).display !== 'none' &&
               window.getComputedStyle(el).visibility !== 'hidden';
      }

      // Workday pageHeader / progressBar
      var headers = Array.from(document.querySelectorAll("[data-automation-id='pageHeader'], h1[data-automation-id='pageTitle'], [data-automation-id='stepTitle'], h1")).filter(isVisible);
      if (headers.length > 0) {
        out.stepTitle = (headers[0].innerText || headers[0].textContent || '').trim();
      }

      var nextBtns = Array.from(document.querySelectorAll("[data-automation-id='bottom-navigation-next-button'], [data-automation-id='nextButton'], button[data-automation-id='saveAndContinueButton']")).filter(isVisible);
      var nextBtn = nextBtns[0];
      if (!nextBtn) {
        var btns = Array.from(document.querySelectorAll('button')).filter(isVisible);
        nextBtn = btns.find(function(b){
          var t = (b.innerText || '').trim().toLowerCase();
          return t === "save and continue" || t === "save & continue" || t === "next" || t === "continue";
        });
      }
      out.hasNextButton = !!nextBtn;

      var submitBtns = Array.from(document.querySelectorAll("[data-automation-id='submitButton'], [data-automation-id='bottom-navigation-submit-button']")).filter(isVisible);
      var submitBtn = submitBtns[0];
      if (!submitBtn) {
        var btns = Array.from(document.querySelectorAll('button')).filter(isVisible);
        submitBtn = btns.find(function(b){
          var t = (b.innerText || '').trim().toLowerCase();
          return t === "submit application" || t === "submit" || t === "complete application";
        });
      }
      out.hasSubmitButton = !!submitBtn;

      var steps = document.querySelectorAll("[data-automation-id*='step-'], [data-automation-id='progressBar'] li");
      if (steps.length > 1) {
        out.isWizard = true;
        out.totalSteps = steps.length;
      } else if (out.hasNextButton || /step \d|my information|my experience|disclosures|voluntary|review/i.test(out.stepTitle)) {
        out.isWizard = true;
      }

      var txt = (document.body ? document.body.innerText : '').toLowerCase();
      out.isReviewPage = out.hasSubmitButton || txt.indexOf("review your application") !== -1 || /review/i.test(out.stepTitle);

      return JSON.stringify(out);
    })()"""

    def inspect(self, d):
        """Introspect page to see if we are inside a multi-step wizard."""
        try:
            raw = d.js(self.JS_INSPECT_WIZARD)
            return json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception:
            return {"isWizard": False}

    def click_next(self, d):
        """Click the wizard's Next / Save & Continue button."""
        script = r"""(function(){
          function isVisible(el) {
            if (!el) return false;
            var r = el.getBoundingClientRect();
            return (el.offsetWidth > 0 || el.offsetHeight > 0 || r.width > 0 || r.height > 0) &&
                   window.getComputedStyle(el).display !== 'none' &&
                   window.getComputedStyle(el).visibility !== 'hidden';
          }
          var nextBtns = Array.from(document.querySelectorAll("[data-automation-id='bottom-navigation-next-button'], [data-automation-id='nextButton'], button[data-automation-id='saveAndContinueButton']")).filter(isVisible);
          var nextBtn = nextBtns[0];
          if (!nextBtn) {
            var btns = Array.from(document.querySelectorAll('button')).filter(isVisible);
            nextBtn = btns.find(function(b){
              var t = (b.innerText || '').trim().toLowerCase();
              return t === "save and continue" || t === "save & continue" || t === "next" || t === "continue";
            });
          }
          if (nextBtn) {
            nextBtn.scrollIntoView({block: 'center'});
            nextBtn.click();
            var r = nextBtn.getBoundingClientRect();
            return JSON.stringify({ ok: true, x: r.left + r.width/2, y: r.top + r.height/2 });
          }
          return JSON.stringify({ ok: false });
        })()"""
        try:
            raw = d.js(script)
            res = json.loads(raw) if isinstance(raw, str) else (raw or {})
            if res.get("ok"):
                try:
                    d.click_point(res["x"], res["y"])
                except Exception:
                    pass
                return True
            return False
        except Exception:
            return False

    def click_final_submit(self, d):
        """Click the final submit button on the review page."""
        script = r"""(function(){
          function isVisible(el) {
            if (!el) return false;
            var r = el.getBoundingClientRect();
            return (el.offsetWidth > 0 || el.offsetHeight > 0 || r.width > 0 || r.height > 0) &&
                   window.getComputedStyle(el).display !== 'none' &&
                   window.getComputedStyle(el).visibility !== 'hidden';
          }
          // Accept any required attestation checkboxes on review page
          document.querySelectorAll("input[type='checkbox']").forEach(function(cb){
            if (!cb.checked && (cb.required || cb.getAttribute('aria-required') === 'true' || /agree|attest|certify|truth|acknowledge/i.test(cb.parentElement.innerText||''))) {
              cb.click();
              cb.checked = true;
              cb.dispatchEvent(new Event('change', {bubbles: true}));
            }
          });

          var submitBtns = Array.from(document.querySelectorAll("[data-automation-id='submitButton'], [data-automation-id='bottom-navigation-submit-button']")).filter(isVisible);
          var submitBtn = submitBtns[0];
          if (!submitBtn) {
            var btns = Array.from(document.querySelectorAll('button')).filter(isVisible);
            submitBtn = btns.find(function(b){
              var t = (b.innerText || '').trim().toLowerCase();
              return t === "submit application" || t === "submit" || t === "complete application";
            });
          }
          if (submitBtn) {
            submitBtn.scrollIntoView({block: 'center'});
            submitBtn.click();
            var r = submitBtn.getBoundingClientRect();
            return JSON.stringify({ ok: true, x: r.left + r.width/2, y: r.top + r.height/2 });
          }
          return JSON.stringify({ ok: false });
        })()"""
        try:
            raw = d.js(script)
            res = json.loads(raw) if isinstance(raw, str) else (raw or {})
            if res.get("ok"):
                try:
                    d.click_point(res["x"], res["y"])
                except Exception:
                    pass
                return True
            return False
        except Exception:
            return False

    def fill_workday_step_controls(self, d, driver):
        """Fill Workday-specific multiselect prompts, Yes/No radio fields, and regional dropdowns."""
        # 1. Referral Source ("How Did You Hear About Us?") via 2-step physical CDP click
        parent_needs_src = d.js(r"""(function(){
          var parent = document.querySelector("[data-fkit-id='source--source'], [data-automation-id='formField-source']");
          if (!parent) return false;
          var hasSelection = parent.querySelector("[data-automation-id='selectedItem']") || (parent.innerText && parent.innerText.indexOf("1 item selected") !== -1);
          return !hasSelection;
        })()""")
        if parent_needs_src:
            pt = d.js(r"""(function(){
              var parent = document.querySelector("[data-fkit-id='source--source'], [data-automation-id='formField-source']");
              var icon = parent ? parent.querySelector("[data-automation-id='promptIcon'], svg") : null;
              if (!icon) return null;
              icon.scrollIntoView({block: 'center'});
              var r = icon.getBoundingClientRect();
              return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
            })()""")
            if pt and "x" in pt and hasattr(d, "click_point"):
                try:
                    d.click_point(pt["x"], pt["y"])
                    time.sleep(2.0)
                    jb_pt = d.js(r"""(function(){
                      var opts = Array.from(document.querySelectorAll("[data-automation-id='promptOption']"));
                      var target = opts.find(o => (o.innerText||'').trim() === 'Job Board' || (o.innerText||'').trim() === 'A Nike Website');
                      if (!target) return null;
                      target.scrollIntoView({block: 'center'});
                      var r = target.getBoundingClientRect();
                      return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
                    })()""")
                    if jb_pt and "x" in jb_pt:
                        d.click_point(jb_pt["x"], jb_pt["y"])
                        time.sleep(2.0)
                        leaf_pt = d.js(r"""(function(){
                          var opts = Array.from(document.querySelectorAll("[data-automation-id='promptOption']"));
                          var target = opts.find(o => {
                            var t = (o.innerText||'').trim();
                            return t !== 'Job Board' && t.indexOf('United States') === -1 && t.length > 2;
                          });
                          if (!target) return null;
                          target.scrollIntoView({block: 'center'});
                          var r = target.getBoundingClientRect();
                          return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
                        })()""")
                        if leaf_pt and "x" in leaf_pt:
                            d.click_point(leaf_pt["x"], leaf_pt["y"])
                            time.sleep(1.5)
                except Exception:
                    pass

        # 2. State / Region ("Select One" -> "Oregon")
        reg_pt = d.js(r"""(function(){
          var parent = document.querySelector("[data-fkit-id='address--countryRegion'], [data-automation-id='formField-countryRegion']");
          if (!parent) return null;
          var hasVal = parent.querySelector("[data-automation-id='selectedItem']") || (parent.innerText && parent.innerText.indexOf("Select One") === -1);
          if (hasVal) return null;
          var icon = parent.querySelector("[data-automation-id='promptIcon'], svg, button");
          if (!icon) return null;
          icon.scrollIntoView({block: 'center'});
          var r = icon.getBoundingClientRect();
          return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
        })()""")
        if reg_pt and "x" in reg_pt:
            try:
                if hasattr(d, "click_point"):
                    d.click_point(reg_pt["x"], reg_pt["y"])
                else:
                    d.js("var i = document.querySelector(\"[data-fkit-id='address--countryRegion'] [data-automation-id='promptIcon']\"); if(i) i.click();")
                time.sleep(1.5)
                opt_reg = d.js(r"""(function(){
                  var o = document.querySelector("[data-automation-label='Oregon'], [data-automation-label*='Oregon']");
                  if (!o) return null;
                  o.scrollIntoView({block: 'center'});
                  var r = o.getBoundingClientRect();
                  return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
                })()""")
                if opt_reg and "x" in opt_reg and hasattr(d, "click_point"):
                    d.click_point(opt_reg["x"], opt_reg["y"])
                else:
                    d.js("var o = document.querySelector(\"[data-automation-label='Oregon'], [data-automation-label*='Oregon']\"); if (o) o.click();")
                time.sleep(1.0)
            except Exception:
                pass

        # 3. Dedicated Workday Previous Worker Check ("Have you ever been employed by Nike...") -> YES
        pw_pt = d.js(r"""(function(){
          var pw = document.querySelector("#previousWorker--candidateIsPreviousWorker, [data-fkit-id*='candidateIsPreviousWorker'], [data-automation-id*='candidateIsPreviousWorker']");
          if (!pw) {
            var all = Array.from(document.querySelectorAll("[data-automation-id^='formField'], fieldset, div"));
            pw = all.find(f => /employed by nike|worked for nike|previous worker/i.test(f.innerText||''));
          }
          if (!pw) return null;
          var yesRadio = pw.querySelector("input[value='true'], input[value='yes'], input[value='1']");
          if (!yesRadio) {
            var radios = Array.from(pw.querySelectorAll("input[type='radio']"));
            yesRadio = radios.find(r => {
              var parent = r.closest('label') || r.parentElement;
              return /yes/i.test(parent.innerText || '') || r.value === 'true' || r.value === 'yes' || r.value === '1';
            });
          }
          if (!yesRadio) return null;
          yesRadio.scrollIntoView({block: 'center'});
          yesRadio.click();
          yesRadio.checked = true;
          yesRadio.dispatchEvent(new Event('change', {bubbles: true}));
          yesRadio.dispatchEvent(new Event('input', {bubbles: true}));
          var r = yesRadio.getBoundingClientRect();
          return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
        })()""")
        if pw_pt and "x" in pw_pt and hasattr(d, "click_point"):
            try:
                d.click_point(pw_pt["x"], pw_pt["y"])
                time.sleep(0.5)
            except Exception:
                pass

        # 4. Workday Yes/No Radios (Previous Worker, Work Auth, Sponsorship)
        script_radios = r"""(function(){
          var radios = Array.from(document.querySelectorAll("input[type='radio']"));
          radios.forEach(function(r){
            var container = r.closest("fieldset, [data-automation-id^='formField'], tr, div");
            var txt = container ? (container.innerText || '').toLowerCase() : '';
            var rVal = (r.value || '').toLowerCase();
            var rLabel = r.labels && r.labels[0] ? (r.labels[0].innerText || '').toLowerCase() : '';
            var parentLabel = (r.closest('label') || r.parentElement.querySelector('label') || r.parentElement).innerText.toLowerCase();
            
            var isYes = (rVal === "yes" || rVal === "true" || rVal === "1" || /yes/i.test(rLabel) || /yes/i.test(parentLabel));
            var isNo = (rVal === "no" || rVal === "false" || rVal === "0" || /no/i.test(rLabel) || /no/i.test(parentLabel));

            // Previous worker / employee at Nike -> Yes
            if (/previous worker|worked for nike|employed by nike/i.test(txt)) {
              if (isYes) {
                r.scrollIntoView({block: 'center'});
                r.click(); r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true}));
              }
            }
            // Authorized to work in US -> Yes
            else if (/authorized to work|work authorization|legally authorized/i.test(txt)) {
              if (isYes) {
                r.scrollIntoView({block: 'center'});
                r.click(); r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true}));
              }
            }
            // Require sponsorship -> No
            else if (/require sponsorship|visa sponsorship|need sponsorship/i.test(txt)) {
              if (isNo) {
                r.scrollIntoView({block: 'center'});
                r.click(); r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true}));
              }
            }
            // Non-compete -> No
            else if (/non-compete|restrictive covenant/i.test(txt)) {
              if (isNo) {
                r.scrollIntoView({block: 'center'});
                r.click(); r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true}));
              }
            }
            // 18 years of age or older -> Yes
            else if (/18 years of age|at least 18/i.test(txt)) {
              if (isYes) {
                r.scrollIntoView({block: 'center'});
                r.click(); r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true}));
              }
            }
          });
        })()"""
        try:
            d.js(script_radios)
        except Exception:
            pass

        # 5. Workday Step 1 scalar cleanup (Phone Number, Extension, Zip Code)
        script_step1 = r"""(function(){
          function setVal(inp, val) {
            if (!inp) return;
            inp.focus();
            var proto = inp instanceof HTMLTextAreaElement ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
            var set = Object.getOwnPropertyDescriptor(proto, 'value');
            if (set && set.set) { set.set.call(inp, val); } else { inp.value = val; }
            inp.dispatchEvent(new Event('input', {bubbles: true}));
            inp.dispatchEvent(new Event('change', {bubbles: true}));
            inp.blur();
          }

          // Phone number: clean 10-digit 503-484-0864 (no +1)
          var phoneInp = document.querySelector("#phoneNumber--phoneNumber, [data-fkit-id*='phoneNumber--phoneNumber'], input[id*='phoneNumber']");
          if (phoneInp) {
            var raw = (phoneInp.value || "").trim();
            if (/^\+?1/i.test(raw) || raw.indexOf('+') !== -1 || raw.length > 14 || !raw) {
              setVal(phoneInp, "503-484-0864");
            }
          }

          // Phone extension: MUST be empty
          var extInp = document.querySelector("#phoneNumber--phoneExtension, [data-fkit-id*='phoneExtension'], input[id*='phoneExtension']");
          if (extInp && extInp.value) {
            setVal(extInp, "");
          }

          // Postal Code: 97005 (not Beaverton, OR)
          var zipInp = document.querySelector("#address--postalCode, [data-fkit-id*='postalCode'], input[id*='postalCode']");
          if (zipInp) {
            var zVal = (zipInp.value || "").trim();
            if (!/^\d{5}$/.test(zVal)) {
              setVal(zipInp, "97005");
            }
          }

          // City: Beaverton
          var cityInp = document.querySelector("#address--city, [data-fkit-id*='city'], input[id*='city']");
          if (cityInp && (!cityInp.value || !cityInp.value.trim())) {
            setVal(cityInp, "Beaverton");
          }

          // Address Line 1
          var addrInp = document.querySelector("#address--addressLine1, [data-fkit-id*='addressLine1'], input[id*='addressLine1']");
          if (addrInp && (!addrInp.value || !addrInp.value.trim())) {
            setVal(addrInp, "Beaverton, OR");
          }
        })()"""
        try:
            d.js(script_step1)
        except Exception:
            pass

    def traverse(self, d, driver, max_steps=8):
        """
        Progressively traverse wizard steps until reaching the review page or completion.
        """
        for step in range(max_steps):
            wiz = self.inspect(d)
            if not wiz.get("isWizard"):
                return {"outcome": "not_wizard", "detail": "Single page form"}

            title = wiz.get("stepTitle") or f"Step {step+1}"
            if self.visual:
                self.visual.hud(f"WIZARD STEP: {title}", f"Progressing step {step+1}", badge="WIZARD", step="WIZARD_STEP")
                self.visual.snapshot()

            # Fill the current step's controls using DirectDriver routines
            if hasattr(driver, "fill_scalars"):
                driver.fill_scalars()
            driver.fill_comboboxes()
            driver.fill_custom_questions()
            driver.fill_radio_groups()
            driver.fill_checkboxes()
            self.fill_workday_step_controls(d, driver)

            # Attach resume if file upload exists on this step
            if hasattr(driver, "upload") and hasattr(driver, "req") and driver.req.get("resumePath"):
                driver.upload("resume", ["input[type='file']", "input[data-automation-id='file-upload-input-ref']"], driver.req.get("resumePath"))
            if hasattr(driver, "upload") and hasattr(driver, "req") and driver.req.get("coverLetterPath"):
                driver.upload("cover_letter", ["input[type='file']", "input[data-automation-id='file-upload-input-ref']"], driver.req.get("coverLetterPath"))

            if wiz.get("isReviewPage") or wiz.get("hasSubmitButton"):
                if self.visual:
                    self.visual.hud("WIZARD REVIEW PAGE", "Reached final review step", badge="REVIEW", step="REVIEW")
                    self.visual.snapshot()
                submitted = self.click_final_submit(d)
                if submitted:
                    time.sleep(5)
                    return {"outcome": "submitted", "stepTitle": title, "stepNumber": step+1}
                return {"outcome": "reached_review", "stepTitle": title, "stepNumber": step+1}

            # Advance to next step
            if wiz.get("hasNextButton"):
                if self.visual:
                    self.visual.action(f"Advancing Wizard", f"Clicking Next from '{title}'")
                advanced = self.click_next(d)
                time.sleep(3.5)
                post_wiz = self.inspect(d)
                if post_wiz.get("stepTitle") == title and not post_wiz.get("isReviewPage"):
                    if hasattr(driver, "fill_scalars"):
                        driver.fill_scalars()
                    driver.fill_comboboxes()
                    driver.fill_custom_questions()
                    driver.fill_radio_groups()
                    driver.fill_checkboxes()
                    self.fill_workday_step_controls(d, driver)
                    time.sleep(1.5)
                    self.click_next(d)
                    time.sleep(3.5)
                    post_wiz2 = self.inspect(d)
                    if post_wiz2.get("stepTitle") == title and not post_wiz2.get("isReviewPage"):
                        errs = d.js(r"""Array.from(document.querySelectorAll("[data-automation-id='errorMessage'], [role='alert'], .WDFE")).map(e => (e.innerText||'').trim()).filter(Boolean)""") or []
                        if self.visual:
                            self.visual.action("Step Not Advancing", f"Step '{title}' did not advance. Errors: {'; '.join(errs[:3])}")
            else:
                break

        # Check if the final state reached review
        final_wiz = self.inspect(d)
        if final_wiz.get("isReviewPage") or final_wiz.get("hasSubmitButton"):
            submitted = self.click_final_submit(d)
            if submitted:
                time.sleep(5)
                return {"outcome": "submitted", "stepTitle": final_wiz.get("stepTitle"), "stepNumber": step+1}
            return {"outcome": "reached_review", "stepTitle": final_wiz.get("stepTitle"), "stepNumber": step+1}

        return {"outcome": "stalled", "lastStepTitle": title, "totalStepsHandled": step+1}


if __name__ == "__main__":
    wt = WizardTraverser()
    print("FLASHPOINT Wizard Traverser initialized.")
