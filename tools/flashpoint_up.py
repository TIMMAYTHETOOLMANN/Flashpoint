#!/usr/bin/env python3
"""
flashpoint_up.py — Single entry point that brings up EVERY FLASHPOINT resource.

One command → full stack. Idempotent: safe to run repeatedly, only starts what is
down. This is what the scheduled task calls at logon, and what a human calls after
a reboot.

Brings up:
    1. Dashboard server      (port 5178)   node jobagent/autonomy/gui.mjs
    2. Ops browser window    (port 9225)   isolated profile, app-mode
    3. Discord bridge        (gateway ws)   node discord_bridge.mjs
    4. Daily maintenance     (scheduled task)

Usage:
    python tools/flashpoint_up.py            # bring up everything, report
    python tools/flashpoint_up.py --status   # report only, start nothing
    python tools/flashpoint_up.py --down     # stop the runtime processes
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "jobagent" / "state"
TOOLS = ROOT / "tools"
LOGS = STATE / "logs"

DASH_PORT = 5178
OPS_PORT = 9225
DISCORD_BRIDGE = ROOT / "jobagent" / "autonomy" / "discord_bridge.mjs"
GUI = ROOT / "jobagent" / "autonomy" / "gui.mjs"

NODE_CANDIDATES = [r"C:\Program Files\nodejs\node.exe", shutil.which("node") or ""]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def find_node() -> str:
    for c in NODE_CANDIDATES:
        if c and Path(c).exists():
            return c
    return "node"


def detect_python() -> str:
    cand = Path(r"C:\Users\timot\AppData\Local\Programs\Python\Python312\python.exe")
    return str(cand) if cand.exists() else sys.executable


def http_ok(port: int, path: str = "/api/heartbeat") -> bool:
    for host in ("127.0.0.1", "localhost"):
        try:
            with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=2) as r:
                return r.status == 200
        except Exception:
            continue
    return False


def port_listening(port: int) -> bool:
    try:
        return bool(http_ok(port, "/json/version"))
    except Exception:
        return False


def _cim_processes() -> list:
    """Return [(pid, commandline)] using PowerShell CIM (robust to line wrapping)."""
    try:
        ps = (
            "Get-CimInstance Win32_Process -Filter \"Name='node.exe' or Name='chrome.exe'\" | "
            "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
        )
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                             capture_output=True, text=True, timeout=40).stdout.strip()
        if not out:
            return []
        data = json.loads(out)
        if isinstance(data, dict):
            data = [data]
        return [(int(d.get("ProcessId")), d.get("CommandLine") or "") for d in data]
    except Exception:
        return []


def procs_matching(needle: str) -> list:
    return [pid for pid, cmd in _cim_processes() if needle in cmd]


def proc_ids_for_profile(profile_name: str) -> list:
    # Only top-level browser processes (drop renderer/GPU children).
    return [pid for pid, cmd in _cim_processes()
            if profile_name in cmd and "--type=" not in cmd]


def start_dashboard() -> bool:
    if http_ok(DASH_PORT):
        return True
    LOGS.mkdir(parents=True, exist_ok=True)
    node = find_node()
    out = open(LOGS / "gui.log", "ab")
    err = open(LOGS / "gui.err", "ab")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0
    subprocess.Popen([node, str(GUI)], cwd=str(ROOT), creationflags=flags,
                     stdout=out, stderr=err, stdin=subprocess.DEVNULL, close_fds=True)
    for _ in range(40):
        time.sleep(0.5)
        if http_ok(DASH_PORT):
            return True
    return False


def start_ops_window() -> bool:
    r = subprocess.run([detect_python(), str(TOOLS / "ops_window.py"), "--launch", "--page", "dashboard"],
                       cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    return "ready" in (r.stdout or "") or "already running" in (r.stdout or "")


def start_discord_bridge() -> bool:
    existing = procs_matching("discord_bridge")
    if len(existing) > 1:
        # Duplicate gateways both answer messages -> double sends. Keep the oldest.
        for pid in sorted(existing)[:-1]:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return True
    if existing:
        return True
    LOGS.mkdir(parents=True, exist_ok=True)
    node = find_node()
    out = open(LOGS / "discord_bridge.log", "ab")
    err = open(LOGS / "discord_bridge.err", "ab")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS if sys.platform == "win32" else 0
    subprocess.Popen([node, str(DISCORD_BRIDGE)], cwd=str(ROOT), creationflags=flags,
                     stdout=out, stderr=err, stdin=subprocess.DEVNULL, close_fds=True)
    for _ in range(30):
        time.sleep(0.5)
        if procs_matching("discord_bridge"):
            return True
    return False


def ensure_maintenance_task() -> bool:
    try:
        q = subprocess.run(["schtasks", "/query", "/tn", "FLASHPOINT Maintenance"],
                           capture_output=True, text=True, timeout=20)
        if q.returncode == 0:
            return True
        py = detect_python()
        tr = f'"{py}" "{TOOLS / "maintenance.py"}" --run --apply'
        subprocess.run(["schtasks", "/create", "/tn", "FLASHPOINT Maintenance", "/tr", tr,
                        "/sc", "daily", "/st", "07:00", "/f"],
                       capture_output=True, text=True, timeout=30)
        return True
    except Exception:
        return False


def report(start: bool) -> int:
    results = {}

    dash = http_ok(DASH_PORT) if not start else start_dashboard()
    results["dashboard"] = {"ok": dash, "port": DASH_PORT}

    if start:
        results["ops_window"] = {"ok": start_ops_window(), "port": OPS_PORT}
        results["discord_bridge"] = {"ok": start_discord_bridge()}
        results["maintenance_task"] = {"ok": ensure_maintenance_task()}
    else:
        results["ops_window"] = {"ok": port_listening(OPS_PORT), "port": OPS_PORT}
        results["discord_bridge"] = {"ok": bool(procs_matching("discord_bridge"))}
        q = subprocess.run(["schtasks", "/query", "/tn", "FLASHPOINT Maintenance"],
                           capture_output=True, text=True)
        results["maintenance_task"] = {"ok": q.returncode == 0}

    # Data readiness
    try:
        sys.path.insert(0, str(TOOLS))
        from integration_setup import status as istatus
        s = istatus()
        results["calendar"] = {"ok": s["calendar"]["ready"]}
        results["google_chat"] = {"ok": s["chat"]["ready"]}
    except Exception:
        results["calendar"] = {"ok": False}
        results["google_chat"] = {"ok": False}

    print("\nFLASHPOINT — ALL RESOURCES")
    print("=" * 62)
    labels = {
        "dashboard": "Dashboard server",
        "ops_window": "Ops browser window",
        "discord_bridge": "Discord bridge",
        "maintenance_task": "Daily maintenance task",
        "calendar": "Google Calendar OAuth",
        "google_chat": "Google Chat webhook",
    }
    all_ok = True
    for key, label in labels.items():
        ok = results.get(key, {}).get("ok")
        mark = "OK  " if ok else "DOWN"
        if not ok and key not in ("calendar", "google_chat"):
            all_ok = False
        extra = f"  (port {results[key]['port']})" if results.get(key, {}).get("port") else ""
        print(f"  [{mark}] {label}{extra}")
    print("=" * 62)
    print("Runtime : " + ("all services up" if all_ok else "SERVICE DOWN — see above"))
    print("Creds   : " + ("all configured" if results["calendar"]["ok"] and results["google_chat"]["ok"]
                         else "calendar/chat still need operator setup"))
    return 0 if all_ok else 1


def down() -> int:
    for pid in procs_matching("discord_bridge"):
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        print(f"stopped discord bridge {pid}")
    for pid in procs_matching("gui.mjs"):
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        print(f"stopped dashboard {pid}")
    for pid in proc_ids_for_profile("_chrome_ops_profile"):
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        print(f"stopped ops window {pid}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Bring up every FLASHPOINT resource")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--down", action="store_true")
    a = ap.parse_args()
    if a.down:
        return down()
    return report(start=not a.status)


if __name__ == "__main__":
    sys.exit(main())
