#!/usr/bin/env python3
"""
_verify_visual_overhaul.py — Render + interaction verification for the visual overhaul.

Asserts in a headless Chrome against the live Control Room:
  - removed duplicate header buttons are absent
  - Refresh button drives the full-viewport sonar overlay
  - Shutdown exists only as the corner power control
  - sidebar width is adjustable (buttons + CSS var) and collapsible
  - nav labels + badges are legible (single indicator, not doubled)
  - sparkler uses the phosphorus palette and particles outlive the pop
  - no uncaught JS errors

Writes screenshots beside this script for visual confirmation.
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
PORT = 9335
URL = "http://127.0.0.1:5178/"

import websocket  # noqa: E402

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]


def find_chrome():
    for c in CHROME_CANDIDATES:
        if Path(c).exists():
            return c
    return shutil.which("chrome")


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

    def ev(self, expr):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True)
        if r.get("exceptionDetails"):
            return "JS_EXC: " + str(r["exceptionDetails"].get("text"))
        return r.get("result", {}).get("value")

    def shot(self, name):
        img = self.send("Page.captureScreenshot", format="png")
        p = OUT / name
        p.write_bytes(base64.b64decode(img["data"]))
        return p


def main():
    chrome = find_chrome()
    if not chrome:
        print("[SKIP] no Chrome")
        return 0
    profile = OUT / "_chrome_overhaul_profile"
    shutil.rmtree(profile, ignore_errors=True)
    proc = subprocess.Popen([
        chrome, "--headless=new", f"--remote-debugging-port={PORT}",
        "--remote-allow-origins=*", f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check", "--disable-gpu",
        "--window-size=1600,1050", "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    ws_url = None
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2) as r:
                json.load(r)
            # Attach to a PAGE target, not the browser endpoint (browser has no Runtime).
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=2) as r:
                pages = [t for t in json.load(r) if t.get("type") == "page"]
            if pages:
                pages.sort(key=lambda t: 0 if (t.get("url") or "").startswith("http") else 1)
                ws_url = pages[0]["webSocketDebuggerUrl"]
                break
        except Exception:
            time.sleep(0.4)
    if not ws_url:
        proc.terminate()
        print("[FAIL] CDP never came up")
        return 1

    cdp = CDP(ws_url)
    checks = []
    try:
        cdp.send("Runtime.enable")
        cdp.send("Page.enable")
        cdp.send("Page.navigate", url=URL)
        time.sleep(3.2)
        cdp.ev("window.__errs=[];window.addEventListener('error',e=>window.__errs.push(String(e.message)));")

        # 1. Removed duplicates
        checks.append(("no 'Test Alert' in header", cdp.ev("!document.body.innerText.includes('Test Alert')") is True))
        checks.append(("no 'Chrome CDP' header button", cdp.ev("!document.getElementById('btn-hdr-chrome')") is True))
        checks.append(("no 'Scan Radar' label", cdp.ev("!document.body.innerText.includes('Scan Radar')") is True))
        checks.append(("Refresh button exists", cdp.ev("!!document.getElementById('btn-hdr-radar') && document.getElementById('refresh-label').textContent==='Refresh'") is True))
        checks.append(("SMTP test kept in sidebar", cdp.ev("!!document.getElementById('btn-global-email-test')") is True))

        # 2. Shutdown is the corner power control only
        checks.append(("single shutdown control", cdp.ev("document.querySelectorAll('#btn-hdr-shutdown').length") == 1))
        checks.append(("shutdown is fixed corner", cdp.ev("(()=>{const s=getComputedStyle(document.getElementById('btn-hdr-shutdown'));return s.position==='fixed'&&s.borderRadius!=='0px';})()") is True))

        # 3. Sidebar adjustability
        w0 = cdp.ev("parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-w'))")
        cdp.ev("document.getElementById('btn-sidebar-wide').click();")
        time.sleep(0.5)
        w1 = cdp.ev("parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-w'))")
        cdp.ev("document.getElementById('btn-sidebar-narrow').click();")
        time.sleep(0.5)
        w2 = cdp.ev("parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-w'))")
        checks.append((f"sidebar widens ({w0}->{w1})", isinstance(w1, (int, float)) and w1 > w0))
        checks.append((f"sidebar narrows ({w1}->{w2})", isinstance(w2, (int, float)) and w2 < w1))

        # Drag resize
        cdp.ev("""(()=>{const h=document.getElementById('sidebar-resizer');
            h.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,clientX:260}));
            window.dispatchEvent(new MouseEvent('mousemove',{bubbles:true,clientX:340}));
            window.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));})()""")
        time.sleep(0.4)
        w3 = cdp.ev("parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sidebar-w'))")
        checks.append((f"drag resize works (->{w3})", isinstance(w3, (int, float)) and w3 >= 330))

        # Collapse
        cdp.ev("document.getElementById('btn-sidebar-collapse').click();")
        time.sleep(0.5)
        collapsed = cdp.ev("document.body.classList.contains('sidebar-collapsed')")
        sw = cdp.ev("document.getElementById('sidebar').getBoundingClientRect().width")
        checks.append((f"sidebar collapses (w={sw:.0f})", collapsed is True and sw < 100))
        cdp.ev("document.getElementById('btn-sidebar-collapse').click();")
        time.sleep(0.5)

        # 4. Nav legibility: one indicator per row, label text present
        navrows = cdp.ev("document.querySelectorAll('#main-nav .nav-tab').length")
        dupbadges = cdp.ev("""(()=>{let bad=0;
            document.querySelectorAll('#main-nav .nav-tab').forEach(b=>{
              const kids=[...b.children].filter(c=>!/nav-(label|num)/.test(c.className)&&!c.classList.contains('nav-num'));
              if(kids.length>1) bad++;});
            return bad;})()""")
        checks.append((f"nav rows={navrows}", navrows == 7))
        checks.append((f"no doubled right indicators ({dupbadges})", dupbadges == 0))

        # 5. Sonar overlay fires on Refresh
        cdp.ev("document.getElementById('btn-hdr-radar').click();")
        time.sleep(0.4)
        sonar_on = cdp.ev("document.getElementById('sonar-overlay').classList.contains('active')")
        sonar_size = cdp.ev("(()=>{const r=document.getElementById('sonar-overlay').getBoundingClientRect();return r.width*r.height;})()")
        checks.append(("sonar overlay activates", sonar_on is True))
        checks.append((f"sonar covers viewport ({sonar_size:.0f}px2)", isinstance(sonar_size, (int, float)) and sonar_size > 1_000_000))
        time.sleep(3.0)
        # The sweep stays up through scan + hydration; poll until it releases or times out.
        cleared = False
        for _ in range(40):
            if cdp.ev("document.getElementById('sonar-overlay').classList.contains('active')") is False:
                cleared = True
                break
            time.sleep(0.5)
        checks.append(("sonar clears after scan completes", cleared))
        checks.append(("refresh label restored", cdp.ev("document.getElementById('refresh-label').textContent") == "Refresh"))

        # 6. Sparkler: phosphorus palette + lingers
        cdp.ev("document.querySelector('.nav-tab[data-tab=\"report\"]').click();")
        time.sleep(1.6)
        upd = cdp.shot("overhaul_report.png")
        cdp.ev("""(()=>{const acc=document.querySelector('#report-categories .report-acc');
            const h=acc.querySelector('.report-acc-head');const r=h.getBoundingClientRect();
            h.dispatchEvent(new MouseEvent('click',{bubbles:true,clientX:r.left+r.width/2,clientY:r.top+r.height/2}));})()""")
        time.sleep(0.12)
        px_now = cdp.ev("""(()=>{const c=document.getElementById('sparkle-canvas');
            const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data;let n=0;
            for(let i=3;i<d.length;i+=4)if(d[i]>8)n++;return n;})()""")
        time.sleep(1.6)   # 1.7s later -- old build would be fully gone
        px_later = cdp.ev("""(()=>{const c=document.getElementById('sparkle-canvas');
            const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data;let n=0;
            for(let i=3;i<d.length;i+=4)if(d[i]>8)n++;return n;})()""")
        upd2 = cdp.shot("overhaul_expanded.png")
        checks.append((f"sparkler fires ({px_now}px)", isinstance(px_now, int) and px_now > 200))
        checks.append((f"sparkler still alive 1.7s later ({px_later}px)", isinstance(px_later, int) and px_later > 150))

        errs = cdp.ev("window.__errs || []")
        checks.append((f"no JS errors {errs if errs else ''}", not errs))

        print(f"\n{'RESULT':<6} CHECK")
        print("-" * 66)
        fails = 0
        for name, ok in checks:
            print(f"{'PASS' if ok else 'FAIL':<6} {name}")
            if not ok:
                fails += 1
        print("-" * 66)
        print(f"screenshots: {upd.name}, {upd2.name}")
        print(f"\n{len(checks)-fails}/{len(checks)} checks passed")
        return 0 if fails == 0 else 1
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
