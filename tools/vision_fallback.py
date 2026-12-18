#!/usr/bin/env python3
"""
vision_fallback.py — Visual Coordinate & Layout Fallback Engine for Custom / Non-Standard Controls.

Provides visual fallback mechanisms when standard CSS / XPath / ARIA selectors fail
or elements reside within shadow DOM / dynamic canvases / custom web components:
  1. Element visual location via text heuristics, placeholder matching, label proximity,
     and bounding client rects.
  2. Animated reticle positioning and visual pulse feedback via VisualDirector.
  3. Direct CDP coordinate-based typing and mouse dispatching.
"""
import json
import time


class VisionFallback:
    def __init__(self, visual_director=None):
        self.visual = visual_director

    def locate_element_visually(self, direct_client, label_or_text):
        """
        Locates an element on the live page by visible text, label, aria-label,
        or placeholder, and returns its center coordinates {'x': float, 'y': float}
        within the viewport, or None if not found.
        """
        if not direct_client or not label_or_text:
            return None

        js_locate = r"""(function(targetText) {
            function isVisible(el) {
                if (!el) return false;
                var r = el.getBoundingClientRect();
                return (r.width > 0 && r.height > 0) &&
                       window.getComputedStyle(el).display !== 'none' &&
                       window.getComputedStyle(el).visibility !== 'hidden';
            }

            var query = String(targetText).toLowerCase().trim();
            if (!query) return null;

            // 1. Search buttons, links, inputs, and elements with explicit labels
            var candidates = Array.from(document.querySelectorAll(
                'button, input, select, textarea, [role="button"], [role="combobox"], [role="checkbox"], [role="radio"], a, label, h1, h2, h3, h4, [data-automation-id]'
            ));

            // Priority match: inputs where label text matches query
            for (var i = 0; i < candidates.length; i++) {
                var el = candidates[i];
                if (!isVisible(el)) continue;

                var txt = (el.innerText || el.textContent || '').toLowerCase().trim();
                var aria = (el.getAttribute('aria-label') || '').toLowerCase().trim();
                var placeholder = (el.getAttribute('placeholder') || '').toLowerCase().trim();
                var val = (el.value || '').toLowerCase().trim();
                var autoId = (el.getAttribute('data-automation-id') || '').toLowerCase().trim();

                // If element is a label or heading, see if an adjacent or nested input exists
                if (el.tagName === 'LABEL' || /^h[1-6]$/.test(el.tagName)) {
                    if (txt.indexOf(query) !== -1) {
                        // Check for input linked by 'for'
                        if (el.htmlFor) {
                            var targetInput = document.getElementById(el.htmlFor);
                            if (targetInput && isVisible(targetInput)) {
                                var ir = targetInput.getBoundingClientRect();
                                return { x: ir.left + ir.width / 2, y: ir.top + ir.height / 2 };
                            }
                        }
                        // Check nested input
                        var nested = el.querySelector('input, select, textarea');
                        if (nested && isVisible(nested)) {
                            var nr = nested.getBoundingClientRect();
                            return { x: nr.left + nr.width / 2, y: nr.top + nr.height / 2 };
                        }
                        // Check following sibling
                        var sibling = el.nextElementSibling;
                        if (sibling) {
                            var sibInput = sibling.matches('input, select, textarea') ? sibling : sibling.querySelector('input, select, textarea');
                            if (sibInput && isVisible(sibInput)) {
                                var sr = sibInput.getBoundingClientRect();
                                return { x: sr.left + sr.width / 2, y: sr.top + sr.height / 2 };
                            }
                        }
                    }
                }

                // Direct element match
                if (aria.indexOf(query) !== -1 || placeholder.indexOf(query) !== -1 || autoId.indexOf(query) !== -1 || txt === query || (txt.length < 80 && txt.indexOf(query) !== -1)) {
                    var r = el.getBoundingClientRect();
                    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
                }
            }

            // 2. Fallback: search all elements with text match
            var allElements = Array.from(document.querySelectorAll('div, span, p')).filter(isVisible);
            for (var j = 0; j < allElements.length; j++) {
                var elem = allElements[j];
                var t = (elem.innerText || elem.textContent || '').toLowerCase().trim();
                if (t === query || (t.length <= 60 && t.indexOf(query) !== -1)) {
                    var rect = elem.getBoundingClientRect();
                    return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
                }
            }

            return null;
        })(%s)""" % json.dumps(label_or_text)

        try:
            coords = direct_client.js(js_locate)
            if coords and isinstance(coords, dict) and "x" in coords and "y" in coords:
                return {"x": float(coords["x"]), "y": float(coords["y"])}
        except Exception:
            pass
        return None

    def click_at(self, direct_client, x, y, label=""):
        """
        Animates the visual director reticle to (x, y) with click ripple,
        and dispatches native CDP mousePressed and mouseReleased events.
        """
        if self.visual:
            try:
                self.visual.pulse_click(label=label or f"Click ({int(x)}, {int(y)})")
            except Exception:
                pass

        if direct_client:
            try:
                direct_client._send("Input.dispatchMouseEvent", {
                    "type": "mouseMoved",
                    "x": int(x),
                    "y": int(y)
                })
                time.sleep(0.04)
                direct_client._send("Input.dispatchMouseEvent", {
                    "type": "mousePressed",
                    "button": "left",
                    "clickCount": 1,
                    "x": int(x),
                    "y": int(y)
                })
                time.sleep(0.05)
                direct_client._send("Input.dispatchMouseEvent", {
                    "type": "mouseReleased",
                    "button": "left",
                    "clickCount": 1,
                    "x": int(x),
                    "y": int(y)
                })
            except Exception:
                pass

    def type_at(self, direct_client, x, y, text, label=""):
        """
        Focuses the element at (x, y) via CDP click, clears existing text,
        and inputs the text string via CDP Input.insertText / Input.dispatchKeyEvent.
        """
        self.click_at(direct_client, x, y, label=label or f"Type ({int(x)}, {int(y)})")
        time.sleep(0.08)

        if direct_client and text is not None:
            try:
                # Select all and clear
                direct_client._send("Input.dispatchKeyEvent", {
                    "type": "rawKeyDown",
                    "windowsVirtualKeyCode": 65,
                    "modifiers": 2
                })
                direct_client._send("Input.dispatchKeyEvent", {
                    "type": "keyUp",
                    "windowsVirtualKeyCode": 65,
                    "modifiers": 2
                })
                direct_client._send("Input.dispatchKeyEvent", {
                    "type": "rawKeyDown",
                    "windowsVirtualKeyCode": 8
                })
                direct_client._send("Input.dispatchKeyEvent", {
                    "type": "keyUp",
                    "windowsVirtualKeyCode": 8
                })
                # Insert text
                direct_client._send("Input.insertText", {"text": str(text)})
            except Exception:
                pass
