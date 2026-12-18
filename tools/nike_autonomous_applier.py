#!/usr/bin/env python3
"""
nike_autonomous_applier.py — Deterministic End-to-End Workday Applier for Nike Requisitions.

Uses Workday's live 'current step X of Y' DOM telemetry to reliably transition through
all wizard phases with zero guessing, full document attachment, and DOM receipt verification.
"""
import os
import sys
import time
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from cdp_direct import Direct
from port_sentinel import ensure_cdp_ready


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class NikeApplier:
    def __init__(self, direct=None):
        ensure_cdp_ready(auto_spawn=True)
        self.d = direct or Direct()
        self.db_path = ROOT / "jobagent" / "state" / "flashpoint.db"

    def detect_step(self):
        """Introspect current Workday step number and name from DOM."""
        return self.d.js(r"""(function(){
          var body = document.body ? document.body.innerText : '';
          var match = body.match(/current step (\d+) of (\d+)\s*\n([^\n]+)/i);
          if (match) {
            return {
              stepNum: parseInt(match[1]),
              totalSteps: parseInt(match[2]),
              stepName: match[3].trim().toLowerCase()
            };
          }
          var h = document.querySelector("[data-automation-id='pageHeader'], [data-automation-id='stepTitle'], h1");
          var header = h ? h.innerText.trim().toLowerCase() : '';
          var submitBtn = document.querySelector("[data-automation-id='submitButton'], [data-automation-id='bottom-navigation-submit-button']");
          if (submitBtn || /review/i.test(header) || /review your application/i.test(body)) {
            return { stepNum: 7, totalSteps: 7, stepName: "review" };
          }
          return { stepNum: 0, totalSteps: 0, stepName: header };
        })()""")

    def cdp_type(self, sel, text):
        """Type text using real CDP keyboard events to satisfy FalconKit/React 18."""
        res = self.d.js(f"""(function(){{
            var el = document.querySelector("{sel}");
            if (!el) return null;
            el.focus();
            el.scrollIntoView({{block: 'center', behavior: 'instant'}});
            var r = el.getBoundingClientRect();
            return {{x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)}};
        }})()""")
        if not res:
            return False
        self.d.click_point(res["x"], res["y"])
        time.sleep(0.06)
        self.d.js(f"""var el = document.querySelector("{sel}"); if(el) el.value = '';""")
        for ch in text:
            self.d._send("Input.dispatchKeyEvent", {"type": "keyDown", "text": ch, "key": ch})
            self.d._send("Input.dispatchKeyEvent", {"type": "keyUp", "key": ch})
            time.sleep(0.015)
        self.d.js(f"""var el = document.querySelector("{sel}"); if(el) {{ el.dispatchEvent(new Event('input', {{bubbles:true}})); el.dispatchEvent(new Event('change', {{bubbles:true}})); el.blur(); }}""")
        return True

    def click_save_and_continue(self):
        """Click the Save and Continue / Next / Continue button with fresh coordinates."""
        btn_res = self.d.js(r"""(function(){
          var btn = document.querySelector("[data-automation-id='pageFooterNextButton'], [data-automation-id='bottom-navigation-next-button']");
          if (!btn) return { ok: false };
          btn.scrollIntoView({block: 'center', behavior: 'instant'});
          var r = btn.getBoundingClientRect();
          return {
            ok: true,
            text: (btn.innerText||'').trim(),
            x: Math.round(r.left + r.width/2),
            y: Math.round(r.top + r.height/2)
          };
        })()""")
        if btn_res.get("ok"):
            time.sleep(0.3)
            self.d.js("var b = document.querySelector(\"[data-automation-id='pageFooterNextButton'], [data-automation-id='bottom-navigation-next-button']\"); if(b) b.click();")
            self.d.click_point(btn_res["x"], btn_res["y"])
            return True
        return False

    def handle_step_autofill(self):
        """Step: Autofill with Resume -> Advance to My Information."""
        log("  [Step 1] Autofill with Resume: Advancing past preliminary step...")
        self.click_save_and_continue()
        time.sleep(4.0)

    def handle_step_my_information(self):
        """Step: My Information -> Populate contact, source, location, previous worker."""
        log("  [Step 2] My Information: Auditing and populating personal fields...")
        
        # Check if first name is populated
        first_val = self.d.js("var e = document.querySelector(\"input[name='legalName--firstName']\"); e ? e.value : null")
        if not first_val or not first_val.strip():
            log("    Typing personal information via CDP...")
            self.cdp_type("input[name='legalName--firstName']", "Timothy")
            self.cdp_type("input[name='legalName--lastName']", "Roessel")
            self.cdp_type("input[name='addressLine1']", "Beaverton, OR")
            self.cdp_type("input[name='city']", "Beaverton")
            self.cdp_type("input[name='postalCode']", "97005")
            self.cdp_type("input[name='phoneNumber']", "5034840864")

        # Referral Source (2-step physical click)
        needs_source = self.d.js(r"""(function(){
          var ctl = document.querySelector("[data-fkit-id='source--source'], [data-automation-id='formField-source'], [data-automation-id='multiSelectContainer']");
          if (!ctl) return false;
          var hasVal = ctl.querySelector("[data-automation-id='selectedItem']") || (ctl.innerText && ctl.innerText.indexOf("item selected") !== -1);
          return !hasVal;
        })()""")
        if needs_source:
            log("    Selecting referral source...")
            svg_pt = self.d.js(r"""(function(){
              var ctl = document.querySelector("[data-fkit-id='source--source'], [data-automation-id='formField-source'], [data-automation-id='multiSelectContainer']");
              if (!ctl) return null;
              var svg = ctl.querySelector("svg, .wd-icon-prompts");
              if (!svg) return null;
              svg.scrollIntoView({block: 'center', behavior: 'instant'});
              var r = svg.getBoundingClientRect();
              return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
            })()""")
            if svg_pt:
                self.d.click_point(svg_pt["x"], svg_pt["y"])
                time.sleep(1.5)
                cat_pt = self.d.js(r"""(function(){
                  var opts = Array.from(document.querySelectorAll("[data-automation-id='promptOption']"));
                  var target = opts.find(o => (o.innerText||'').trim() === 'A Nike Website' || (o.innerText||'').trim() === 'Job Board');
                  if (!target) return null;
                  target.scrollIntoView({block: 'center', behavior: 'instant'});
                  var r = target.getBoundingClientRect();
                  return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
                })()""")
                if cat_pt:
                    self.d.click_point(cat_pt["x"], cat_pt["y"])
                    time.sleep(1.5)
                    leaf_pt = self.d.js(r"""(function(){
                      var opts = Array.from(document.querySelectorAll("[data-automation-id='promptOption']"));
                      var target = opts.find(o => {
                        var t = (o.innerText||'').trim();
                        return t !== 'A Nike Website' && t !== 'Job Board' && t.indexOf('United States') === -1 && t.length > 2;
                      });
                      if (!target) return null;
                      target.scrollIntoView({block: 'center', behavior: 'instant'});
                      var r = target.getBoundingClientRect();
                      return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
                    })()""")
                    if leaf_pt:
                        self.d.click_point(leaf_pt["x"], leaf_pt["y"])
                        time.sleep(1.0)

        # State: Oregon
        reg_pt = self.d.js(r"""(function(){
          var parent = document.querySelector("[data-fkit-id='address--countryRegion'], [data-automation-id='formField-countryRegion']");
          if (!parent) return null;
          var hasVal = parent.querySelector("[data-automation-id='selectedItem']") || (parent.innerText && parent.innerText.indexOf("Select One") === -1);
          if (hasVal) return null;
          var icon = parent.querySelector("[data-automation-id='promptIcon'], svg, button");
          if (!icon) return null;
          icon.scrollIntoView({block: 'center', behavior: 'instant'});
          var r = icon.getBoundingClientRect();
          return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
        })()""")
        if reg_pt:
            log("    Selecting State (Oregon)...")
            self.d.click_point(reg_pt["x"], reg_pt["y"])
            time.sleep(1.2)
            opt_reg = self.d.js(r"""(function(){
              var o = document.querySelector("[data-automation-label='Oregon'], [data-automation-label*='Oregon']");
              if (!o) return null;
              o.scrollIntoView({block: 'center', behavior: 'instant'});
              var r = o.getBoundingClientRect();
              return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
            })()""")
            if opt_reg:
                self.d.click_point(opt_reg["x"], opt_reg["y"])
                time.sleep(0.8)

        # Previous Worker: Yes
        pw_pt = self.d.js(r"""(function(){
          var pw = document.querySelector("#previousWorker--candidateIsPreviousWorker, [data-fkit-id*='candidateIsPreviousWorker']");
          if (!pw) return null;
          var yesRadio = pw.querySelector("input[value='true'], input[value='yes'], input[value='1']");
          if (!yesRadio || yesRadio.checked) return null;
          yesRadio.scrollIntoView({block: 'center', behavior: 'instant'});
          yesRadio.click();
          yesRadio.checked = true;
          yesRadio.dispatchEvent(new Event('change', {bubbles: true}));
          var r = yesRadio.getBoundingClientRect();
          return {x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)};
        })()""")
        if pw_pt:
            log("    Setting Previous Worker: Yes...")
            self.d.click_point(pw_pt["x"], pw_pt["y"])
            time.sleep(0.8)
            self.d.js("var e = document.querySelector(\"#previousWorker--email, input[name='email']\"); if (e && !e.value) { e.value = 'gsxrrwolf@gmail.com'; e.dispatchEvent(new Event('input', {bubbles:true})); e.dispatchEvent(new Event('change', {bubbles:true})); }")

        log("    Advancing from Step 2 to Step 3...")
        self.click_save_and_continue()
        time.sleep(5.0)

    def handle_step_my_experience(self, resume_path):
        """Step: My Experience -> Attach tailored resume."""
        log(f"  [Step 3] My Experience: Attaching resume ({Path(resume_path).name})...")
        has_file_input = self.d.js("!!document.querySelector(\"input[type='file'], [data-automation-id='file-upload-input-ref']\")")
        if has_file_input and os.path.exists(resume_path):
            eval_res = self.d._send("Runtime.evaluate", {
                "expression": "document.querySelector(\"input[type='file'], [data-automation-id='file-upload-input-ref']\")",
                "returnByValue": False
            })
            obj_id = eval_res.get("result", {}).get("objectId")
            if obj_id:
                desc = self.d._send("DOM.describeNode", {"objectId": obj_id})
                backend_id = desc.get("node", {}).get("backendNodeId")
                if backend_id:
                    self.d._send("DOM.setFileInputFiles", {
                        "files": [os.path.abspath(resume_path)],
                        "backendNodeId": backend_id
                    })
                    log("    [+] Resume attached via CDP")
                    time.sleep(2.0)

        log("    Advancing from Step 3...")
        self.click_save_and_continue()
        time.sleep(5.0)

    def handle_application_questions(self, step_label=""):
        """Steps: Application Questions 1 of 2 & 2 of 2 -> Dynamically answer dropdowns."""
        log(f"  [{step_label}] Answering Application Questions...")
        for attempt in range(16):
            unanswered = self.d.js(r"""(function(){
              var fields = Array.from(document.querySelectorAll("[data-automation-id^='formField'], div[class*='formField']"));
              for (var i = 0; i < fields.length; i++) {
                var f = fields[i];
                var btn = f.querySelector("button, [data-automation-id='promptIcon']");
                if (!btn) continue;
                var btnText = (btn.innerText || '').trim();
                if (btnText !== "Select One") continue;
                var labelEl = f.querySelector("label, legend, h3, h4, [data-automation-id='formField-label']");
                var label = (labelEl ? labelEl.innerText : f.innerText).toLowerCase();
                return { id: btn.id, label: label };
              }
              return null;
            })()""")
            if not unanswered:
                break
            btn_id = unanswered["id"]
            label = unanswered["label"]

            target_val = "No"
            if "18 yrs of age" in label or "at least 18" in label:
                target_val = "Yes"
            elif "authorized to work in the united states" in label or "authorized to work" in label:
                target_val = "Yes"
            elif "current immigration status" in label:
                target_val = "Not Applicable"
            elif "require" in label and "sponsorship" in label:
                target_val = "No"
            elif "sponsorship will you need" in label:
                target_val = "Not Applicable"
            elif "max-out" in label:
                target_val = "Not Applicable"
            elif "close personal relationship" in label:
                target_val = "No"
            elif "conflict of interest" in label or "additional work" in label:
                target_val = "No"
            elif "combination of education and experience" in label or "education and experience" in label:
                target_val = "bachelor"

            log(f"    Selecting '{target_val}' for: {label[:45]}...")
            btn_pt = self.d.js(f"""(function(){{
              var btn = document.getElementById({json.dumps(btn_id)});
              if (!btn) return null;
              btn.scrollIntoView({{block: 'center', behavior: 'instant'}});
              var r = btn.getBoundingClientRect();
              return {{ x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2) }};
            }})()""")
            if not btn_pt:
                continue
            self.d.click_point(btn_pt["x"], btn_pt["y"])
            time.sleep(1.0)

            opt_pt = self.d.js(f"""(function(){{
              var opts = Array.from(document.querySelectorAll("[data-automation-label], [data-automation-id='promptOption'], [role='option'], li"));
              var t = {json.dumps(target_val.lower())};
              var match = opts.find(o => {{
                var txt = (o.getAttribute('data-automation-label') || o.innerText || '').trim().toLowerCase();
                if (t === "not applicable") return txt.indexOf("not applicable") !== -1 || txt.indexOf("none") !== -1 || txt.indexOf("n/a") !== -1;
                if (t === "bachelor") return txt.indexOf("bachelor") !== -1 || txt.indexOf("degree") !== -1 || txt.indexOf("associate") !== -1;
                return txt === t || txt.indexOf(t) === 0;
              }});
              if (!match && t === "bachelor" && opts.length > 0) {{
                match = opts[opts.length - 1];
              }}
              if (!match) return null;
              match.scrollIntoView({{block: 'center', behavior: 'instant'}});
              var r = match.getBoundingClientRect();
              return {{ text: match.innerText, x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2) }};
            }})()""")
            if opt_pt:
                self.d.click_point(opt_pt["x"], opt_pt["y"])
                log(f"      [+] Clicked: {opt_pt.get('text', '')[:40]}")
            else:
                self.d.click_point(btn_pt["x"], btn_pt["y"])
            time.sleep(0.8)

        log(f"    Advancing past {step_label}...")
        self.click_save_and_continue()
        time.sleep(5.0)

    def handle_voluntary_disclosures(self):
        """Step: Voluntary Disclosures -> Select EEO disclosures."""
        log("  [Step 6] Voluntary Disclosures: Selecting EEO responses...")
        answers = [
            ("personalInfoUS--gender", "Male"),
            ("personalInfoUS--hispanicOrLatino", "No"),
            ("personalInfoUS--ethnicity", "White (United States of America)"),
            ("personalInfoUS--veteranStatus", "I am not a veteran")
        ]
        for btn_id, target in answers:
            btn_pt = self.d.js(f"""(function(){{
              var b = document.getElementById({json.dumps(btn_id)});
              if (!b) return null;
              if (b.innerText && b.innerText.indexOf("Select One") === -1) return null;
              b.scrollIntoView({{block: 'center', behavior: 'instant'}});
              var r = b.getBoundingClientRect();
              return {{ x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2) }};
            }})()""")
            if not btn_pt:
                continue
            log(f"    Selecting disclosure: {target}...")
            self.d.click_point(btn_pt["x"], btn_pt["y"])
            time.sleep(1.0)
            opt_pt = self.d.js(f"""(function(){{
              var opts = Array.from(document.querySelectorAll("[data-automation-label], [data-automation-id='promptOption'], [role='option'], li"));
              var t = {json.dumps(target.lower())};
              var match = opts.find(o => {{
                var txt = (o.getAttribute('data-automation-label') || o.innerText || '').trim().toLowerCase();
                return txt === t || txt.indexOf(t) === 0;
              }});
              if (!match) return null;
              match.scrollIntoView({{block: 'center', behavior: 'instant'}});
              var r = match.getBoundingClientRect();
              return {{ text: match.innerText, x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2) }};
            }})()""")
            if opt_pt:
                self.d.click_point(opt_pt["x"], opt_pt["y"])
            else:
                self.d.click_point(btn_pt["x"], btn_pt["y"])
            time.sleep(0.8)

        log("    Advancing from Voluntary Disclosures to Review...")
        self.click_save_and_continue()
        time.sleep(5.0)

    def handle_review_and_submit(self, job_id, job_title):
        """Step: Review -> Final click on Submit and verify DOM confirmation."""
        log("  [Step 7] Review: Inspecting final submission controls...")
        self.d.js(r"""(function(){
          document.querySelectorAll("input[type='checkbox']").forEach(function(cb){
            if (!cb.checked) { cb.click(); cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true})); }
          });
        })()""")

        submit_btn = self.d.js(r"""(function(){
          var btn = document.querySelector("[data-automation-id='pageFooterNextButton'], [data-automation-id='bottom-navigation-submit-button']");
          if (!btn) return null;
          var t = (btn.innerText || '').trim();
          if (t !== "Submit" && t !== "Submit Application") return null;
          btn.scrollIntoView({block: 'center', behavior: 'instant'});
          var r = btn.getBoundingClientRect();
          return {
            x: Math.round(r.left + r.width/2),
            y: Math.round(r.top + r.height/2)
          };
        })()""")

        if not submit_btn:
            log("    [-] Submit button not found on current page")
            return {"ok": False, "reason": "SUBMIT_BUTTON_NOT_FOUND"}

        pre_screen = f"submitted/{job_id}_pre_submit.png"
        self.d.screenshot(pre_screen)

        log(f"    [+] Executing physical click on Submit button for {job_id}...")
        self.d.js("var b = document.querySelector(\"[data-automation-id='pageFooterNextButton'], [data-automation-id='bottom-navigation-submit-button']\"); if(b) b.click();")
        self.d.click_point(submit_btn["x"], submit_btn["y"])

        log("    Waiting for post-submit confirmation...")
        time.sleep(8.0)

        confirmed = False
        post_url = ""
        post_snippet = ""
        for _ in range(6):
            info = self.d.js(r"""(function(){
              var text = document.body ? document.body.innerText : '';
              var url = window.location.href;
              var isConf = /application received|thank you for applying|application submitted|candidateHome|jobTasks\/completed/i.test(text) || url.indexOf("completed/application") !== -1;
              return { url: url, isConf: isConf, snippet: text.slice(0, 400) };
            })()""")
            if info.get("isConf"):
                confirmed = True
                post_url = info.get("url")
                post_snippet = info.get("snippet")
                break
            time.sleep(2.0)

        post_screen = f"submitted/{job_id}_post_submit.png"
        self.d.screenshot(post_screen)

        if confirmed:
            log(f"    [+] DOM CONFIRMATION VERIFIED for {job_id}!")
            self._update_db_submitted(job_id, post_url)
            receipt = {
                "job_id": job_id,
                "title": job_title,
                "status": "submitted",
                "confirmation_url": post_url,
                "snippet": post_snippet,
                "pre_screenshot": pre_screen,
                "post_screenshot": post_screen,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z")
            }
            with open(f"submitted/{job_id}_receipt.json", "w", encoding="utf-8") as f:
                json.dump(receipt, f, indent=2)
            return {"ok": True, "receipt": receipt}
        else:
            log(f"    [-] DOM confirmation not verified for {job_id}")
            return {"ok": False, "reason": "DOM_CONFIRMATION_TIMEOUT"}

    def _update_db_submitted(self, job_id, confirmation_url):
        """Update job record in SQLite DB as submitted."""
        try:
            conn = sqlite3.connect(self.db_path)
            c = conn.cursor()
            c.execute("""
                UPDATE jobs 
                SET status = 'submitted', 
                    submitted_at = datetime('now'),
                    confirmation_url = ?,
                    reason_code = 'DOM_VERIFIED_AND_SUBMITTED',
                    updated_at = datetime('now')
                WHERE job_id = ?
            """, (confirmation_url, job_id))
            conn.commit()
            conn.close()
            log(f"    [+] SQLite record updated to submitted for {job_id}")
        except Exception as e:
            log(f"    [-] DB update error for {job_id}: {e}")

    def apply_single_job(self, job):
        """Apply for a single Nike requisition end-to-end using deterministic step telemetry."""
        job_id = job["job_id"]
        title = job.get("title", "")
        url = job.get("apply_url") or job.get("url")
        if not url.endswith("/apply") and not "apply" in url:
            url = url.rstrip("/") + "/apply/autofillWithResume"
        elif url.endswith("/apply"):
            url = url + "/autofillWithResume"

        resume_path = f"submitted/{job_id}__Resume.pdf"
        if not os.path.exists(resume_path):
            fallback = list(Path("submitted").glob("*nike*Resume.pdf"))
            if fallback:
                resume_path = str(fallback[0])

        log("=" * 70)
        log(f"STARTING APPLICATION: {job_id} ({title[:40]})")
        log(f"URL: {url}")
        log(f"Resume: {resume_path}")
        log("=" * 70)

        self.d.navigate(url)
        time.sleep(5.0)

        # Loop through detected steps
        last_step_name = None
        stuck_count = 0

        for loop_iter in range(12):
            step = self.detect_step()
            sname = step.get("stepName", "")
            snum = step.get("stepNum", 0)

            log(f"Step Loop {loop_iter+1}: Step {snum} ('{sname}')")

            if sname == last_step_name:
                stuck_count += 1
                if stuck_count >= 3:
                    log(f"  [-] Stuck on step '{sname}'. Attempting Save and Continue bypass...")
                    self.click_save_and_continue()
                    time.sleep(4.0)
            else:
                stuck_count = 0
            last_step_name = sname

            if "autofill" in sname:
                self.handle_step_autofill()
            elif "my information" in sname:
                self.handle_step_my_information()
            elif "my experience" in sname:
                self.handle_step_my_experience(resume_path)
            elif "application questions" in sname or "questions" in sname:
                self.handle_application_questions(step_label=f"Step {snum}: {sname}")
            elif "voluntary disclosures" in sname or "disclosures" in sname:
                self.handle_voluntary_disclosures()
            elif "review" in sname:
                return self.handle_review_and_submit(job_id, title)
            else:
                # If Next or Submit exists
                btn_txt = self.d.js("(document.querySelector(\"[data-automation-id='pageFooterNextButton']\")||{}).innerText||''").lower()
                if "submit" in btn_txt:
                    return self.handle_review_and_submit(job_id, title)
                log(f"  Unrecognized step '{sname}'. Attempting Save and Continue...")
                if not self.click_save_and_continue():
                    break
                time.sleep(4.0)

        # Final attempt on review
        return self.handle_review_and_submit(job_id, title)


if __name__ == "__main__":
    applier = NikeApplier()
    target_id = sys.argv[1] if len(sys.argv) > 1 else "nike_r_96197_a9cc7445"
    
    conn = sqlite3.connect(ROOT / "jobagent" / "state" / "flashpoint.db")
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT job_id, title, url, apply_url FROM jobs WHERE job_id = ?", (target_id,))
    row = c.fetchone()
    conn.close()

    if row:
        res = applier.apply_single_job(dict(row))
        print("\nRESULT:", json.dumps(res, indent=2))
    else:
        print(f"Job {target_id} not found in database.")
