#!/usr/bin/env python3
"""
test_gate4_tailored_renders.py — Automated Verification Suite for Gate 4 Dual-Track Resume Forge.

Verifies:
  1. Render tailored PDFs for 1 Track-A role (Blue Origin), 1 Track-B role (Databricks), 1 Track-C role (Figure AI)
  2. All 3 pass pdf_parse_gate.py with 100% adherence to ATS requirements
  3. Cross-track Jaccard bullet overlap < 0.35 between all pairs
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from formidable_doc_engine import FormidableDocEngine
from pdf_parse_gate import validate_pdf

def jaccard_similarity(set_a: set, set_b: set) -> float:
    if not set_a or not set_b:
        return 0.0
    intersection = len(set_a.intersection(set_b))
    union = len(set_a.union(set_b))
    return intersection / float(union) if union > 0 else 0.0

def main():
    print("==================================================")
    print("   FLASHPOINT v4.0 — GATE 4 DUAL-TRACK RESUME     ")
    print("==================================================")

    engine = FormidableDocEngine()

    test_jobs = [
        {
            "id": "blueorigin_controls_01",
            "title": "Controls & Automation Engineer (Robotics)",
            "company": "Blue Origin",
            "location": "Kent, WA",
            "track": "controls_auto",
            "description": "Design PLC programs, Beckhoff TwinCAT, Allen-Bradley automation systems, SCADA, and hardware-in-the-loop robotic assembly cells.",
        },
        {
            "id": "databricks_ai_platform_01",
            "title": "AI Platform Infrastructure Engineer",
            "company": "Databricks",
            "location": "Remote, US",
            "track": "ai_platform",
            "description": "Build distributed PyTorch model evaluation pipelines, LLM agent guardrails, and FastAPI model serving infrastructure in Python.",
        },
        {
            "id": "figureai_physical_ai_01",
            "title": "Physical AI & Robotics Systems Engineer",
            "company": "Figure AI",
            "location": "Sunnyvale, CA",
            "track": "physical_ai",
            "description": "Bridge physical robotic hardware with Python edge telemetry, sensor fusion, actuators, and computer vision models.",
        },
    ]

    rendered_docs = {}
    bullet_sets = {}

    for job in test_jobs:
        jid = job["id"]
        track = job["track"]
        print(f"\n[gate4] Synthesizing documents for {job['company']} ({track})...")

        res = engine.generate_documents(jid, page_budget=1, track=track)
        pdf_path = Path(res["resume_pdf"])
        print(f"  -> Generated PDF: {pdf_path.name} ({res['resume_size_bytes']} bytes)")

        # Validate with pdf_parse_gate
        passed, errors, metadata = validate_pdf(pdf_path, expected_track=track)
        print(f"  -> PDF Parse Gate result: passed={passed}, pages={metadata.get('num_pages')}, text_len={metadata.get('text_length')}")
        if not passed:
            print(f"  -> Validation errors: {errors}")
            sys.exit(1)

        rendered_docs[track] = pdf_path

        # Extract bullets used in this track
        prof = engine.profile
        bullets = []
        for e in prof.get("experience", []):
            bullets.extend(e.get("lenses", {}).get(track, []))
        for p in prof.get("projects", []):
            bullets.extend(p.get("lenses", {}).get(track, []))
        bullet_sets[track] = set(bullets)
        print(f"  -> Extracted {len(bullets)} distinct Google XYZ bullets for track '{track}'")

    print("\n[gate4] Computing cross-track Jaccard bullet overlaps...")
    tracks = ["controls_auto", "ai_platform", "physical_ai"]
    for i in range(len(tracks)):
        for j in range(i + 1, len(tracks)):
            t1, t2 = tracks[i], tracks[j]
            overlap = jaccard_similarity(bullet_sets[t1], bullet_sets[t2])
            print(f"  -> Jaccard({t1}, {t2}) = {overlap:.4f} (target < 0.35)")
            assert overlap < 0.35, f"Cross-track Jaccard overlap between {t1} and {t2} exceeded 0.35 threshold: {overlap:.4f}"

    print("\n==================================================")
    print("   ALL GATE 4 REQUIREMENTS 100% VERIFIED!        ")
    print("==================================================")

if __name__ == "__main__":
    main()
