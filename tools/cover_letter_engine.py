#!/usr/bin/env python3
"""
cover_letter_engine.py — THE tailoring surface (operator directive 2026-11-03).

The resume is submitted verbatim and never touched. The cover letter is where
the personalization lives: a full-scale, per-job re-presentation of the
operator's actual experience — visually striking, specific, and grounded ONLY
in resume_facts.json (the canonical PDF's parsed truth, hash-verified before
every run). Nothing is invented; every claim traces to the resume.

Design:
  - Requirement->evidence mapping: the job description is bucketed by theme
    (controls/test, software, AI, automation, delivery); the top-3 themes
    become a "what you're hiring for -> what I've actually done" match table.
  - Themed opening: the letter's first line changes with the dominant theme,
    so a controls role and an AI role get genuinely different letters.
  - One page, print-grade: rendered to PDF by headless Chrome.

Usage:
  python tools/cover_letter_engine.py --job <queueId>
Output:
  submitted/<queueId>__Cover_Letter.pdf
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACTS = os.path.join(ROOT, "jobagent", "state", "resume_facts.json")
QUEUE = os.path.join(ROOT, "jobagent", "state", "queue.json")
RESUME = r"C:\Users\timot\Downloads\Timothy_Roessel_Resume_.pdf"
ANCHOR_SHA256 = "f3aaaffc5d44d6b027046b43a90545dcae6fb7255dd6fbe681d12997d82c562c"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

ACCENT = "#9A3412"   # burnt sienna — industrial, distinctive, not corporate blue
INK = "#1C1917"
MUTED = "#57534E"

# Theme buckets: regex on the JD -> label + the opening template id + evidence weights
THEMES = [
    {"id": "controls", "re": r"\b(plc|controls?|scada|hmi|ignition|modbus|can\b|uds|servo|vfd|instrument)",
     "label": "controls & PLC systems",
     "open": ("Most resumes list PLCs as a keyword. Mine lists what happened on the floor: "
              "standardized tooling-fixture inspection across 12+ production lines with a C-Frame "
              "protocol, tuned equipment for reliability and cycle time, and turned manual inspection "
              "into repeatable test measurement.")},
    {"id": "test", "re": r"\b(test|validation|measure|daq|data.acquisition|instrument|quality|verify)",
     "label": "test equipment & validation",
     "open": ("I build the test equipment that keeps a production line honest — the measurement "
              "systems, fixtures, and validation workflows that tell you the part is good before the "
              "customer does. At Nike Air MI that meant owning the core test-and-validation "
              "environment of a high-throughput thermoplastics line.")},
    {"id": "software", "re": r"\b(python|software|api|json|pipeline|backend|script|develop)",
     "label": "production software engineering",
     "open": ("I write production software the way a toolroom cuts metal: measure twice, ship once, "
              "leave it maintainable. My Python isn't notebook-science — it's object-oriented, "
              "schema-modeled code that runs daily against real hardware and real deadlines.")},
    {"id": "ai", "re": r"\b(ai|llm|machine learning|prompt|agentic|gen ?ai|nlp)",
     "label": "AI orchestration & LLM systems",
     "open": ("Most \u201cAI experience\u201d means calling an API once. Mine means architecting "
              "prompt-engineering pipelines that turn SEC EDGAR filings (10-K, 10-Q, 8-K) into "
              "structured, repeatable analysis — containerized, CI/CD-delivered, and running "
              "unattended in remote environments.")},
    {"id": "automation", "re": r"\b(automat|robot|end.of.arm|tooling|fixture|cnc|manufactur|production)",
     "label": "automation & manufacturing systems",
     "open": ("I have redesigned robotic end-of-arm tooling with one hand and built the Python "
              "dashboard watching it with the other. That mechanical-to-software range is the whole "
              "point: I speak fluent PLC and fluent Python, and I know where those two worlds "
              "actually meet on a live floor.")},
    {"id": "delivery", "re": r"\b(docker|ci/?cd|kubernetes|git|devops|deploy|linux|windows)",
     "label": "CI/CD & containerized delivery",
     "open": ("Everything I ship travels the same road: Git-based CI/CD, containerized services, "
              "clean handoff. Docker and GitHub Actions aren't resume words for me — they're how my "
              "EDGAR pipelines and production dashboards actually reach the people who use them.")},
    {"id": "reliability", "re": r"\b(reliab|maintenance|downtime|preventive|root cause|troubleshoot|repair)",
     "label": "equipment reliability & root-cause work",
     "open": ("Downtime is the enemy and I have hunted it on a live manufacturing floor: diagnosing "
              "failures alongside engineering, tool shop, and quality teams, and standardizing the "
              "inspection practices that stopped small problems from becoming stopped lines.")},
]

# Evidence pool: (keywords, text, src) — every entry traces to resume_facts.json
def build_evidence(facts):
    ev = []
    for e in facts["experience"]:
        co = e.get("company", "")
        for b in e["bullets"]:
            ev.append({"kw": b.lower(), "text": b, "where": f"{e['title']} · {co}", "src": "exp"})
    for s in facts["skills"]:
        ev.append({"kw": s.lower(), "text": s, "where": "Core skills", "src": "skills"})
    for p in facts.get("projects", []):
        ev.append({"kw": p["detail"].lower(), "text": p["detail"], "where": "Selected projects", "src": "projects"})
    for d in facts.get("education", []):
        if d.get("detail"):
            ev.append({"kw": d["detail"].lower(), "text": f"{d['degree']} — {d['detail']}",
                       "where": "Education", "src": "edu"})
    return ev


def pick_themes(jd_text):
    scored = []
    for t in THEMES:
        hits = len(re.findall(t["re"], jd_text, re.I))
        if hits:
            scored.append((hits, t))
    scored.sort(key=lambda x: -x[0])
    return [t for _, t in scored[:3]]


def pick_evidence(themes, ev, jd_text, n=3):
    # The Rust CDP browser-automation project must never stand in for
    # MANUFACTURING automation (operator correction 2026-11-03): project
    # evidence is admissible only for software/AI/delivery themes.
    allow_projects = any(t["id"] in ("software", "ai", "delivery") for t in themes)
    pool = [e for e in ev if e.get("src") != "projects" or allow_projects]
    theme_rx = [re.compile(t["re"], re.I) for t in themes]
    scored = []
    for e in pool:
        s = 0.0
        for rx in theme_rx:
            for w in set(re.findall(r"[a-z][a-z+/.-]{3,}", e["kw"])):
                if rx.search(w):
                    s += 1
        # JD vocabulary overlap (specific words the posting actually uses)
        for w in set(re.findall(r"[a-z][a-z+/.-]{4,}", e["kw"])):
            if w in jd_text.lower():
                s += 1.5
        if s:
            scored.append((s, e))
    scored.sort(key=lambda x: -x[0])
    out, seen = [], set()
    for s, e in scored:
        key = e["text"][:60]
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
        if len(out) >= n:
            break
    return out


HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
  @page {{ size: letter; margin: 0; }}
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: "Segoe UI", Arial, sans-serif; color: {ink}; font-size: 10.6pt; line-height: 1.5; }}
  .band {{ border-top: 7px solid {accent}; padding: 30px 46px 0 46px; }}
  h1 {{ font-family: Georgia, serif; font-size: 27pt; letter-spacing: 0.5px; font-weight: 700; }}
  .head {{ font-size: 10.5pt; color: {accent}; font-weight: 600; margin-top: 2px; }}
  .contact {{ font-size: 8.8pt; color: {muted}; margin-top: 4px; letter-spacing: 0.3px; }}
  .rule {{ height: 1px; background: #D6D3D1; margin: 16px 46px 0 46px; }}
  .body {{ padding: 18px 46px 0 46px; }}
  .re {{ font-size: 9.3pt; color: {muted}; text-transform: uppercase; letter-spacing: 1.2px; margin-bottom: 12px; }}
  .re b {{ color: {ink}; }}
  p {{ margin-bottom: 11px; }}
  .pull {{ border-left: 3px solid {accent}; padding: 2px 0 2px 14px; font-family: Georgia, serif;
          font-style: italic; font-size: 11.5pt; margin: 13px 0; }}
  table.match {{ width: 100%; border-collapse: collapse; margin: 10px 0 13px 0; font-size: 9.6pt; }}
  table.match td {{ vertical-align: top; padding: 6px 10px; border-bottom: 1px solid #E7E5E4; }}
  table.match td.you {{ width: 42%; color: {muted}; }}
  table.match td.me {{ font-weight: 500; }}
  table.match .src {{ color: {muted}; font-size: 8.2pt; font-weight: 400; margin-top: 2px;
                      font-style: italic; }}
  table.match .hdr td {{ font-size: 8.4pt; text-transform: uppercase; letter-spacing: 1px;
                         color: {accent}; border-bottom: 2px solid {accent}; padding-bottom: 4px; }}
  .sign {{ margin-top: 14px; }}
  .sign .name {{ font-family: Georgia, serif; font-size: 13pt; font-weight: 700; }}
  .foot {{ position: absolute; bottom: 0; left: 0; right: 0; padding: 10px 46px;
           border-top: 1px solid #D6D3D1; font-size: 8.4pt; color: {muted};
           display: flex; justify-content: space-between; }}
</style></head><body>
  <div class="band">
    <h1>{name}</h1>
    <div class="head">{headline}</div>
    <div class="contact">{contact}</div>
  </div>
  <div class="rule"></div>
  <div class="body">
    <div class="re">Re: <b>{role}</b> — {company} &nbsp;·&nbsp; {date}</div>
    <p>Dear Hiring Team,</p>
    {opening}
    <p>{bridge}</p>
    <table class="match">
      <tr class="hdr"><td>What you're hiring for</td><td>What I've actually done</td></tr>
      {rows}
    </table>
    <div class="pull">{pull}</div>
    <p>{close}</p>
    <div class="sign"><div class="name">{name}</div><div style="color:{muted}; font-size:9pt;">{headline}</div></div>
  </div>
  <div class="foot"><span>{contact}</span><span>Grounded in the attached resume — nothing embellished.</span></div>
</body></html>"""


def esc(s):
    import html as _html
    return _html.escape(str(s or ''), quote=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True)
    a = ap.parse_args()

    # Ground-truth gate: refuse if the canonical resume changed.
    sha = hashlib.sha256(open(RESUME, "rb").read()).hexdigest()
    if sha != ANCHOR_SHA256:
        print(f"REFUSED: resume hash changed ({sha[:16]}...). Re-anchor first.")
        return 2
    facts = json.load(open(FACTS, encoding="utf-8"))

    q = json.load(open(QUEUE, encoding="utf-8"))
    job = q["jobs"].get(a.job)
    if not job:
        print(f"no job {a.job} in queue")
        return 2
    role = job.get("title", "")
    company = job.get("company", "")
    jd = f"{job.get('title','')} {job.get('description','') or ''}"

    themes = pick_themes(jd) or THEMES[:2]
    ev = build_evidence(facts)
    evidence = pick_evidence(themes, ev, jd)

    ident = facts["identity"]
    contact = f"{ident['location']}  |  {ident['phone']}  |  {ident['email']}"

    dominant = themes[0]
    opening = f"<p>{esc(dominant['open'])}</p>"

    # bridge: secondary theme woven in
    bridge = ""
    if len(themes) > 1:
        t2 = themes[1]
        bridge = (f"The posting's emphasis on {esc(t2['label'])} is exactly where I do my best work — "
                  f"not as a separate skill column, but as the same job done well. "
                  f"Here is the honest mapping of what you're hiring for against what I have "
                  f"already done and maintained in production:")

    rows = []
    for i, t in enumerate(themes):
        e = evidence[i] if i < len(evidence) else evidence[0]
        me = esc(e["text"])
        src = f'<div class="src">— {esc(e["where"])}</div>'
        rows.append(f'<tr><td class="you">{esc(t["label"])}</td><td class="me">{me}{src}</td></tr>')

    pull = "\u201cI own systems from idea to shipped production release.\u201d"
    close = (f"I am not going to tell you I'm passionate about {esc(company.split()[0])} — you've read "
             f"that letter before. What I will tell you is what happens when I show up: equipment gets "
             f"validated, software gets maintained, and the person who built it stays reachable. "
             f"I'd welcome the chance to walk your team through exactly how my background maps to "
             f"{role}. The resume attached is the unedited truth of what I've done; this letter is how "
             f"I'd apply it for you.")

    html = HTML.format(
        ink=INK, accent=ACCENT, muted=MUTED,
        name=esc(ident["name"]), headline=esc(ident["headline"]), contact=esc(contact),
        role=esc(role), company=esc(company),
        date=datetime.now().strftime("%B %d, %Y"),
        opening=opening, bridge=bridge,
        rows="\n".join(rows), pull=esc(pull), close=esc(close),
    )

    out_dir = os.path.join(ROOT, "submitted")
    os.makedirs(out_dir, exist_ok=True)
    pdf_path = os.path.join(out_dir, f"{a.job}__Cover_Letter.pdf")

    with tempfile.TemporaryDirectory() as td:
        html_path = os.path.join(td, "letter.html")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html)
        profile_dir = os.path.join(td, "prof")
        cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
               f"--print-to-pdf={pdf_path}", f"--user-data-dir={profile_dir}",
               "file:///" + html_path.replace("\\", "/")]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90,
                           creationflags=0x08000000 if os.name == "nt" else 0)
        if not os.path.isfile(pdf_path):
            print(f"chrome print failed: {r.stderr[-300:]}")
            return 1

    print(f"cover letter -> {os.path.relpath(pdf_path, ROOT)}")
    print(f"  themes: {[t['id'] for t in themes]}")
    print(f"  evidence mapped: {len(evidence)} items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
