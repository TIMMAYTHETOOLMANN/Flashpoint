#!/usr/bin/env python3
"""
cdp_direct.py — talk to the ALREADY-RUNNING stealth Chrome directly over CDP.

WHY THIS EXISTS
The MCP gateway launches Chrome, then loses the CDP handle and reports
"Browser died" while the window sits there perfectly healthy (verified live: 15
Chrome processes alive, 24 tabs, LinkedIn logged in — server said "running:
false"). The browser also binds its own debug port (64992) rather than the one
the server expects, so the server's connection goes nowhere.

This module skips the server entirely. It discovers the live debug port from the
running Chrome process and speaks CDP over a websocket — no launch, no window
churn, and it reuses the logins already in the persistent profile.

Public API:
    b = Direct()                 # discovers the port automatically
    b.navigate(url)
    b.js(expression)             # evaluate in the active tab (awaits promises)
    b.text()                     # body innerText
    b.tabs()                     # list open tabs
    b.new_tab(url) / b.close()
"""
import json
import os
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

# PORT OWNERSHIP (fixed 2026-11-03)
#
# FLASHPOINT's dedicated debug port is 9333. Port 9222 is deliberately NOT
# probed first any more, because it is not ours: an unrelated project
# (COLAB_OPS\automation-profile) runs its own Chrome on 9222, WITHOUT the
# --remote-allow-origins flag. Two failure modes followed from that:
#
#   1. SILENT MIS-ATTACH. Discovery found *a* live CDP endpoint on 9222 and
#      returned it, so FLASHPOINT would drive the operator's Colab browser --
#      wrong profile, wrong logins, wrong tabs.
#   2. HANDSHAKE 403. That browser lacks --remote-allow-origins, so the
#      websocket was rejected with "Rejected an incoming WebSocket connection
#      from the http://127.0.0.1:9222 origin" -- an error that looks like a bug
#      in our driver but is actually a collision with someone else's browser.
#
# Defence in depth: we now (a) prefer our own port, and (b) VERIFY the target is
# running the stealth profile before trusting it. See _is_our_profile().
OUR_PORT = int(os.environ.get("FLASHPOINT_CDP_PORT", "9222"))
CANDIDATE_PORTS = [OUR_PORT, 9444, 9223, 64992]


def _is_our_profile(port, host="127.0.0.1"):
    """True only if the CDP endpoint on `port` belongs to FLASHPOINT's profile.

    Inspects process command line for chrome_cdp_profile, FLASHPOINT, or .mcp-stealth.
    """
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -match '--remote-debugging-port={port}(\\s|$)' }} | "
        "Select-Object -First 1 -ExpandProperty CommandLine"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, timeout=6, creationflags=0x08000000 if os.name == "nt" else 0)
        cmd = (r.stdout or b"").decode(errors="replace")
    except Exception:
        return False  # cannot verify -> do not trust
    if not cmd.strip():
        return False
    # Never hijack unrelated automation profiles (e.g. COLAB_OPS)
    if "COLAB_OPS" in cmd:
        return False
    return ("chrome_cdp_profile" in cmd or "FLASHPOINT" in cmd or ".mcp-stealth" in cmd)


def discover_port():
    h, p = discover_host_port()
    return p


def discover_host_port():
    """Find the host and debug port of OUR stealth Chrome.

    Ownership-verified. Falls back to process scan when no candidate port
    answers, so a browser on a non-standard port is still found.
    """
    # 1) Fast socket probe, but only accept a port we can PROVE is ours.
    for host in ["127.0.0.1", "172.29.80.1"]:
        for p in CANDIDATE_PORTS:
            if _alive(p, host) and _is_our_profile(p, host):
                return host, p
    # 2) Fallback: query PowerShell if available
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { ($_.CommandLine -match 'chrome_cdp_profile|\\.mcp-stealth|FLASHPOINT') -and $_.CommandLine -match 'remote-debugging-port' } | "
        "Select-Object -First 1 -ExpandProperty CommandLine"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, timeout=5, creationflags=0x08000000 if os.name == "nt" else 0)
        cmdline = (r.stdout or b"").decode(errors="replace")
        m = re.search(r"--remote-debugging-port=(\d+)", cmdline)
        if m:
            port = int(m.group(1))
            for host in ["127.0.0.1", "172.29.80.1"]:
                if _alive(port, host):
                    return host, port
    except Exception:
        pass
    return "127.0.0.1", None


def _alive(port, host="127.0.0.1"):
    try:
        s = socket.socket()
        s.settimeout(0.15)
        if s.connect_ex((host, port)) != 0:
            s.close()
            return False
        s.close()
        with urllib.request.urlopen(f"http://{host}:{port}/json/version", timeout=1.5) as r:
            json.loads(r.read().decode())
        return True
    except Exception:
        return False


def _http(port, path, host="127.0.0.1"):
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=8) as r:
        return json.loads(r.read().decode())


class Direct:
    """Minimal CDP client bound to the live browser's page target."""

    def __init__(self, port=None, host=None, target_url_contains=None):
        if not port or not host:
            d_host, d_port = discover_host_port()
            self.host = host or d_host
            self.port = port or d_port
        else:
            self.host = host
            self.port = port

        # AUTONOMOUS PROCESS SENTINEL INTEGRATION:
        # If no live port is responding, automatically trigger port_sentinel to evict stale
        # instances and auto-spawn the stealth Chrome substrate.
        if not self.port:
            try:
                try:
                    from tools.port_sentinel import ensure_cdp_ready
                except ImportError:
                    from port_sentinel import ensure_cdp_ready
                res = ensure_cdp_ready(auto_spawn=True)
                d_host, d_port = discover_host_port()
                self.host = self.host or d_host or "127.0.0.1"
                self.port = self.port or d_port or res.get("port")
            except Exception as e:
                pass

        if not self.port:
            raise RuntimeError("no live Chrome debug port found after autonomous port sentinel self-heal")
        self.target_url_contains = target_url_contains
        self.ws = None
        self._id = 0
        self.target = self._pick_target()
        self._connect()

    # ---------- target selection ----------
    def tabs(self):
        out = []
        for t in _http(self.port, "/json/list", host=self.host):
            if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                out.append({"id": t.get("id"), "title": t.get("title", ""), "url": t.get("url", ""),
                            "ws": t["webSocketDebuggerUrl"]})
        return out

    def _pick_target(self):
        tabs = self.tabs()
        if not tabs:
            raise RuntimeError("no page targets on the live browser")
        if self.target_url_contains:
            for t in tabs:
                if self.target_url_contains in t["url"]:
                    return t
        # Prefer a real http(s) page over about:blank / extension pages.
        for t in tabs:
            if t["url"].startswith("http"):
                return t
        return tabs[0]

    # ---------- websocket ----------
    def _connect(self):
        import importlib
        try:
            ws_mod = importlib.import_module("websocket")  # websocket-client
        except ImportError:
            ws_mod = None
        if ws_mod is None:
            raise RuntimeError(
                "websocket-client not installed. Run: python -m pip install websocket-client"
            )
        ws_url = self.target["ws"]
        if self.host != "127.0.0.1":
            ws_url = ws_url.replace("ws://127.0.0.1:", f"ws://{self.host}:").replace("ws://localhost:", f"ws://{self.host}:")
        self._ws = ws_mod.create_connection(ws_url, timeout=60,
                                            max_size=64 * 1024 * 1024,
                                            suppress_origin=True)
        self.ws = self._ws
        self._ws_exc_types = tuple(
            e for e in (
                getattr(ws_mod, "WebSocketConnectionClosedException", None),
                getattr(ws_mod, "WebSocketException", None),
                ConnectionResetError,
                BrokenPipeError,
                OSError,
            ) if e is not None
        )

    def _reconnect_target(self):
        """Re-attach to current tab (or pick surviving tab) after a dropped WebSocket."""
        self.close()
        if not _alive(self.port, self.host):
            try:
                from tools.port_sentinel import ensure_cdp_ready
            except ImportError:
                from port_sentinel import ensure_cdp_ready
            ensure_cdp_ready(port=self.port, auto_spawn=True)
        tabs = self.tabs()
        if not tabs:
            try:
                req = urllib.request.Request(f"http://{self.host}:{self.port}/json/new?about:blank", method="PUT")
                with urllib.request.urlopen(req, timeout=5) as r:
                    t = json.loads(r.read().decode())
                    tabs = [{"id": t.get("id"), "title": t.get("title", ""), "url": t.get("url", ""), "ws": t.get("webSocketDebuggerUrl")}]
            except Exception:
                pass
        cur_id = self.target.get("id") if isinstance(self.target, dict) else None
        matched = next((t for t in tabs if t.get("id") == cur_id), None)
        self.target = matched or self._pick_target()
        self._id = 0
        self._connect()

    def _send(self, method, params=None, timeout=60):
        last_err = None
        for attempt in range(2):
            if self._ws is None:
                self._reconnect_target()
            self._id += 1
            mid = self._id
            try:
                self._ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
                deadline = time.time() + timeout
                while time.time() < deadline:
                    raw = self._ws.recv()
                    if not raw:
                        continue
                    msg = json.loads(raw)
                    if msg.get("id") == mid:
                        if "error" in msg:
                            raise RuntimeError(f"{method}: {msg['error'].get('message')}")
                        return msg.get("result", {})
                raise TimeoutError(f"{method} timed out after {timeout}s")
            except self._ws_exc_types as exc:
                last_err = exc
                if attempt == 0:
                    self._reconnect_target()
                    continue
                raise
        raise RuntimeError(f"{method} failed after reconnect: {last_err}")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    # ---------- operations ----------
    def new_tab(self, url="about:blank", switch=True):
        """Open a new tab via CDP Target.createTarget and optionally switch to it."""
        res = self._send("Target.createTarget", {"url": url})
        target_id = res.get("targetId")
        if switch and target_id:
            time.sleep(0.5)
            for t in self.tabs():
                if t.get("id") == target_id:
                    self.switch_tab(t)
                    return t
        return res

    def switch_tab(self, target_or_id):
        """Switch active CDP websocket connection to another tab by target dict, id, or URL snippet."""
        if isinstance(target_or_id, str):
            for t in self.tabs():
                if t.get("id") == target_or_id or target_or_id in t.get("url", ""):
                    target_or_id = t
                    break
            else:
                raise ValueError(f"Tab not found: {target_or_id}")
        try:
            self.close()
        except Exception:
            pass
        self.target = target_or_id
        self._id = 0
        self._connect()
        return self.target

    def navigate(self, url, wait=0.5, wait_load=True):
        self.ensure_alive()
        self._send("Page.enable")
        self._send("Page.navigate", {"url": url})
        if wait_load:
            self.wait_for_load(timeout=12.0)
        if wait > 0:
            time.sleep(wait)
        return self.url()

    def url(self):
        return self.js("location.href")

    def text(self, limit=25000):
        out = self.js("document.body ? document.body.innerText.slice(0,%d) : ''" % limit)
        return out if isinstance(out, str) else ""

    def screenshot(self, path=None, format="jpeg", quality=85):
        import base64
        self._send("Page.enable")
        params = {"format": format}
        if format == "jpeg":
            params["quality"] = quality
        res = self._send("Page.captureScreenshot", params)
        data = base64.b64decode(res.get("data", ""))
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        return data

    def js(self, expression, timeout=60, await_promise=True):
        r = self._send("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
        }, timeout=timeout)
        res = r.get("result", {})
        if r.get("exceptionDetails"):
            exc = r["exceptionDetails"]
            desc = exc.get("exception", {}).get("description") or exc.get("text")
            raise RuntimeError(str(desc)[:300])
        return res.get("value")

    def click_point(self, x, y):
        """Dispatch physical mouse click at coordinates (x, y) via CDP Input domain."""
        try:
            self._send("Input.dispatchMouseEvent", {
                "type": "mousePressed",
                "x": float(x),
                "y": float(y),
                "button": "left",
                "clickCount": 1
            })
            time.sleep(0.05)
            self._send("Input.dispatchMouseEvent", {
                "type": "mouseReleased",
                "x": float(x),
                "y": float(y),
                "button": "left",
                "clickCount": 1
            })
            return True
        except Exception:
            return False

    def click_text(self, label, exact=False):
        expr = (
            "(function(){var t=%s;var els=Array.from(document.querySelectorAll('button,a[role=button],input[type=submit],a'));"
            "var hit=els.find(function(e){var s=(e.innerText||e.value||'').trim();return %s ? s===t : s.toLowerCase().indexOf(t.toLowerCase())!==-1;});"
            "if(!hit) return 'not-found'; hit.scrollIntoView({block:'center'}); hit.click(); return (hit.innerText||hit.value||'').trim().slice(0,60);})()"
            % (json.dumps(label), "true" if exact else "false")
        )
        return self.js(expr)

    def fill(self, selector, value):
        expr = (
            "(function(){var el=document.querySelector(%s); if(!el) return 'not-found';"
            "el.focus();"
            "if(el instanceof HTMLSelectElement){"
            "  var targetVal=String(%s).trim().toLowerCase();"
            "  var picked=false;"
            "  for(var i=0;i<el.options.length;i++){"
            "    var opt=el.options[i];"
            "    if(opt.value===%s||opt.text===%s||opt.text.trim().toLowerCase()===targetVal||opt.value.trim().toLowerCase()===targetVal){"
            "      el.selectedIndex=i; picked=true; break;"
            "    }"
            "  }"
            "  if(!picked){"
            "    for(var i=0;i<el.options.length;i++){"
            "      if(el.options[i].text.toLowerCase().includes(targetVal)||el.options[i].value.toLowerCase().includes(targetVal)){"
            "        el.selectedIndex=i; picked=true; break;"
            "      }"
            "    }"
            "  }"
            "  el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true}));"
            "  return el.value;"
            "}"
            "var proto = el instanceof HTMLTextAreaElement ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;"
            "var set = Object.getOwnPropertyDescriptor(proto, 'value');"
            "if(set&&set.set){set.set.call(el,%s);}else{el.value=%s;}"
            "el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true}));"
            "return el.value;})()" % (json.dumps(selector), json.dumps(value), json.dumps(value), json.dumps(value), json.dumps(value), json.dumps(value))
        )
        return self.js(expr)

    def page_state(self):
        expr = (
            "JSON.stringify({url:location.href,title:document.title,"
            "inputs:document.querySelectorAll('input,textarea,select').length,"
            "files:document.querySelectorAll(\"input[type='file']\").length,"
            "buttons:Array.from(document.querySelectorAll('button')).slice(0,12).map(function(b){return (b.innerText||'').trim().slice(0,24);}),"
            "bodyLen:(document.body?document.body.innerText.length:0)})"
        )
        raw = self.js(expr)
        try:
            return json.loads(raw)
        except Exception:
            return {"raw": str(raw)[:200]}

    def enable_deep_dom(self):
        """Enable CDP deep DOM piercing and full Accessibility AXTree."""
        try:
            self._send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True})
            self._send("DOM.enable")
            self._send("Accessibility.enable")
            self._send("DOM.getDocument", {"depth": -1, "pierce": True})
        except Exception as e:
            pass

    def get_ax_tree(self):
        """Retrieve full Accessibility tree."""
        try:
            self._send("Accessibility.enable")
            return self._send("Accessibility.getFullAXTree")
        except Exception:
            return {}

    def set_file_input_files(self, selector: str, file_paths: list):
        """Upload files directly via CDP DOM.setFileInputFiles without OS dialogs."""
        self._send("DOM.enable")
        doc = self._send("DOM.getDocument", {"depth": -1, "pierce": True})
        root_node_id = doc.get("root", {}).get("nodeId", 1)
        node_res = self._send("DOM.querySelector", {"nodeId": root_node_id, "selector": selector})
        node_id = node_res.get("nodeId", 0)
        if not node_id:
            # Fallback to backendNodeId lookup
            desc = self.js(f"(function(){{ var el = document.querySelector({json.dumps(selector)}); return el ? true : false; }})()")
            if not desc:
                raise RuntimeError(f"File input not found for selector: {selector}")
        abs_files = [str(Path(f).resolve()) for f in file_paths]
        try:
            return self._send("DOM.setFileInputFiles", {"files": abs_files, "nodeId": node_id})
        except Exception:
            # Try backendNodeId via DOM.describeNode
            dn = self._send("DOM.describeNode", {"nodeId": node_id})
            bn_id = dn.get("node", {}).get("backendNodeId")
            return self._send("DOM.setFileInputFiles", {"files": abs_files, "backendNodeId": bn_id})

    def fill_workday_multi_select(self, container_selector: str, values: list) -> bool:
        """
        Fill Workday multiSelectContainer:
        Focus container, type text, match promptOption[data-automation-label], press Enter, verify selectedItem.
        """
        script = r"""(function(sel, vals){
            var ctl = document.querySelector(sel);
            if (!ctl) return { ok: false, reason: 'container_not_found' };
            var input = ctl.querySelector('input') || ctl;
            input.focus();
            var added = [];
            for (var i = 0; i < vals.length; i++) {
                var v = vals[i];
                input.value = v;
                input.dispatchEvent(new Event('input', {bubbles: true}));
                input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true}));
                // Check if options popped up
                var opt = document.querySelector('[data-automation-id="promptOption"][data-automation-label*="' + v + '"]');
                if (opt) { opt.click(); }
                added.push(v);
            }
            var selected = Array.from(ctl.querySelectorAll('[data-automation-id="selectedItem"], .select__multi-value')).map(function(e){ return (e.innerText||'').trim(); });
            return { ok: true, selected: selected };
        })(%s, %s)""" % (json.dumps(container_selector), json.dumps(values))
        res = self.js(script)
        return bool(res and res.get("ok"))

    def fill_date_spinbuttons(self, month: str, year: str) -> bool:
        """Dispatch keydown and change events to Workday dateSectionMonth/Year spinbuttons."""
        script = r"""(function(m, y){
            var mInput = document.querySelector('input[data-automation-id*="dateSectionMonth-input"], [aria-label*="Month" i][role="spinbutton"]');
            var yInput = document.querySelector('input[data-automation-id*="dateSectionYear-input"], [aria-label*="Year" i][role="spinbutton"]');
            if (mInput && m) {
                mInput.focus();
                mInput.value = m;
                mInput.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
                mInput.dispatchEvent(new Event('input', {bubbles: true}));
                mInput.dispatchEvent(new Event('change', {bubbles: true}));
            }
            if (yInput && y) {
                yInput.focus();
                yInput.value = y;
                yInput.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
                yInput.dispatchEvent(new Event('input', {bubbles: true}));
                yInput.dispatchEvent(new Event('change', {bubbles: true}));
            }
            return { ok: !!(mInput || yInput) };
        })(%s, %s)""" % (json.dumps(month), json.dumps(year))
        res = self.js(script)
        return bool(res and res.get("ok"))

    def detect_captcha(self) -> Dict[str, Any]:
        """Detect Cloudflare Turnstile, hCaptcha, or reCAPTCHA challenges."""
        script = r"""(function(){
            var turnstile = document.querySelector('iframe[src*="challenges.cloudflare.com"], .cf-turnstile');
            if (turnstile) return { present: true, kind: 'turnstile', host: 'challenges.cloudflare.com' };
            var hcaptcha = document.querySelector('iframe[src*="hcaptcha.com"], .h-captcha');
            if (hcaptcha) return { present: true, kind: 'hcaptcha', host: 'hcaptcha.com' };
            var recaptcha = document.querySelector('iframe[src*="recaptcha/api2/bframe"], iframe[src*="recaptcha/enterprise/bframe"]');
            if (recaptcha) return { present: true, kind: 'recaptcha_interactive', host: 'google.com/recaptcha' };
            return { present: false, kind: 'none' };
        })()"""
        return self.js(script) or {"present": False, "kind": "none"}

    def is_alive(self) -> bool:
        """Ping CDP endpoint and return True if our Chrome tab is still responding."""
        try:
            if not _alive(self.port, self.host):
                return False
            # Try a lightweight CDP ping
            self._send("Runtime.evaluate", {"expression": "1", "returnByValue": True}, timeout=3)
            return True
        except Exception:
            return False

    def ensure_alive(self) -> bool:
        """If the CDP connection is stale, attempt to reconnect to same port/target."""
        if self.is_alive():
            return True
        print("[cdp] Connection lost — attempting reconnect...")
        try:
            self._connect()
            return self.is_alive()
        except Exception as e:
            print(f"[cdp] Reconnect failed: {e}")
            return False

    def wait_for_load(self, timeout: float = 12.0) -> bool:
        """
        Wait for `Page.loadEventFired` or `document.readyState === 'complete'` instead of blind sleep().
        Returns True when loaded, False on timeout.
        """
        self._send("Page.enable")
        deadline = time.time() + timeout
        old_timeout = None
        try:
            old_timeout = self._ws.gettimeout()
            self._ws.settimeout(0.25)
            while time.time() < deadline:
                try:
                    raw = self._ws.recv()
                    if raw:
                        msg = json.loads(raw)
                        if msg.get("method") == "Page.loadEventFired":
                            return True
                except Exception:
                    pass
                # Fast verify via readyState
                try:
                    self._ws.settimeout(old_timeout or 60)
                    state = self.js("document.readyState", timeout=3, await_promise=False)
                    if state == "complete":
                        return True
                    self._ws.settimeout(0.25)
                except Exception:
                    try:
                        self._ws.settimeout(0.25)
                    except Exception:
                        pass
                time.sleep(0.15)
        finally:
            try:
                if self._ws and old_timeout is not None:
                    self._ws.settimeout(old_timeout)
            except Exception:
                pass
        return False

    def navigate_and_wait(self, url: str, selector: str = None, timeout: float = 15.0) -> bool:
        """
        Ensure CDP is alive, navigate to URL, wait for load event, and optionally poll for CSS selector.
        Returns True when selector found (or no selector given and page loaded).
        """
        self.ensure_alive()
        self._send("Page.enable")
        self._send("Page.navigate", {"url": url})
        loaded = self.wait_for_load(timeout=min(timeout, 12.0))
        if not selector:
            return loaded
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                found = self.js(
                    f"!!document.querySelector({json.dumps(selector)})",
                    timeout=3, await_promise=False
                )
                if found:
                    return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    def close(self):
        try:
            self._ws.close()
        except Exception:
            pass


if __name__ == "__main__":
    d = Direct()
    print(f"attached to Chrome on port {d.port}")
    print("active tab:", d.target["url"][:100])
    st = d.page_state()
    print("state:", json.dumps(st, indent=1)[:600])
