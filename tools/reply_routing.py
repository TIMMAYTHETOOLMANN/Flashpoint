#!/usr/bin/env python3
"""
reply_routing.py — Decide WHERE a reply may safely be sent, and refuse otherwise.

Why this exists:
  Recruiting platforms (guide.co, modernhire, greenhouse, workday, hirevue) send mail
  From: a generic relay address such as notifications@mail3.guide.co. Replying to that
  relay does NOT reach the recruiter. The real route is the per-thread Reply-To token,
  e.g. reply+1.z8hn-xj5u4b3h8o-lfx894nv3pcmwc@mail3.guide.co, which the platform maps
  back to the human. Misreading From: for the contact is exactly the mistake that
  nearly produced an email to the wrong place, so routing is now enforced in code.

Rules:
  1. NEVER send to a known relay address (notifications@, no-reply@, donotreply@, ...).
  2. PREFER the Reply-To address captured from the original message.
  3. Fall back to a direct personal address on the employer's own domain.
  4. If none of the above is available, REFUSE and mark the request BLOCKED_ROUTING
     rather than guessing.
"""
import re
from typing import Any, Dict, Optional, Tuple

# Generic platform relays. Mail From these receives replies but does not deliver them
# to a human, so they are never valid reply targets.
RELAY_LOCALS = {
    "notifications", "notification", "no-reply", "noreply", "do-not-reply",
    "donotreply", "donotemail", "support", "hello", "info", "postmaster",
    "mailer-daemon", "bounce", "bounces", "scheduler", "calendar-notification",
    "alerts", "noreply-dsn", "auto-responder",
}

# Known ATS / scheduling platform domains. Addresses here are acceptable ONLY when they
# are per-thread reply tokens (reply+...), never the bare relay.
PLATFORM_DOMAINS = (
    "guide.co", "modernhire.com", "greenhouse.io", "greenhouse-mail.io",
    "myworkday.com", "myworkdayjobs.com", "hirevue.com", "brighthire.ai",
    "lever.co", "ashbyhq.com", "icims.com", "smartrecruiters.com",
    "calendly.com", "goodtime.io", "jobvite.com", "workable.com",
)

# Per-thread routing tokens minted by the scheduling platform.
REPLY_TOKEN_REGEX = re.compile(r"^reply\+[a-z0-9.\-_]+$", re.I)


def _split(addr: str) -> Tuple[str, str]:
    a = (addr or "").strip().lower()
    if "@" not in a:
        return a, ""
    local, domain = a.rsplit("@", 1)
    return local, domain


def is_relay(addr: str) -> bool:
    """True if this address is a generic platform relay (never a valid reply target)."""
    local, domain = _split(addr)
    if not local or not domain:
        return True
    # Per-thread routing tokens ARE deliverable, even though they look automated.
    if REPLY_TOKEN_REGEX.match(local):
        return False
    if local in RELAY_LOCALS:
        return True
    if any(local.startswith(r) for r in (
        "no-reply", "noreply", "do-not-reply", "donotreply", "notification",
        "hr-no-reply", "hr-noreply", "noreply-", "no-reply-",
    )):
        return True
    # Catch hyphenated variants such as hr-no-reply / careers-no-reply
    if "no-reply" in local or "noreply" in local or "donotreply" in local:
        return True
    return False


def is_platform(addr: str) -> bool:
    _, domain = _split(addr)
    return any(domain == d or domain.endswith("." + d) for d in PLATFORM_DOMAINS)


def resolve_reply_target(
    from_email: str,
    from_raw: str = "",
    reply_to_email: str = "",
    company_domain: str = "",
) -> Dict[str, Any]:
    """
    Return {'ok', 'target', 'route', 'reason'}.

    route is one of: reply_token | direct_person | employer_domain | none
    """
    candidates = []

    rt = (reply_to_email or "").strip().lower()
    if rt:
        candidates.append(("reply_token" if REPLY_TOKEN_REGEX.match(_split(rt)[0]) else "reply_to", rt))

    fe = (from_email or "").strip().lower()
    if fe:
        candidates.append(("from", fe))

    for route, addr in candidates:
        if not addr or "@" not in addr:
            continue
        # Per-thread reply token: always the best route, even on a platform domain.
        # Some ATS platforms put the token in From: rather than Reply-To:.
        if route == "reply_token" or REPLY_TOKEN_REGEX.match(_split(addr)[0]):
            return {"ok": True, "target": addr, "route": "reply_token",
                    "reason": "Per-thread Reply-To token routes to the recruiter."}
        if is_relay(addr):
            continue
        if is_platform(addr):
            # A non-token address on a platform domain is a shared mailbox, not a person.
            continue
        if company_domain and addr.split("@")[-1].endswith(company_domain.lower()):
            return {"ok": True, "target": addr, "route": "employer_domain",
                    "reason": "Direct address on the employer's own domain."}
        if route == "reply_to":
            return {"ok": True, "target": addr, "route": "direct_person",
                    "reason": "Explicit Reply-To header set by the sender."}

    return {
        "ok": False,
        "target": "",
        "route": "none",
        "reason": (
            "No safe reply route. The only known address is a platform relay "
            f"({from_email or 'unknown'}) and no Reply-To token was captured. "
            "Replies would not reach the recruiter — blocked rather than guessed."
        ),
    }


if __name__ == "__main__":
    samples = [
        ("notifications@mail3.guide.co", "", "reply+1.z8hn-xj5u4b3h8o-lfx894nv3pcmwc@mail3.guide.co", "twistbioscience.com"),
        ("notifications@mail3.guide.co", "", "", "twistbioscience.com"),
        ("andrew.lozovoy@cascadiahealth.org", "", "", "cascadiahealth.org"),
        ("nike@myworkday.com", "", "", "nike.com"),
        ("noreply@us.greenhouse-mail.io", "", "", "twistbioscience.com"),
    ]
    for fe, raw, rt, dom in samples:
        r = resolve_reply_target(fe, raw, rt, dom)
        print(f"{fe[:34]:<34} rt={rt[:26]:<26} -> ok={r['ok']} route={r['route']:<14} {r['target'][:34]}")
