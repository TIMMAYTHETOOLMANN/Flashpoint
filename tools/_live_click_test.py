#!/usr/bin/env python3
"""
_live_click_test.py — Expand a category in the VISIBLE browser and confirm the burst.

Drives the real on-screen Chrome (port from argv, default 9223) so we prove the
interaction the operator will actually perform.
"""
import json
import sys
import time
import urllib.request

import websocket

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9223
HOST = "localhost"
URL = "http://127.0.0.1:5178/"


def page_targets():
    with urllib.request.urlopen(f"http://{HOST}:{PORT}/json/list", timeout=8) as r:
        return [t for t in json.load(r) if t.get("type") == "page"]


def attach(p):
    return websocket.create_connection(p["webSocketDebuggerUrl"], timeout=20,
                                       origin=f"http://{HOST}:{PORT}")


def main():
    pages = [p for p in page_targets() if "127.0.0.1:5178" in (p.get("url") or "")]
    if not pages:
        print("[FAIL] dashboard tab not found")
        return 1
    ws = attach(pages[0])
    mid = [0]

    def cmd(method, **params):
        mid[0] += 1
        ws.send(json.dumps({"id": mid[0], "method": method, "params": params}))
        while True:
            m = json.loads(ws.recv())
            if m.get("id") == mid[0]:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})

    def ev(expr):
        return cmd("Runtime.evaluate", expression=expr, returnByValue=True).get("result", {}).get("value")

    try:
        cmd("Runtime.enable")
        cmd("Page.bringToFront")
        ev("document.querySelector('.nav-tab[data-tab=\"report\"]')?.click(); 'ok'")
        time.sleep(1.2)

        # Clear any prior state so we test a genuine expand
        ev("document.querySelectorAll('#report-categories .report-acc.open .report-acc-head').forEach(h=>h.click()); 'reset'")
        time.sleep(0.6)
        ev("(()=>{const c=document.getElementById('sparkle-canvas');c.getContext('2d').clearRect(0,0,c.width,c.height);})()")

        target = ev("document.querySelectorAll('#report-categories .report-acc')[0].dataset.cat")
        ev("""(() => {
            const acc = document.querySelectorAll('#report-categories .report-acc')[0];
            const head = acc.querySelector('.report-acc-head');
            const r = head.getBoundingClientRect();
            head.dispatchEvent(new MouseEvent('click', {bubbles:true, clientX: r.left + r.width/2, clientY: r.top + r.height/2}));
        })()""")
        time.sleep(0.12)

        px = ev("""(()=>{const c=document.getElementById('sparkle-canvas');
            const d=c.getContext('2d').getImageData(0,0,c.width,c.height).data;
            let n=0; for(let i=3;i<d.length;i+=4) if(d[i]>8) n++; return n;})()""")
        is_open = ev("document.querySelectorAll('#report-categories .report-acc')[0].classList.contains('open')")
        rows = ev("document.querySelectorAll('#report-categories .report-acc.open .report-acc-body-inner > div').length")
        toggle = ev("document.getElementById('sparkle-toggle-label')?.textContent")

        print(f"category expanded : {target} (open={is_open}, rows={rows})")
        print(f"sparkle particles : {px}")
        print(f"effects toggle    : {toggle}")
        ok = is_open and rows > 0 and isinstance(px, int) and px > 200
        print("\n" + ("[PASS] Clicking a category expands it and fires the sparkler."
                      if ok else "[FAIL] see values above"))
        return 0 if ok else 1
    finally:
        ws.close()


if __name__ == "__main__":
    sys.exit(main())
