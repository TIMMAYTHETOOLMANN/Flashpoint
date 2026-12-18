#!/usr/bin/env python3
"""
no_cap_resolver.py — NO-CAP Human-in-the-Loop (HITL) Anti-Bot & CAPTCHA Resolver (v3.0).

Implements the NO-CAP operational pattern for FLASHPOINT:
  1. Perimeter Detection across Cloudflare Turnstile, Google reCAPTCHA (v2/v3/Enterprise),
     hCaptcha, Arkose Labs / FunCaptcha, and anti-bot interstitial titles.
  2. Immediate Suspension of synthetic clicks/keystrokes & HUD escalation to amber
     'PAUSED: Solve CAPTCHA'.
  3. Non-Invasive Completion Polling (token population, iframe unmount, or URL shift).
  4. Persistent Session State caching (`jobagent/state/session_state.json`) via CDP
     `Network.getAllCookies` and `Network.setCookies` to bypass redundant challenges.
"""
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION_STATE_PATH = ROOT / "jobagent" / "state" / "session_state.json"

CHALLENGE_SELECTORS = [
    'iframe[src*="challenges.cloudflare.com"]',
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha.com"]',
    'iframe[src*="arkoselabs.com"]',
    '#challenge-stage',
    '#cf-challenge-running',
    '.g-recaptcha',
    '.h-captcha',
    '#fc-iframe-wrap',
]

INTERSTITIAL_TITLES = [
    "just a moment",
    "attention required",
    "security check",
    "verify you are human",
    "access denied - cloudflare",
]

JS_DETECT_CHALLENGE = r"""
(function() {
  var selectors = %s;
  var titles = %s;
  var foundSelector = null;
  for (var i = 0; i < selectors.length; i++) {
    var el = document.querySelector(selectors[i]);
    if (el) {
      var r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        foundSelector = selectors[i];
        break;
      }
    }
  }
  var title = (document.title || '').toLowerCase();
  var titleBlocked = false;
  for (var j = 0; j < titles.length; j++) {
    if (title.indexOf(titles[j]) !== -1) {
      titleBlocked = true;
      break;
    }
  }
  var turnstileToken = '';
  var tokenInputs = document.querySelectorAll('input[name="cf-turnstile-response"], textarea[name="g-recaptcha-response"], textarea[name="h-captcha-response"]');
  for (var k = 0; k < tokenInputs.length; k++) {
    if (tokenInputs[k].value && tokenInputs[k].value.trim().length > 10) {
      turnstileToken = tokenInputs[k].value.trim();
      break;
    }
  }
  return JSON.stringify({
    blocked: Boolean((foundSelector || titleBlocked) && !turnstileToken),
    selector: foundSelector,
    titleBlocked: titleBlocked,
    tokenSolved: Boolean(turnstileToken),
    title: document.title || '',
    url: location.href
  });
})()
""" % (json.dumps(CHALLENGE_SELECTORS), json.dumps(INTERSTITIAL_TITLES))


def detect_challenge_dom(cdp_client):
    """Inspect active tab for anti-bot challenge signatures without synthetic interaction."""
    raw = cdp_client.js(JS_DETECT_CHALLENGE)
    if not raw:
        return {"blocked": False, "selector": None, "tokenSolved": False}
    try:
        return json.loads(raw)
    except Exception:
        return {"blocked": False, "selector": None, "tokenSolved": False}


def save_session_state(cdp_client, path=SESSION_STATE_PATH):
    """Persist cookies and origin storage metadata to session_state.json."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cookies = []
    try:
        res = cdp_client._send("Network.getAllCookies")
        cookies = (res or {}).get("cookies", [])
    except Exception:
        pass
    origin_state = {}
    try:
        raw_ls = cdp_client.js("JSON.stringify({origin: location.origin, keys: Object.keys(localStorage || {})})")
        if raw_ls:
            origin_state = json.loads(raw_ls)
    except Exception:
        pass
    payload = {
        "version": "3.0",
        "savedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cookiesCount": len(cookies),
        "cookies": cookies,
        "originState": origin_state,
    }
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, str(path))
    return payload


def load_session_state(cdp_client, path=SESSION_STATE_PATH):
    """Restore cached cookies into Chrome session prior to navigating to protected portals."""
    path = Path(path)
    if not path.exists():
        return {"restored": False, "cookiesRestored": 0}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        cookies = data.get("cookies", [])
        if cookies and hasattr(cdp_client, "_send"):
            cdp_client._send("Network.setCookies", {"cookies": cookies})
        return {"restored": True, "cookiesRestored": len(cookies)}
    except Exception as e:
        return {"restored": False, "error": str(e)}


def resolve_captcha_checkpoint(cdp_client, visual_director=None, timeout_sec=180, poll_interval=1.5):
    """
    Halts automated pointer/keyboard dispatch when a CAPTCHA is present, escalates
    the in-browser HUD to amber 'PAUSED: Solve CAPTCHA', polls non-invasively until
    the challenge clears or a token is populated, and saves session_state.json.
    """
    state = detect_challenge_dom(cdp_client)
    if not state.get("blocked"):
        return {"resolved": True, "challenged": False, "state": state}

    # 1. Escalate HUD to amber warning state
    try:
        cdp_client.js(r"""
        (function(){
          var badge = document.getElementById('fp-hud-badge');
          var action = document.getElementById('fp-hud-action');
          var detail = document.getElementById('fp-hud-detail');
          if (badge) {
            badge.textContent = 'PAUSED: Solve CAPTCHA';
            badge.style.background = 'rgba(245, 158, 11, 0.25)';
            badge.style.color = '#f59e0b';
            badge.style.borderColor = '#f59e0b';
          }
          if (action) action.textContent = 'PAUSED: Solve CAPTCHA in Browser';
          if (detail) detail.textContent = 'Synthetic clicks halted to preserve browser trust score';
          var legacy = document.getElementById('__agent_hud_status__');
          if (legacy) legacy.textContent = 'PAUSED: Solve CAPTCHA';
        })()
        """)
    except Exception:
        pass

    start = time.time()
    resolved = False
    while time.time() - start < timeout_sec:
        cur = detect_challenge_dom(cdp_client)
        if not cur.get("blocked") or cur.get("tokenSolved"):
            resolved = True
            state = cur
            break
        time.sleep(poll_interval)

    if resolved:
        try:
            cdp_client.js(r"""
            (function(){
              var badge = document.getElementById('fp-hud-badge');
              var action = document.getElementById('fp-hud-action');
              if (badge) {
                badge.textContent = 'ACTIVE';
                badge.style.background = 'rgba(16, 185, 129, 0.2)';
                badge.style.color = '#10b981';
                badge.style.borderColor = '#10b981';
              }
              if (action) action.textContent = 'Verification Passed — Resuming';
            })()
            """)
        except Exception:
            pass
        saved = save_session_state(cdp_client)
        return {"resolved": True, "challenged": True, "sessionSaved": saved.get("cookiesCount", 0), "state": state}

    return {"resolved": False, "challenged": True, "timedOut": True, "state": state}
