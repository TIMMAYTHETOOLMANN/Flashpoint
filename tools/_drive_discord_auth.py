#!/usr/bin/env python3
"""
_drive_discord_auth.py — Drive the Discord bot install in a CDP-controlled Chrome.

Reports the page state, then (optionally) clicks Authorize. Never types credentials
and never attempts a captcha. Exits with a clear reason when human action is needed.

Usage:
    python tools/_drive_discord_auth.py --inspect
    python tools/_drive_discord_auth.py --authorize
"""
import json
import sys
import time
import urllib.request

import websocket

PORT = 9224
HOST = "localhost"
AUTH_URL = (
    "https://discord.com/api/oauth2/authorize?client_id=1580477308223881331"
    "&permissions=346112&scope=bot%20applications.commands"
    "&guild_id=1580496597199093770&disable_guild_select=true"
)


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
    t = targets()[0]
    return CDP(websocket.create_connection(t["webSocketDebuggerUrl"], timeout=25,
                                          origin=f"http://{HOST}:{PORT}")), t


def main() -> int:
    mode = "inspect"
    if "--authorize" in sys.argv:
        mode = "authorize"

    cdp, t = attach()
    try:
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")

        url = cdp.ev("location.href") or ""
        print(f"current url : {url[:120]}")

        on_login = "/login" in url
        if on_login:
            print("\nSTATE: still on Discord login. A human must sign in in THIS window.")
            # Report which fields the page expects, without filling them.
            fields = cdp.ev("""(()=>{
                const ins=[...document.querySelectorAll('input')].map(i=>({type:i.type,name:i.name||i.getAttribute('aria-label')||'',ph:i.placeholder||''}));
                return JSON.stringify(ins.slice(0,6));
            })()""")
            print(f"form fields : {fields}")
            return 3

        if "oauth2/authorize" in url or "/authorize" in url:
            print("\nSTATE: on the authorize screen")
            body = cdp.ev("document.body.innerText.slice(0,600)") or ""
            print("--- page text ---")
            print(body)
            print("-----------------")
            if "code grant" in body.lower() or "requires code grant" in body.lower():
                print("\nBLOCKER: app still requires code grant.")
                print("  Fix: Developer Portal -> OAuth2 -> Authorization Method -> Bot -> Save Changes")
                return 4
            if "captcha" in body.lower():
                print("\nBLOCKER: captcha present. Human must solve it in this window.")
                return 5

            if mode == "authorize":
                clicked = cdp.ev("""(()=>{
                    const btns=[...document.querySelectorAll('button')];
                    const b=btns.find(x=>/^authorize$/i.test((x.innerText||'').trim()));
                    if(b){b.click();return 'clicked:'+b.innerText.trim();}
                    return 'not-found:'+btns.map(x=>x.innerText.trim()).filter(Boolean).slice(0,8).join('|');
                })()""")
                print(f"\nauthorize click: {clicked}")
                time.sleep(4)
                after = cdp.ev("location.href") or ""
                print(f"after click : {after[:120]}")
                txt = cdp.ev("document.body.innerText.slice(0,400)") or ""
                print(f"page says   : {txt[:300]}")
            return 0

        # somewhere else entirely -> navigate to authorize
        print("\nSTATE: elsewhere; navigating to authorize URL")
        cdp.send("Page.navigate", url=AUTH_URL)
        time.sleep(4)
        print(f"now at      : {(cdp.ev('location.href') or '')[:120]}")
        return 0
    finally:
        try:
            cdp.ws.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
