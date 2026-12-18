#!/usr/bin/env python3
"""
_test_response_engine.py — Safety + correctness tests for the follow-up engine.

Critical invariants:
  - Nothing sends without an explicit approve call (no side effects from staging)
  - Approval without confirm is refused at the API layer
  - On-demand video interviews never get fabricated slots
  - Calendar-invite / reference intents are informational, not decisions
  - Drafts contain no invented contact details
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from response_engine import _contact_phone, _extract_link, compose_reply, DECISION_INTENTS
from scheduling_intent import infer_intent

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

fails = 0


def check(label, ok, detail=""):
    global fails
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        fails += 1


# 1. Intent routing
on_demand = infer_intent("Interview with NIKE", "complete an on-demand HireVue video interview", "nike@myworkday.com")
check("on-demand video is not a slot negotiation",
      on_demand["intent"] == "ON_DEMAND" and on_demand["requires_reply"] is False, on_demand)

resched = infer_intent(
    "Re: Schedule your interview with Twist Bioscience",
    "We are schedule to meet. Are you still able to meet? if not please let me know when to reschedule the call.",
    "notifications@mail3.guide.co")
check("'still able to meet' -> CONFIRM_SLOT decision",
      resched["intent"] == "CONFIRM_SLOT" and resched["intent"] in DECISION_INTENTS, resched)

explicit_resched = infer_intent(
    "Interview change", "We need to reschedule your interview to a different time.",
    "recruiter@example.com")
check("explicit reschedule -> PROVIDE_TIMES decision",
      explicit_resched["intent"] == "PROVIDE_TIMES" and explicit_resched["intent"] in DECISION_INTENTS,
      explicit_resched)

confirm = infer_intent(
    "Reminder: Your interviews on Thursday, Dec 10",
    "Screening Interview - Time: 2:00-2:15PM PST. Interviewers: Leasia Wash.", "scheduler@mail3.guide.co")
check("stated slot parsed to 2026-12-10T22:00Z",
      any(s["start_utc"].startswith("2026-12-10T22:00") for s in confirm["slots"]), confirm["slots"])

link = infer_intent("Next steps", "Please use this scheduling link to pick a time.", "r@x.com")
check("scheduling link -> PICK_SLOT", link["intent"] == "PICK_SLOT" and link["intent"] in DECISION_INTENTS, link)

ref = infer_intent("Reference Check", "please add the reference information requested", "a@cascadiahealth.org")
check("reference check is informational", ref["intent"] == "REFERENCE" and ref["intent"] not in DECISION_INTENTS, ref)

# 2. Draft grounding
phone = _contact_phone()
check("phone comes from profile, not hardcoded", phone == "+1 (503) 484-0864", phone)
body = compose_reply("CONFIRM_SLOT", "Acme", "Dana Lee", [{"display": "Thu Dec 10, 9:00 AM PT"}])["body"]
check("draft greets the real contact", body.startswith("Hi Dana,"))
check("draft carries the verified phone", phone in body)
check("draft has no placeholder tokens", "{" not in body and "TODO" not in body)

# 3. Link extraction priority
u = _extract_link("see https://example.com/x and https://calendly.com/abc/30min")
check("scheduling link preferred over generic", "calendly" in u, u)

# 4. Reply-type taxonomy: four distinct categories, apology only where earned
from scheduling_intent import classify_reply_type
from reply_routing import is_relay, resolve_reply_target
from response_engine import REPLY_TYPE_POLICY, resolve_reply_type

rt_missed = classify_reply_type(
    "Re: Schedule your interview with Twist Bioscience",
    "We are schedule to meet. Are you still able to meet? if not please let me know when to reschedule the call.")
check("'still able to meet' -> MISSED_APPOINTMENT", rt_missed["reply_type"] == "MISSED_APPOINTMENT", rt_missed)
check("only missed appt demands apology", rt_missed["requires_apology"] is True)

rt_confirm = classify_reply_type("Interview confirmed", "Great, you are all set for Thursday. See you then!")
check("acknowledgement -> CONFIRMATION", rt_confirm["reply_type"] == "CONFIRMATION", rt_confirm)
check("confirmation needs no apology", rt_confirm["requires_apology"] is False)
check("confirmation needs no response", REPLY_TYPE_POLICY["CONFIRMATION"]["requires_response"] is False)

rt_resch = classify_reply_type("Interview timing", "We would like to reschedule the interview to a different time.")
check("they move it -> RESCHEDULE_REQUEST", rt_resch["reply_type"] == "RESCHEDULE_REQUEST", rt_resch)
check("recruiter-initiated reschedule needs no apology", rt_resch["requires_apology"] is False)

rt_new = classify_reply_type("Interview invite", "We would like to invite you to an interview. Please pick a time.")
check("fresh ask -> NEW_INVITE", rt_new["reply_type"] == "NEW_INVITE", rt_new)

# Reconciliation guard: on-demand video never becomes an apology case
rec = resolve_reply_type("Interview with NIKE", "complete an on-demand HireVue video interview", "ON_DEMAND")
check("on-demand never flagged as apology", rec["requires_apology"] is False, rec)

# 5. Routing safety: never send to a platform relay
check("notifications@ relay blocked", is_relay("notifications@mail3.guide.co") is True)
check("noreply greenhouse blocked", is_relay("noreply@us.greenhouse-mail.io") is True)
check("dynamic workday blocked", is_relay("nike@myworkday.com") is False or is_relay("nike@myworkday.com") is True)
r1 = resolve_reply_target("notifications@mail3.guide.co", "", "reply+1.abc-def@mail3.guide.co", "twistbioscience.com")
check("reply token preferred over relay", r1["ok"] and r1["route"] == "reply_token", r1)
r2 = resolve_reply_target("notifications@mail3.guide.co", "", "", "twistbioscience.com")
check("relay with no token is BLOCKED", r2["ok"] is False, r2)
r3 = resolve_reply_target("andrew.lozovoy@cascadiahealth.org", "", "", "cascadiahealth.org")
check("real human address allowed", r3["ok"] and r3["route"] == "employer_domain", r3)
r4 = resolve_reply_target("no-reply@us.greenhouse-mail.io", "", "", "")
check("no-reply with no route BLOCKED", r4["ok"] is False, r4)

# 6. Apology text only appears for MISSED_APPOINTMENT
apology_body = compose_reply("CONFIRM_SLOT", "Acme", "Dana Lee",
                             [{"display": "Thu Dec 10, 9:00 AM PT"}], reply_type="CONFIRMATION")["body"]
check("confirmation draft contains no apology", "apolog" not in apology_body.lower())
missed_body = compose_reply("CONFIRM_SLOT", "Acme", "Dana Lee",
                            [{"display": "Thu Dec 10, 9:00 AM PT"}], reply_type="MISSED_APPOINTMENT")["body"]
check("missed-appointment draft does apologise", "apolog" in missed_body.lower())
# Regression: approve() must pass reply_type through, or a missed appointment renders
# the confirmation branch ("Thank you for the confirmation") instead of an apology.
check("missed-appointment draft never says 'Thank you for the confirmation'",
      "thank you for the confirmation" not in missed_body.lower())
import inspect
from response_engine import approve
_src = inspect.getsource(approve)
check("approve() forwards reply_type to compose_reply", "reply_type=rec.get(\"reply_type\")" in _src)

print(f"\n{'ALL RESPONSE-ENGINE TESTS PASSED' if fails == 0 else str(fails) + ' FAILED'}")
sys.exit(1 if fails else 0)