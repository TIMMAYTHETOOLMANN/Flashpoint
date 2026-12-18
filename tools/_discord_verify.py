import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
cfg = json.loads((ROOT / "jobagent" / "state" / "discord.json").read_text(encoding="utf-8"))
tok, ch = cfg["token"], cfg["channelId"]

req = urllib.request.Request(
    f"https://discord.com/api/v10/channels/{ch}/messages?limit=14",
    headers={"Authorization": f"Bot {tok}",
             "User-Agent": "DiscordBot (https://flashpoint.local, 1.0)"},
)
with urllib.request.urlopen(req, timeout=15) as r:
    msgs = json.load(r)

print("recent channel messages (newest last):")
for m in reversed(msgs):
    who = m.get("author", {}).get("username", "?")
    emb = m.get("embeds") or []
    title = emb[0].get("title") if emb else ""
    desc = (emb[0].get("description", "").split("\n")[0] if emb else (m.get("content") or ""))
    btns = sum(len(row.get("components", [])) for row in m.get("components", []))
    tag = f" [{btns} buttons]" if btns else ""
    print(f"  {who[:18]:<18} {(title or desc)[:58]:<58}{tag}")
