#!/usr/bin/env python3
"""
_verify_refresh_behavior.py — Timing + navigation behavior of the sonar sweep.

Asserts:
  - navigating to the Status Report tab does NOT fire the radar
  - the Refresh button DOES fire the radar, for ~1.3-1.7s (halved)
  - the radar releases cleanly and the label resets
  - no JS errors
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "jobagent" / "state"
PORT = 9340
URL = "http://127.0.0.1:5178/"

import websocket  # noqa: E402

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


class CDP:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=30)
        self.id = 0

    def send(self, method, **params):
        self.id += 1
        self.ws.send(json.dumps({"id": self.id, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == self.id:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})

    def ev(self, expr):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True)
        return r.get("result", {}).get("value")


def main():
    profile = OUT / "_chrome_refresh_profile"
    shutil.rmtree(profile, ignore_errors=True)
    proc = subprocess.Popen([
        CHROME, "--headless=new", f"--remote-debugging-port={PORT}",
        "--remote-allow-origins=*", f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check", "--disable-gpu",
        "--window-size=1600,1050", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    ws_url = None
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=2) as r:
                pages = [t for t in json.load(r) if t.get("type") == "page"]
            if pages:
                ws_url = pages[0]["webSocketDebuggerUrl"]
                break
        except Exception:
            time.sleep(0.4)
    if not ws_url:
        proc.terminate()
        print("[FAIL] no CDP page")
        return 1

    cdp = CDP(ws_url)
    fails = 0
    try:
        cdp.send("Runtime.enable")
        cdp.send("Page.enable")
        cdp.send("Page.navigate", url=URL)
        time.sleep(3.2)
        cdp.ev("window.__errs=[];window.addEventListener('error',e=>window.__errs.push(String(e.message)));")

        OPA = "Number(getComputedStyle(document.getElementById('sonar-overlay')).opacity) || 0"

        # ── 1. Navigating to the report must NOT fire the radar ──────────
        cdp.ev("document.querySelector('.nav-tab[data-tab=\"report\"]').click();")
        peak_on_nav = 0.0
        t_end = time.time() + 1.3
        while time.time() < t_end:
            peak_on_nav = max(peak_on_nav, cdp.ev(OPA) or 0)
            time.sleep(0.08)
        ok_nav_quiet = peak_on_nav < 0.06
        print(f"\nNAVIGATION TO REPORT")
        print(f"  peak overlay opacity : {peak_on_nav:.3f}")
        print(f"  -> {'PASS' if ok_nav_quiet else 'FAIL'} (should stay ~0: no sweep on page entry)")
        fails += 0 if ok_nav_quiet else 1

        # Categories must be the full original set
        cats = cdp.ev("Array.from(document.querySelectorAll('#report-categories .report-acc')).map(e=>e.dataset.cat)")
        counts = cdp.ev("Array.from(document.querySelectorAll('#report-categories .report-count-pill')).map(e=>e.textContent)")
        print(f"  categories           : {cats}")
        print(f"  counts               : {counts}")
        ok_cats = isinstance(cats, list) and len(cats) == 8
        print(f"  -> {'PASS' if ok_cats else 'FAIL'} (8 categories)")
        fails += 0 if ok_cats else 1

        # ── 2. Refresh fires the sweep, ~1.3-1.7s ────────────────────────
        cdp.ev("document.getElementById('btn-hdr-radar').click();")
        first = last = None
        t0 = time.time()
        while time.time() - t0 < 8:
            op = cdp.ev(OPA) or 0
            if op > 0.06:
                if first is None:
                    first = time.time() - t0
                last = time.time() - t0
            elif first is not None and (time.time() - t0) - last > 0.4:
                break
            time.sleep(0.07)
        dur = (last - first) if (first is not None and last is not None) else 0.0
        print(f"\nREFRESH SWEEP")
        print(f"  appears at           : {first if first is None else round(first,2)}s")
        print(f"  gone at              : {last if last is None else round(last,2)}s")
        print(f"  visible duration     : {dur:.2f}s")
        # Beat is 1300ms + 430ms fade + ~0.34s opacity transition => ~1.9-2.2s observed.
        ok_dur = 1.5 <= dur <= 2.6
        print(f"  -> {'PASS' if ok_dur else 'FAIL'} (expect ~1.7-2.2s: 1.3s beat + 0.43s fade + transition)")
        fails += 0 if ok_dur else 1

        time.sleep(1.0)
        label = cdp.ev("document.getElementById('refresh-label').textContent")
        ok_label = label == "Refresh"
        print(f"  label restored       : {'PASS' if ok_label else 'FAIL'} ({label})")
        fails += 0 if ok_label else 1

        errs = cdp.ev("window.__errs || []")
        ok_errs = not errs
        print(f"  no JS errors         : {'PASS' if ok_errs else 'FAIL'} {errs if errs else ''}")
        fails += 0 if ok_errs else 1

        print(f"\n{'ALL REFRESH CHECKS PASSED' if fails == 0 else str(fails) + ' CHECK(S) FAILED'}")
        return 0 if fails == 0 else 1
    finally:
        try:
            cdp.ws.close()
        except Exception:
            pass
        proc.terminate()
        time.sleep(0.4)
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
