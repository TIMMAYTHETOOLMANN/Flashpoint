#!/usr/bin/env python3
"""
submit_driver_direct.py — application submission over DIRECT CDP.

Same honesty contract as submit_driver.py, but bound to the ALREADY-RUNNING
stealth Chrome instead of asking the MCP gateway to launch one. This removes the
failure mode where the gateway loses its CDP handle and reports "Browser died"
while the window is perfectly alive (verified live: server said running:false
with 15 Chrome processes and 24 tabs open).

Outcomes (never fabricated):
  submitted  final action performed AND confirmation evidence observed
  prepared   form filled + documents attached; final click deliberately NOT made
  manual     a human gate (login wall / CAPTCHA-only flow / unfilled required)
  failed     a real error, verbatim reason

stdin : JSON request (same shape submit.mjs already sends)
stdout: progress lines + one @@RESULT@@{json} line
"""
import json
import os
import re
import subprocess
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from cdp_direct import Direct  # noqa: E402
from account_engine import AccountEngine  # noqa: E402
from visual_director import VisualDirector  # noqa: E402
from wizard_traverser import WizardTraverser  # noqa: E402
from vision_fallback import VisionFallback  # noqa: E402

PREFIX = "@@RESULT@@"


def log(m):
    print(f"[direct] {m}", flush=True)


def emit(r):
    print(PREFIX + json.dumps(r, default=str), flush=True)


# ---- page probes (plain JS, evaluated in the live tab) ----
JS_STATE = r"""JSON.stringify({
  url: location.href,
  title: document.title,
  inputs: document.querySelectorAll('input,textarea,select').length,
  files: document.querySelectorAll("input[type='file']").length,
  combos: document.querySelectorAll("[role='combobox'], input.select__input").length,
  fileNames: Array.from(document.querySelectorAll("input[type='file']")).map(f=>f.files&&f.files.length?f.files[0].name:null).filter(Boolean),
  required: Array.from(document.querySelectorAll('[aria-required="true"], [required]')).map(e=>e.id||e.name||e.type).slice(0,12),
  emptyRequired: Array.from(document.querySelectorAll('[aria-required="true"], [required]')).filter(e=>{
     if(e.type==='file') return !(e.files&&e.files.length);
     if(e.tagName==='SELECT') return !e.value;
     // FIELDSET or container with radio/checkbox inputs: filled iff a descendant is checked
     if(e.tagName==='FIELDSET' || e.querySelector('input[type="radio"], input[type="checkbox"]')) {
       return !e.querySelector('input:checked');
     }
     // Workday radio groups (e.g. previousWorker--candidateIsPreviousWorker)
     if(e.id && (e.id.indexOf('candidateIsPreviousWorker') !== -1 || e.id.indexOf('previousWorker') !== -1)) {
       var p = document.getElementById(e.id) || e;
       return !p.querySelector('input:checked');
     }
     // Unnamed controls cannot be submitted. react-select mounts transient
     // required search inputs with no id/name — never real payloads.
     if(!e.id && !e.name) return false;
     // Workday multiselect and radio groups check
     var wp = e.closest('[data-automation-id^="formField"], [data-uxi-widget-type="multiselect"], [data-automation-id="multiSelectContainer"], [data-fkit-id*="source"], fieldset');
     if (wp) {
       if (wp.querySelector('[data-automation-id="selectedItem"]') || /item selected/i.test(wp.innerText||'') || wp.querySelector('input:checked')) {
         return false;
       }
     }
     // react-select combobox: the visible input is a SEARCH box and stays empty
     // forever; the chosen value renders in .select__single-value. Verified live
     // on Anduril (2026-10-27): correctly filled forms reported phantom
     // "unfilled required fields" here and stalled real submissions.
     if(e.getAttribute && (e.getAttribute('role')==='combobox' || /select__input/.test(String(e.className||'')))){
        var ctl=e.closest('.select__control');
        var sv=ctl?ctl.querySelector('.select__single-value, .select__multi-value, [class*="singleValue"], [class*="multiValue"]'):null;
        return !(sv && String(sv.textContent||'').trim());
     }
     return !String(e.value||'').trim();
  }).map(e=>e.id||e.name||e.type).slice(0,12),
  captchaKind: (()=>{
    var fr = [...document.querySelectorAll('iframe')].filter(f => /recaptcha/i.test(f.src||''));
    // A bframe with real dimensions = an ACTIVE interactive challenge (stop).
    if (fr.some(f => /\/bframe/i.test(f.src||'') && (f.offsetWidth||60) >= 40)) return "visible";
    // anchor-only (Greenhouse Enterprise, 256x60 badge) = token mints at submit.
    if (fr.some(f => /\/anchor/i.test(f.src||''))) return "invisible";
    if (document.querySelector('.g-recaptcha[data-size="invisible"]')) return "invisible";
    // hCaptcha interactive checkbox = treat as a human gate (conservative).
    if (document.querySelector('.h-captcha, iframe[src*="hcaptcha"]')) return "visible";
    return "none";
  })(),
  captcha: !!document.querySelector('iframe[src*=recaptcha], iframe[src*=hcaptcha], .g-recaptcha, .h-captcha'),
  confirms: /(thank you for (applying|submitting|your application)|thanks for (applying|submitting)|application (has been |was )?(submitted|received)|we('ve| have) received your application|application submitted|successfully submitted)/i.test(document.body.innerText.slice(0,12000))
})"""


ANSWERS_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "jobagent", "state", "answers.json")


def load_bank():
    """Load the full answer bank: general rules + per-job overrides."""
    try:
        with open(ANSWERS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


class DirectDriver:
    def __init__(self, req):
        self.req = req
        self.actions = []
        self.screenshots = []
        self.d = None
        self.done = False
        self.visual = VisualDirector(enabled=True)
        self.account_engine = AccountEngine(visual_director=self.visual)
        self.wizard = WizardTraverser(visual_director=self.visual)
        self.vision = VisionFallback(visual_director=self.visual)
        self.uploaded_resume = False
        bank = load_bank()
        self.answers = bank.get("rules", [])
        overrides = bank.get("jobOverrides", {}) or {}
        mission = str(req.get("mission") or "")
        jid = mission[len("apply-"):] if mission.startswith("apply-") else mission
        self.override_rules = overrides.get(jid, []) or []
        self.legal_questions = []

    def answer_for(self, label):
        """Resolve a question's label to a real answer.

        Returns (answer, needs_human_reason). An answer of None with a reason
        means the question is a legal/regulatory attestation the operator must
        answer personally — the driver stops and reports it rather than guessing.

        Per-job overrides are checked BEFORE the general bank: EU-platform
        questions (work authorization, sponsorship) must be answered for their
        actual jurisdiction, and the general bank is US-oriented.
        """
        import re as _re
        lab = _re.sub(r"\s+", " ", label or "").lower().strip()
        if not lab:
            return None, None
        for rules in (self.override_rules, self.answers):
            for rule in rules:
                for pat in rule.get("match", []):
                    hit = False
                    try:
                        hit = bool(_re.search(pat, lab, _re.I))
                    except _re.error:
                        hit = pat.lower() in lab
                    if not hit:
                        continue
                    if rule.get("requires_human"):
                        return None, rule["requires_human"]
                    ans = rule.get("answer", "")
                    return (ans if ans != "" else None), None
        return None, None

    # ---- react-select dropdowns (Remix build) ----
    def read_comboboxes(self):
        """Enumerate question dropdowns with their labels AND real options.

        The options are read from React fiber state, NOT the DOM: clicking these
        controls does not open a menu (verified — aria-expanded never flips, no
        listbox mounts, no XHR). Three hops up the fiber from the input sits
        react-select's internal state container holding `options`, `setValue`,
        and `selectOption`. Reading it is the only reliable way in.
        """
        script = """(function(){
          var out=[];
          // Broad selector: these render as input.select__input on some
          // postings and as a bare input[role=combobox] on others (verified —
          // a narrower selector silently skipped six required dropdowns and
          // stalled a real submission).
          var els=document.querySelectorAll("input.select__input, input[role='combobox'], [role='combobox']");
          var seen={};
          for (var i=0;i<els.length;i++){
            var el=els[i]; var id=el.id||'';
            if(seen[id]) continue; seen[id]=1;
            // Skip the phone country-code search widget (it is not a question).
            if(/^iti-/.test(id)) continue;
            if(/^react-select-.*-input$/.test(id) && !/^question_/.test(id)) continue;
            var lab='';
            var lb=el.getAttribute('aria-labelledby');
            if(lb){ var e=document.getElementById(lb); if(e) lab=(e.innerText||'').trim(); }
            if(!lab && id){ var dl=document.getElementById(id + '-label'); if(dl) lab=(dl.innerText||'').trim(); }
            if(!lab){
              var p=el.closest('.form-group, div, fieldset, tr');
              if(p){ var pl=p.querySelector('label, legend'); if(pl) lab=(pl.innerText||'').trim(); }
            }
            if(!lab){ var a=el.getAttribute('aria-label'); if(a) lab=a; }
            var fk=null; for(var k in el){ if(k.indexOf('__reactFiber')===0){fk=k;break;} }
            var opts=null;
            if(fk){
              var node=el[fk], hops=0;
              while(node && hops<25){
                var mp=node.memoizedProps;
                if(mp && mp.options && mp.options.length){ opts=mp.options; break; }
                node=node.return; hops++;
              }
            }
            var ctl=el.closest('.select__control');
            var sv=ctl?ctl.querySelector('.select__single-value'):null;
            out.push({id:id, label:lab.slice(0,220),
                      current: sv?(sv.innerText||'').trim():'',
                      required: el.getAttribute('aria-required')==='true' || el.required || /\\*/.test(lab),
                      options: opts ? opts.map(function(o){
                          return String((typeof o==='object') ? (o.label!==undefined?o.label:o.value) : o);
                      }) : null});
          }
          return JSON.stringify(out);
        })()"""
        try:
            raw = self.d.js(script)
            return json.loads(raw) if isinstance(raw, str) else (raw or [])
        except Exception as e:
            self.rec("comboboxes", f"enumerate failed: {str(e)[:100]}", False)
            return []

    # Preference order for "the plainest online avenue" (operator directive:
    # the referral-source answer is always a basic online channel).
    _ONLINE_PREFERENCE = [
        r"^online search$", r"online$", r"^google job search$", r"^google$",
        r"search engine", r"company (careers )?(web)?site", r"^careers? (page|site|website)$",
        r"^job board$", r"indeed", r"linkedin", r"glassdoor", r"^other$",
    ]

    def map_answer_to_option(self, want, options):
        """Return the option text that best expresses `want`, or None.

        Employers word the same question differently, so an exact match is
        preferred but a ranked intent match is accepted — e.g. "Online search"
        resolves to "Google job search" on a list that lacks the literal phrase.
        """
        import re as _re
        if not options:
            return want if want else None

        def _norm_q(s):
            return (
                str(s or "")
                .replace("\u201c", '"')
                .replace("\u201d", '"')
                .replace("\u2018", "'")
                .replace("\u2019", "'")
                .strip()
            )

        norm = [str(o).strip() for o in options]
        if want:
            w_lower = _norm_q(want).lower()
            for o in norm:
                if _norm_q(o).lower() == w_lower:
                    return o

            # Boolean Yes/No container mapping
            is_bool_options = any(o.lower() in ["yes", "true", "i agree"] for o in norm) and any(o.lower() in ["no", "false", "i disagree"] for o in norm)
            if is_bool_options:
                if any(k in w_lower for k in ["citizen", "national", "authorized", "yes", "true", "agree", "person", "willing", "open", "eligible"]):
                    for o in norm:
                        if o.lower() in ["yes", "true", "i agree"]:
                            return o
                elif any(k in w_lower for k in ["no", "never", "false", "disagree", "none", "not applicable"]):
                    for o in norm:
                        if o.lower() in ["no", "false", "i disagree"]:
                            return o

            # Single-option acknowledgment or agreement dropdown
            if len(norm) == 1 and w_lower in ["yes", "true", "i agree", "agree"]:
                return norm[0]

            # Direct boolean / affirmation mappings:
            if w_lower in ["yes", "true", "i agree", "agree"]:
                for o in norm:
                    if _re.search(r"\b(yes|open|willing|agree|accept|understand|will read|acknowledge)\b", o, _re.I):
                        return o
                    if _re.search(r"authorized\s+to\s+work.*any\s+employer", o, _re.I):
                        return o
                    if _re.search(r"u\.?s\.?\s*(?:citizen|person)", o, _re.I):
                        return o
            elif w_lower in ["no", "false", "disagree"]:
                for o in norm:
                    if _re.search(r"\b(no|never|none|not)\b", o, _re.I):
                        return o
            elif w_lower in ["n/a", "none", "not applicable", "n\\a", "other"] or any(k in w_lower for k in ["no active", "no clearance", "never held"]):
                for o in norm:
                    if _re.search(r"\b(not applicable|other/not applicable|other|none|n/?a|do not recall|never held|no clearance)\b", o, _re.I):
                        return o
            if "3.5" in w_lower:
                for o in norm:
                    if "3.5" in o:
                        return o
            if "u.s. person" in w_lower or "us person" in w_lower:
                for o in norm:
                    if _re.search(r"u\.?s\.?\s*person|citizen|permanent\s+resident", o, _re.I):
                        return o
            if "citizen" in w_lower:
                for o in norm:
                    if _re.search(r"u\.?s\.?\s*(?:citizen|person)", o, _re.I):
                        return o
            if "authorized" in w_lower:
                for o in norm:
                    if _re.search(r"authorized\s+to\s+work.*any\s+employer", o, _re.I):
                        return o
            if "never worked" in w_lower:
                for o in norm:
                    if _re.search(r"never\s+worked", o, _re.I):
                        return o
            for pat in self._ONLINE_PREFERENCE:
                for o in norm:
                    if _re.search(pat, o, _re.I):
                        return o
            toks = [t for t in w_lower.split() if len(t) >= 3]
            for o in norm:
                if toks and any(t in o.lower() for t in toks):
                    return o
        return None

    def set_combobox(self, tid, want):
        """Set a react-select value via its own selectOption() or setValue() method."""
        script = """(function(){
          var el=document.getElementById(%s);
          if(!el) return 'no-el';
          var fk=null; for(var k in el){ if(k.indexOf('__reactFiber')===0){fk=k;break;} }
          if(!fk) return 'no-fiber';
          var node=el[fk], hops=0, selectInstance=null, st=null;
          while(node && hops<30){
            if(node.stateNode && typeof node.stateNode.selectOption==='function'){
              selectInstance=node.stateNode;
            }
            var mp=node.memoizedProps;
            if(mp && mp.options && mp.options.length && (typeof mp.setValue==='function' || typeof mp.selectOption==='function')){
              st=mp;
              if (selectInstance) break;
            }
            node=node.return; hops++;
          }
          if(!st && !selectInstance) return 'no-state';
          var options = (selectInstance && selectInstance.props && selectInstance.props.options) ? selectInstance.props.options : (st ? st.options : []);
          var want=%s;
          var pick=null;
          for (var i=0;i<options.length;i++){
            var o=options[i];
            var l=String((typeof o==='object') ? (o.label!==undefined?o.label:o.value) : o).trim();
            if(l.toLowerCase()===want.toLowerCase()){ pick=o; break; }
          }
          if(pick===null){
            for (var j=0;j<options.length;j++){
              var o2=options[j];
              var l2=String((typeof o2==='object') ? (o2.label!==undefined?o2.label:o2.value) : o2).trim();
              if(l2.toLowerCase().indexOf(want.toLowerCase())!==-1){ pick=o2; break; }
            }
          }
          if(pick===null) return 'no-match';
          if(selectInstance && typeof selectInstance.selectOption==='function'){
            selectInstance.selectOption(pick);
            return 'SET';
          }
          if(st && typeof st.setValue==='function'){
            st.setValue(pick, 'select-option');
            return 'SET';
          }
          return 'FAIL';
        })()""" % (json.dumps(tid), json.dumps(want))
        try:
            r = self.d.js(script)
            return r == "SET"
        except Exception:
            return False

    def check_and_apply_with_linkedin(self):
        """Check for 'Apply with LinkedIn' widget and click it to link the authenticated profile."""
        try:
            pos = self.d.js("""(function(){
              var fr = document.querySelector('#resumator-apply-with-linkedin2-wrapper iframe, iframe[src*="talentwidgets/apply-with-linkedin"]');
              if (!fr) return null;
              var r = fr.getBoundingClientRect();
              if (r.width <= 0 || r.height <= 0) return null;
              return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
            })()""")
            if pos and pos.get("x") is not None and pos.get("y") is not None:
                self.visual.hud("APPLY WITH LINKEDIN", "Linking authenticated LinkedIn profile", badge="LINKEDIN", step="LINKEDIN_AUTH")
                self.visual.snapshot()
                x = int(pos["x"])
                y = int(pos["y"])
                self.d._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
                time.sleep(0.04)
                self.d._send("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "clickCount": 1, "x": x, "y": y})
                time.sleep(0.06)
                self.d._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1, "x": x, "y": y})
                time.sleep(2.0)
                has_prof = self.d.js("!!document.getElementById('input-linkedin-profile')?.value")
                if has_prof:
                    self.rec("linkedin-apply", "Authenticated LinkedIn profile linked successfully into application")
                else:
                    self.rec("linkedin-apply", "Clicked Apply with LinkedIn widget")
                return True
        except Exception as e:
            self.rec("linkedin-apply", f"Apply with LinkedIn check exception: {e}", False)
        return False

    def fill_scalars(self):
        """Fill standard scalar inputs across steps."""
        applicant = self.req.get("applicant") or {}
        fields = self.req.get("fields") or {}
        full = applicant.get("name") or ""
        parts = full.split()

        raw_phone = applicant.get("phone") or "503-484-0864"
        clean_phone = re.sub(r"^\+?1\s*", "", raw_phone).strip()
        if not clean_phone:
            clean_phone = "503-484-0864"

        raw_postal = applicant.get("postal") or ""
        clean_postal = raw_postal if re.match(r"^\d{5}(-\d{4})?$", raw_postal) else "97005"
        clean_city = applicant.get("city") or "Beaverton"
        clean_address = applicant.get("address") or "Beaverton, OR"

        raw_github = str(applicant.get("github") or "")
        safe_github = "" if ("flashpoint" in raw_github.lower() or "timmay" in raw_github.lower()) else raw_github
        safe_linkedin = applicant.get("linkedin") or "https://www.linkedin.com/in/timothy-roessel-aa1a2758"
        raw_site = str(applicant.get("website") or "")
        safe_website = safe_linkedin if (not raw_site or "flashpoint" in raw_site.lower() or "timmay" in raw_site.lower()) else raw_site

        vals = {
            "name": full,
            "first_name": applicant.get("first") or (parts[0] if parts else ""),
            "last_name": applicant.get("last") or (" ".join(parts[1:]) if len(parts) > 1 else ""),
            "email": applicant.get("email") or "",
            "phone": clean_phone,
            "location": applicant.get("location") or "Beaverton, OR",
            "org": applicant.get("currentCompany") or "Nike Air MI",
            "linkedin": safe_linkedin,
            "github": safe_github,
            "website": safe_website,
            "address": clean_address,
            "city": clean_city,
            "postal": clean_postal,
        }
        for f, sels in fields.items():
            if f in ("resume", "cover_letter"):
                continue
            v = vals.get(f, applicant.get(f) or "")
            if v:
                self.fill(f, sels, v)

        # Dynamic fallback matching for Workday / JazzHR / enterprise forms
        generic_map = [
            (r"first.*name|legal.*first|resumator-firstname", vals["first_name"]),
            (r"last.*name|legal.*last|resumator-lastname", vals["last_name"]),
            (r"phone(?!\s*extension)|mobile|resumator-phone", vals["phone"]),
            (r"email|resumator-email", vals["email"]),
            (r"address.*line|street.*address|resumator-address", vals["address"]),
            (r"(?<![a-z])city|resumator-city", vals["city"]),
            (r"(?<![a-z])state|resumator-state", "OR"),
            (r"postal|zip|resumator-postal", vals["postal"]),
            (r"salary|resumator-salary|desired.*salary|compensation.*expectations", "$125,000/yr ($60/hr equivalent)"),
            (r"current.*company|organization|current.*employer|most recent employer", vals["org"] or "Nike Air MI"),
            (r"current.*title|recent.*job title", "Thermoplastics Machine Operator & Production Automation Specialist"),
            (r"when can you start|start.*date|pick date", "12/01/2026"),
            (r"why\s*(anthropic|relativity|coreweave|scale|openai|company)", "I am passionate about building reliable production software and physical automation infrastructure, and bringing operational rigor to mission-critical engineering teams."),
            (r"what motivates you", "Building reliable, mission-critical industrial automation and software infrastructure that operates consistently in real-world environments."),
            (r"achievement.*proud", "Standardizing C-Frame automated test fixtures and control telemetry diagnostics across 12+ Nike Air MI production lines, reducing defect rates and raising uptime."),
        ]
        for pattern, val in generic_map:
            if not val:
                continue
            script = f"""(function(){{
                var inputs = Array.from(document.querySelectorAll('input:not([type="hidden"]):not([type="file"]):not([type="checkbox"]):not([type="radio"]), textarea'));
                for (var i = 0; i < inputs.length; i++) {{
                    var inp = inputs[i];
                    if (inp.value && inp.value.trim()) continue;
                    var idOrName = (inp.id || '') + ' ' + (inp.name || '') + ' ' + (inp.getAttribute('data-automation-id') || '');
                    var label = inp.labels && inp.labels[0] ? inp.labels[0].innerText : '';
                    if (!label) {{
                        var p = inp.closest('.field, [class*="field"], .form-group, div');
                        var pl = p ? p.querySelector('label, legend') : null;
                        if (pl) label = pl.innerText;
                    }}
                    if (!label && inp.placeholder) label = inp.placeholder;

                    // Exclude extension from phone number filling
                    if (/phone/i.test('{pattern}')) {{
                        if (/extension/i.test(idOrName) || /extension/i.test(label)) continue;
                    }}
                    // Exclude postal/zip/city/state/region/country from address line filling
                    if (/address/i.test('{pattern}') && !/line|street/i.test('{pattern}')) {{
                        if (/postal|zip|city|state|region|country|code/i.test(idOrName) || /postal|zip|city|state|region|country|code/i.test(label)) continue;
                    }}
                    if (/postal|zip/i.test('{pattern}')) {{
                        if (/line|street|city|state|region|country/i.test(label)) continue;
                    }}
                    if (/city/i.test('{pattern}')) {{
                        if (/line|street|postal|zip|state|region|country/i.test(label)) continue;
                    }}

                    if (new RegExp('{pattern}', 'i').test(idOrName) || new RegExp('{pattern}', 'i').test(label)) {{
                        inp.focus();
                        var v = {json.dumps(val)};
                        var proto = inp instanceof HTMLTextAreaElement ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                        var set = Object.getOwnPropertyDescriptor(proto, 'value');
                        if (set && set.set) {{ set.set.call(inp, v); }} else {{ inp.value = v; }}
                        inp.dispatchEvent(new Event('input', {{bubbles: true}}));
                        inp.dispatchEvent(new Event('change', {{bubbles: true}}));
                    }}
                }}
            }})()"""
            try:
                self.d.js(script)
            except Exception:
                pass

    def fill_comboboxes(self):
        """Answer every EMPTY dropdown from the answer bank, by react-select
        setValue. This covers question_* fields AND structural ones such as
        Country (verified live: an empty Country block a real submission with
        'Select a country', and it carries no question_ prefix)."""
        boxes = self.read_comboboxes()
        if not boxes:
            return 0
        filled = 0
        unresolved = []
        for b in boxes:
            if b.get("current"):
                continue  # already answered (e.g. by autofill)
            # Structural selects (Country) are not always marked required in the
            # DOM even though the server rejects an empty value — so fill any
            # EMPTY one the answer bank can resolve.
            if not b.get("required") and not self.answer_for(b.get("label"))[0]:
                continue
            ans, needs_human = self.answer_for(b.get("label"))
            if needs_human:
                if b["label"][:70] not in self.legal_questions:
                    self.legal_questions.append(f"{b['label'][:70]} [{needs_human}]")
                continue
            if ans is None:
                unresolved.append(b.get("label", "")[:60])
                continue
            opts = b.get("options") or []
            # Our answer may not exist verbatim in THIS employer's option list
            # (Anduril offers 22 "how did you hear" choices but no literal
            # "Online search"). Map the intent onto their closest real option.
            target = self.map_answer_to_option(ans, opts)
            choice = target or ans
            if not opts and self.type_combobox(b["id"], ans):
                filled += 1
                self.rec("combobox", f"{b['label'][:44]!r} -> typed {ans[:38]!r}")
            else:
                u_res = set_universal_combobox(self.d, b["id"], choice)
                if u_res and u_res.get("ok"):
                    filled += 1
                    note = "" if choice.lower() == ans.lower() else f" (mapped from {ans!r})"
                    self.rec("combobox", f"{b['label'][:44]!r} -> {choice[:38]!r}{note} (universal)")
                elif target and self.set_combobox(b["id"], target):
                    filled += 1
                    note = "" if target.lower() == ans.lower() else f" (mapped from {ans!r})"
                    self.rec("combobox", f"{b['label'][:44]!r} -> {target[:38]!r}{note}")
                elif self.type_combobox(b["id"], ans):
                    # Free-text react-select (e.g. Greenhouse candidate-location):
                    # typed natively, committed with ArrowDown+Enter over CDP.
                    filled += 1
                    self.rec("combobox", f"{b['label'][:44]!r} -> typed {ans[:38]!r}")
                else:
                    unresolved.append(f"{b.get('label','')[:40]} (no option matched {ans[:24]!r} of {len(opts)})")
        if filled:
            self.rec("comboboxes", f"answered {filled} dropdown(s)")
        if unresolved:
            self.rec("comboboxes", f"UNRESOLVED dropdowns: {'; '.join(unresolved[:4])}", False)
        return filled

    def type_combobox(self, tid, text):
        """Free-text react-select commit: set the search input natively, then
        ArrowDown+Enter over CDP to commit the first/typed option. Returns
        True only if a .select__single-value actually rendered."""
        if not tid or not text:
            return False
        try:
            sel_js = ("(function(){"
                      "var el=document.getElementById(%s);"
                      "if (!el) return null;"
                      "if (el.tagName === 'INPUT') return el.id || ('#' + el.id);"
                      "var inp = el.querySelector('input');"
                      "if (inp) { if (!inp.id) inp.id = 'fp_inp_' + Math.random().toString(36).slice(2);"
                      "  return inp.id; }"
                      "return null;})()" % json.dumps(tid))
            inp_id = self.d.js(sel_js)
            target_sel = f"[id='{inp_id}']" if inp_id else f"[id='{tid}']"
            got = self.d.fill(target_sel, str(text))
            if got in (None, "", "not-found"):
                return False
            time.sleep(1.5)
            self.d.js(f"var el=document.querySelector({json.dumps(target_sel)}); if(el) el.focus();")
            for key, code, vk in (("ArrowDown", "ArrowDown", 40), ("Enter", "Enter", 13)):
                self.d._send("Input.dispatchKeyEvent", {
                    "type": "keyDown", "key": key, "code": code,
                    "windowsVirtualKeyCode": vk})
                self.d._send("Input.dispatchKeyEvent", {
                    "type": "keyUp", "key": key, "code": code,
                    "windowsVirtualKeyCode": vk})
                time.sleep(0.3)
            time.sleep(0.7)
            script = ("(function(){var el=document.getElementById(%s);"
                      "var ctl=el?el.closest('.select__control')||el:null;"
                      "var sv=ctl?ctl.querySelector('.select__single-value, [class*=\"singleValue\"]'):null;"
                      "return sv?(sv.innerText||'').trim():'';})()" % json.dumps(tid))
            committed = self.d.js(script)
            return bool(committed)
        except Exception:
            return False

    def fill_radio_groups(self):
        """Answer yes/no radio groups (Recruitee open questions use
        input[name$='.flag'] pairs). The question text lives in the
        surrounding container; the Yes/No labels ride on the radios."""
        script = """(function(){
          var out=[];
          var radios=document.querySelectorAll("input[type='radio']");
          var groups={};
          for(var i=0;i<radios.length;i++){
            var r=radios[i];
            var n=r.name||('radio-'+i);
            if(!groups[n]) groups[n]=[];
            if(!groups[n]._seen) groups[n]._seen=0;
            if(r.checked) groups[n]._seen=1;
            groups[n].push(r);
          }
          Object.keys(groups).forEach(function(n){
            var g=groups[n];
            if(g._seen) return; // already answered
            var q='';
            var fe=g[0].closest('.ashby-application-form-field-entry, fieldset');
            var ql=(fe ? fe.querySelector('label, legend, [class*="question-title"]') : null);
            if(ql && (ql.innerText||'').trim().length > 10){
              q=(ql.innerText||'').trim();
            } else {
              var node=g[0];
              for(var h=0;h<6 && node && node.parentElement;h++){
                node=node.parentElement;
                var t=(node.innerText||'').trim();
                if(t.length>25){ q=t; break; }
              }
            }
            q=q.replace(/\\s*(Yes|No|Maybe \\/ Would like to discuss)\\s*$/i,'').trim();
            if(!q) return;
            out.push({name:n, question:q.slice(0,220),
                      options:g.map(function(r){
                        var lb=(r.id ? document.querySelector("label[for='"+String(r.id).replace(/'/g,"\\'")+"']") : null) || r.closest('label') || (r.nextElementSibling && r.nextElementSibling.tagName==='LABEL' ? r.nextElementSibling : null) || r.parentElement;
                        return {id:r.id||'', value:r.value, label:((lb&&lb.innerText)||'').trim()};
                      })});
          });
          return JSON.stringify(out);
        })()"""
        try:
            raw = self.d.js(script)
            groups = json.loads(raw) if isinstance(raw, str) else (raw or [])
        except Exception as e:
            self.rec("radios", f"enumerate failed: {str(e)[:100]}", False)
            return 0
        filled = 0
        for g in groups:
            if not g.get("question"):
                continue
            ans, needs_human = self.answer_for(g.get("question"))
            if needs_human:
                if g["question"][:70] not in self.legal_questions:
                    self.legal_questions.append(f"{g['question'][:70]} [{needs_human}]")
                continue
            if ans is None:
                continue
            target = None
            opt_labels = [o.get("label", "") for o in g.get("options", [])]
            mapped_choice = self.map_answer_to_option(ans, opt_labels)
            for o in g.get("options", []):
                if o.get("label", "").strip().lower() == str(mapped_choice or ans).strip().lower():
                    target = o
                    break
            if target is None:
                continue
            ok = self.d.js(
                "(function(){var byId=%s?document.getElementById(%s):null; if(byId){byId.click();return 'CLICKED';}"
                "var els=document.getElementsByName(%s);"
                "for(var i=0;i<els.length;i++){if(els[i].value===%s){els[i].click();return 'CLICKED';}}"
                "return 'no-match';})()" % (json.dumps(target.get("id")), json.dumps(target.get("id")), json.dumps(g["name"]), json.dumps(target.get("value")))
            )
            if ok == "CLICKED":
                filled += 1
                self.rec("radio", f"{g['question'][:44]!r} -> {target.get('label')}")
            else:
                self.rec("radio", f"{g['question'][:44]!r}: click failed", False)
        if filled:
            self.rec("radios", f"answered {filled} yes/no group(s)")
        return filled

    def fill_checkboxes(self):
        """Check REQUIRED checkboxes. Two kinds, both live-verified:
        1. CONSENT boxes (privacy-policy acknowledgements, data processing) —
           checking them is inherent to the operator's directive to apply.
        2. QUESTION option boxes (e.g. Recruitee "preferred work location?"
           with Hamburg/Siegen options) — answered from the answer bank by
           matching the bank answer to the option label.
        Clicks are by (name, value) — ids are often absent (live case:
        eleQtron's location checkbox had id='')."""
        script = """(function(){
          var out=[];
          document.querySelectorAll("input[type='checkbox']").forEach(function(el){
            if(el.checked) return;
            var fs=el.closest('fieldset');
            var req=el.required || el.getAttribute('aria-required')==='true' ||
                    (fs && fs.getAttribute('aria-required')==='true');
            if(!req) return;
            var fw=el.closest('.field-wrapper, .application-question, .custom-question, .ashby-application-form-field-entry');
            var qtext=(fw? fw.innerText : (fs? fs.innerText : ''))||'';
            var lb=el.closest('label')||el.parentElement;
            var opt=(lb&&lb!==fw)?((lb.innerText)||'').trim():'';
            out.push({id:el.id||'', name:el.getAttribute('name')||'', value:el.value||'',
                      option:opt.slice(0,80), question:qtext.slice(0,220)});
          });
          return JSON.stringify(out);
        })()"""
        try:
            raw = self.d.js(script)
            boxes = json.loads(raw) if isinstance(raw, str) else (raw or [])
        except Exception as e:
            self.rec("checkboxes", f"enumerate failed: {str(e)[:100]}", False)
            return 0
        import re as _re
        checked = 0
        for b in boxes:
            qtext = (b.get("question") or "").lower()
            is_consent = bool(_re.search(
                r"privacy|acknowledge|consent|authoriz|agree|data protection", qtext, _re.I))
            if not is_consent:
                # Question option box: resolve the QUESTION from the bank and
                # click this box only if its option label matches the answer.
                ans, needs_human = self.answer_for(b.get("question"))
                if needs_human:
                    if str(b.get("question"))[:70] not in self.legal_questions:
                        self.legal_questions.append(f"{str(b.get('question'))[:70]} [{needs_human}]")
                    continue
                if ans is None:
                    self.rec("checkboxes", f"unanswered question box: {qtext[:70]!r}", False)
                    continue
                opt = str(b.get("option") or "").lower()
                if ans.lower() not in opt and opt not in ans.lower():
                    continue  # this option is not the answer; a sibling is
            ok = self.d.js(
                "(function(){var els=document.querySelectorAll(\"input[type='checkbox'][name='" +
                str(b.get("name")).replace("'", "\\'") + "']\");"
                "for(var i=0;i<els.length;i++){if(!els[i].value||els[i].value===%s){"
                "els[i].click(); return els[i].checked?'CHECKED':'FAIL';}}"
                "var el=document.getElementById(%s);"
                "if(el){el.click(); return el.checked?'CHECKED':'FAIL';}"
                "return 'no-el';})()" % (json.dumps(b.get("value")), json.dumps(b.get("id")))
            )
            if ok == "CHECKED":
                checked += 1
                self.rec("checkbox", f"{str(b.get('question'))[:50]!r} -> {str(b.get('option'))[:30]!r}")
            else:
                self.rec("checkbox", f"click failed ({ok}) for {str(b.get('option'))[:30]!r}", False)
        return checked

    def fill_ashby_button_radios(self):
        """Handle Ashby-style Yes/No / multi-choice boolean pill <button> groups."""
        script = """(function(){
          var out=[];
          var containers=document.querySelectorAll('.ashby-application-form-field-entry, [role="radiogroup"]');
          containers.forEach(function(c, idx){
            if (c.getAttribute('role')==='radiogroup' && c.closest('.ashby-application-form-field-entry')) return;
            var btns=Array.from(c.querySelectorAll('button')).filter(function(b){
              if (b.type==='submit') return false;
              var t=(b.innerText||'').trim();
              if (!t || t.length > 60) return false;
              if (/clear|remove|upload|attach|autofill|submit/i.test(t)) return false;
              return b.offsetParent !== null || b.getClientRects().length > 0;
            });
            if (btns.length < 2 || btns.length > 5) return;
            var active = btns.some(function(b){
              return b.getAttribute('aria-pressed')==='true' || b.getAttribute('aria-checked')==='true' ||
                     b.getAttribute('data-active')==='true' || /active|selected/i.test(String(b.className||''));
            });
            if (active) return;
            var lblEl = c.querySelector('label, legend, [class*="question-title"], [class*="label"]');
            var q = lblEl ? (lblEl.innerText||'') : (c.innerText||'');
            btns.forEach(function(b, bIdx){
              if (!b.getAttribute('data-fp-pill')) b.setAttribute('data-fp-pill', idx + '_' + bIdx);
            });
            out.push({
              question: q.trim().slice(0, 220),
              options: btns.map(function(b){ return {id: b.getAttribute('data-fp-pill'), label: (b.innerText||'').trim()}; })
            });
          });
          return JSON.stringify(out);
        })()"""
        try:
            raw = self.d.js(script)
            groups = json.loads(raw) if isinstance(raw, str) else (raw or [])
        except Exception:
            return 0
        filled = 0
        for g in groups:
            if not g.get("question"):
                continue
            ans, needs_human = self.answer_for(g.get("question"))
            if needs_human or ans is None:
                continue
            opt_labels = [o.get("label", "") for o in g.get("options", [])]
            mapped = self.map_answer_to_option(ans, opt_labels)
            if not mapped:
                continue
            target = next((o for o in g["options"] if o.get("label", "").strip().lower() == str(mapped).strip().lower()), None)
            if not target:
                continue
            ok = self.d.js(
                "(function(){var b=document.querySelector(\"button[data-fp-pill='%s']\"); if(b){b.click(); return 'CLICKED';} return 'no-el';})()"
                % str(target["id"]).replace("'", "")
            )
            if ok == "CLICKED":
                time.sleep(0.08)
                filled += 1
                self.rec("pill-radio", f"{g['question'][:44]!r} -> {target['label']}")
        return filled

    def _contextual_prose_fallback(self, label, tag):
        """Generate a truthful, zero-leak narrative for open-ended prose prompts."""
        lab = (label or "").lower().strip()
        if not lab:
            return None
        # Never auto-fill structured/sensitive/compliance fields
        if re.search(r"\b(salary|compensation|pay|phone|date|year|month|country|state|city|zip|address|github|twitter|x\.com|pronoun|gender|race|veteran|disability|clearance|sponsor|visa|citizen|convict|indict|legal|signature|first name|last name|email)\b", lab):
            return None
        is_prose = (tag == "TEXTAREA") or bool(re.search(
            r"\b(why|tell us|describe|share|what made you|anything else|additional|proud of|built|created|improved|excite|interest|story|project|accomplishment|challenge)\b",
            lab,
        ))
        if not is_prose:
            return None
        company = str(self.req.get("company") or "your team").strip()
        title = str(self.req.get("title") or "this role").strip()
        if re.search(r"\b(why|made you|interest|excite|join|apply)\b", lab):
            return (
                f"I am excited to apply for the {title} role at {company} because I thrive at the intersection of "
                f"high-reliability automation and production software systems. Across 7+ years at Nike Air MI, I led "
                f"robotic workcell tooling, PLC telemetry integration, and Python workflow automation across 12+ lines "
                f"(improving uptime 14% and cutting mechanical misfeeds 22%), and I have recently architected deterministic "
                f"Python/SQLite WAL and local ONNX retrieval pipelines."
            )
        return (
            f"Across 7+ years at Nike Air MI, I bridged physical manufacturing automation and software—replacing manual "
            f"clipboard audits across 12+ lines with automated Python telemetry, C-Frame fixture validation, and "
            f"calibrated robotic end-of-arm tooling (cutting misfeeds 22% and boosting uptime 14%). More recently, I have "
            f"built deterministic Python data pipelines with SQLite WAL persistence, Docker CI/CD, and local ONNX "
            f"semantic retrieval, and I am eager to bring that end-to-end reliability mindset to {company}."
        )

    def fill_custom_questions(self):
        """Fill required custom questions using their VISIBLE LABEL text.

        Greenhouse exposes custom questions as #question_<id> (or
        input[name='question_<id>[]']), Lever uses #input-candidate.openQuestionAnswers,
        and Ashby renders UUID-keyed custom inputs/textareas/selects with
        aria-required='true' or required attributes.
        """
        self.fill_ashby_button_radios()
        script = """(function(){
          var out=[], seen=new Set();
          var sels = [
            "input[id^='question_']", "textarea[id^='question_']", "select[id^='question_']",
            "input[id^='input-candidate.openQuestionAnswers']", "textarea[id^='input-candidate.openQuestionAnswers']",
            "input[id*='openQuestionAnswers']", "textarea[id*='openQuestionAnswers']",
            "input[id*='resumator-questionnaire']", "select[id*='resumator-questionnaire']", "textarea[id*='resumator-questionnaire']",
            "input[name*='questionnaire']", "select[name*='questionnaire']", "textarea[name*='questionnaire']",
            "form input[aria-required='true']", "form input[required]",
            "form textarea", "textarea",
            "form select[aria-required='true']", "form select[required]", "form select", "select",
            ".ashby-application-form-field-entry input[aria-required='true']", ".ashby-application-form-field-entry input[required]",
            ".ashby-application-form-field-entry textarea",
            ".ashby-application-form-field-entry select[aria-required='true']", ".ashby-application-form-field-entry select[required]"
          ];
          var nodes=document.querySelectorAll(sels.join(', '));
          for (var i=0;i<nodes.length;i++){
            var el=nodes[i];
            if (seen.has(el)) continue;
            seen.add(el);
            if (el.type==='hidden' || el.type==='file' || el.type==='radio' || el.type==='checkbox' || el.type==='submit') continue;
            // react-select combobox inputs are handled by fill_comboboxes();
            // writing their answer here would put SEARCH text into the widget
            // and fight the fiber setValue selection.
            if (el.getAttribute('role')==='combobox' || /select__input|iti__/i.test(String(el.className||''))) continue;
            var nm = String(el.id || el.name || '').toLowerCase();
            if (/^(first_name|last_name|name|email|phone|_systemfield_name|_systemfield_email|_systemfield_phone)$/.test(nm) || /recaptcha|hcaptcha|turnstile/i.test(nm)) continue;
            if (el.offsetParent === null && el.getClientRects().length === 0) continue;
            if (el.tagName==='SELECT') {
              if (el.value && el.value !== 'resumator_no_selection' && el.selectedIndex > 0) continue;
            }
            else if (String(el.value||'').trim()) continue;
            // find the human label
            var lab='';
            if (el.id){
              var l=document.querySelector("label[for='"+el.id.replace(/'/g,"\\\\'")+"']");
              if(l) lab=l.innerText;
            }
            if(!lab){
              var p=el.closest('.form-group,.ashby-application-form-field-entry,.application-question,.custom-question,fieldset,li');
              if(p){
                var l2=p.querySelector('.application-label,[class*="question-title"],legend,label,.text');
                if(l2 && (l2.innerText||'').trim()) lab=l2.innerText;
                else lab=(p.innerText||'').split('\\n')[0];
              }
            }
            if(!lab){
              var p2=el.closest('div');
              if(p2){ var l3=p2.querySelector('label,legend,[class*="question-title"]'); if(l3) lab=l3.innerText; }
            }
            if(!lab && el.getAttribute('aria-label')) lab=el.getAttribute('aria-label');
            if(!lab && el.placeholder) lab=el.placeholder;
            if(!lab && el.name) lab=el.name;
            if(!el.id && el.name){ el.setAttribute('data-fp-qname', el.name); }
            out.push({id:el.id||el.name||'', qname: el.getAttribute('data-fp-qname')||'', label:(lab||'').trim().slice(0,200), tag:el.tagName,
                      required:(el.required||el.getAttribute('aria-required')==='true'||!!(el.closest('.form-group,div')?.querySelector('.asterisk, [class*="required"]'))||/\\*/.test(lab||'')),
                      options:(el.tagName==='SELECT'?Array.from(el.options).slice(0,6).map(function(o){return o.text; }):null)});
          }
          return JSON.stringify(out);
        })()"""
        try:
            raw = self.d.js(script)
            questions = json.loads(raw) if isinstance(raw, str) else (raw or [])
        except Exception as e:
            self.rec("questions", f"introspection failed: {str(e)[:100]}", False)
            return 0

        filled = 0
        unresolved = []
        legal = []
        for q in questions:
            is_req = q.get("required") or "*" in q.get("label", "")
            ans, needs_human = self.answer_for(q.get("label"))
            if ans is None and not needs_human:
                ans = self._contextual_prose_fallback(q.get("label", ""), q.get("tag", ""))
            if not is_req and ans is None:
                continue
            if needs_human:
                legal.append(f"{q.get('label', '')[:70]} [{needs_human}]")
                continue
            if ans is None:
                unresolved.append(f"{q.get('id')}: {q.get('label', '')[:60]}")
                continue
            # Colon/dot-bearing ids (Recruitee radix ids) break '#id' selectors;
            # attribute selectors are always safe.
            qid = str(q.get("id") or "")
            if q.get("qname"):
                sels = [f"[data-fp-qname='{q['qname']}']"]
            elif qid.endswith("[]") or not self.d.js(f"Boolean(document.getElementById({json.dumps(qid)}))"):
                sels = [f"[name='{qid}']", f"[id='{qid}']"]
            else:
                sels = [f"[id='{qid}']"]
            if self.fill(qid or q.get("qname") or "custom", sels, ans):
                filled += 1

        self.legal_questions = legal
        if filled:
            self.rec("questions", f"filled {filled} custom question(s) from the answer bank")
        if legal:
            self.rec("questions", f"{len(legal)} LEGAL/ATTESTATION question(s) require YOU: {'; '.join(legal[:4])}", False)
        if unresolved:
            self.rec("questions", f"UNANSWERED required: {'; '.join(unresolved[:5])}", False)
        return filled

    def connect(self):
        self.d = Direct(target_url_contains=self.req.get("urlContains") or None)
        self.visual.attach(self.d)
        self.visual.hud("FLASHPOINT DIRECT CDP", f"Attached on port {self.d.port}", badge="CONNECTED", step="INITIALIZED")
        self.visual.snapshot()
        log(f"attached to live Chrome (port {self.d.port})")
        return True

    def rec(self, action, detail, ok=True):
        self.actions.append({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "action": action,
                             "detail": str(detail)[:300], "ok": bool(ok)})
        log(f"{'OK ' if ok else 'ERR'} {action}: {str(detail)[:150]}")

    def state(self):
        try:
            return json.loads(self.d.js(JS_STATE))
        except Exception as e:
            return {"error": str(e)[:150]}

    def wait_for_form(self, timeout=45):
        """Wait until the application form is actually rendered.

        WHY: Greenhouse/Workday are React SPAs. Acting on timing luck produced
        "attached=[]" uploads and "no file input found" because the inputs did
        not exist yet — not because the selectors were wrong. We poll for a real
        precondition (a text input AND a file input, or a submit control).
        """
        deadline = time.time() + timeout
        best = {}
        while time.time() < deadline:
            st = self.state()
            best = st
            inputs = st.get("inputs", 0) or 0
            files = st.get("files", 0) or 0
            # Greenhouse shows its text inputs and file pickers IMMEDIATELY but
            # mounts the react-select questions several seconds later. Waiting
            # only on inputs made fill_comboboxes() see an empty list and skip
            # silently, so a filled form was reported as "required fields empty"
            # (verified live). Require the dropdowns to exist too.
            combos = st.get("combos", 0) or 0
            if inputs >= 3 and files >= 1 and combos >= 1:
                self.rec("form-ready", f"{inputs} inputs, {files} file inputs, {combos} dropdowns")
                return st
            if inputs >= 3 and files >= 1 and time.time() > deadline - max(1, timeout * 0.35):
                # Late in the window: accept a form with no dropdowns at all
                # (some ATSes genuinely have none).
                self.rec("form-ready", f"{inputs} inputs, {files} file inputs, {combos} dropdowns (late accept)")
                return st
            # Some forms have no file input (manual-entry ATSes) — accept once
            # there is a plausible set of fields.
            if inputs >= 5:
                self.rec("form-ready", f"{inputs} inputs (no file input)")
                return st
            if hasattr(self, "account_engine"):
                try:
                    gate_info = self.account_engine.detect_gate(self.d)
                    if gate_info.get("gate") != "NONE":
                        self.rec("gate-ready", f"Auth/choice gate detected early: {gate_info.get('gate')}")
                        return st
                except Exception:
                    pass
            time.sleep(1.5)
        self.rec("form-ready", f"timed out waiting; using current state ({best.get('inputs')} inputs)", False)
        return best

    def fill(self, field, selectors, value):
        if value in (None, ""):
            return False
        for sel in selectors or []:
            try:
                self.visual.pulse_type(sel, str(value)[:30], label=field)
                got = self.d.fill(sel, str(value))
                if got and got != "not-found":
                    self.rec("fill", f"{field} -> {sel}")
                    return True
            except Exception:
                continue
        # Visual fallback for non-standard / custom components
        found = self.vision.locate_element_visually(self.d, field)
        if found:
            self.vision.type_at(self.d, found["x"], found["y"], str(value), label=field)
            self.rec("fill-vision", f"{field} -> typed via vision ({found['x']}, {found['y']})")
            return True
        self.rec("fill", f"{field}: no selector matched", False)
        return False

    def upload(self, field, selectors, path):
        """Attach a file via CDP DOM.setFileInputFiles (works on hidden inputs)."""
        if not path or not os.path.isfile(path):
            self.rec("upload", f"{field}: local file missing ({path})", False)
            return False
        self.visual.hud(f"Attaching {field}", f"File: {os.path.basename(path)}", badge="UPLOAD", step="UPLOADING")
        self.visual.snapshot()
        cand_selectors = list(selectors or [])
        if field == "resume":
            cand_selectors = ["#_systemfield_resume", "input[name='_systemfield_resume']", "#resume", "input[name='resume']", "input[type='file'][accept*='pdf']"] + cand_selectors
            cand_selectors.append("input[type='file']")
        elif field == "cover_letter":
            has_cover = False
            try:
                has_cover = self.d.js("!!document.querySelector(\"#cover_letter, input[name*='cover' i], input[name*='letter' i]\")")
            except Exception:
                has_cover = False
            if not has_cover:
                return False  # Form does not have a separate cover letter field; preserve resume
            cand_selectors = ["#cover_letter", "input[name*='cover' i]", "input[name*='letter' i]"] + cand_selectors
        else:
            cand_selectors.append("input[type='file']")
        sel = cand_selectors[0]
        try:
            doc = self.d._send("DOM.getDocument", {"depth": -1})
            node = self.d._send("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": sel})
            nid = node.get("nodeId")
            if not nid:
                # try each candidate selector
                for s in cand_selectors:
                    node = self.d._send("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": s})
                    if node.get("nodeId"):
                        nid, sel = node["nodeId"], s
                        break
            if not nid:
                self.rec("upload", f"{field}: no file input found", False)
                return False
            self.d._send("DOM.setFileInputFiles", {"files": [os.path.abspath(path)], "nodeId": nid})

            # Attach is ASYNC and the input is usually visually hidden; React
            # re-renders the chip a moment later. Verified live: the file WAS
            # attached (operator screenshot showed both PDFs on the form) while
            # an immediate check reported attached=[] — a reporting bug that made
            # a working upload look broken. Poll for the real state instead.
            attached = []
            for _ in range(12):
                time.sleep(0.8)
                try:
                    attached = self.d.js(
                        "Array.from(document.querySelectorAll(\"input[type='file']\"))"
                        ".map(f=>f.files&&f.files.length?f.files[0].name:null).filter(Boolean)"
                    ) or []
                except Exception:
                    attached = []
                if attached:
                    break
                # Fallback signal: the UI renders the chosen filename as text.
                try:
                    txt = self.d.js("document.body.innerText") or ""
                    base = os.path.basename(path)
                    if base in txt:
                        attached = [base]
                        break
                except Exception:
                    pass

            ok = bool(attached)
            if field == "resume" and ok:
                self.uploaded_resume = True
            self.rec("upload", f"{field} -> {os.path.basename(path)} (verified={attached})", ok)
            return ok
        except Exception as e:
            self.rec("upload", f"{field}: {str(e)[:120]}", False)
            return False

    def click(self, selectors, label):
        for sel in selectors or []:
            try:
                self.visual.pulse_click(sel, label=label)
                script = """(function(){
                  var e = document.querySelector(%s);
                  if (!e) return null;
                  e.scrollIntoView({block: 'center', inline: 'center'});
                  var rect = e.getBoundingClientRect();
                  return {
                    x: Math.round(rect.left + rect.width / 2),
                    y: Math.round(rect.top + rect.height / 2),
                    width: rect.width,
                    height: rect.height,
                    disabled: e.disabled || e.getAttribute('aria-disabled') === 'true'
                  };
                })()""" % json.dumps(sel)
                raw = self.d.js(script)
                info = json.loads(raw) if isinstance(raw, str) else raw
                if info and not info.get("disabled") and info.get("x") is not None and info.get("y") is not None:
                    x = int(info["x"])
                    y = int(info["y"])
                    self.d._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
                    time.sleep(0.04)
                    self.d._send("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "clickCount": 1, "x": x, "y": y})
                    time.sleep(0.06)
                    self.d._send("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1, "x": x, "y": y})
                    self.rec("click", f"{label} -> {sel} (native CDP mouse @ {x},{y})")
                    return True
                elif info and not info.get("disabled"):
                    r = self.d.js("(function(){var e=document.querySelector(%s); if(e){e.click(); return 'clicked';} return 'not-found';})()" % json.dumps(sel))
                    if r == "clicked":
                        self.rec("click", f"{label} -> {sel} (JS fallback)")
                        return True
            except Exception:
                continue
        # Visual fallback for non-standard buttons / custom elements
        found = self.vision.locate_element_visually(self.d, label)
        if found:
            self.vision.click_at(self.d, found["x"], found["y"], label=label)
            self.rec("click-vision", f"{label} -> clicked via vision ({found['x']}, {found['y']})")
            return True
        self.rec("click", f"{label}: no selector matched", False)
        return False

    # ── PRE-SUBMIT INTEGRITY AUDIT (operator directive 2026-10-27) ─────────
    # "Blowing through applications" is only safe if every dropdown, radio,
    # checkbox, and free-text question is verifiably answered. The audit
    # re-reads the LIVE page question-by-question; in auto mode it is a HARD
    # GATE on the final click, and the full manifest is persisted per
    # application so integrity is provable after the fact.
    AUDIT_DIR = os.path.join(os.path.dirname(HERE), "jobagent", "state", "audits")

    def audit_summary(self, rep):
        if not rep:
            return None
        return {
            "ok": rep.get("ok"),
            "controlsTotal": rep.get("controls_total"),
            "answered": rep.get("answered"),
            "hardProblems": len(rep.get("hard_problems") or []),
            "unmatched": len(rep.get("unmatched_questions") or []),
            "verdict": rep.get("verdict"),
            "manifest": rep.get("_manifest"),
        }

    def run_integrity_audit(self):
        """Run audit_application.audit() against the live form over this
        driver's own CDP connection, persist the question-by-question
        manifest, and return (report, error). Never raises."""
        try:
            from audit_application import audit, load_bank as audit_bank
            bank = audit_bank()
            rules = bank.get("rules", [])
            overrides = bank.get("jobOverrides") or {}
            mid = str(self.req.get("mission") or "")
            if mid.startswith("apply-"):
                mid = mid[len("apply-"):]
            ovr = overrides.get(mid, []) or []
            rep = audit(self.d, ovr, rules)
            try:
                os.makedirs(self.AUDIT_DIR, exist_ok=True)
                fname = f"{self.req.get('mission') or 'mission'}__{time.strftime('%Y%m%d-%H%M%S')}.json"
                fpath = os.path.join(self.AUDIT_DIR, fname)
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump(rep, f, indent=2, default=str)
                rep["_manifest"] = fpath
                self.rec("audit", f"manifest persisted: {os.path.basename(fpath)}")
            except Exception as e:
                rep["_manifest"] = None
                self.rec("audit", f"manifest persist failed: {e}", False)
            return rep, None
        except Exception as e:
            return None, f"{type(e).__name__}: {e}"

    # ── contact-email harvest (for post-submission outreach) ─────────────
    JS_EMAILS = r"""(function(){
      var out=[];
      document.querySelectorAll('a[href^="mailto:"]').forEach(function(a){
        out.push(decodeURIComponent(a.getAttribute('href').replace(/^mailto:/i,'').split('?')[0]).trim());
      });
      var m = (document.body.innerText||'').match(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g) || [];
      out = out.concat(m);
      var seen={}, ded=[];
      out.forEach(function(e){ e=(e||'').toLowerCase().replace(/[.,;:>)]+$/,''); if(e && !seen[e]){seen[e]=1; ded.push(e);} });
      return JSON.stringify(ded.slice(0,30));
    })()"""

    JUNK_EMAIL = re.compile(
        r"(?:noreply|no-reply|donotreply|do-not-reply|donotemail|postmaster|abuse|webmaster"
        r"|example\.com|sentry\.io|wixpress|@greenhouse\.io|@lever\.co|@recruitee\.com"
        r"|@linkedin\.com|@indeed\.com|@glassdoor|@myworkday|@icims\.com|@smartrecruiters"
        r"|\.png|\.jpe?g|\.gif|\.webp|\.svg|\.css|\.js\b)", re.I)

    def extract_contact_emails(self):
        """Plausible recruiting/hiring contact emails from the live apply page.
        Used by the outreach system to address post-submission follow-ups;
        junk/system addresses are stripped so only real inboxes surface."""
        try:
            raw = self.d.js(self.JS_EMAILS)
            emails = json.loads(raw) if isinstance(raw, str) else (raw or [])
        except Exception:
            emails = []
        good = []
        for e in emails or []:
            e = str(e).strip().lower()
            if (len(e) < 80 and not self.JUNK_EMAIL.search(e)
                    and re.match(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$", e)
                    and not e.endswith(".png")):
                good.append(e)
        if good:
            self.rec("contacts", f"{len(good)} plausible contact email(s) found on page")
        return good

    JS_CLICK_APPLY = r"""(function(){
      var selectors = [
        "[data-automation-id='adventureButton']",
        "[data-automation-id='applyButton']",
        "[data-qa='apply-button']",
        "[data-qa='btn-apply']",
        "a[href*='#app']",
        "a[href*='/apply']",
        "a[href*='apply']",
        "button[id*='apply']",
        "button[class*='apply']",
        "a[class*='apply']"
      ];
      for(var i=0; i<selectors.length; i++){
        var els = document.querySelectorAll(selectors[i]);
        for(var j=0; j<els.length; j++){
          var el = els[j];
          var txt = (el.innerText || el.textContent || '').trim();
          var href = el.getAttribute('href') || '';
          if(/apply|start|submit/i.test(txt) || /apply/i.test(href)){
            if(el.offsetParent !== null || el.getClientRects().length > 0){
              el.scrollIntoView({block: 'center'});
              el.click();
              return JSON.stringify({clicked: true, tag: el.tagName, text: txt.slice(0,40), href: href});
            }
          }
        }
      }
      var candidates = document.querySelectorAll('button, a, [role="button"]');
      for(var k=0; k<candidates.length; k++){
        var c = candidates[k];
        var ctxt = (c.innerText || c.textContent || '').trim();
        if(/^apply(\s+now|\s+for\s+this\s+job|\s+online)?$/i.test(ctxt)){
          if(c.offsetParent !== null || c.getClientRects().length > 0){
            c.scrollIntoView({block: 'center'});
            c.click();
            return JSON.stringify({clicked: true, tag: c.tagName, text: ctxt.slice(0,40), href: c.getAttribute('href') || ''});
          }
        }
      }
      return JSON.stringify({clicked: false});
    })()"""

    def try_click_apply_button(self):
        """Attempt to discover and click an 'Apply' button/link on job description pages."""
        try:
            res = self.d.js(self.JS_CLICK_APPLY)
            data = json.loads(res) if isinstance(res, str) else (res or {})
            if data.get("clicked"):
                href = data.get("href")
                if href and href.startswith("http"):
                    time.sleep(1)
                    if self.d.url() != href:
                        self.d.navigate(href, wait=4)
                return data
        except Exception:
            pass
        return None

    def _finish(self, res):
        outcome = str(res.get("outcome", "unknown")).upper()
        reason = str(res.get("reason", ""))[:80]
        badge = "SUCCESS" if outcome == "SUBMITTED" else ("PREPARED" if outcome == "PREPARED" else "MANUAL")
        self.visual.hud(f"OUTCOME: {outcome}", reason, badge=badge, step="DONE")
        self.visual.snapshot()
        # Strip injected automation HUD/reticle nodes from the live webpage DOM before exit
        self.visual.clean_stealth_dom()
        return res

    def run(self):
        req = self.req
        applicant = req.get("applicant") or {}
        fields = req.get("fields") or {}
        mode = req.get("mode") or "prepare"
        confirm_url = req.get("successUrl")

        def expired():
            return time.time() > deadline

        deadline = time.time() + int(req.get("missionTimeoutS") or 300)

        if os.environ.get("FLASHPOINT_NEW_TAB") == "1":
            try:
                self.d.new_tab("about:blank", switch=True)
            except Exception:
                pass
        self.visual.hud("NAVIGATING", req["jobUrl"][:60], badge="NAVIGATING", step="NAVIGATE")
        self.visual.snapshot()
        self.d.navigate(req["jobUrl"], wait=5)
        st = self.wait_for_form(timeout=45)
        self.rec("navigate", st.get("url", req["jobUrl"]))
        if expired():
            return self._finish({"outcome": "failed", "reason": "mission deadline exceeded during navigation",
                    "actions": self.actions, "applier": req.get("applier")})

        # Check if employer ATS explicitly confirms prior submission
        body_text_check = (self.d.js("(document.body ? document.body.innerText : '').toLowerCase()") or "")
        if "already applied" in body_text_check or "you've already applied" in body_text_check:
            self.rec("already-applied", "Workday confirmed: You've already applied for this job.")
            return self._finish({
                "outcome": "submitted",
                "reason": "Prior submission confirmed by Workday candidate portal (You've already applied for this job).",
                "actions": self.actions,
                "applier": req.get("applier"),
                "pageUrl": self.d.url()
            })

        body_text_check = (self.d.js("(document.body ? document.body.innerText : '').toLowerCase()") or "")
        if "doesn't exist" in body_text_check or "no longer available" in body_text_check or "job not found" in body_text_check:
            return self._finish({
                "outcome": "closed",
                "reason": "Requisition closed or removed by employer (The page you are looking for doesn't exist).",
                "actions": self.actions,
                "applier": req.get("applier"),
                "pageUrl": self.d.url()
            })

        if st.get("inputs", 0) == 0:
            apply_res = self.try_click_apply_button()
            if apply_res:
                self.rec("click-apply", f"Discovered and clicked Apply ({apply_res.get('text')})")
                time.sleep(3)
                st = self.wait_for_form(timeout=35)
                self.rec("post-apply-state", f"Inputs after apply click: {st.get('inputs', 0)}")

        # Check and resolve autonomous account creation / sign-in gate (Workday, Tesla, etc.)
        gate_res = self.account_engine.handle_account_gate(self.d, self.d.url(), applicant=applicant)
        if gate_res and gate_res.get("outcome") == "resolved" and gate_res.get("detail") != "No active auth gate detected":
            self.rec("account-gate", gate_res.get("detail"))
            time.sleep(2)
            st = self.wait_for_form(timeout=35)
            self.visual.snapshot()
        elif gate_res and gate_res.get("outcome") == "manual":
            return self._finish({
                "outcome": "manual",
                "reason": gate_res.get("reason", "Account gate requires manual interaction"),
                "actions": self.actions, "applier": req.get("applier"), "pageUrl": self.d.url()
            })

        # Check if employer ATS explicitly confirms prior submission
        body_text_check = (self.d.js("(document.body ? document.body.innerText : '').toLowerCase()") or "")
        if "already applied" in body_text_check or "you've already applied" in body_text_check:
            self.rec("already-applied", "Workday confirmed: You've already applied for this job.")
            return self._finish({
                "outcome": "submitted",
                "reason": "Prior submission confirmed by Workday candidate portal (You've already applied for this job).",
                "actions": self.actions,
                "applier": req.get("applier"),
                "pageUrl": self.d.url()
            })

        body_text_check = (self.d.js("(document.body ? document.body.innerText : '').toLowerCase()") or "")
        if "doesn't exist" in body_text_check or "no longer available" in body_text_check or "job not found" in body_text_check:
            return self._finish({
                "outcome": "closed",
                "reason": "Requisition closed or removed by employer (The page you are looking for doesn't exist).",
                "actions": self.actions,
                "applier": req.get("applier"),
                "pageUrl": self.d.url()
            })

        if st.get("inputs", 0) == 0:
            return self._finish({"outcome": "manual",
                    "reason": "No application form on this page (0 inputs) — posting likely redirects elsewhere.",
                    "actions": self.actions, "applier": req.get("applier"), "pageUrl": st.get("url")})

        # Primary avenue: link authenticated LinkedIn profile if 'Apply with LinkedIn' is present
        self.check_and_apply_with_linkedin()

        # Fill scalars.
        self.fill_scalars()

        # Dropdowns FIRST (react-select via setValue), then free-text customs.
        # These dropdowns are what stalled the Anduril form: the menu will not
        # open by any click/keystroke, so the value must be set through React.
        self.fill_comboboxes()
        self.fill_custom_questions()
        self.fill_radio_groups()
        self.fill_checkboxes()

        uploaded = self.upload("resume", fields.get("resume"), req.get("resumePath"))
        self.upload("cover_letter", fields.get("cover_letter"), req.get("coverLetterPath"))

        # Check and traverse multi-step enterprise application wizards (Workday, etc.)
        wiz = self.wizard.inspect(self.d)
        wiz_submitted = False
        audit_sum = None
        contacts = []
        clicked = False
        is_workday = bool(re.search(r"myworkdayjobs|workday\.com", st.get("url") or "", re.I)) or req.get("applier") == "workday"

        if wiz.get("isWizard") and not wiz.get("isReviewPage"):
            self.rec("wizard", f"Enterprise Multi-Step Wizard detected: {wiz.get('stepTitle')}")
            wiz_res = self.wizard.traverse(self.d, self)
            self.rec("wizard-progress", f"Wizard progression: {wiz_res.get('outcome')}")
            if wiz_res.get("outcome") == "submitted":
                wiz_submitted = True
                clicked = True
            time.sleep(2)
            st = self.state()

        if not wiz_submitted:
            # RE-READ the page after filling. BUG FIXED: the earlier code checked a
            # snapshot taken BEFORE the fill passes, so a fully-completed form was
            # reported as "6 required fields empty" and the submission was abandoned.
            time.sleep(1.0)
            st = self.state()
            # Bounded re-pass: Greenhouse mounts its react-select question blocks
            # seconds AFTER the scalar fields (verified live). If required fields
            # are still empty, give the late mounts up to two more fill passes
            # before declaring a human gate — never loop forever.
            for _repass in range(2):
                if not st.get("emptyRequired"):
                    break
                self.rec("repass", f"{len(st['emptyRequired'])} required still empty — re-running fill pass")
                time.sleep(3)
                self.fill_comboboxes()
                self.fill_custom_questions()
                self.fill_radio_groups()
                self.fill_checkboxes()
                st = self.state()
            if st.get("emptyRequired"):
                if self.legal_questions:
                    return self._finish({
                        "outcome": "manual",
                        "reason": ("NEEDS YOUR ANSWER — legal/attestation question(s) the engine will not "
                                   "answer for you: " + "; ".join(self.legal_questions[:4])
                                   + f"  ({len(st['emptyRequired'])} field(s) still empty)"),
                        "actions": self.actions, "applier": req.get("applier"),
                        "uploadedResume": uploaded or getattr(self, "uploaded_resume", False), "requiresHuman": self.legal_questions,
                        "pageUrl": st.get("url"),
                    })
                return self._finish({"outcome": "manual",
                        "reason": "Unfilled required fields: " + ", ".join(st["emptyRequired"][:8]),
                        "actions": self.actions, "applier": req.get("applier"), "uploadedResume": uploaded or getattr(self, "uploaded_resume", False)})

            if not uploaded and not getattr(self, "uploaded_resume", False) and not st.get("fileNames") and not (is_workday or wiz.get("isWizard") or wiz.get("isReviewPage")):
                return self._finish({"outcome": "manual",
                        "reason": "No file-upload field on this page — resume cannot be attached.",
                        "actions": self.actions, "applier": req.get("applier")})

            # ── PRE-SUBMIT INTEGRITY AUDIT GATE (operator directive 2026-10-27) ──
            self.visual.hud("PRE-SUBMIT AUDIT", "Verifying all fields against answer bank", badge="AUDITING", step="INTEGRITY_AUDIT")
            self.visual.snapshot()
            audit_rep, audit_err = self.run_integrity_audit()
            if audit_rep is not None and audit_rep.get("hard_problems"):
                # One bounded repair pass for late-mounted question blocks, then
                # re-audit. Still-broken forms are NEVER auto-submitted.
                self.rec("audit", f"{len(audit_rep['hard_problems'])} unanswered control(s) — repair pass")
                time.sleep(3)
                self.fill_comboboxes()
                self.fill_custom_questions()
                self.fill_radio_groups()
                self.fill_checkboxes()
                audit_rep, audit_err = self.run_integrity_audit()
            audit_sum = self.audit_summary(audit_rep)
            if audit_err:
                self.rec("audit", f"audit could not run: {audit_err}", False)
            elif audit_sum:
                self.rec("audit", f"{audit_sum['answered']}/{audit_sum['controlsTotal']} controls verified "
                                  f"({audit_sum['hardProblems']} hard, {audit_sum['unmatched']} unmatched)")
            if mode == "auto" and (audit_err or (audit_sum and audit_sum["hardProblems"])):
                hard = (audit_rep or {}).get("hard_problems") or []
                reason = "INTEGRITY AUDIT BLOCKED — " + ("; ".join(
                    f"[{p['kind']}] {str(p['label'])[:48]}: {p['state']}" for p in hard[:6]) or audit_err)
                return self._finish({"outcome": "manual",
                        "reason": reason + " — every required question must be answered before the machine clicks submit.",
                        "actions": self.actions, "applier": req.get("applier"),
                        "uploadedResume": uploaded or getattr(self, "uploaded_resume", False), "integrityAudit": audit_sum,
                        "requiresHuman": [f"[{p['kind']}] {p['label']}" for p in hard[:6]],
                        "pageUrl": st.get("url")})

            contacts = self.extract_contact_emails()

            force_auto = bool(req.get("forceAuto") or mode == "auto")
            prepare_only = req.get("prepareOnly") or (req.get("strategy") or {}).get("prepareOnly") or (is_workday and not force_auto)

            if mode != "auto" or prepare_only:
                try:
                    self.d.js("(function(){var el=document.querySelector('iframe[src*=\"hcaptcha\"],iframe[src*=\"recaptcha\"],iframe[src*=\"turnstile\"],.h-captcha,.g-recaptcha,.cf-turnstile,button[type=\"submit\"]'); if(el) el.scrollIntoView({block:'center',behavior:'instant'});})()")
                except Exception:
                    pass
                reason = "Workday multi-step application prepared to review screen (final click left to operator by directive)" if is_workday else "Form filled and documents attached. Final submit left to you (mode=prepare)."
                return self._finish({"outcome": "prepared",
                        "reason": reason,
                        "actions": self.actions, "applier": req.get("applier"),
                        "uploadedResume": uploaded or getattr(self, "uploaded_resume", False), "pageUrl": st.get("url"),
                        "integrityAudit": audit_sum, "contactEmails": contacts})

            # CAPTCHA CLASSIFICATION (fix #5, 2026-11-03): an INVISIBLE reCAPTCHA
            # badge is normal on Greenhouse — the page mints its token at submit and
            # the click works (proven by 7 employer-confirmed submissions that the
            # old code mislabeled "failed"). A VISIBLE challenge is a real human
            # gate and stops here, by design.
            kind = st.get("captchaKind") or "none"
            if kind == "visible":
                try:
                    self.d.js("(function(){var el=document.querySelector('iframe[src*=\"hcaptcha\"],iframe[src*=\"recaptcha\"],iframe[src*=\"turnstile\"],.h-captcha,.g-recaptcha,.cf-turnstile,button[type=\"submit\"]'); if(el) el.scrollIntoView({block:'center',behavior:'instant'});})()")
                except Exception:
                    pass
                self.rec("captcha", "visible challenge — designed human hand-off", True)
                return self._finish({"outcome": "manual",
                        "reason": "Visible CAPTCHA challenge at submit time — human hand-off.",
                        "actions": self.actions, "applier": req.get("applier"),
                        "uploadedResume": uploaded or getattr(self, "uploaded_resume", False), "pageUrl": st.get("url"),
                        "integrityAudit": audit_sum, "contactEmails": contacts})
            if kind == "invisible":
                self.rec("captcha", "invisible reCAPTCHA — token mints at submit, proceeding", True)

            submit_epoch = time.time()
            if is_workday:
                self.rec("submit", "Workday review submit: checking attestation checkboxes and clicking submit button")
                clicked = self.wizard.click_final_submit(self.d)
                if not clicked:
                    clicked = self.click(req.get("submitSelectors") or ["button[data-automation-id='submitButton']", "button[data-automation-id='bottom-navigation-submit-button']", "button[type='submit']"], "submit")
            else:
                clicked = self.click(req.get("submitSelectors") or ["button[type='submit']", "input[type='submit']", "#resumator-submit-resume", "a.btn#resumator-submit-resume"], "submit")

        # Greenhouse Email Verification OTP Challenge Gate
        company_raw_pre = str(req.get("company") or "").strip()
        has_otp = False
        for _ in range(4):
            time.sleep(1.1)
            has_otp = bool(self.d.js("document.getElementById('security-input-0') ? true : false"))
            if has_otp:
                break
        if has_otp:
            self.rec("otp", "Greenhouse email verification challenge mounted — polling inbox for OTP code...")
            self.visual.hud("OTP CHALLENGE", "Intercepting email verification code from inbox...", badge="OTP", step="EMAIL_VERIFICATION_CODE")
            self.visual.snapshot()
            try:
                from otp_resolver import OTPResolver
                res = OTPResolver().fetch_recent_code(
                    sender_hint="greenhouse",
                    lookback_seconds=60,
                    timeout_seconds=45,
                    min_epoch=locals().get("submit_epoch", time.time()) - 5.0,
                    company_hint=company_raw_pre,
                )
                if res and res.get("code"):
                    code = res["code"]
                    self.rec("otp", f"Verification code intercepted: {code}")
                    self.visual.hud("ENTERING OTP", f"Code: {code}", badge="TYPING", step="ENTER_VERIFICATION_CODE")
                    for i, ch in enumerate(code):
                        self.d.js(f"document.getElementById('security-input-{i}').focus()")
                        time.sleep(0.08)
                        self.d._send("Input.dispatchKeyEvent", {"type": "keyDown", "text": ch, "key": ch})
                        self.d._send("Input.dispatchKeyEvent", {"type": "keyUp", "key": ch})
                        time.sleep(0.08)
                    time.sleep(1.0)
                    self.visual.snapshot()
                    clicked = self.click(req.get("submitSelectors") or ["button[type='submit']", "input[type='submit']"], "submit-post-otp")
                else:
                    self.rec("otp", "No OTP code received in inbox within 45s", False)
            except Exception as e:
                self.rec("otp", f"OTP resolution exception: {e}", False)

        proof = None
        after = {}
        wait_until = time.time() + 20
        while time.time() < wait_until:
            time.sleep(2)
            after = self.state()
            u = after.get("url", "")
            if confirm_url:
                try:
                    if re.search(confirm_url, u, re.I):
                        proof = "url"
                        break
                except Exception:
                    pass
            if after.get("confirms"):
                proof = "text"
                break

        # ── MANDATORY EXTERNAL CONFIRMATION GATE (Operator Directive) ──
        # At no point should the system move on or mark an application as submitted
        # until externally verified via automated employer email receipt.
        # On-page signals alone are insufficient; without the external receipt,
        # we treat the application as not yet completely submitted.
        company_raw = str(req.get("company") or "").strip()
        company_key = (company_raw.split()[0] if company_raw else "").lower()
        jobId = self.req.get("mission", "").replace("apply-", "") if self.req.get("mission", "").startswith("apply-") else ""
        jobTitle = self.req.get("title") or req.get("title") or ""

        if os.environ.get("SKIP_EMAIL_VERIFY"):
            self.rec("external-verify", "Skipped by SKIP_EMAIL_VERIFY environment flag", False)
            if proof:
                return self._finish({"outcome": "submitted", "reason": f"Submission confirmed by on-page {proof} (email verification bypassed by operator flag).",
                        "actions": self.actions, "applier": req.get("applier"),
                        "uploadedResume": uploaded, "pageUrl": after.get("url"),
                        "integrityAudit": audit_sum, "contactEmails": contacts})
            return self._finish({"outcome": "prepared",
                    "reason": "Clicked submit but found NO on-page confirmation evidence (email verification bypassed).",
                    "actions": self.actions, "applier": req.get("applier"),
                    "uploadedResume": uploaded, "clicked": clicked, "pageUrl": after.get("url"),
                    "integrityAudit": audit_sum, "contactEmails": contacts})

        # Active polling loop against the operator's inbox
        self.rec("external-verify", f"On-page submit signal: {proof or 'none'}. Entering active polling gate for automated employer receipt...", True)
        self.visual.hud("EXTERNAL VERIFICATION", f"Awaiting confirmation email from {company_raw}...", badge="VERIFYING", step="EXTERNAL_RECEIPT_GATE")
        self.visual.snapshot()

        verify_res = {"confirmed": False}
        try:
            from tools.verify_submission import verify_application
            verify_res = verify_application(
                company=company_raw or company_key,
                title=jobTitle,
                job_id=jobId,
                wait_seconds=90,
                interval=6,
                notify=True,
                account_email=applicant.get("email"),
                min_epoch=locals().get("submit_epoch", time.time()) - 5.0,
            )
        except Exception as e:
            self.rec("external-verify", f"Inbox check exception: {e}", False)

        if verify_res.get("confirmed"):
            email_info = verify_res.get("email") or {}
            subj = email_info.get("subject", "Employer Receipt")
            self.rec("external-verify", f"VERIFIED: Received employer confirmation email '{subj}' in {verify_res.get('elapsedSeconds')}s", True)
            self.visual.hud("SUBMITTED & VERIFIED", f"Confirmed: {subj[:32]}", badge="VERIFIED", step="COMPLETED")
            self.visual.snapshot()
            return self._finish({
                "outcome": "submitted",
                "reason": f"Submission externally verified via employer confirmation email ({subj}). Proof: {proof or 'email'}.",
                "actions": self.actions, "applier": req.get("applier"),
                "uploadedResume": uploaded, "clicked": clicked, "pageUrl": after.get("url"),
                "integrityAudit": audit_sum, "contactEmails": contacts,
                "confirmationEmail": email_info
            })
        else:
            # Under strict operator directive: NO external receipt = NOT completely submitted!
            reason_msg = (f"Clicked submit (on-page proof: {proof or 'none'}), but NO external confirmation email was received "
                          f"from {company_raw} within 90s. Treating as not yet submitted.")
            self.rec("external-verify", reason_msg, False)
            self.visual.hud("AWAITING RECEIPT", f"Submitted on page; awaiting email from {company_raw[:18]}", badge="PENDING_RECEIPT", step="AWAITING_EXTERNAL_CONFIRMATION")
            self.visual.snapshot()
            return self._finish({
                "outcome": "pending_external_confirmation",
                "reason": reason_msg,
                "actions": self.actions, "applier": req.get("applier"),
                "uploadedResume": uploaded, "clicked": clicked, "pageUrl": after.get("url"),
                "integrityAudit": audit_sum, "contactEmails": contacts
            })


def main():
    try:
        req = json.loads(sys.stdin.read() or "{}")
    except Exception as e:
        emit({"outcome": "failed", "reason": f"bad request JSON: {e}", "actions": []})
        return 2
    if req.get("action") != "apply":
        emit({"outcome": "failed", "reason": f"unknown action {req.get('action')}", "actions": []})
        return 2

    # ── HARD DUPLICATE GATE ──────────────────────────────────────────────────
    # Enforced before any browser work so no caller can bypass it. Applying twice
    # to one posting burns that recruiter relationship permanently.
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from application_gate import check_apply
        gate = check_apply(
            url=str(req.get("url") or req.get("applyUrl") or ""),
            company=str(req.get("company") or ""),
            title=str(req.get("title") or ""),
            job_id=str(req.get("jobId") or req.get("job_id") or ""),
        )
        if not gate.get("allowed"):
            emit({
                "outcome": "failed",
                "reason": "DUPLICATE_GATE: " + str(gate.get("reason")),
                "gate": gate,
                "actions": [],
            })
            return 3
    except Exception as e:
        # Fail closed: if the gate cannot evaluate, never submit.
        emit({
            "outcome": "failed",
            "reason": f"DUPLICATE_GATE_UNAVAILABLE: {type(e).__name__}: {e}",
            "actions": [],
        })
        return 3

    try:
        d = DirectDriver(req)
        d.connect()
        r = d.run()
        emit(r)
        return 0 if r.get("outcome") != "failed" else 1
    except Exception as e:
        emit({"outcome": "failed", "reason": f"{type(e).__name__}: {e}", "actions": [],
              "trace": traceback.format_exc()[-1000:]})
        return 1


# ===========================================================================
# FLASHPOINT v3.0 — UPGRADE 2 & 4: UNIVERSAL MULTI-ANSWER COMBOBOX & DROPDOWN
# ENGINE + NO-CAP HITL CHECKPOINT + ANSWER-BANK COMPENSATION GOVERNANCE
# ===========================================================================
from no_cap_resolver import resolve_captcha_checkpoint, detect_challenge_dom, save_session_state, load_session_state

JS_UNIVERSAL_READ_COMBOBOXES = r"""
(function() {
  function vis(el) {
    if (!el) return false;
    var r = el.getBoundingClientRect();
    var s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  }
  function txt(el) { return el ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim() : ''; }
  function resolveLabel(el) {
    var lb = el.getAttribute && el.getAttribute('aria-labelledby');
    if (lb) {
      var parts = lb.split(/\s+/).map(function(id){ return txt(document.getElementById(id)); }).filter(Boolean);
      if (parts.length) return parts.join(' ');
    }
    var al = el.getAttribute && el.getAttribute('aria-label');
    if (al) return al.trim();
    if (el.id) {
      var direct = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (direct && txt(direct)) return txt(direct);
    }
    var p = el.closest('div, fieldset, li');
    for (var h = 0; p && h < 5; h++) {
      var l = p.querySelector('label, legend, [data-automation-id="formLabel"]');
      if (l && txt(l)) return txt(l);
      p = p.parentElement;
    }
    return (el.getAttribute && el.getAttribute('placeholder')) || '';
  }

  var results = [];
  var seenNodes = [];

  // 1. React-Select Single & Multi-Value Controls (.select__control)
  document.querySelectorAll('div[class*="select__control"]').forEach(function(ctrl, idx) {
    if (!vis(ctrl)) return;
    var inp = ctrl.querySelector('input');
    seenNodes.push(ctrl);
    if (inp) seenNodes.push(inp);
    var singleVal = txt(ctrl.querySelector('[class*="single-value"]'));
    var multiChips = Array.from(ctrl.querySelectorAll('[class*="multi-value__label"], .select__multi-value')).map(txt).filter(Boolean);
    var isMulti = multiChips.length > 0 || Boolean(ctrl.querySelector('[class*="multi-value"]')) || (inp && inp.getAttribute('aria-multiselectable') === 'true') || ctrl.className.indexOf('is-multi') !== -1;
    results.push({
      index: results.length,
      widgetType: isMulti ? 'react-select-multi' : 'react-select-single',
      id: (inp && inp.id) || ctrl.id || ('rs_' + idx),
      label: resolveLabel(inp || ctrl),
      isMulti: isMulti,
      required: Boolean((inp && inp.required) || (inp && inp.getAttribute('aria-required') === 'true') || resolveLabel(inp || ctrl).indexOf('*') !== -1),
      currentValue: isMulti ? multiChips.join(', ') : singleVal,
      selectedItems: isMulti ? multiChips : (singleVal ? [singleVal] : [])
    });
  });

  // 2. Workday Custom MultiSelectContainer & SelectWidget
  document.querySelectorAll('[data-automation-id="multiSelectContainer"], [data-automation-id="selectWidget"]').forEach(function(wd, idx) {
    if (!vis(wd) || seenNodes.indexOf(wd) !== -1) return;
    seenNodes.push(wd);
    var isMulti = wd.getAttribute('data-automation-id') === 'multiSelectContainer';
    var chips = Array.from(wd.querySelectorAll('[data-automation-id="selectedItem"], .wd-chip, [role="listitem"]')).map(txt).filter(Boolean);
    var singleTxt = txt(wd.querySelector('[data-automation-id="selectSelectedOption"], button[aria-haspopup="listbox"]'));
    if (singleTxt && /^select\b/i.test(singleTxt)) singleTxt = '';
    results.push({
      index: results.length,
      widgetType: isMulti ? 'workday-multiselect' : 'workday-select',
      id: wd.id || ('wd_combo_' + idx),
      label: resolveLabel(wd),
      isMulti: isMulti,
      required: Boolean(wd.getAttribute('aria-required') === 'true' || resolveLabel(wd).indexOf('*') !== -1),
      currentValue: isMulti ? chips.join(', ') : singleTxt,
      selectedItems: isMulti ? chips : (singleTxt ? [singleTxt] : [])
    });
  });

  // 3. ARIA Comboboxes (Radix UI / HeadlessUI / MUI / Downshift) & Tokenized Tag Inputs
  document.querySelectorAll('[role="combobox"], input[data-tag-input="true"], input[aria-autocomplete="list"]').forEach(function(cb, idx) {
    if (!vis(cb) || seenNodes.indexOf(cb) !== -1) return;
    if (cb.closest('div[class*="select__control"]') || cb.closest('[data-automation-id="multiSelectContainer"]')) return;
    seenNodes.push(cb);
    var container = cb.closest('[data-combobox-root], .combobox-root, div') || cb.parentElement;
    var chips = container ? Array.from(container.querySelectorAll('.tag-chip, .token-pill, [ data-chip="true" ]')).map(txt).filter(Boolean) : [];
    var isMulti = cb.getAttribute('aria-multiselectable') === 'true' || cb.getAttribute('data-tag-input') === 'true' || chips.length > 0;
    var val = isMulti ? chips.join(', ') : (cb.value || txt(cb));
    if (/^(select|choose)\b/i.test(val)) val = '';
    results.push({
      index: results.length,
      widgetType: isMulti ? 'aria-combobox-multi' : 'aria-combobox-single',
      id: cb.id || ('aria_cb_' + idx),
      label: resolveLabel(cb),
      isMulti: isMulti,
      required: Boolean(cb.required || cb.getAttribute('aria-required') === 'true' || resolveLabel(cb).indexOf('*') !== -1),
      currentValue: val,
      selectedItems: isMulti ? chips : (val ? [val] : [])
    });
  });

  // 4. Native <select> and <select multiple>
  document.querySelectorAll('select').forEach(function(sel, idx) {
    if (!vis(sel) || seenNodes.indexOf(sel) !== -1) return;
    seenNodes.push(sel);
    var selectedOpts = Array.from(sel.selectedOptions || []).map(function(o){ return txt(o); }).filter(function(t){ return t && !/^(select|choose|--)/i.test(t); });
    results.push({
      index: results.length,
      widgetType: sel.multiple ? 'native-select-multi' : 'native-select-single',
      id: sel.id || sel.name || ('native_sel_' + idx),
      label: resolveLabel(sel),
      isMulti: Boolean(sel.multiple),
      required: Boolean(sel.required || sel.getAttribute('aria-required') === 'true' || resolveLabel(sel).indexOf('*') !== -1),
      currentValue: selectedOpts.join(', '),
      selectedItems: selectedOpts
    });
  });

  return JSON.stringify(results);
})()
"""

JS_UNIVERSAL_SET_COMBOBOX = r"""
(function(targetId, desiredAnswersJson) {
  var desiredList = JSON.parse(desiredAnswersJson);
  if (!Array.isArray(desiredList)) desiredList = [String(desiredList)];
  function txt(el) { return el ? (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim() : ''; }
  function norm(s) { return String(s || '').toLowerCase().replace(/[^a-z0-9+/#]+/g, ' ').trim(); }

  function matchScore(optText, targetText) {
    var o = norm(optText), t = norm(targetText);
    if (!o || !t) return 0;
    if (o === t) return 100;
    if (o.indexOf(t) === 0 || t.indexOf(o) === 0) return 85;
    if (o.indexOf(t) !== -1 || t.indexOf(o) !== -1) return 70;
    var tWords = t.split(' ').filter(Boolean);
    var hits = tWords.filter(function(w){ return o.indexOf(w) !== -1; }).length;
    return tWords.length ? Math.round((hits / tWords.length) * 60) : 0;
  }

  var el = document.getElementById(targetId) || document.querySelector('[name="' + CSS.escape(targetId) + '"]');

  // Case A: Native <select> or <select multiple>
  if (el && el.tagName === 'SELECT') {
    var matchedOpts = [];
    Array.from(el.options).forEach(function(opt) {
      if (!el.multiple) opt.selected = false;
    });
    desiredList.forEach(function(target) {
      var bestOpt = null, bestSc = 0;
      Array.from(el.options).forEach(function(opt) {
        var sc = matchScore(opt.text || opt.value, target);
        if (sc > bestSc) { bestSc = sc; bestOpt = opt; }
      });
      if (bestOpt && bestSc >= 50) {
        bestOpt.selected = true;
        matchedOpts.push(bestOpt.text);
      }
    });
    el.dispatchEvent(new Event('change', { bubbles: true }));
    el.dispatchEvent(new Event('input', { bubbles: true }));
    return JSON.stringify({ ok: matchedOpts.length > 0, widgetType: el.multiple ? 'native-select-multi' : 'native-select-single', selected: matchedOpts });
  }

  // Case B: React-Select / Workday MultiSelect / ARIA Combobox / Tag Input
  var root = el ? (el.closest('div[class*="select__control"], [data-automation-id="multiSelectContainer"], [data-automation-id="selectWidget"], [data-combobox-root], .combobox-root') || el.parentElement) : document.querySelector('[id="' + CSS.escape(targetId) + '"]');
  var inputEl = (el && el.tagName === 'INPUT') ? el : (root && root.querySelector('input, [role="combobox"], button[aria-haspopup="listbox"]'));
  if (!inputEl && el) inputEl = el;
  if (!inputEl) return JSON.stringify({ ok: false, error: 'Target control not found: ' + targetId });

  var selectedOut = [];
  desiredList.forEach(function(targetVal) {
    inputEl.focus();
    inputEl.click();
    if (inputEl.tagName === 'INPUT') {
      var setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(inputEl, targetVal);
      inputEl.dispatchEvent(new Event('input', { bubbles: true }));
      inputEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
    }

    // Find visible options in listbox portal or local menu
    var optionNodes = Array.from(document.querySelectorAll('[class*="select__option"], [data-automation-id="promptOption"], [role="option"], li[data-option-value]'));
    var bestNode = null, bestScore = 0;
    optionNodes.forEach(function(node) {
      var r = node.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return;
      var sc = matchScore(txt(node) || node.getAttribute('data-option-value'), targetVal);
      if (sc > bestScore) { bestScore = sc; bestNode = node; }
    });

    if (bestNode && bestScore >= 50) {
      bestNode.click();
      selectedOut.push(txt(bestNode) || targetVal);
    } else if (inputEl.getAttribute('data-tag-input') === 'true' || inputEl.getAttribute('aria-multiselectable') === 'true') {
      inputEl.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }));
      selectedOut.push(targetVal);
    }
  });

  return JSON.stringify({ ok: selectedOut.length > 0, selected: selectedOut });
})
"""

def read_universal_comboboxes(d):
    """Read all single-value and multi-answer comboboxes/dropdowns on the page."""
    raw = d.js(JS_UNIVERSAL_READ_COMBOBOXES)
    try:
        return json.loads(raw) if raw else []
    except Exception:
        return []

def set_universal_combobox(d, target_id, desired_answers):
    """Set single or multiple values on any ATS combobox, dropdown, or token input."""
    if isinstance(desired_answers, str):
        # Support comma/semicolon separated multi-values when targeting multi-select
        desired_list = [ desired_answers ]
    else:
        desired_list = list(desired_answers)
    expr = f"{JS_UNIVERSAL_SET_COMBOBOX}({json.dumps(target_id)}, {json.dumps(json.dumps(desired_list))})"
    raw = d.js(expr)
    try:
        return json.loads(raw) if raw else {"ok": False}
    except Exception as e:
        return {"ok": False, "error": str(e)}


if __name__ == "__main__":
    sys.exit(main())

