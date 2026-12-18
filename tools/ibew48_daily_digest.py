#!/usr/bin/env python3
"""
ibew48_daily_digest.py — Automated 6:00 PM Dispatcher Report Monitor & Email Alert (v4.2).

Fetches the fresh evening Dispatcher's Report from IBEW Local 48
(https://www.ibew48.com/members/dispatchers-report/) via:
  1. Stealth Chrome CDP (`Direct` using `navigate_and_wait`, properly closed after read)
  2. Rotating desktop User-Agent `urllib` HTTP fallback if CDP is unavailable or empty

Parses open calls by classification (Material Handler/Support Tech, Inside Construction,
Sound & Comm, Direct-Apply Employer Leads), highlights non-licensed / Material Handler /
high-tech contractor calls at the top of the email, logs delivery receipt or failure to
SQLite WAL (`flashpoint.db`), and fires a CRITICAL toast + notification on failure.
"""
import argparse
import html as html_lib
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from cdp_direct import Direct
from db_state import FlashpointDB
from email_sender import send_email_payload
from notify_toast import send_toast

REPORT_URL = "https://www.ibew48.com/members/dispatchers-report/"
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Edg/131.0.0.0 Safari/537.36",
]


def _fetch_via_http(url: str) -> List[str]:
    """HTTP fallback with rotating User-Agent headers."""
    for ua in USER_AGENTS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "text/html"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw_html = resp.read().decode("utf-8", errors="replace")
            if "just a moment" in raw_html.lower() or "cf-turnstile" in raw_html.lower():
                continue
            m = re.search(r"<main[^>]*>(.*?)</main>", raw_html, re.S | re.I)
            chunk = m.group(1) if m else raw_html
            text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", chunk, flags=re.S | re.I)
            text = html_lib.unescape(re.sub(r"<[^>]+>", "\n", text))
            lines = [re.sub(r"\s+", " ", l).strip() for l in text.splitlines() if l.strip()]
            if len(lines) >= 20:
                return lines
        except Exception as exc:
            print(f"[-] HTTP fallback warning ({ua[:25]}...): {exc}")
    return []


def fetch_dispatch_report() -> Tuple[List[str], str, str]:
    """Fetch live Dispatcher's Report text; returns (lines, url, source_used)."""
    print("[*] Fetching IBEW Local 48 Dispatcher's Report via stealth CDP substrate...")
    try:
        with Direct() as b:
            ok = b.navigate_and_wait(REPORT_URL, selector="main, .entry-content, body", timeout=15.0)
            captcha = b.detect_captcha()
            if captcha.get("present"):
                print(f"[!] Challenge detected on {REPORT_URL}: {captcha} — stopping CDP scrape cleanly.")
                return [], REPORT_URL, "challenge_gated"
            raw_text = b.js("document.querySelector('main')?.innerText || document.body.innerText || ''") or ""
            lines = [re.sub(r"\s+", " ", l).strip() for l in raw_text.splitlines() if l.strip()]
            if lines and ok:
                return lines, REPORT_URL, "cdp"
    except Exception as exc:
        print(f"[-] CDP error ({exc}); trying HTTP fallback...")

    http_lines = _fetch_via_http(REPORT_URL)
    if http_lines:
        return http_lines, REPORT_URL, "http_fallback"
    return [], REPORT_URL, "unavailable"


def parse_dispatch_report(lines: List[str]) -> Dict[str, Any]:
    """Parse structured open calls, summary counts, and highlights from Dispatcher's Report lines."""
    parsed: Dict[str, Any] = {
        "report_date_line": "",
        "summaries": [],
        "calls": [],
        "material_handler_calls": [],
        "no_license_or_tech_calls": [],
        "other_opportunities": [],
    }
    if not lines:
        return parsed

    known_cats_map = {
        "inside construction": "Inside Construction",
        "material handler/support tech": "Material Handler/Support Tech",
        "sound & comm": "Sound & Comm",
        "residential": "Residential",
        "marine": "Marine",
        "line": "Line",
        "stockman": "Stockman",
        "limited energy": "Limited Energy",
    }

    start_idx = 0
    for idx, line in enumerate(lines):
        if "dispatcher’s report for" in line.lower() or "dispatcher's report for" in line.lower():
            parsed["report_date_line"] = line
            start_idx = idx + 1
            break

    other_idx = len(lines)
    for idx in range(start_idx, len(lines)):
        if lines[idx].lower() == "other job opportunities":
            other_idx = idx
            break

    i = start_idx
    while i < other_idx:
        line = lines[i].strip()
        # Case 1a: Single-line category summary: "Material Handler/Support Tech – Positions Available: 3"
        m_single = re.match(r"^(.+?)\s*[–—-]\s*Positions Available:\s*(\d+)\s*$", line, re.I)
        if m_single and m_single.group(1).strip().lower() in known_cats_map:
            parsed["summaries"].append({
                "category": known_cats_map[m_single.group(1).strip().lower()],
                "positions": int(m_single.group(2)),
            })
            i += 1
            continue

        # Case 1b: Two-line category summary: "Inside Construction –" / "Positions Available: 3"
        clean_cat_low = re.sub(r"\s*[–—-]\s*$", "", line).strip().lower()
        if clean_cat_low in known_cats_map and i + 1 < other_idx:
            m_pos = re.search(r"Positions Available:\s*(\d+)", lines[i + 1], re.I)
            if m_pos:
                parsed["summaries"].append({
                    "category": known_cats_map[clean_cat_low],
                    "positions": int(m_pos.group(1)),
                })
                i += 2
                continue

        # Case 2: Individual employer call block (category header is often ALL CAPS in CDP innerText)
        line_low = line.lower()
        if line_low in known_cats_map and i + 2 < other_idx:
            cat_canonical = known_cats_map[line_low]
            employer = lines[i + 1]
            pos_line = lines[i + 2]
            m_pos = re.search(r"Positions Available:\s*(\d+)", pos_line, re.I)
            if m_pos:
                positions = int(m_pos.group(1))
                details = []
                j = i + 3
                while j < other_idx:
                    nxt = lines[j].strip()
                    nxt_low = re.sub(r"\s*[–—-]\s*$", "", nxt).strip().lower()
                    nxt_summary = re.match(r"^(.+?)\s*[–—-]\s*Positions Available:\s*\d+", nxt, re.I)
                    if nxt.lower() in known_cats_map or nxt_low in known_cats_map or (
                        nxt_summary and nxt_summary.group(1).strip().lower() in known_cats_map
                    ):
                        break
                    details.append(nxt)
                    j += 1
                detail_text = " ".join(details).strip()
                phones = re.findall(r"\b\d{3}[-.]\d{3}[-.]\d{4}\b", detail_text)
                zone_pay = re.search(r"\$\d+(?:\.\d+)?/hr\s*Zone Pay", detail_text, re.I)
                sched = re.search(r"\b\d+[x×]\d+'?s?\b", detail_text, re.I)

                call = {
                    "category": cat_canonical,
                    "employer": employer,
                    "positions": positions,
                    "details": detail_text,
                    "phones": phones,
                    "schedule": sched.group(0) if sched else "",
                    "zone_pay": zone_pay.group(0) if zone_pay else "",
                }
                parsed["calls"].append(call)
                d_low = f"{cat_canonical} {detail_text}".lower()
                if "material handler" in d_low or "mh/st" in d_low:
                    parsed["material_handler_calls"].append(call)
                if any(k in d_low for k in ("material handler", "mh/st", "estimator", "tool support", "data center", "intel", "bas controls", "solar", "rosendin", "cupertino")):
                    parsed["no_license_or_tech_calls"].append(call)
                i = j
                continue
        i += 1

    if other_idx < len(lines):
        parsed["other_opportunities"] = lines[other_idx + 1 : other_idx + 35]

    return parsed


def generate_digest_html(lines: List[str], parsed: Dict[str, Any], report_url: str, source_used: str) -> Tuple[str, str]:
    now_str = datetime.now().strftime("%A, %B %d, %Y")
    report_title_date = parsed.get("report_date_line") or f"Report Checked {now_str}"

    # Build summaries badges HTML
    summary_badges = ""
    for s in parsed.get("summaries", []):
        bg = "#fef3c7" if "material" in s["category"].lower() else "#e0f2fe"
        fg = "#92400e" if "material" in s["category"].lower() else "#075985"
        summary_badges += (
            f'<span style="display:inline-block;background:{bg};color:{fg};'
            f'padding:6px 12px;border-radius:999px;font-size:13px;font-weight:700;margin:4px 6px 4px 0;">'
            f'{html_lib.escape(s["category"])}: {s["positions"]} Open</span>'
        )
    if not summary_badges:
        summary_badges = '<span style="color:#64748b;font-size:13px;">Live report counts unavailable — open link below to inspect directly.</span>'

    # Build call cards HTML
    calls_html = ""
    for c in parsed.get("calls", []):
        is_mh = "material handler" in c["category"].lower()
        is_highlight = c in parsed.get("no_license_or_tech_calls", [])
        border = "#d97706" if is_mh else ("#0284c7" if is_highlight else "#cbd5e1")
        tag = "⭐ PRIORITY NON-LICENSE CALL" if is_mh else ("⚡ TECH / ESTIMATOR MATCH" if is_highlight else c["category"])
        calls_html += f"""
        <div style="border-left:4px solid {border};background:#f8fafc;padding:12px 14px;border-radius:6px;margin-bottom:10px;">
          <div style="font-size:11px;font-weight:700;color:{border};text-transform:uppercase;letter-spacing:0.04em;">{html_lib.escape(tag)} · {html_lib.escape(c['category'])}</div>
          <div style="font-size:15px;font-weight:700;color:#0f172a;margin:2px 0 4px;">{html_lib.escape(c['employer'])} — {c['positions']} Position(s)</div>
          <div style="font-size:13px;color:#334155;">{html_lib.escape(c['details'])}</div>
        </div>
        """

    if not calls_html and lines:
        snippet = "\n".join(lines[20:65])
        calls_html = f'<pre style="background:#f8fafc;padding:12px;border-radius:6px;font-size:12px;white-space:pre-wrap;">{html_lib.escape(snippet)}</pre>'
    elif not calls_html:
        calls_html = f'<p style="color:#64748b;">Could not parse live calls ({html_lib.escape(source_used)}). Use the button above to inspect the live report.</p>'

    html = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;line-height:1.6;color:#1e293b;background:#f8fafc;padding:20px;">
  <div style="background:#ffffff;border-radius:8px;border:1px solid #e2e8f0;padding:24px;max-width:700px;margin:0 auto;">
    <div style="border-bottom:2px solid #0284c7;padding-bottom:12px;margin-bottom:18px;">
      <div style="font-size:20px;font-weight:700;color:#0f172a;">⚡ IBEW Local 48 — Evening Dispatcher's Report Digest</div>
      <div style="font-size:13px;color:#64748b;margin-top:4px;">{html_lib.escape(report_title_date)} · Source: {html_lib.escape(source_used)}</div>
    </div>

    <p>Hi Tim,</p>
    <p>Here is tonight's live parsed <strong>IBEW Local 48 Dispatcher's Report</strong> for tomorrow morning's dispatch.</p>

    <div style="margin:14px 0;">{summary_badges}</div>

    <center>
      <a href="{report_url}" target="_blank" style="display:inline-block;background:#0284c7;color:#ffffff;text-decoration:none;padding:11px 20px;border-radius:6px;font-weight:600;margin:10px 0;">Open Live Dispatcher's Report →</a>
    </center>

    <div style="font-size:14px;font-weight:700;color:#0f172a;text-transform:uppercase;letter-spacing:0.05em;margin:18px 0 8px;">📋 Live Open Calls ({len(parsed.get('calls', []))} Listings Parsed)</div>
    {calls_html}

    <div style="font-size:14px;font-weight:700;color:#0f172a;text-transform:uppercase;letter-spacing:0.05em;margin:18px 0 8px;">🔍 What to Look For Tonight</div>
    <ul style="padding-left:20px;margin:6px 0;">
      <li><strong>Material Handler Calls (Non-Licensed Entry):</strong> Book I / II Material Handler & Support Tech calls allow immediate entry and accredited hours without a journeyman electrical license.</li>
      <li><strong>Tool Support & PM/Estimator Calls:</strong> Explicitly exempt from state electrical license requirements per Local 48 Hiring Hall Rules.</li>
      <li><strong>High-Tech & Data Center Builds:</strong> Watch Hillsboro / Washington County calls (Intel Ronler Acres, Aligned, QTS, Rosendin, Cupertino).</li>
    </ul>

    <div style="font-size:14px;font-weight:700;color:#0f172a;text-transform:uppercase;letter-spacing:0.05em;margin:18px 0 8px;">📍 Morning Dispatch Protocol</div>
    <div style="background:#f1f5f9;border-left:4px solid #0284c7;padding:12px 16px;border-radius:4px;font-size:13px;">
      <strong>Local 48 Hall:</strong> 15937 NE Airport Way, Portland, OR 97230<br>
      <strong>Sign-In Window:</strong> Doors open <strong>8:30 AM</strong> sharp · Sign-ins close <strong>9:00 AM</strong> · Dispatch begins <strong>9:05 AM</strong><br>
      <strong>Bring:</strong> Valid Government Photo ID, Social Security Card, Resume / Transcripts<br>
      <strong>Job Hotline:</strong> (503) 251-9134 · <strong>Dispatch Desk:</strong> (503) 251-8689 · <strong>Online:</strong> <a href="https://48dispatch.com/">48dispatch.com</a>
    </div>

    <div style="font-size:12px;color:#94a3b8;text-align:center;margin-top:22px;">
      FLASHPOINT v4.2 Autonomous Dispatch Monitor · Beaverton, OR
    </div>
  </div>
</body>
</html>"""

    # Plain-text version
    plain_lines = [
        f"⚡ IBEW Local 48 — Evening Dispatcher's Report Digest",
        f"{report_title_date} (source: {source_used})",
        f"Live Report: {report_url} | Online Portal: https://48dispatch.com/",
        "",
    ]
    if parsed.get("summaries"):
        plain_lines.append("OPEN POSITION SUMMARY:")
        for s in parsed["summaries"]:
            plain_lines.append(f"  • {s['category']}: {s['positions']} open")
        plain_lines.append("")

    if parsed.get("calls"):
        plain_lines.append("LIVE OPEN CALLS:")
        for c in parsed["calls"]:
            mh_tag = "[PRIORITY MATERIAL HANDLER] " if "material handler" in c["category"].lower() else ""
            plain_lines.append(f"  - {mh_tag}{c['category']} | {c['employer']} ({c['positions']} pos)")
            plain_lines.append(f"    {c['details']}")
        plain_lines.append("")

    plain_lines.extend([
        "MORNING DISPATCH PROTOCOL:",
        "  • Hall: 15937 NE Airport Way, Portland, OR 97230",
        "  • Sign-in: 8:30 AM - 9:00 AM | Dispatch: 9:05 AM",
        "  • Bring: Photo ID, Social Security Card, Resume",
        "  • Hotline: (503) 251-9134 | Dispatch Desk: (503) 251-8689",
    ])

    return html, "\n".join(plain_lines)


def send_digest_email(dry_run: bool = False) -> bool:
    db = FlashpointDB()
    lines, report_url, source_used = fetch_dispatch_report()
    parsed = parse_dispatch_report(lines)
    html, plain = generate_digest_html(lines, parsed, report_url, source_used)

    mh_count = len(parsed.get("material_handler_calls", []))
    total_calls = len(parsed.get("calls", []))
    print(f"[*] Parsed {total_calls} call block(s) ({mh_count} Material Handler/ST) via '{source_used}'.")

    if dry_run:
        print("\n--- PLAIN TEXT PREVIEW ---\n" + plain[:1500])
        return True

    subj_suffix = f" ({mh_count} Material Handler Call!)" if mh_count else f" ({total_calls} Open Listings)"
    payload = {
        "to": "Timothy Roessel <timothyroessel@gmail.com>",
        "subject": f"⚡ IBEW Local 48: Fresh Dispatcher's Report{subj_suffix}",
        "text": plain,
        "html": html,
    }

    print("[*] Delivering Dispatch Digest to timothyroessel@gmail.com...")
    res = send_email_payload(payload)
    if res.get("ok"):
        msg_id = res.get("messageId", "")
        print(f"✅ Dispatch digest delivered! Message-ID: {msg_id}")
        db.log_event(
            "ibew48_daily_digest",
            "DISPATCH_DIGEST_SENT",
            {
                "message_id": msg_id,
                "source": source_used,
                "calls_parsed": total_calls,
                "material_handler_calls": mh_count,
                "summaries": parsed.get("summaries", []),
            },
        )
        send_toast(
            "⚡ IBEW 48 Dispatch Digest Sent",
            f"Parsed {total_calls} open call(s) ({mh_count} Material Handler) via {source_used}.",
            "asterisk",
        )
        return True

    err = res.get("error", "Unknown SMTP error")
    print(f"❌ Failed to send digest: {err}")
    db.log_event("ibew48_daily_digest", "DISPATCH_DIGEST_FAIL", {"error": err, "source": source_used})
    db.add_notification("🔴 IBEW 48 Dispatch Digest Failed", f"Error: {err}", level="CRITICAL", category="dispatch_digest")
    send_toast("🔴 IBEW 48 Digest FAILED", f"Email delivery failed: {err[:120]}", "hand")
    return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="IBEW Local 48 Daily Evening Dispatch Digest")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and parse live report without emailing")
    args = parser.parse_args()

    ok = send_digest_email(dry_run=args.dry_run)
    sys.exit(0 if ok else 1)
