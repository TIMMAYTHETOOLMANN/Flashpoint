#!/usr/bin/env python3
"""
discord_setup.py — Configure and verify the Discord control channel.

    python tools/discord_setup.py --status   # what is configured
    python tools/discord_setup.py --open     # open the Discord developer pages
    python tools/discord_setup.py --verify   # live handshake + post a test message
    python tools/discord_setup.py --write --token XXX --channel YYY

Never prints the token back in full.
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "jobagent" / "state" / "discord.json"
API = "https://discord.com/api/v10"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def load() -> dict:
    try:
        return json.loads(CFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def call(token: str, method: str, path: str, body=None):
    req = urllib.request.Request(
        f"{API}{path}",
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={
            "Authorization": f"Bot {token}",
            "Content-Type": "application/json",
            # Discord fronted by Cloudflare rejects the default urllib UA with
            # "403 error code: 1010". A normal UA gets through.
            "User-Agent": "DiscordBot (https://flashpoint.local, 1.0)",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode() or "{}")


def mask(t: str) -> str:
    if not t:
        return "(none)"
    return t[:6] + "…" + t[-4:] if len(t) > 12 else "(set)"


def token_shape(t: str) -> dict:
    """
    Discord bot tokens are three dot-separated base64url segments.
    A bare 32/64-char hex string is an Application ID or OAuth2 Client Secret,
    which authenticate nothing on the Bot API. Catch that locally.
    """
    t = (t or "").strip()
    looks_hex = bool(t) and all(c in "0123456789abcdefABCDEF" for c in t)
    segs = t.split(".")
    # A real bot token: exactly 3 non-empty segments, base64url-ish charset.
    charset_ok = all(c.isalnum() or c in "-_." for c in t)
    ok = len(segs) == 3 and all(segs) and not looks_hex and charset_ok
    if ok:
        return {"ok": True, "hint": ""}
    if not t:
        return {"ok": False, "hint": "no token"}
    if looks_hex and len(t) in (32, 64):
        kind = "Application (client) ID" if len(t) == 32 else "Public Key or Client Secret"
        return {
            "ok": False,
            "hint": (
                f"This looks like the Discord {kind}, not a bot token. "
                "Those live under General Information / OAuth2. "
                "A bot token is on the Bot tab and has the form XXXXXX.YYYYYY.ZZZZZZ "
                "(three dot-separated parts)."
            ),
        }
    return {
        "ok": False,
        "hint": (
            f"Token shape unrecognised ({len(segs)} segment(s), {len(t)} chars). "
            "Expected three dot-separated parts from the Bot tab."
        ),
    }


def status() -> int:
    cfg = load()
    tok = cfg.get("token", "")
    ch = cfg.get("channelId", "")
    print("\nDISCORD CONTROL CHANNEL")
    print("=" * 58)
    print(f"config file : {CFG} {'(present)' if CFG.exists() else '(MISSING)'}")
    print(f"bot token   : {'set ' + mask(tok) if tok else 'NOT SET'}")
    if tok:
        shape = token_shape(tok)
        print(f"token shape : {'VALID (3 segments)' if shape['ok'] else 'INVALID'}")
        if not shape["ok"]:
            print(f"              -> {shape['hint']}")
    print(f"channel id  : {ch or 'NOT SET'}")
    print(f"guild id    : {cfg.get('guildId') or '-'}")
    print(f"autoNotify  : {cfg.get('autoNotify', True)}")
    print("=" * 58)
    if not tok or not ch:
        print("Not ready. Run: python tools/discord_setup.py --open")
        print(f"Guide: {ROOT / 'DISCORD_SETUP.md'}")
    else:
        print("Configured. Verify with: python tools/discord_setup.py --verify")
    return 0


def open_pages() -> int:
    import subprocess
    pages = [
        ("Create application", "https://discord.com/developers/applications"),
        ("Bot page (token + intents)", "https://discord.com/developers/applications"),
        ("OAuth2 URL generator", "https://discord.com/developers/applications"),
    ]
    print("\nSTEPS")
    print("-" * 58)
    print("1. New Application -> name it FLASHPOINT")
    print("2. Bot tab -> Reset Token -> copy it")
    print("3. Bot tab -> enable MESSAGE CONTENT INTENT")
    print("4. OAuth2 -> URL Generator -> scopes: bot, applications.commands")
    print("   permissions: Send Messages, Read Message History, Embed Links")
    print("5. Open the URL, pick your private server, Authorize")
    print("6. Discord settings -> Advanced -> Developer Mode ON")
    print("7. Right-click target channel -> Copy Channel ID")
    print("8. Save both with:")
    print("   python tools/discord_setup.py --write --token <TOKEN> --channel <ID>")
    print()
    for label, url in pages[:1]:
        try:
            subprocess.Popen(["rundll32", "url.dll,FileProtocolHandler", url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print(f"  opened: {url}")
        except Exception:
            print(f"  open manually: {url}")
    return 0


def write_cfg(tok: str, ch: str, guild: str = "") -> int:
    if not tok or not ch:
        print("[FAIL] need --token and --channel")
        return 1
    shape = token_shape(tok)
    if not shape["ok"]:
        print(f"[WARN] token shape invalid: {shape['hint']}")
        print("       Saving anyway so you can correct it with --write, but it will not authenticate.")
    data = load()
    data.update({"token": tok.strip(), "channelId": ch.strip(),
                 "guildId": guild.strip() or data.get("guildId", ""),
                 "autoNotify": data.get("autoNotify", True)})
    CFG.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"[OK] wrote {CFG}")
    print(f"     token {mask(data['token'])} | channel {data['channelId']}")
    return 0


def verify() -> int:
    cfg = load()
    tok, ch = cfg.get("token", ""), cfg.get("channelId", "")
    if not tok:
        print("[FAIL] no token configured")
        return 1
    shape = token_shape(tok)
    if not shape["ok"]:
        print(f"[FAIL] token shape invalid — not contacting Discord.")
        print(f"       {shape['hint']}")
        return 1
    fails = 0
    try:
        me = call(tok, "GET", "/users/@me")
        print(f"[OK] bot authenticated as {me.get('username')}#{me.get('discriminator','0')} (id {me.get('id')})")
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:200]
        print(f"[FAIL] auth rejected: {e.code} {body}")
        return 1
    except Exception as e:
        print(f"[FAIL] cannot reach Discord: {e}")
        return 1

    if ch:
        try:
            chan = call(tok, "GET", f"/channels/{ch}")
            print(f"[OK] channel resolved: #{chan.get('name')} (guild {chan.get('guild_id')})")
            try:
                call(tok, "POST", f"/channels/{ch}/messages", {
                    "embeds": [{
                        "title": "⚡ FLASHPOINT — channel test",
                        "color": 0x10b981,
                        "description": "Two-way control channel verified.\n"
                                       "Try `!status`, `!queue`, or ask \"what's pending?\"",
                    }]
                })
                print("[OK] test message posted")
            except Exception as e:
                print(f"[FAIL] could not post message: {e}")
                fails += 1
        except urllib.error.HTTPError as e:
            print(f"[FAIL] channel {ch} not accessible: {e.code} (is the bot in that server?)")
            fails += 1
        except Exception as e:
            print(f"[FAIL] channel check failed: {e}")
            fails += 1

    print()
    if fails == 0:
        print("READY. Start the bridge: node jobagent/autonomy/discord_bridge.mjs")
    return 0 if fails == 0 else 1


def main() -> int:
    a = sys.argv[1:]
    if "--write" in a:
        def get(flag):
            return a[a.index(flag) + 1] if flag in a and a.index(flag) + 1 < len(a) else ""
        return write_cfg(get("--token"), get("--channel"), get("--guild"))
    if "--open" in a:
        return open_pages()
    if "--verify" in a:
        return verify()
    return status()


if __name__ == "__main__":
    sys.exit(main())
