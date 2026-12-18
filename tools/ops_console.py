#!/usr/bin/env python3
"""
ops_console.py — The persistent operator window.

Drives the isolated Chrome (port 9225, its own profile) so every manual step the
system needs lives in ONE window beside the agent, never in the operator's main
Chrome profile.

Commands:
    python tools/ops_console.py --open <name>    # navigate the ops window to a known page
    python tools/ops_console.py --where          # where is it right now
    python tools/ops_console.py --checklist      # what still needs a human
"""
import argparse
import json
import sys
import time
import urllib.request

import websocket

PORT = 9225
HOST = "localhost"

PAGES = {
    "dashboard":   "http://127.0.0.1:5178/",
    "gcp-console": "https://console.cloud.google.com/projectcreate",
    "gcp-apis":    "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
    "gcp-consent": "https://console.cloud.google.com/apis/credentials/consent",
    "gcp-creds":   "https://console.cloud.google.com/apis/credentials",
    "gmail":       "https://mail.google.com/",
    "discord-dev": "https://discord.com/developers/applications",
}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def targets():
    with urllib.request.urlopen(f"http://{HOST}:{PORT}/json/list", timeout=5) as r:
        return [t for t in json.load(r) if t.get("type") == "page"]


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

    def ev(self, expr):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True)
        return r.get("result", {}).get("value")


def attach():
    t = targets()
    if not t:
        raise RuntimeError("ops window not running (port 9225)")
    return CDP(websocket.create_connection(t[0]["webSocketDebuggerUrl"], timeout=25,
                                          origin=f"http://{HOST}:{PORT}"))


def checklist() -> int:
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
    from integration_setup import status

    s = status()
    print("\nMANUAL STEPS REMAINING")
    print("=" * 68)

    n = 1
    if not s["calendar"]["credentialsFile"]:
        print(f"{n}. [ ] Create OAuth client JSON -> jobagent/state/google_credentials.json")
        print("       ops window: --open gcp-apis, then gcp-consent, then gcp-creds")
        n += 1
    if s["calendar"]["credentialsFile"] and not s["calendar"]["tokenFile"]:
        print(f"{n}. [ ] Authorise Google Calendar")
        print("       run: python tools/integration_setup.py --auth")
        n += 1
    if not s["chat"]["ready"]:
        print(f"{n}. [ ] (Optional) Google Chat webhook -> google_chat.json")
        n += 1
    if n == 1:
        print("  Nothing outstanding — all systems configured.")

    print("=" * 68)
    print(f"calendar: {'READY' if s['calendar']['ready'] else 'pending'}"
          f" | chat: {'READY' if s['chat']['ready'] else 'pending (Discord is live)'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--open")
    ap.add_argument("--where", action="store_true")
    ap.add_argument("--checklist", action="store_true")
    a = ap.parse_args()

    if a.checklist:
        return checklist()

    try:
        cdp = attach()
    except Exception as e:
        print(f"[FAIL] {e}")
        return 1
    try:
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        if a.open:
            url = PAGES.get(a.open, a.open)
            cdp.send("Page.navigate", url=url)
            time.sleep(3)
            print(f"ops window -> {url}")
        print("now showing:", (cdp.ev("location.href") or "")[:100])
        print("title      :", (cdp.ev("document.title") or "")[:70])
        return 0
    finally:
        try:
            cdp.ws.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
