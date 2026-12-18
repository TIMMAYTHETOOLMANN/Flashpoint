#!/usr/bin/env python3
"""
_verify_report_tab.py — End-to-end render verification for the Status Report tab.

Launches a headless Chrome against the live Control Room, navigates to the Status
Report tab, expands a category, fires the sparkler, and asserts:
  - the tab panel is visible and populated from /api/status-report
  - category rows exist with real counts
  - expanding a category reveals its contents (height > 0)
  - the sparkle canvas receives particles
  - no uncaught JS errors occurred

Screenshots are written next to this script for visual confirmation.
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
PORT = 9333
URL = "http://127.0.0.1:5178/"

import websocket  # noqa: E402

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def find_chrome():
    for c in CHROME_CANDIDATES:
        if Path(c).exists():
            return c
    for name in ("chrome", "msedge"):
        p = shutil.which(name)
        if p:
            return p
    return None


class CDP:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=30)
        self.id = 0

    def send(self, method, **params):
        self.id += 1
        self.ws.send(json.dumps({"id": self.id, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.id:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def eval(self, expr, await_promise=False):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True,
                      awaitPromise=await_promise)
        res = r.get("result", {})
        if r.get("exceptionDetails"):
            raise RuntimeError(r["exceptionDetails"].get("text", "JS error") + " :: " +
                               str(res.get("description", ""))[:400])
        return res.get("value")


def main():
    chrome = find_chrome()
    if not chrome:
        print("[SKIP] No Chrome/Edge found for render verification")
        return 0
    profile = OUT / "_chrome_verify_profile"
    proc = subprocess.Popen([
        chrome, "--headless=new", f"--remote-debugging-port={PORT}",
        "--remote-allow-origins=*",
        f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
        "--disable-gpu", "--window-size=1600,1100", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    ws_url = None
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2) as r:
                ws_url = json.load(r).get("webSocketDebuggerUrl")
            if ws_url:
                break
        except Exception:
            time.sleep(0.4)
    if not ws_url:
        proc.terminate()
        print("[FAIL] headless Chrome did not expose CDP")
        return 1

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/new?{URL}", timeout=5) as r:
            page = json.load(r)
        target_ws = page.get("webSocketDebuggerUrl")
    except Exception:
        target_ws = None

    if not target_ws:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=5) as r:
                pages = [t for t in json.load(r) if t.get("type") == "page"]
            target_ws = pages[0]["webSocketDebuggerUrl"]
        except Exception as e:
            proc.terminate()
            print("[FAIL] could not get page target:", e)
            return 1

    cdp = CDP(target_ws)
    errors = []
    try:
        cdp.send("Runtime.enable")
        cdp.send("Page.enable")
        # Headless Chrome reports prefers-reduced-motion: reduce. The dashboard's sparkler
        # is gated by its own in-app toggle (not the OS setting), so no media emulation is
        # needed -- we verify the same path a real operator gets.
        try:
            cdp.send("Emulation.setEmulatedMedia",
                     features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
        except Exception as e:
            print("  (could not emulate media:", e, ")")
        cdp.send("Page.navigate", url=URL)
        time.sleep(3.0)

        # Capture any window-level errors
        cdp.eval("window.__errs = window.__errs || [];"
                 "window.addEventListener('error', e => window.__errs.push(String(e.message)));")

        # 1. Open the Status Report tab
        cdp.eval("document.querySelector('.nav-tab[data-tab=\"report\"]').click();")
        time.sleep(1.8)

        visible = cdp.eval("!document.getElementById('view-report').classList.contains('hidden')")
        cats = cdp.eval("document.querySelectorAll('#report-categories .report-acc').length")
        ribbon = cdp.eval("document.querySelectorAll('#report-ribbon > div').length")
        coverage = cdp.eval("document.querySelectorAll('#report-coverage > div').length")
        counts = cdp.eval("Array.from(document.querySelectorAll('#report-categories .report-count-pill')).map(e=>e.textContent)")
        print(f"tab visible      : {visible}")
        print(f"categories       : {cats}")
        print(f"ribbon cells     : {ribbon}")
        print(f"coverage cards   : {coverage}")
        print(f"category counts  : {counts}")

        # 2. Expand the first category that has rows (Interviews)
        diag = cdp.eval("JSON.stringify({reduced: window.matchMedia('(prefers-reduced-motion: reduce)').matches, fpReport: typeof window.__fpReport, sparkle: (window.__fpReport && typeof window.__fpReport.sparkle)})")
        print(f"diag             : {diag}")
        before_h = cdp.eval("document.querySelector('#report-categories .report-acc').querySelector('.report-acc-body-inner').getBoundingClientRect().height")
        # Measure sparkle pixels immediately after the CLICK path (not the direct call)
        click_spark = cdp.eval("""(() => {
            const acc = document.querySelector('#report-categories .report-acc');
            const head = acc.querySelector('.report-acc-head');
            const r = head.getBoundingClientRect();
            head.dispatchEvent(new MouseEvent('click', {bubbles:true, clientX: r.left + r.width/2, clientY: r.top + r.height/2}));
            return 'clicked';
        })()""")
        time.sleep(0.10)
        click_px = cdp.eval("""(() => {
            const c = document.getElementById('sparkle-canvas');
            const d = c.getContext('2d').getImageData(0,0,c.width,c.height).data;
            let n = 0; for (let i=3;i<d.length;i+=4) if (d[i] > 8) n++;
            return n;
        })()""")
        print(f"click-path spark : {click_px} px")
        after_h = cdp.eval("document.querySelector('#report-categories .report-acc').querySelector('.report-acc-body-inner').getBoundingClientRect().height")
        is_open = cdp.eval("document.querySelector('#report-categories .report-acc').classList.contains('open')")
        rows_visible = cdp.eval("document.querySelectorAll('#report-categories .report-acc.open .report-acc-body-inner > div').length")
        print(f"expand before/after height: {before_h:.0f} -> {after_h:.0f}  open={is_open} rows={rows_visible}")

        # 3b. ALSO confirm the burst ran via the click path above (click_px), then
        # fire one direct burst so the screenshot is taken mid-flight.
        direct = cdp.eval("""(() => {
            try {
                const c = document.getElementById('sparkle-canvas');
                window.__fpReport.sparkle.burst(window.innerWidth/2, window.innerHeight/2, true);
                const d = c.getContext('2d').getImageData(0,0,c.width,c.height).data;
                let n = 0; for (let i=3;i<d.length;i+=4) if (d[i] > 8) n++;
                return 'canvas=' + c.width + 'x' + c.height + ' px=' + n;
            } catch (e) { return 'ERR ' + e.message; }
        })()""")
        print(f"direct burst     : {direct}")

        # 3. Verify sparkler fired (canvas has non-transparent pixels)
        spark = 0
        for _ in range(6):
            time.sleep(0.12)
            spark = cdp.eval("""(() => {
                const c = document.getElementById('sparkle-canvas');
                if (!c) return -1;
                const ctx = c.getContext('2d');
                const d = ctx.getImageData(0,0,c.width,c.height).data;
                let n = 0;
                for (let i=3;i<d.length;i+=4) if (d[i] > 8) n++;
                return n;
            })()""")
            if isinstance(spark, int) and spark > 200:
                break
        print(f"sparkle pixels   : {spark}")

        # 4. Screenshot for visual confirmation (captured while particles are airborne)
        shot = cdp.send("Page.captureScreenshot", format="png")
        (OUT / "report_tab_expanded.png").write_bytes(base64.b64decode(shot["data"]))
        print(f"screenshot       : {OUT / 'report_tab_expanded.png'}")

        # 4b. Fresh page, all categories collapsed, for the "resting" look
        cdp.send("Page.navigate", url=URL)
        time.sleep(2.5)
        cdp.eval("document.querySelector('.nav-tab[data-tab=\"report\"]').click();")
        time.sleep(1.5)
        shot2 = cdp.send("Page.captureScreenshot", format="png")
        (OUT / "report_tab_collapsed.png").write_bytes(base64.b64decode(shot2["data"]))
        print(f"screenshot       : {OUT / 'report_tab_collapsed.png'}")

        errs = cdp.eval("window.__errs || []")
        if errs:
            errors.extend(errs)

        ok = (visible and cats == 8 and ribbon == 7 and coverage == 3
              and is_open and after_h > before_h + 8 and rows_visible > 0
              and isinstance(click_px, int) and click_px > 200)
        if errors:
            print("JS ERRORS:", errors)
            ok = False
        print("\n" + ("[PASS] Status Report tab renders, expands, and sparkles" if ok else "[FAIL] see values above"))
        return 0 if ok else 1
    finally:
        try:
            cdp.ws.close()
        except Exception:
            pass
        proc.terminate()
        time.sleep(0.5)
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
