import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from appointments import (
    INTERVIEWER_REGEX, APPOINTMENT_LANGUAGE, NOISE_REGEX, SELF_SENDERS,
    extract_dates, extract_time_windows,
)

f = json.loads((ROOT / "jobagent/state/forensic_status.json").read_text(encoding="utf-8"))

for j in f["jobs"]:
    if j.get("company") != "Twist Bioscience" or j.get("status") != "INTERVIEW_INVITE":
        continue
    print("=" * 76)
    print("ROLE:", j["title"][:56], "|", j["jobId"])
    # thread participants
    people = set()
    for m in j["messages"]:
        raw = m.get("from") or ""
        nm = raw.split("<")[0].strip().strip('"').strip().lower()
        people.update(p for p in re.split(r"\s+", nm) if len(p) >= 3)
        people.update(x.lower() for x in re.findall(r"\b([a-z][a-z0-9'\-]{2,})@", raw, re.I))
    print("  thread participants:", sorted(people)[:14])

    for m in j["messages"]:
        body = m.get("snippet") or ""
        subj = m.get("subject") or ""
        snd = m.get("from") or ""
        blob = f"{subj}\n{body}"
        if not (extract_dates(body) and extract_time_windows(body)):
            continue
        iv = INTERVIEWER_REGEX.search(blob)
        print(f"  MSG {m['kind']:<10} {m['date'][:20]} from={snd[:40]}")
        print(f"      self={bool(SELF_SENDERS.search(snd))} noise={bool(NOISE_REGEX.search(blob))} "
              f"appt_lang={bool(APPOINTMENT_LANGUAGE.search(blob))}")
        print(f"      interviewer_regex={iv.group(1) if iv else None!s}")
        print(f"      dates={[d['date'] for d in extract_dates(body)][:2]} times={[w['raw'] for w in extract_time_windows(body)][:2]}")
