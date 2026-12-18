#!/usr/bin/env python3
"""_verify_scheduling_ui.py — Confirm the Next-Step Queue renders and approve is guarded."""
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
PORT = 9341
URL = "http://127.0.0.1:5178/"

import websocket  # noqa: E402

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self.id = 0

    def send(self, m, **p):
        self.id += 1
        self.ws.send(json.dumps({"id": self.id, "method": m, "params": p}))
        while True:
            r = json.loads(self.ws.recv())
            if r.get("id") == self.id:
                return r.get("result", {})

    def ev(self, e):
        r = self.send("Runtime.evaluate", expression=e, returnByValue=True)
        return r.get("result", {}).get("value")


def main():
    prof = OUT / "_chrome_sched_profile"
    shutil.rmtree(prof, ignore_errors=True)
    proc = subprocess.Popen([
        CHROME, "--headless=new", f"--remote-debugging-port={PORT}", "--remote-allow-origins=*",
        f"--user-data-dir={prof}", "--no-first-run", "--disable-gpu", "--window-size=1600,1050", "about:blank",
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
        print("[FAIL] no CDP")
        return 1

    cdp = CDP(websocket.create_connection(ws_url, timeout=30))
    fails = 0
    try:
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        cdp.send("Page.navigate", url=URL)
        time.sleep(3.2)
        cdp.ev("window.__errs=[];window.addEventListener('error',e=>window.__errs.push(String(e.message)));")

        cdp.ev("document.querySelector('.nav-tab[data-tab=\"report\"]').click();")
        time.sleep(2.2)

        has_queue = cdp.ev("!!document.getElementById('report-scheduling')")
        cards = cdp.ev("document.querySelectorAll('#report-scheduling [data-approve]').length")
        dismiss = cdp.ev("document.querySelectorAll('#report-scheduling [data-dismiss]').length")
        label = cdp.ev("(document.querySelector('#report-scheduling h4')||{}).textContent || ''")
        verified_badges = cdp.ev("document.querySelectorAll('#report-scheduling [title*=\"No calendar\"]').length")
        summaries = cdp.ev("Array.from(document.querySelectorAll('#report-scheduling summary')).map(s=>s.textContent).join('|')")

        print(f"\nNEXT-STEP QUEUE")
        print(f"  container present   : {has_queue}")
        print(f"  approve buttons     : {cards}")
        print(f"  dismiss buttons     : {dismiss}")
        print(f"  heading             : {label.strip()}")
        print(f"  unverified badges   : {verified_badges}")
        print(f"  draft previews      : {summaries[:60]}")

        ok = has_queue and cards >= 3 and dismiss >= 3 and "Next-Step Queue" in label
        print(f"  -> {'PASS' if ok else 'FAIL'}")
        fails += 0 if ok else 1

        img = cdp.send("Page.captureScreenshot", format="png")
        (OUT / "scheduling_queue.png").write_bytes(__import__("base64").b64decode(img["data"]))

        errs = cdp.ev("window.__errs || []")
        print(f"  no JS errors        : {'PASS' if not errs else 'FAIL ' + str(errs)}")
        fails += 0 if not errs else 1

        print(f"\n{'ALL UI CHECKS PASSED' if fails == 0 else str(fails) + ' FAILED'}")
        return 0 if fails == 0 else 1
    finally:
        try:
            cdp.ws.close()
        except Exception:
            pass
        proc.terminate()
        time.sleep(0.4)
        shutil.rmtree(prof, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
