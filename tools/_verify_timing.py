#!/usr/bin/env python3
"""
_verify_timing.py — Measure the actual on-screen duration of the sonar and sparkler.

Asserts:
  - the Refresh sweep stays visible for at least ~2.2s (was ~0.4s)
  - the sparkler is still alive well after the pop (>= 2.5s) and decays gradually
  - the sweep is not so slow it feels broken (< 6s)
"""
import base64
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
PORT = 9337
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
    profile = OUT / "_chrome_timing_profile"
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

        # ── Sonar duration ───────────────────────────────────────────────
        cdp.ev("document.getElementById('btn-hdr-radar').click();")
        active = False
        t0 = time.time()
        first_vis = last_vis = None
        while time.time() - t0 < 12:
            op = cdp.ev("Number(getComputedStyle(document.getElementById('sonar-overlay')).opacity) || 0") or 0
            if op > 0.05:
                active = True
                if first_vis is None:
                    first_vis = time.time() - t0
                last_vis = time.time() - t0
            elif first_vis is not None and (time.time() - t0) - last_vis > 0.5:
                break
            time.sleep(0.1)
        sonar_dur = (last_vis - first_vis) if (first_vis is not None and last_vis is not None) else 0.0
        print(f"\nSONAR")
        print(f"  activated          : {active}")
        print(f"  fade-in begins at  : {first_vis:.2f}s")
        print(f"  fully gone at      : {last_vis:.2f}s")
        print(f"  visible duration   : {sonar_dur:.2f}s")
        ok_sonar = active and 2.2 <= sonar_dur <= 6.0
        print(f"  -> {'PASS' if ok_sonar else 'FAIL'} (expect 2.2-6.0s)")
        fails += 0 if ok_sonar else 1

        # ── Sparkler duration ────────────────────────────────────────────
        cdp.ev("document.querySelector('.nav-tab[data-tab=\"report\"]').click();")
        time.sleep(1.6)
        cdp.ev("document.querySelectorAll('#report-categories .report-acc.open .report-acc-head').forEach(h=>h.click());")
        time.sleep(0.7)
        cdp.ev("(()=>{const c=document.getElementById('sparkle-canvas');c.getContext('2d').clearRect(0,0,c.width,c.height);})()")

        cdp.ev("""(()=>{const acc=document.querySelector('#report-categories .report-acc');
            const h=acc.querySelector('.report-acc-head');const r=h.getBoundingClientRect();
            h.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:r.left+r.width/2,clientY:r.top+r.height/2}));})()""")

        PX = """(()=>{const c=document.getElementById('sparkle-canvas');
            const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data;let n=0;
            for(let i=3;i<d.length;i+=4)if(d[i]>8)n++;return n;})()"""

        samples = []
        ts = time.time()
        for target in (0.15, 0.8, 1.6, 2.5, 3.5, 4.5):
            wait = target - (time.time() - ts)
            if wait > 0:
                time.sleep(wait)
            samples.append((round(time.time() - ts, 2), cdp.ev(PX)))

        print(f"\nSPARKLER (particle pixels over time)")
        for t, px in samples:
            bar = "#" * min(40, int((px or 0) / 260))
            print(f"  {t:>4.1f}s  {str(px):>6}  {bar}")

        at_pop = samples[0][1] or 0
        at_16 = samples[2][1] or 0
        at_25 = samples[3][1] or 0
        at_45 = samples[5][1] or 0
        ok_pop = at_pop > 200
        ok_alive = at_25 > 150          # still visible 2.5s in
        ok_later = at_45 > 0            # still some embers at 4.5s
        # Particles expand after the pop, so pixel count peaks around 0.6-1.0s.
        # Monotonic decay applies from peak onward, not from the raw first sample.
        peak_i = max(range(len(samples)), key=lambda i: samples[i][1] or 0)
        post_peak = [samples[i][1] or 0 for i in range(peak_i, len(samples))]
        ok_decay = all(post_peak[i] >= post_peak[i + 1] for i in range(len(post_peak) - 1))
        print(f"\n  fires at pop       : {'PASS' if ok_pop else 'FAIL'} ({at_pop}px)")
        print(f"  peak at ~{samples[peak_i][0]}s      : {samples[peak_i][1]}px")
        print(f"  alive at 2.5s      : {'PASS' if ok_alive else 'FAIL'} ({at_25}px)")
        print(f"  embers at 4.5s     : {'PASS' if ok_later else 'FAIL'} ({at_45}px)")
        print(f"  decay after peak   : {'PASS' if ok_decay else 'FAIL'} ({post_peak})")
        fails += sum(0 if x else 1 for x in (ok_pop, ok_alive, ok_later, ok_decay))

        shot = cdp.send("Page.captureScreenshot", format="png")
        (OUT / "timing_expanded.png").write_bytes(base64.b64decode(shot["data"]))

        print(f"\n{'ALL TIMING CHECKS PASSED' if fails == 0 else str(fails) + ' CHECK(S) FAILED'}")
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
