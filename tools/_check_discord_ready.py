#!/usr/bin/env python3
"""
_check_discord_ready.py — One-shot readiness check for the Discord control channel.

Reports every prerequisite in one place so there is no guessing about why buttons
or commands are not responding.

    python tools/_check_discord_ready.py
"""
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

UA = "DiscordBot (https://flashpoint.local, 1.0)"


def get(url, token):
    req = urllib.request.Request(url, headers={"Authorization": f"Bot {token}", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def main() -> int:
    cfg = json.loads((ROOT / "jobagent/state/discord.json").read_text(encoding="utf-8"))
    tok, ch = cfg.get("token", ""), cfg.get("channelId", "")

    print("\nDISCORD READINESS")
    print("=" * 64)

    ok = True

    # 1. auth
    try:
        me = get("https://discord.com/api/v10/users/@me", tok)
        print(f"  [OK  ] auth            {me.get('username')}")
    except Exception as e:
        print(f"  [FAIL] auth            {e}")
        return 1

    # 2. guild
    try:
        guilds = get("https://discord.com/api/v10/users/@me/guilds", tok)
        print(f"  [{'OK  ' if guilds else 'FAIL'}] guilds          {len(guilds)}")
        ok = ok and bool(guilds)
    except Exception as e:
        print(f"  [FAIL] guilds          {e}")
        ok = False

    # 3. channel
    try:
        c = get(f"https://discord.com/api/v10/channels/{ch}", tok)
        print(f"  [OK  ] channel         #{c.get('name')}")
    except Exception as e:
        print(f"  [FAIL] channel         {e}")
        ok = False

    # 4. privileged intent
    try:
        app = get("https://discord.com/api/v10/applications/@me", tok)
        mc = bool(int(app.get("flags", 0)) & (1 << 18))
        print(f"  [{'OK  ' if mc else 'FAIL'}] message content {'enabled' if mc else 'DISABLED'}")
        if not mc:
            print("         -> Buttons and commands will NOT fire until this is on.")
            print("         -> https://discord.com/developers/applications/1580477308223881331/bot")
            print("            Privileged Gateway Intents -> MESSAGE CONTENT INTENT -> Save")
            ok = False
    except Exception as e:
        print(f"  [FAIL] app flags       {e}")
        ok = False

    # 5. bridge process
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | "
             "Where-Object { $_.CommandLine -like '*discord_bridge*' } | Measure-Object | "
             "Select-Object -ExpandProperty Count"],
            capture_output=True, text=True, timeout=40).stdout.strip()
        n = int(out or "0")
        print(f"  [{'OK  ' if n else 'FAIL'}] bridge          {n} process(es)")
        ok = ok and n > 0
    except Exception as e:
        print(f"  [FAIL] bridge          {e}")
        ok = False

    print("=" * 64)
    if ok:
        print("READY — buttons and commands are live.")
    else:
        print("NOT READY — resolve the FAIL lines above.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
