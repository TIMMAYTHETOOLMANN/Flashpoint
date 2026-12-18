#!/usr/bin/env python3
"""
audit_application_v4.py — Hardened Pre-Submit Live DOM Integrity Auditor (FLASHPOINT v4.0).

READ-ONLY safety backstop executed immediately before final Submit.
Fixes all v3 defects:
  1. Proper checkbox group rollup (`checkboxGroups` with `anyChecked` + FIELDSET/aria-required)
  2. Visibility, disabled, and anti-honeypot filtering
  3. Supports single-value AND multi-value React-Select, Workday multiSelectContainer,
     Workday custom listbox buttons, and Workday spinbuttons
  4. Removes mutually exclusive `^react-select-` / `^question_` filter and empty-ID collisions
  5. Prevents optional radio groups from triggering hard submission blocks
  6. Hard-blocks zero-control pages (iframe/CAPTCHA/blank page protection)
  7. Detects live validation error banners (`[role="alert"]`, `[aria-invalid="true"]`)
  8. Verifies attached tailored PDF belongs to current `--mission <jobId>`
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from cdp_direct import Direct  # noqa: E402
from db_state import FlashpointDB  # noqa: E402

PREFIX = "@@AUDIT@@"
ANSWERS_PATH = HERE.parent / "jobagent" / "state" / "answers.json"

AUDIT_JS_V4 = r"""
(function(){
  function txt(e){ return e ? (e.innerText || e.textContent || '').replace(/\s+/g,' ').trim() : ''; }

  function isVisible(el){
    if (!el || el.disabled) return false;
    if (el.getAttribute && el.getAttribute('aria-hidden') === 'true') return false;
    var cs = window.getComputedStyle(el);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    var r = el.getBoundingClientRect();
    if (r.width <= 1 && r.height <= 1) return false;
    if (r.right < -50 || r.left > window.innerWidth + 2000) return false;
    return true;
  }

  function isHoneypot(el, label){
    var s = ((label || '') + ' ' + (el.name || '') + ' ' + (el.id || '') + ' ' + (el.placeholder || '')).toLowerCase();
    if (/robots?\s*only|do not (enter|fill)|honeypot/.test(s)) return true;
    if (el.getAttribute && el.getAttribute('tabindex') === '-1' && /website|url|hp/.test(s)) return true;
    return false;
  }

  function labelFor(el){
    var lab = '';
    var lb = el.getAttribute && el.getAttribute('aria-labelledby');
    if (lb) {
      lb.split(/\s+/).forEach(function(id){ var e = document.getElementById(id); if (e) lab += ' ' + txt(e); });
    }
    if (!lab && el.getAttribute) {
      lab = el.getAttribute('aria-label') || '';
    }
    if (!lab && el.id) {
      var direct = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (direct) lab = txt(direct);
    }
    if (!lab) {
      var p = el.closest('div,fieldset,li,[data-automation-id]');
      for (var hops = 0; p && hops < 5; hops++) {
        var l = p.querySelector && p.querySelector('label,legend');
        if (l && txt(l)) { lab = txt(l); break; }
        p = p.parentElement;
      }
    }
    if (!lab && el.getAttribute) lab = el.getAttribute('placeholder') || '';
    return lab.replace(/\s+/g,' ').trim();
  }

  function isRequired(el, label){
    if (el.required === true) return true;
    if (el.getAttribute && (el.getAttribute('aria-required') === 'true' || el.getAttribute('data-required') === 'true')) return true;
    var fs = el.closest('fieldset,[data-automation-id^="formField"]');
    if (fs && fs.getAttribute && fs.getAttribute('aria-required') === 'true') return true;
    if (/\*\s*$/.test(label || '') || /$required$/i.test(label || '')) return true;
    return false;
  }

  var out = {
    comboboxes: [],
    nativeSelects: [],
    radios: [],
    checkboxGroups: [],
    spinbuttons: [],
    texts: [],
    files: [],
    validationErrors: []
  };

  // ---- 0. Live validation error banners ----
  document.querySelectorAll("[role='alert'], [data-automation-id='errorMessage'], [aria-invalid='true']").forEach(function(el){
    if (!isVisible(el)) return;
    var msg = txt(el) || (el.getAttribute('aria-label') || el.id || 'invalid field');
    if (msg && msg.length > 2) out.validationErrors.push(msg.slice(0, 180));
  });

  // ---- 1. Comboboxes: React-Select (single + multi), Workday multiSelectContainer, ARIA listbox buttons ----
  var seenNodes = new Set();
  var comboNodes = document.querySelectorAll(
    "input.select__input, input[role='combobox'], [role='combobox'], [data-automation-id='multiSelectContainer'], button[aria-haspopup='listbox']"
  );
  comboNodes.forEach(function(el){
    if (!isVisible(el) || seenNodes.has(el)) return;
    var id = el.id || '';
    if (/^iti-/.test(id)) return;
    var ctl = el.closest('.select__control, [data-automation-id="multiSelectContainer"]');
    if (ctl && seenNodes.has(ctl)) return;
    if (ctl) seenNodes.add(ctl);
    seenNodes.add(el);

    var label = labelFor(ctl || el).slice(0, 200);
    if (isHoneypot(el, label)) return;

    var values = [];
    var sv = ctl ? ctl.querySelector('.select__single-value') : null;
    if (sv && txt(sv)) values.push(txt(sv));
    if (ctl) {
      ctl.querySelectorAll('.select__multi-value__label, [data-automation-id="selectedItem"]').forEach(function(chip){
        var t = txt(chip);
        if (t) values.push(t);
      });
    }
    if (!values.length && el.tagName === 'BUTTON') {
      var bt = txt(el);
      if (bt && !/^(select one|select|choose|--)/i.test(bt)) values.push(bt);
    }
    if (!values.length && el.tagName === 'INPUT' && (el.value || '').trim()) {
      values.push(el.value.trim());
    }

    out.comboboxes.push({
      id: id,
      label: label,
      filled: values.length > 0,
      value: values.join(', ').slice(0, 120),
      required: isRequired(el, label)
    });
  });

  // ---- 2. Native <select> ----
  document.querySelectorAll('select').forEach(function(el){
    if (!isVisible(el)) return;
    var label = labelFor(el).slice(0, 200);
    if (isHoneypot(el, label)) return;
    var v = el.value || '';
    var selText = (el.options && el.selectedIndex >= 0) ? txt(el.options[el.selectedIndex]) : v;
    var placeholder = !v || /^(select|choose|pick|please|--)/i.test(v) || (el.selectedIndex === 0 && /^(select|choose|pick|please|--)/i.test(selText));
    out.nativeSelects.push({
      id: el.id || el.name || '',
      label: label,
      filled: !!v && !placeholder,
      value: selText.slice(0, 80),
      placeholderLike: placeholder,
      required: isRequired(el, label)
    });
  });

  // ---- 3. Radio groups ----
  var rGroups = {};
  document.querySelectorAll("input[type='radio']").forEach(function(el){
    if (!isVisible(el) && !(el.parentElement && isVisible(el.parentElement))) return;
    var key = el.name || el.id || ('radio_' + Object.keys(rGroups).length);
    if (!rGroups[key]) {
      var fs = el.closest('fieldset, [role="radiogroup"], div');
      var glabel = (fs ? (txt(fs.querySelector('legend')) || labelFor(fs)) : '') || labelFor(el);
      rGroups[key] = {
        key: key,
        label: glabel.slice(0, 200),
        required: isRequired(el, glabel),
        checked: [],
        optionsCount: 0
      };
    }
    rGroups[key].optionsCount += 1;
    if (el.checked) {
      rGroups[key].checked.push((labelFor(el) || el.value || 'selected').slice(0, 80));
    }
  });
  for (var rk in rGroups) out.radios.push(rGroups[rk]);

  // ---- 4. Checkbox groups (FIXED: emits grouped anyChecked rollup) ----
  var cbg = {};
  document.querySelectorAll("input[type='checkbox']").forEach(function(el){
    if (!isVisible(el) && !(el.parentElement && isVisible(el.parentElement))) return;
    var fs = el.closest('fieldset');
    var key = el.name ? ('name:' + el.name) : (fs ? ('fs:' + txt(fs.querySelector('legend')).slice(0, 60)) : ('id:' + (el.id || Object.keys(cbg).length)));
    var itemLabel = labelFor(el) || txt(el.closest('label')) || el.name || el.id;
    if (!cbg[key]) {
      var groupLabel = (fs && txt(fs.querySelector('legend'))) ? txt(fs.querySelector('legend')) : itemLabel;
      cbg[key] = {
        key: key,
        label: groupLabel.slice(0, 200),
        anyChecked: false,
        checkedCount: 0,
        totalCount: 0,
        required: isRequired(el, groupLabel)
      };
    }
    cbg[key].totalCount += 1;
    if (el.checked) {
      cbg[key].anyChecked = true;
      cbg[key].checkedCount += 1;
    }
    if (isRequired(el, itemLabel)) cbg[key].required = true;
  });
  for (var ck in cbg) out.checkboxGroups.push(cbg[ck]);

  // ---- 5. Spinbuttons (Workday dateSectionMonth/Year) ----
  document.querySelectorAll("[role='spinbutton'], input[data-automation-id^='dateSection']").forEach(function(el){
    if (!isVisible(el)) return;
    var label = labelFor(el).slice(0, 180);
    var v = (el.value || el.getAttribute('aria-valuenow') || '').trim();
    out.spinbuttons.push({
      id: el.id || el.getAttribute('data-automation-id') || '',
      label: label,
      filled: !!v,
      value: v,
      required: isRequired(el, label)
    });
  });

  // ---- 6. Text inputs & textareas ----
  document.querySelectorAll("input[type='text'],input[type='email'],input[type='tel'],input[type='number'],input[type='date'],input[type='url'],input:not([type]),textarea").forEach(function(el){
    if (!isVisible(el)) return;
    var cls = String(el.className || '');
    var role = el.getAttribute && el.getAttribute('role');
    if (role === 'combobox' || role === 'spinbutton' || /select__input/.test(cls)) return;
    if (el.closest('[data-automation-id="multiSelectContainer"]')) return;
    var label = labelFor(el).slice(0, 180);
    if (isHoneypot(el, label)) return;
    var v = String(el.value || '').trim();
    out.texts.push({
      id: el.id || el.name || '',
      label: label,
      filled: !!v,
      value: v.slice(0, 60),
      required: isRequired(el, label),
      type: el.type || 'text'
    });
  });

  // ---- 7. File uploads ----
  document.querySelectorAll("input[type='file']").forEach(function(el){
    if (el.closest('[class*="autofill" i], [id*="autofill" i]')) return;
    var n = (el.files && el.files.length) ? el.files[0].name : '';
    if (!n) {
      var container = el.closest('[data-automation-id*="resume" i], [data-automation-id*="file" i], div');
      var item = container ? container.querySelector('[data-automation-id="file-upload-item-name"]') : null;
      if (item) n = txt(item);
    }
    var label = labelFor(el).slice(0, 180);
    out.files.push({
      id: el.id || el.name || '',
      label: label,
      filled: !!n,
      value: n,
      required: isRequired(el, label) || /resume|cv/i.test(label)
    });
  });

  return JSON.stringify(out);
})()
"""

def load_bank():
    try:
        return json.loads(ANSWERS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

def lab_hit(label: str, pattern: str) -> bool:
    try:
        return bool(re.search(pattern, label, re.I))
    except re.error:
        return pattern.lower() in (label or "").lower()

def answer_for(label: str, override_rules: list, rules: list):
    lab = (label or "").lower().strip()
    if not lab:
        return None, None, False
    for rset in (override_rules, rules):
        for rule in rset:
            for pat in rule.get("match", []):
                if not lab_hit(lab, pat):
                    continue
                if rule.get("requires_human"):
                    return None, rule["requires_human"], True
                ans = rule.get("answer", "")
                return (ans if ans != "" else None), None, True
    return None, None, False

def audit(cdp, override_rules: list, rules: list, expected_job_id: str = ""):
    raw = cdp.js(AUDIT_JS_V4)
    d = json.loads(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
    st = cdp.page_state() or {}

    findings, hard, soft, unmatched = [], [], [], []

    for err in sorted(set(d.get("validationErrors", []))):
        hard.append(("alert", err, "VALIDATION_ERR", "live validation error present on page"))

    for cb in d.get("comboboxes", []):
        label = cb.get("label") or cb.get("id") or "(unlabeled combobox)"
        ans, needs_human, matched = answer_for(label, override_rules, rules)
        if not cb.get("filled"):
            if matched and needs_human:
                hard.append(("combobox", label, "NEEDS HUMAN", str(needs_human)))
            elif cb.get("required"):
                hard.append(("combobox", label, "EMPTY", "required combobox has no selected value"))
            else:
                soft.append(("combobox", label, "EMPTY (optional)", "optional combobox unset"))
            if not matched:
                unmatched.append(label)
        else:
            findings.append(("combobox", label, "OK", cb.get("value")))

    for ns in d.get("nativeSelects", []):
        label = ns.get("label") or ns.get("id") or "(unlabeled select)"
        ans, needs_human, matched = answer_for(label, override_rules, rules)
        if ns.get("placeholderLike") or not ns.get("filled"):
            if matched and needs_human:
                hard.append(("select", label, "NEEDS HUMAN", str(needs_human)))
            elif ns.get("required"):
                hard.append(("select", label, "PLACEHOLDER", "required select still on placeholder"))
            else:
                soft.append(("select", label, "UNSET (optional)", "optional select unset"))
            if not matched and ns.get("required"):
                unmatched.append(label)
        else:
            findings.append(("select", label, "OK", ns.get("value")))

    for rg in d.get("radios", []):
        label = rg.get("label") or rg.get("key") or "(unlabeled radio group)"
        ans, needs_human, matched = answer_for(label, override_rules, rules)
        sel = rg.get("checked") or []
        if not sel:
            if matched and needs_human:
                hard.append(("radio", label, "NEEDS HUMAN", str(needs_human)))
            elif rg.get("required"):
                hard.append(("radio", label, "UNANSWERED", f"required radio group ({rg.get('optionsCount', 0)} opts)"))
            else:
                soft.append(("radio", label, "UNANSWERED (opt)", "optional radio group unset"))
            if not matched and rg.get("required"):
                unmatched.append(label)
        else:
            findings.append(("radio", label, "OK", sel[0]))

    for g in d.get("checkboxGroups", []):
        label = g.get("label") or g.get("key")
        ans, needs_human, matched = answer_for(label, override_rules, rules)
        if g.get("anyChecked"):
            findings.append(("checkbox", label, "OK", f"{g.get('checkedCount', 1)} checked"))
        elif g.get("required"):
            if matched and needs_human:
                hard.append(("checkbox", label, "NEEDS HUMAN", str(needs_human)))
            else:
                hard.append(("checkbox", label, "UNCHECKED", "required checkbox group unchecked"))
            if not matched:
                unmatched.append(label)

    for sp in d.get("spinbuttons", []):
        label = sp.get("label") or sp.get("id") or "(spinbutton)"
        if not sp.get("filled"):
            if sp.get("required"):
                hard.append(("spinbutton", label, "EMPTY", "required date/numeric spinbutton empty"))
            else:
                soft.append(("spinbutton", label, "EMPTY (optional)", "optional spinbutton empty"))
        else:
            findings.append(("spinbutton", label, "OK", sp.get("value")))

    for tx in d.get("texts", []):
        label = tx.get("label") or tx.get("id") or "(unlabeled text)"
        ans, needs_human, matched = answer_for(label, override_rules, rules)
        if not tx.get("filled"):
            if tx.get("required"):
                if matched and needs_human:
                    hard.append(("text", label, "NEEDS HUMAN", str(needs_human)))
                else:
                    hard.append(("text", label, "EMPTY", "required text input empty"))
                if not matched:
                    unmatched.append(label)
            else:
                soft.append(("text", label, "EMPTY (optional)", ""))
        else:
            findings.append(("text", label, "OK", tx.get("value")))

    for fl in d.get("files", []):
        label = fl.get("label") or fl.get("id") or "(file upload)"
        fname = fl.get("value") or ""
        if not fl.get("filled"):
            if fl.get("required"):
                hard.append(("file", label, "NO FILE", "required file upload empty"))
        else:
            if expected_job_id and "tailored_" in fname.lower() and expected_job_id.lower() not in fname.lower():
                hard.append(("file", label, "WRONG_JOB_PDF", f"attached '{fname}' does not match mission '{expected_job_id}'"))
            else:
                findings.append(("file", label, "OK", fname))

    n_controls = sum(
        len(d.get(k, []))
        for k in ("comboboxes", "nativeSelects", "radios", "checkboxGroups", "spinbuttons", "texts", "files")
    )
    if n_controls == 0:
        hard.append(("page", "document", "NO_CONTROLS", "0 visible controls detected (iframe/CAPTCHA/unloaded page)"))

    unmatched = sorted(set(u for u in unmatched if u and len(u) > 1))
    report = {
        "ok": len(hard) == 0,
        "url": st.get("url", ""),
        "title": st.get("title", ""),
        "controls_total": n_controls,
        "controls_ok": len(findings),
        "hard_problems": [{"kind": k, "label": l, "state": s, "detail": dt} for k, l, s, dt in hard],
        "soft_problems": [{"kind": k, "label": l, "state": s, "detail": dt} for k, l, s, dt in soft],
        "unmatched_questions": unmatched,
        "findings": [{"kind": k, "label": l, "state": s, "value": v} for k, l, s, v in findings[:80]],
        "verdict": "READY TO SUBMIT" if not hard else "BLOCKED",
    }

    try:
        FlashpointDB().record_audit(expected_job_id or "focused-tab", report)
    except Exception:
        pass
    return report

def main():
    argv = sys.argv[1:]
    mission = argv[argv.index("--mission") + 1] if "--mission" in argv else ""
    if mission.startswith("apply-"):
        mission = mission[len("apply-"):]
    target_url = argv[argv.index("--url") + 1] if "--url" in argv else None
    as_json = "--json" in argv

    bank = load_bank()
    rules = bank.get("rules", [])
    override_rules = (bank.get("jobOverrides") or {}).get(mission, []) or []

    cdp = Direct()
    try:
        if target_url:
            cdp.navigate(target_url, wait=6.0)
        rep = audit(cdp, override_rules, rules, expected_job_id=mission)
    finally:
        try:
            cdp.close()
        except Exception:
            pass

    if as_json:
        print(PREFIX + json.dumps(rep), flush=True)
        return 0 if rep["ok"] else 1

    print(f"\n[audit v4] {rep['verdict']} | {rep['controls_ok']}/{rep['controls_total']} OK | {rep['url']}")
    for p in rep["hard_problems"]:
        print(f"  BLOCK  [{p['kind']:10}] {p['state']:15} {p['label'][:60]} :: {p['detail']}")
    return 0 if rep["ok"] else 1

if __name__ == "__main__":
    sys.exit(main())
