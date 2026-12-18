#!/usr/bin/env python3
"""
visual_director.py — In-Browser Visual Overlay & Telemetry Engine for FLASHPOINT v4.0.

Provides live visual telemetry with obsidian & gold aesthetics (#d4a847 / #f0c35e):
  1. In-Browser HUD Overlay:
     - Defer attachment to DOMContentLoaded
     - Obsidian & gold theme (#d4a847 border, #f0c35e highlights)
     - Live unread notification counter queried from SQLite flashpoint.db
  2. Animated Reticle & Humanized Jittered Bézier Mouse Trajectories:
     - Calculates Cubic-Bézier curve paths with realistic micro-jitter
     - Dispatches real CDP Input.dispatchMouseEvent calls
  3. Sensitive Field Masking:
     - Automatically masks passwords, SSNs, codes, and tokens in pulse_type()
  4. Stealth DOM Cleaning:
     - stealth_dom_clean=True removes all injected overlay nodes prior to final submission
"""
import base64
import json
import math
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "jobagent" / "state"
LIVE_FRAME_PATH = STATE_DIR / "live_frame.jpg"
LIVE_STATUS_PATH = STATE_DIR / "live_status.json"

sys.path.insert(0, str(ROOT / "tools"))


def save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, str(path))


def get_sqlite_unread_count() -> int:
    try:
        from db_state import FlashpointDB
        return FlashpointDB().unread_count()
    except Exception:
        return 0


def generate_bezier_trajectory(
    p0: Tuple[float, float], p3: Tuple[float, float], steps: int = 12
) -> List[Tuple[float, float]]:
    """Generate human-like Cubic-Bézier path with realistic curvature and jitter."""
    x0, y0 = p0
    x3, y3 = p3
    dx = x3 - x0
    dy = y3 - y0
    dist = math.hypot(dx, dy)
    if dist < 5:
        return [p3]

    # Two intermediate control points offset perpendicular to direction
    perp_x = -dy / dist
    perp_y = dx / dist
    offset1 = random.uniform(-0.25, 0.25) * dist
    offset2 = random.uniform(-0.15, 0.15) * dist

    p1 = (x0 + dx * 0.33 + perp_x * offset1, y0 + dy * 0.33 + perp_y * offset1)
    p2 = (x0 + dx * 0.66 + perp_x * offset2, y0 + dy * 0.66 + perp_y * offset2)

    path = []
    for i in range(1, steps + 1):
        t = i / float(steps)
        # Cubic bezier formula
        u = 1.0 - t
        x = (u**3) * p0[0] + 3 * (u**2) * t * p1[0] + 3 * u * (t**2) * p2[0] + (t**3) * p3[0]
        y = (u**3) * p0[1] + 3 * (u**2) * t * p1[1] + 3 * u * (t**2) * p2[1] + (t**3) * p3[1]
        # Subtle subpixel jitter
        if i < steps:
            x += random.uniform(-1.0, 1.0)
            y += random.uniform(-1.0, 1.0)
        path.append((round(x, 1), round(y, 1)))
    return path


class VisualDirector:
    def __init__(self, cdp_client=None, enabled: bool = True, stealth_dom_clean: bool = True):
        self.d = cdp_client
        self.enabled = enabled
        self.stealth_dom_clean = stealth_dom_clean
        self._injected = False
        self._current_step = ""
        self._last_cursor_pos: Tuple[float, float] = (500.0, 300.0)

    def attach(self, cdp_client):
        self.d = cdp_client
        self._injected = False
        if self.enabled and self.d:
            try:
                self.d._send("Page.enable")
                self.d._send("Page.addScriptToEvaluateOnNewDocument", {"source": self.JS_INJECT_OVERLAY})
            except Exception:
                pass
            self.ensure_hud()

    JS_INJECT_OVERLAY = r"""(function(){
      function initOverlay() {
        if (document.getElementById('flashpoint-hud-root')) return;
        if (!document.body) return;

        var root = document.createElement('div');
        root.id = 'flashpoint-hud-root';
        root.style.cssText = 'all: initial; position: fixed; z-index: 2147483647; pointer-events: none; top: 0; left: 0; width: 100vw; height: 100vh; overflow: visible;';

        // HUD Floating Action Card (Obsidian & Gold Theme)
        var hud = document.createElement('div');
        hud.id = 'flashpoint-hud-banner';
        hud.style.cssText = 'position: fixed; top: 16px; right: 20px; width: 340px; background: rgba(18, 16, 12, 0.94); backdrop-filter: blur(12px); border: 1px solid #d4a847; box-shadow: 0 0 25px rgba(212, 168, 71, 0.28); border-radius: 10px; padding: 12px 16px; color: #f8fafc; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, monospace, sans-serif; z-index: 2147483647; transition: all 0.3s ease; display: flex; flex-direction: column; gap: 6px; pointer-events: none;';
        hud.innerHTML = `
          <div style="display:flex; align-items:center; justify-content:space-between; border-bottom: 1px solid rgba(212,168,71,0.25); padding-bottom: 6px;">
            <div style="display:flex; align-items:center; gap:6px;">
              <div style="width:8px; height:8px; border-radius:50%; background:#d4a847; box-shadow:0 0 8px #f0c35e; animation: fp-pulse 1.6s infinite;"></div>
              <span style="font-weight:700; color:#f0c35e; letter-spacing:1px; font-size:11px;">⚡ FLASHPOINT v4.0</span>
              <span id="fp-hud-notifs" style="display:none; margin-left:6px; background:rgba(212,168,71,0.2); border:1px solid #d4a847; color:#f0c35e; font-size:9px; font-weight:700; padding:1px 6px; border-radius:10px;"></span>
            </div>
            <span id="fp-hud-badge" style="background:rgba(212,168,71,0.15); color:#d4a847; border:1px solid #d4a847; font-size:10px; font-weight:600; padding:2px 7px; border-radius:4px; text-transform:uppercase;">MONITORING</span>
          </div>
          <div id="fp-hud-action" style="font-size:13px; font-weight:600; color:#ffffff; line-height:1.3;">Autonomous Career OS Active</div>
          <div id="fp-hud-detail" style="font-size:11px; color:#cbd5e1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">Direct CDP Substrate Initialized</div>
          <div style="display:flex; justify-content:space-between; align-items:center; margin-top:4px; font-size:10px; color:#94a3b8; border-top:1px solid rgba(212,168,71,0.12); padding-top:4px;">
            <span id="fp-hud-step">STANDBY</span>
            <span id="fp-hud-url" style="max-width:180px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">` + location.hostname + `</span>
          </div>
        `;

        // Gold Reticle Cursor
        var cursor = document.createElement('div');
        cursor.id = 'flashpoint-cursor';
        cursor.style.cssText = 'position: fixed; top: 0; left: 0; width: 28px; height: 28px; pointer-events: none; z-index: 2147483647; transform: translate3d(50vw, 50vh, 0); transition: transform 0.22s cubic-bezier(0.2, 0.9, 0.2, 1);';
        cursor.innerHTML = `
          <svg width="28" height="28" viewBox="0 0 28 28" fill="none" xmlns="http://www.w3.org/2000/svg" style="filter: drop-shadow(0 0 6px #d4a847);">
            <circle cx="14" cy="14" r="5" fill="#d4a847" fill-opacity="0.9" stroke="#ffffff" stroke-width="1.5"/>
            <line x1="14" y1="2" x2="14" y2="8" stroke="#d4a847" stroke-width="2" stroke-linecap="round"/>
            <line x1="14" y1="20" x2="14" y2="26" stroke="#d4a847" stroke-width="2" stroke-linecap="round"/>
            <line x1="2" y1="14" x2="8" y2="14" stroke="#d4a847" stroke-width="2" stroke-linecap="round"/>
            <line x1="20" y1="14" x2="26" y2="14" stroke="#d4a847" stroke-width="2" stroke-linecap="round"/>
          </svg>
          <div id="fp-cursor-ripple" style="position: absolute; top: 50%; left: 50%; width: 6px; height: 6px; margin:-3px 0 0 -3px; border-radius: 50%; border: 2px solid #f0c35e; opacity: 0; transform: scale(1); pointer-events: none;"></div>
        `;

        // Focus Ring
        var ring = document.createElement('div');
        ring.id = 'flashpoint-focus-ring';
        ring.style.cssText = 'position: absolute; border: 2px solid #d4a847; box-shadow: 0 0 16px rgba(212, 168, 71, 0.65), inset 0 0 8px rgba(212, 168, 71, 0.2); border-radius: 6px; pointer-events: none; z-index: 2147483646; transition: all 0.2s ease; opacity: 0;';

        var style = document.createElement('style');
        style.innerHTML = `
          @keyframes fp-pulse { 0% { opacity: 0.4; transform: scale(0.95); } 50% { opacity: 1; transform: scale(1.15); } 100% { opacity: 0.4; transform: scale(0.95); } }
          @keyframes fp-ripple { 0% { transform: scale(1); opacity: 1; border-color: #f0c35e; } 100% { transform: scale(8); opacity: 0; border-color: #d4a847; } }
          .fp-ripple-active { animation: fp-ripple 0.45s ease-out forwards !important; }
        `;

        root.appendChild(style);
        root.appendChild(hud);
        root.appendChild(cursor);
        document.documentElement.appendChild(root);
        document.body.appendChild(ring);
      }

      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initOverlay);
      } else {
        initOverlay();
      }
    })()"""

    def ensure_hud(self):
        if not self.d:
            return
        try:
            self.d.js(self.JS_INJECT_OVERLAY)
            self._injected = True
        except Exception:
            pass

    def clean_stealth_dom(self):
        """Remove all injected HUD elements from DOM before submission or audit."""
        if not self.d:
            return
        clean_js = r"""(function(){
          var root = document.getElementById('flashpoint-hud-root');
          if (root) root.remove();
          var ring = document.getElementById('flashpoint-focus-ring');
          if (ring) ring.remove();
          return 'CLEANED';
        })()"""
        try:
            self.d.js(clean_js)
            self._injected = False
        except Exception:
            pass

    def hud(self, action: str, detail: str, badge: str = "ACTIVE", step: Optional[str] = None):
        self._current_step = step or self._current_step
        self._broadcast_state(action, detail, badge)
        if not self.d or not self.enabled:
            return
        self.ensure_hud()

        unread = get_sqlite_unread_count()
        script = r"""(function(act, det, bdg, stp, url, unread){
          var a = document.getElementById('fp-hud-action');
          var d = document.getElementById('fp-hud-detail');
          var b = document.getElementById('fp-hud-badge');
          var s = document.getElementById('fp-hud-step');
          var u = document.getElementById('fp-hud-url');
          var n = document.getElementById('fp-hud-notifs');
          if (a) a.innerText = act;
          if (d) d.innerText = det;
          if (b) b.innerText = bdg;
          if (s && stp) s.innerText = stp;
          if (u) u.innerText = url;
          if (n) {
            if (unread > 0) {
              n.style.display = 'inline-block';
              n.innerText = '🔔 ' + unread + ' UNREAD';
            } else {
              n.style.display = 'none';
            }
          }
        })(%s, %s, %s, %s, %s, %d)""" % (
            json.dumps(str(action)[:90]),
            json.dumps(str(detail)[:120]),
            json.dumps(str(badge)[:20]),
            json.dumps(str(self._current_step or "AUTOMATION")[:30]),
            json.dumps(str(getattr(self.d, "url", lambda: "")())[:60]),
            int(unread),
        )
        try:
            self.d.js(script)
        except Exception:
            pass

    def action(self, action: str, detail: str):
        self.hud(action, detail, badge="RUNNING")

    def move_to_element(self, selector: str, action_label: Optional[str] = None, detail_label: Optional[str] = None):
        if action_label or detail_label:
            self.hud(action_label or "Targeting Element", detail_label or selector, badge="TARGETING")
        if not self.d or not self.enabled:
            return None
        self.ensure_hud()

        script = r"""(function(sel){
          var el = document.querySelector(sel);
          if (!el) return null;
          var rect = el.getBoundingClientRect();
          var x = rect.left + rect.width / 2;
          var y = rect.top + rect.height / 2;
          var cursor = document.getElementById('flashpoint-cursor');
          if (cursor) {
            cursor.style.transform = 'translate3d(' + x + 'px, ' + y + 'px, 0)';
          }
          var ring = document.getElementById('flashpoint-focus-ring');
          if (ring) {
            var scrollX = window.scrollX || document.documentElement.scrollLeft;
            var scrollY = window.scrollY || document.documentElement.scrollTop;
            ring.style.left = (rect.left + scrollX - 3) + 'px';
            ring.style.top = (rect.top + scrollY - 3) + 'px';
            ring.style.width = (rect.width + 6) + 'px';
            ring.style.height = (rect.height + 6) + 'px';
            ring.style.opacity = '1';
          }
          return { x: x, y: y };
        })(%s)""" % json.dumps(selector)
        try:
            target_pos = self.d.js(script)
            if target_pos and "x" in target_pos and "y" in target_pos:
                dest = (float(target_pos["x"]), float(target_pos["y"]))
                # Emit realistic jittered Cubic-Bezier trajectory via CDP Input.dispatchMouseEvent
                trajectory = generate_bezier_trajectory(self._last_cursor_pos, dest, steps=8)
                for pt in trajectory:
                    try:
                        self.d._send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": pt[0], "y": pt[1]})
                    except Exception:
                        pass
                self._last_cursor_pos = dest
            time.sleep(0.12)
            return target_pos
        except Exception:
            return None

    def pulse_click(self, selector: Optional[str] = None, label: Optional[str] = None):
        if selector:
            self.move_to_element(selector, action_label="Clicking", detail_label=label or selector)
        if not self.d or not self.enabled:
            return
        script = r"""(function(){
          var ripple = document.getElementById('fp-cursor-ripple');
          if (ripple) {
            ripple.classList.remove('fp-ripple-active');
            void ripple.offsetWidth;
            ripple.classList.add('fp-ripple-active');
          }
        })()"""
        try:
            self.d.js(script)
            time.sleep(0.1)
        except Exception:
            pass

    def pulse_type(self, selector: str, value: Any, label: Optional[str] = None):
        val_str = str(value)
        # Mask sensitive inputs
        is_sensitive = bool(re.search(r"password|secret|ssn|token|code|pin|credential", f"{selector} {label}".lower()))
        display_val = "••••••••" if is_sensitive else val_str
        self.move_to_element(selector, action_label="Filling Field", detail_label=f"{label or selector} -> {display_val}")
        self.pulse_click()

    def snapshot(self, save_path: Path = LIVE_FRAME_PATH):
        if not self.d:
            return None
        try:
            res = self.d._send("Page.captureScreenshot", {"format": "jpeg", "quality": 65})
            data_b64 = res.get("data", "")
            if data_b64:
                img_bytes = base64.b64decode(data_b64)
                save_path.parent.mkdir(parents=True, exist_ok=True)
                with open(save_path, "wb") as f:
                    f.write(img_bytes)
                return img_bytes
        except Exception:
            pass
        return None

    def _broadcast_state(self, action: str, detail: str, badge: str):
        try:
            unread = get_sqlite_unread_count()
            state = {
                "active": True,
                "action": action,
                "detail": detail,
                "badge": badge,
                "step": self._current_step,
                "unreadNotifications": unread,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "url": getattr(self.d, "url", lambda: "")() if self.d else "",
            }
            save_json(LIVE_STATUS_PATH, state)
        except Exception:
            pass


if __name__ == "__main__":
    vd = VisualDirector()
    print("[visual_director] FLASHPOINT Visual Director v4.0 initialized.")
    print(f"[visual_director] Unread notifications: {get_sqlite_unread_count()}")
    print(f"[visual_director] Live status path: {LIVE_STATUS_PATH}")
