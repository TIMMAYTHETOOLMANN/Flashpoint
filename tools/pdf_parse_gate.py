#!/usr/bin/env python3
"""
pdf_parse_gate.py — Automated Post-Render ATS PDF Parse Gate (FLASHPOINT v4.0).

Uses pypdf to inspect the rendered PDF text layer and enforce strict enterprise ATS invariants:
  1. Minimum file size (> 15 KB; detects corrupt or blank renders)
  2. Contact line integrity (phone +1 (503) 484-0864 and email present in main body)
  3. Canonical heading sequence (Summary -> Skills -> Experience -> Projects -> Education)
  4. Ligature suppression (zero \ufb00–\ufb06 ligature characters)
  5. Zero template leaks (no unrendered {metric} or {...} braces)
  6. Skills-in-context enforcement (skills must appear in Experience/Projects bullets)
"""
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pypdf

CANONICAL_HEADINGS = ["SUMMARY", "SKILLS", "EXPERIENCE", "PROJECTS", "EDUCATION"]
LIGATURE_REGEX = re.compile(r"[\ufb00-\ufb06]")
LEAKED_BRACES_REGEX = re.compile(r"\{[a-zA-Z0-9_]+\}")


def validate_pdf(pdf_path: Path, expected_track: str = "controls_auto") -> Tuple[bool, List[str], Dict[str, Any]]:
    errors: List[str] = []
    metadata: Dict[str, Any] = {}

    p = Path(pdf_path)
    if not p.exists():
        return False, [f"File does not exist: {p}"], {}

    size_bytes = p.stat().st_size
    metadata["size_bytes"] = size_bytes
    if size_bytes <= 15 * 1024:
        errors.append(f"PDF file size too small ({size_bytes} bytes <= 15 KB; likely blank or truncated render)")

    try:
        reader = pypdf.PdfReader(str(p))
    except Exception as exc:
        return False, [f"Failed to parse PDF with pypdf: {exc}"], metadata

    metadata["num_pages"] = len(reader.pages)
    if len(reader.pages) == 0:
        return False, ["PDF contains zero pages"], metadata

    full_text = ""
    for idx, page in enumerate(reader.pages):
        page_text = page.extract_text() or ""
        full_text += f"\n--- PAGE {idx+1} ---\n" + page_text

    metadata["text_length"] = len(full_text)
    if len(full_text.strip()) < 200:
        errors.append(f"Extracted text too short ({len(full_text)} chars); missing selectable text layer")

    # 1. Contact Info Invariant
    has_email = "timothyroessel@gmail.com" in full_text.lower()
    has_phone = "(503) 484-0864" in full_text or "503.484.0864" in full_text or "+1 (503) 484-0864" in full_text
    if not has_email:
        errors.append("Contact line missing required email: timothyroessel@gmail.com")
    if not has_phone:
        errors.append("Contact line missing required phone: +1 (503) 484-0864")

    # 2. Canonical Headings Sequence
    heading_positions = {}
    full_text_upper = full_text.upper()
    for h in CANONICAL_HEADINGS:
        # Match heading as a standalone line or boundary to avoid matching prose words
        m = re.search(r"(?:^|\n)\s*" + re.escape(h) + r"\s*(?:\n|$)", full_text_upper)
        if not m:
            errors.append(f"Missing canonical section heading: {h}")
        else:
            heading_positions[h] = m.start()

    if len(heading_positions) == len(CANONICAL_HEADINGS):
        last_pos = -1
        for h in CANONICAL_HEADINGS:
            pos = heading_positions[h]
            if pos < last_pos:
                errors.append(f"Scrambled heading order: '{h}' appeared before previous heading in document flow")
            last_pos = pos

    # 3. Ligature Suppression
    ligatures_found = LIGATURE_REGEX.findall(full_text)
    if ligatures_found:
        errors.append(f"Corrupt ligatures detected in text layer: {set(ligatures_found)} (must use font-variant-ligatures: none)")

    # 4. Leaked Template Braces
    leaked_braces = LEAKED_BRACES_REGEX.findall(full_text)
    if leaked_braces:
        errors.append(f"Unrendered template braces leaked into PDF: {set(leaked_braces)}")

    # 5. Skills in Context Enforcement
    exp_pos = heading_positions.get("EXPERIENCE", -1)
    edu_pos = heading_positions.get("EDUCATION", len(full_text_upper))
    experience_text = full_text_upper[exp_pos:edu_pos] if exp_pos != -1 else ""

    key_track_skills = {
        "controls_auto": ["PLC", "ROBOTIC", "CAD", "PYTHON", "TOOLING"],
        "ai_platform": ["PYTHON", "PIPELINE", "ONNX", "DATA", "SCHEMA"],
        "physical_ai": ["ROBOTIC", "SENSOR", "CAD", "PYTHON", "ACTUATOR"],
    }.get(expected_track, ["PYTHON", "MANUFACTURING"])

    missing_in_context = []
    for skill in key_track_skills:
        if skill not in experience_text:
            missing_in_context.append(skill)

    if missing_in_context:
        errors.append(f"Skills-in-context violation: {missing_in_context} listed in skills grid but absent from Experience/Projects bullets")

    passed = len(errors) == 0
    return passed, errors, metadata


def main():
    parser = argparse.ArgumentParser(description="Automated Post-Render ATS PDF Parse Gate")
    parser.add_argument("pdf_path", help="Path to PDF file")
    parser.add_argument("--track", default="controls_auto", choices=["controls_auto", "ai_platform", "physical_ai"])
    args = parser.parse_args()

    passed, errors, metadata = validate_pdf(Path(args.pdf_path), expected_track=args.track)
    report = {
        "ok": passed,
        "pdf_path": str(args.pdf_path),
        "track": args.track,
        "errors": errors,
        "metadata": metadata,
    }

    print(json.dumps(report, indent=2))
    if not passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
