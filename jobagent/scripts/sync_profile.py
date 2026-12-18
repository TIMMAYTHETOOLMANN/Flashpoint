"""
sync_profile — consolidate profile data.

Reads the CANONICAL profile (ajaas/data/profile.json) and derives a document
matching Scout's `Profile` type (Scout/src/lib/types.ts). The canonical
profile is the single source of truth; Scout, the Rust agent, and the render
pipeline all consume this derived output.

Usage:
    python jobagent/scripts/sync_profile.py            # write to default dest
    python jobagent/scripts/sync_profile.py --out <path>
    python jobagent/scripts/sync_profile.py --stdout   # print without writing

Idempotent: safe to re-run.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Project layout
ROOT = Path(__file__).resolve().parents[2]          # .../job
AJAAS = ROOT / "ajaas"
STEALTH = ROOT / "Scout"
PROFILE_PATH = AJAAS / "data" / "profile.json"

DEFAULT_OUT = STEALTH / "data" / "profile.synced.json"


def _load_profile() -> dict:
    if not PROFILE_PATH.exists():
        raise FileNotFoundError(f"Canonical profile not found: {PROFILE_PATH}")
    return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))


def _strip_metrics(text: str) -> str:
    """Convert ajaas '{…}' metric markers to plain text for Stealth display."""
    import re
    return re.sub(r"\{([^{}]+)\}", r"\1", text).strip()


def build_stealth_profile(canonical: dict) -> dict:
    identity = canonical.get("identity", {})
    skills = canonical.get("skills", [])
    experience = canonical.get("experience", [])
    education = canonical.get("education", [])

    # Flatten curated skill categories into a single de-duplicated list; keep the
    # order they appear in the categories (most relevant categories first as the
    # user ordered them in profile.json).
    flat_skills: list[str] = []
    seen: set[str] = set()
    for cat in skills:
        for item in cat.get("items", []):
            if isinstance(item, str) and item.lower() not in seen:
                flat_skills.append(item)
                seen.add(item.lower())

    # Experience: ajaas bullets may contain {…} metric braces — strip for Stealth
    # (Stealth re-words/re-orders them per job; it does not need the markup).
    stealth_experience = []
    for job in experience:
        stealth_experience.append(
            {
                "id": job.get("id", ""),
                "company": job.get("company", ""),
                "title": job.get("title", ""),
                "location": job.get("location") or "",
                "startDate": job.get("start", ""),
                "endDate": job.get("end", ""),
                "bullets": [_strip_metrics(b) for b in job.get("bullets", [])],
            }
        )

    stealth_education = []
    for edu in education:
        stealth_education.append(
            {
                "id": edu.get("id", ""),
                "school": edu.get("school", ""),
                "degree": edu.get("degree", ""),
                "field": "",
                "graduationDate": edu.get("year", ""),
            }
        )

    summary = " ".join(
        p
        for p in [
            canonical.get("summary_atoms", {}).get("identity_short", ""),
            canonical.get("summary_atoms", {}).get("recent_pivot_phrase", ""),
        ]
        if p
    )

    links = []
    if identity.get("linkedin"):
        links.append({"label": "LinkedIn", "url": identity["linkedin"]})
    if identity.get("github"):
        links.append({"label": "GitHub", "url": identity["github"]})

    return {
        # userId is intentionally left for the dashboard to stamp — the canonical
        # profile is not scoped to an operator account.
        "userId": "",
        "fullName": identity.get("name", ""),
        "headline": identity.get("title_line", ""),
        "email": identity.get("email", ""),
        "phone": identity.get("phone", ""),
        "location": identity.get("location", ""),
        "links": links,
        "summary": summary,
        "skills": flat_skills,
        "experience": stealth_experience,
        "education": stealth_education,
        "updatedAt": "",
    }


def main() -> None:
    p = argparse.ArgumentParser(description="Sync canonical profile to consumers")
    p.add_argument("--out", default=str(DEFAULT_OUT), help="Destination JSON path")
    p.add_argument("--stdout", action="store_true", help="Print JSON and exit")
    args = p.parse_args()

    canonical = _load_profile()
    result = build_stealth_profile(canonical)

    if args.stdout:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"✔ Wrote Stealth profile bundle -> {out}")
    print(f"  skills={len(result['skills'])} experience={len(result['experience'])} education={len(result['education'])}")
    return


if __name__ == "__main__":
    main()