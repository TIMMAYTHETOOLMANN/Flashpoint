#!/usr/bin/env python3
"""
FLASHPOINT — Autonomous Port & Process Lifecycle Sentinel
=========================================================
Ensures any required system port (Chrome CDP 9222, MCP Gateway 8000, Scout 3000)
is healthy, responsive, and available.

Predicate:
- Simply calling a port once and failing is unacceptable.
- If a port is occupied by a dead/unresponsive/stale process, the process is safely terminated.
- Socket TIME_WAIT clearance is verified.
- The required substrate (e.g. stealth Chrome CDP) is automatically spawned in the background.
- Readiness is verified via protocol health polling before yielding control to the caller.
"""

import os
import sys
import time
import socket
import json
import subprocess
import urllib.request
import urllib.error
from pathlib import Path

DEFAULT_CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

DEFAULT_USER_DATA_DIR = os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data\Default")
FLASHPOINT_CDP_USER_DATA = os.path.expandvars(r"%LOCALAPPDATA%\FLASHPOINT\chrome_cdp_profile")


def is_port_bound(port: int, host: str = "127.0.0.1") -> bool:
    """Check if a TCP port is currently accepting connections or bound."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        res = s.connect_ex((host, port))
        return res == 0


def check_cdp_health(port: int = 9222, host: str = "127.0.0.1", timeout: float = 1.5) -> dict | None:
    """Probe the CDP /json/version endpoint to verify protocol readiness."""
    url = f"http://{host}:{port}/json/version"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FLASHPOINT-Sentinel/3.5"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                return data
    except Exception:
        return None
    return None


def get_pid_binding_port(port: int) -> int | None:
    """Find the Windows PID currently listening on the specified TCP port."""
    if sys.platform != "win32":
        try:
            out = subprocess.check_output(["lsof", "-t", f"-i:{port}"], text=True).strip()
            return int(out.split()[0]) if out else None
        except Exception:
            return None

    try:
        # Use netstat on Windows to locate the PID for LISTENING state
        cmd = f"netstat -ano -p tcp | findstr :{port}"
        proc = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        for line in proc.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) >= 5 and "LISTENING" in parts:
                local_addr = parts[1]
                if local_addr.endswith(f":{port}"):
                    return int(parts[-1])
            elif len(parts) >= 4 and not parts[1].endswith(f":{port}") and parts[2].endswith(f":{port}"):
                return int(parts[-1])
    except Exception:
        pass

    # Fallback to PowerShell Get-NetTCPConnection (filter Listen + First 1 so multi-row sockets don't fail)
    try:
        ps_cmd = f"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty OwningProcess"
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True)
        out = proc.stdout.strip()
        if out and out.isdigit():
            return int(out)
    except Exception:
        pass

    return None


def kill_pid_safely(pid: int, timeout_sec: float = 3.0) -> bool:
    """Safely terminate a PID and verify termination."""
    if pid <= 4:  # Never touch System / Idle processes
        return False

    try:
        if sys.platform == "win32":
            subprocess.run(f"taskkill /PID {pid} /T /F", shell=True, capture_output=True)
        else:
            os.kill(pid, 15)
            time.sleep(0.5)
            try:
                os.kill(pid, 9)
            except OSError:
                pass
    except Exception:
        return False

    # Verify process death
    start = time.time()
    while time.time() - start < timeout_sec:
        if sys.platform == "win32":
            check = subprocess.run(f"tasklist /FI \"PID eq {pid}\"", shell=True, capture_output=True, text=True)
            if str(pid) not in check.stdout:
                return True
        time.sleep(0.3)
    return True


def clear_port(port: int, wait_clear_sec: float = 3.0) -> bool:
    """Evict any process occupying the port and wait for socket release."""
    pid = get_pid_binding_port(port)
    if pid:
        sys.stderr.write(f"[PORT-SENTINEL] Port {port} occupied by PID {pid}. Evicting stale process...\n")
        kill_pid_safely(pid)

    # Wait for TIME_WAIT / release
    start = time.time()
    while time.time() - start < wait_clear_sec:
        if not is_port_bound(port):
            return True
        time.sleep(0.2)
    return not is_port_bound(port)


def find_chrome_binary() -> str | None:
    """Locate the installed Google Chrome binary."""
    for p in DEFAULT_CHROME_PATHS:
        if os.path.exists(p):
            return p
    return None


def spawn_chrome_cdp(
    port: int = 9222,
    user_data_dir: str | None = None,
    headless: bool = False,
    extra_flags: list[str] | None = None,
) -> int:
    """Spawn an instance of Google Chrome with remote debugging on the specified port."""
    chrome_bin = find_chrome_binary()
    if not chrome_bin:
        raise RuntimeError("Google Chrome executable not found on host machine.")

    profile_dir = user_data_dir or FLASHPOINT_CDP_USER_DATA
    os.makedirs(profile_dir, exist_ok=True)

    args = [
        chrome_bin,
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--disable-background-networking",
        "--disable-background-timer-throttling",
        "--disable-client-side-phishing-detection",
        "--disable-default-apps",
        "--disable-extensions",
        "--disable-popup-blocking",
        "--disable-prompt-on-repost",
        "--disable-sync",
        "--disable-translate",
        "--metrics-recording-only",
        "--safebrowsing-disable-auto-update",
        "--disable-blink-features=AutomationControlled",
    ]

    if headless:
        args.append("--headless=new")

    if extra_flags:
        args.extend(extra_flags)

    # Always provide about:blank to keep the substrate window active
    args.append("about:blank")

    # Launch detached background process
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

    proc = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )
    return proc.pid


def ensure_cdp_ready(
    port: int = 9222,
    max_wait_sec: float = 12.0,
    auto_spawn: bool = True,
    headless: bool = False,
) -> dict:
    """
    Core Entrypoint:
    1. Checks if port is alive and responding to CDP protocol.
    2. If alive, returns health data immediately.
    3. If port is bound by an unresponsive or wrong process, clears it safely.
    4. Automatically spawns Chrome if auto_spawn=True.
    5. Polls readiness with backoff until verified healthy.
    """
    health = check_cdp_health(port)
    if health:
        return {"status": "already_healthy", "port": port, "health": health}

    if not auto_spawn:
        raise RuntimeError(f"CDP port {port} is not responding and auto_spawn is disabled.")

    # If port is bound but not responding to CDP, clear it
    if is_port_bound(port):
        sys.stderr.write(f"[PORT-SENTINEL] Port {port} is bound but protocol is unresponsive. Evicting...\n")
        clear_port(port)

    # Spawn Chrome CDP substrate
    sys.stderr.write(f"[PORT-SENTINEL] Spawning Google Chrome substrate with remote debugging on port {port}...\n")
    pid = spawn_chrome_cdp(port=port, headless=headless)

    # Poll for protocol readiness
    start = time.time()
    delay = 0.25
    while time.time() - start < max_wait_sec:
        health = check_cdp_health(port)
        if health:
            sys.stderr.write(f"[PORT-SENTINEL] Port {port} verified READY in {time.time()-start:.2f}s (Browser: {health.get('Browser')})\n")
            return {
                "status": "spawned_and_ready",
                "port": port,
                "pid": pid,
                "health": health,
                "elapsed": round(time.time() - start, 2),
            }
        time.sleep(delay)
        delay = min(delay * 1.3, 1.0)

    raise TimeoutError(f"Chrome CDP on port {port} failed to become healthy within {max_wait_sec}s.")


def ensure_generic_port_ready(
    port: int,
    spawn_command: list[str] | None = None,
    max_wait_sec: float = 10.0,
) -> bool:
    """Ensure any generic service port is listening, clearing hung processes if necessary."""
    if is_port_bound(port):
        return True

    if not spawn_command:
        return False

    clear_port(port)
    subprocess.Popen(spawn_command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    start = time.time()
    while time.time() - start < max_wait_sec:
        if is_port_bound(port):
            return True
        time.sleep(0.3)
    return is_port_bound(port)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="FLASHPOINT Port & Process Sentinel")
    parser.add_argument("--port", type=int, default=9222, help="Port to probe/manage (default: 9222)")
    parser.add_argument("--auto-spawn", action="store_true", help="Automatically spawn Chrome if port is offline")
    parser.add_argument("--kill", action="store_true", help="Force terminate process occupying the port")
    parser.add_argument("--check-only", action="store_true", help="Check status and exit without changing state")
    parser.add_argument("--headless", action="store_true", help="Spawn Chrome in headless mode")

    args = parser.parse_args()

    if args.kill:
        cleared = clear_port(args.port)
        print(json.dumps({"port": args.port, "cleared": cleared}))
        sys.exit(0 if cleared else 1)

    if args.check_only:
        bound = is_port_bound(args.port)
        health = check_cdp_health(args.port) if bound else None
        pid = get_pid_binding_port(args.port) if bound else None
        res = {"port": args.port, "bound": bound, "pid": pid, "health": health}
        print(json.dumps(res, indent=2))
        sys.exit(0 if health else 1)

    try:
        res = ensure_cdp_ready(port=args.port, auto_spawn=args.auto_spawn, headless=args.headless)
        print(json.dumps(res, indent=2))
        sys.exit(0)
    except Exception as e:
        sys.stderr.write(f"ERROR: {e}\n")
        sys.exit(1)
