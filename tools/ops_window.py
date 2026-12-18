#!/usr/bin/env python3
"""
ops_window.py — Launch the persistent operator Chrome window.

Chrome started from an agent shell dies with that shell. This launcher uses
subprocess.CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS so the browser survives the
caller, with its own user-data-dir so it never touches the operator's main profile.

Usage:
    python tools/ops_window.py --launch [--page dashboard|gcp-apis|...]
    python tools/ops_window.py --status
    python tools/ops_window.py --close
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "jobagent" / "state" / "_chrome_ops_profile"
PORT = 9225
HOST = "localhost"

PAGES = {
    "dashboard":   "http://127.0.0.1:5178/",
    "gcp-console": "https://console.cloud.google.com/projectcreate",
    "gcp-apis":    "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
    "gcp-consent": "https://console.cloud.google.com/apis/oauth-consent",
    "gcp-creds":   "https://console.cloud.google.com/apis/credentials",
    "gmail":       "https://mail.google.com/",
    "discord-dev": "https://discord.com/developers/applications",
}

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def find_chrome():
    for c in CHROME_CANDIDATES:
        if Path(c).exists():
            return c
    return None


def alive() -> bool:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/json/version", timeout=2) as r:
            return bool(json.load(r).get("Browser"))
    except Exception:
        return False


def launch(page: str = "dashboard") -> int:
    if alive():
        print(f"[OK] ops window already running on port {PORT}")
        return navigate(page)

    chrome = find_chrome()
    if not chrome:
        print("[FAIL] Chrome not found")
        return 1

    PROFILE.mkdir(parents=True, exist_ok=True)
    url = PAGES.get(page, page if page.startswith("http") else PAGES["dashboard"])
    args = [
        chrome,
        f"--remote-debugging-port={PORT}",
        "--remote-allow-origins=*",
        f"--user-data-dir={PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1500,1000",
        "--window-position=80,40",
        "--app=" + url,
    ]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    p = subprocess.Popen(args, creationflags=flags, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL)
    print(f"[..] launched chrome pid {p.pid}, waiting for CDP")
    for i in range(40):
        time.sleep(0.5)
        if alive():
            print(f"[OK] ops window ready after {(i+1)*0.5:.1f}s -> {url}")
            return 0
    print("[FAIL] CDP never came up")
    return 1


def navigate(page: str) -> int:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{PORT}/json/list", timeout=5) as r:
            pages = [t for t in json.load(r) if t.get("type") == "page"]
        if not pages:
            print("[FAIL] no page target")
            return 1
        import websocket
        ws = websocket.create_connection(pages[0]["webSocketDebuggerUrl"], timeout=20,
                                         origin=f"http://{HOST}:{PORT}")
        url = PAGES.get(page, page)
        ws.send(json.dumps({"id": 1, "method": "Page.navigate", "params": {"url": url}}))
        time.sleep(2.5)
        ws.close()
        print(f"[OK] ops window -> {url}")
        return 0
    except Exception as e:
        print(f"[FAIL] navigate: {e}")
        return 1


def status() -> int:
    up = alive()
    print(f"ops window running : {up}")
    print(f"port               : {PORT}")
    print(f"profile            : {PROFILE}")
    if up:
        try:
            with urllib.request.urlopen(f"http://{HOST}:{PORT}/json/list", timeout=5) as r:
                for t in json.load(r):
                    if t.get("type") == "page":
                        print(f"showing            : {(t.get('url') or '')[:90]}")
        except Exception:
            pass
    return 0 if up else 1


def close() -> int:
    try:
        subprocess.run(["taskkill", "/F", "/FI", f"WINDOWTITLE eq*"], capture_output=True)
    except Exception:
        pass
    # kill by profile match
    try:
        out = subprocess.run(
            ["wmic", "process", "where", "name='chrome.exe'", "get", "ProcessId,CommandLine"],
            capture_output=True, text=True, timeout=20,
        ).stdout
        for line in out.splitlines():
            if "_chrome_ops_profile" in line:
                pid = line.strip().split()[-1]
                if pid.isdigit():
                    subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
                    print(f"closed pid {pid}")
    except Exception as e:
        print("close issue:", e)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="FLASHPOINT persistent ops window")
    ap.add_argument("--launch", action="store_true")
    ap.add_argument("--page", default="dashboard")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--close", action="store_true")
    a = ap.parse_args()

    if a.close:
        return close()
    if a.status:
        return status()
    return launch(a.page)


if __name__ == "__main__":
    sys.exit(main())
