#!/usr/bin/env python3
"""
_open_dashboard_visible.py — Navigate the VISIBLE CDP Chrome to the Control Room.

Robust flow:
  1. Pick (or create) a page target.
  2. Attach and issue Page.navigate.
  3. Detach. Poll /json/list until the tab URL settles on the dashboard.
  4. Re-attach a fresh socket and report what actually rendered.
"""
import json
import sys
import time
import urllib.request

import websocket

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9223
URL = "http://127.0.0.1:5178/"
# Chrome may bind the DevTools endpoint to IPv6 loopback; "localhost" resolves correctly.
HOST = "localhost"


def get_json(path, method="GET"):
    req = urllib.request.Request(f"http://{HOST}:{PORT}{path}", method=method)
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.load(r)


def page_targets():
    return [t for t in get_json("/json/list") if t.get("type") == "page"]


def attach(target):
    return websocket.create_connection(target["webSocketDebuggerUrl"], timeout=20,
                                       origin=f"http://{HOST}:{PORT}")


def cmd(ws, mid, method, **params):
    ws.send(json.dumps({"id": mid, "method": method, "params": params}))
    while True:
        msg = json.loads(ws.recv())
        if msg.get("id") == mid:
            if "error" in msg:
                raise RuntimeError(f"{method}: {msg['error']}")
            return msg.get("result", {})


def main():
    pages = page_targets()
    if not pages:
        print("[FAIL] no page target in browser")
        return 1
    target = pages[0]

    # 1. Navigate explicitly over CDP (PUT /json/new?url is unreliable here)
    ws = attach(target)
    try:
        cmd(ws, 1, "Page.enable")
        cmd(ws, 2, "Page.navigate", url=URL)
        cmd(ws, 3, "Page.bringToFront")
    except Exception as e:
        print(f"  navigate warning: {e}")
    finally:
        try:
            ws.close()
        except Exception:
            pass

    # 2. Wait for the URL to settle
    deadline = time.time() + 30
    landed = None
    while time.time() < deadline:
        time.sleep(0.8)
        for p in page_targets():
            if "127.0.0.1:5178" in (p.get("url") or ""):
                landed = p
                break
        if landed:
            break

    if not landed:
        urls = [(p.get("url") or "") for p in page_targets()]
        print(f"[FAIL] navigation did not land. current urls: {urls}")
        return 1

    time.sleep(2.0)

    # 3. Re-resolve the target immediately before attaching (IDs go stale on reload),
    #    then drive the UI. Retries cover a still-loading page.
    last_err = None
    for attempt in range(5):
        fresh_pages = [p for p in page_targets() if "127.0.0.1:5178" in (p.get("url") or "")]
        if not fresh_pages:
            time.sleep(1.0)
            continue
        ws = None
        try:
            ws = attach(fresh_pages[0])
            cmd(ws, 1, "Runtime.enable")
            cmd(ws, 2, "Page.bringToFront")

            def ev(expr):
                r = cmd(ws, 10, "Runtime.evaluate", expression=expr, returnByValue=True)
                return r.get("result", {}).get("value")

            if not ev("!!document.getElementById('report-categories')"):
                # dashboard shell not parsed yet
                raise RuntimeError("dashboard DOM not ready")

            ev("document.querySelector('.nav-tab[data-tab=\"report\"]')?.click(); 'ok'")
            time.sleep(1.5)

            href = ev("location.href")
            title = ev("document.title")
            view = ev("document.getElementById('current-view-title')?.textContent")
            cats = ev("document.querySelectorAll('#report-categories .report-acc').length")
            counts = ev("Array.from(document.querySelectorAll('#report-categories .report-count-pill')).map(e=>e.textContent).join(',')")
            fresh = ev("document.getElementById('report-freshness')?.textContent")
            reduced = ev("window.matchMedia('(prefers-reduced-motion: reduce)').matches")
            size = ev("window.innerWidth + 'x' + window.innerHeight")

            print(f"url        : {href}")
            print(f"page title : {title}")
            print(f"viewport   : {size}")
            print(f"active view: {view}")
            print(f"categories : {cats}")
            print(f"counts     : {counts}")
            print(f"freshness  : {fresh}")
            print(f"reduced-motion (sparkler off?): {reduced}")

            ok = href.startswith(URL.rstrip("/")) and cats == 8
            print("\n" + ("[PASS] Dashboard is open and focused on the Status Report tab."
                          if ok else "[WARN] see values above"))
            return 0 if ok else 1
        except Exception as e:
            last_err = e
            time.sleep(1.2)
        finally:
            if ws:
                try:
                    ws.close()
                except Exception:
                    pass

    print(f"[FAIL] could not drive dashboard: {last_err}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
