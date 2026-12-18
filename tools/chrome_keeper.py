#!/usr/bin/env python3
"""
chrome_keeper.py — Autonomous Chrome CDP Supervisor & Health Keeper for FLASHPOINT v4.2.

Maintains a persistent, self-healing Google Chrome substrate on remote debugging port 9222.
Features single-instance PID lockfile, line-buffered logging, and zero-tab recovery.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from port_sentinel import check_cdp_health, ensure_cdp_ready

PID_FILE = ROOT / "jobagent" / "state" / "chrome_keeper.pid"


def _pid_alive(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        out = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}", "/NH"], text=True, stderr=subprocess.DEVNULL)
        return str(pid) in out and "python" in out.lower()
    except Exception:
        return False


def _ensure_page_target(port: int) -> None:
    """Keep Chrome alive with at least one page target if user closed all tabs."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
            targets = json.loads(r.read().decode("utf-8"))
        pages = [t for t in targets if t.get("type") == "page"]
        if not pages:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT")
            urllib.request.urlopen(req, timeout=2).read()
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="FLASHPOINT Chrome Keeper")
    parser.add_argument("--port", type=int, default=9222, help="CDP Port (default: 9222)")
    parser.add_argument("--interval", type=int, default=5, help="Health check interval seconds (default: 5)")
    args = parser.parse_args()

    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if _pid_alive(old_pid):
                print(f"[KEEPER] Already running under PID {old_pid}. Exiting duplicate.")
                return
        except Exception:
            pass
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    print(f"=== FLASHPOINT CHROME KEEPER (PID={os.getpid()}, Port={args.port}, Interval={args.interval}s) ===")
    try:
        while True:
            try:
                health = check_cdp_health(port=args.port)
                if not health:
                    print(f"[KEEPER] Port {args.port} offline. Re-spawning Chrome substrate...")
                    res = ensure_cdp_ready(port=args.port)
                    print(f"[KEEPER] Chrome substrate active (PID: {res.get('pid')})")
                else:
                    _ensure_page_target(args.port)
            except Exception as e:
                print(f"[KEEPER] Error during health check: {e}")
            time.sleep(args.interval)
    finally:
        try:
            if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    main()
