#!/usr/bin/env python3
"""
chrome_launch.py — Convenience launcher for Stealth Chrome CDP on port 9222.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from port_sentinel import ensure_cdp_ready

def main():
    target_url = sys.argv[1] if len(sys.argv) > 1 else "about:blank"
    res = ensure_cdp_ready(port=9222)
    print(f"[CHROME-LAUNCH] Chrome active on port 9222 (PID: {res.get('pid')}) -> {target_url}")

if __name__ == "__main__":
    main()
