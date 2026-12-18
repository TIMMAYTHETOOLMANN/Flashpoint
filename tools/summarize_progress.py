import json
from pathlib import Path

p_prog = Path('jobagent/state/campaign_50_progress.json')
prog = json.loads(p_prog.read_text(encoding='utf-8'))
history = prog.get('history', [])
print(f"Total processed in history: {len(history)}")

reasons = {}
for h in history:
    out = h.get('outcome')
    rsn = h.get('reason', '')
    reasons.setdefault(out, []).append((h.get('jobId'), h.get('company'), h.get('title'), rsn))

for out, items in reasons.items():
    print(f"\nOutcome: {out} ({len(items)} jobs)")
    for jid, co, ti, rsn in items[:15]:
        print(f"  [{jid}] {co} - {ti} : {rsn[:80]}")
