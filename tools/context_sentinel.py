#!/usr/bin/env python3
"""
FLASHPOINT — Intelligent Context Sentinel & System Manifest Builder
===================================================================
Maintains durable, high-fidelity system memory and prevents agent context window
degradation by:
1. Generating and maintaining a compact (<40 KB) machine-readable SYSTEM_MANIFEST.json
   at the workspace root that maps all 18 subsystems, tools, dossiers, and ATS profiles.
2. Intercepting and routing temporary render files or scratch artifacts to .cache/.
3. Verifying architectural health and reporting active queue metrics.
"""

import os
import sys
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def get_tools_catalog() -> list[dict]:
    """Inspect tools/ directory and catalog all active Python/Node utilities."""
    tools_dir = ROOT / "tools"
    catalog = []
    tool_descriptions = {
        "port_sentinel.py": "Autonomous Port & Process Lifecycle Sentinel (probes, clears, auto-spawns CDP/services)",
        "context_cleaner.py": "Workspace Decontamination & Archival Sentinel (safely consolidates clutter)",
        "context_sentinel.py": "Intelligent Memory & System Manifest Builder (keeps SYSTEM_MANIFEST.json synced)",
        "formidable_doc_engine.py": "Executive 1-Page Resume & Cover Letter PDF Renderer (ATS-optimized, headless Chrome)",
        "cover_letter_engine.py": "Contextual Per-Job Cover Letter Generator (HTML escaping & keyword anchoring)",
        "account_engine.py": "Autonomous Account Creation & Verification Engine (Workday & Enterprise ATS)",
        "otp_resolver.py": "Multi-Channel 2FA/OTP Resolution Engine (Email, SMS, TOTP)",
        "no_cap_resolver.py": "Anti-Bot & CAPTCHA Bypass Routing Substrate",
        "wizard_traverser.py": "Multi-Step Application Wizard Traverser & State Machine",
        "visual_director.py": "Visual UI Director & Coordinate Mapper",
        "vision_fallback.py": "DOM-Free OCR & Visual Bounding Box Fallback Applier",
        "submit_driver_direct.py": "Direct Stealth CDP Browser Substrate Driver (Persistent Chrome Connection)",
        "cdp_direct.py": "Low-level Chrome DevTools Protocol Client & Port Discovery",
        "discover_boards.py": "Direct ATS Job Board Reconnaissance & Postings Harvester",
        "inbox_radar.py": "Application Confirmation Email Verifier & Radar",
        "notification_center.py": "System Alert & Multi-Channel Dispatch Hub",
        "audit_application.py": "Pre-Submission Question-by-Question Integrity Auditor",
    }

    if tools_dir.exists():
        for f in sorted(tools_dir.iterdir()):
            if f.is_file() and f.suffix in [".py", ".mjs"]:
                desc = tool_descriptions.get(f.name, f"Utility script: {f.name}")
                catalog.append({
                    "name": f.name,
                    "path": f"tools/{f.name}",
                    "size_bytes": f.stat().st_size,
                    "description": desc,
                })
    return catalog


def get_layer_map() -> dict:
    """Define the 5 architectural layers of FLASHPOINT."""
    return {
        "Layer 0": {
            "name": "Candidate Truth & Evidence Base",
            "directories": ["00_EXECUTIVE", "01_SOURCES", "02_EVIDENCE", "03_CANDIDATE", "04_PROJECTS"],
            "core_assets": [
                "03_CANDIDATE/Candidate_Master_Dossier.md",
                "02_EVIDENCE/Evidence_Ledger.md",
                "00_EXECUTIVE/Campaign_Manager_Spec.md",
                "04_PROJECTS/Repo Portfolio References/SEC PROJECT/JLAW_Forensic_Enhancement_Report.md",
            ],
            "description": "Ground truth repository of candidate facts, verified capabilities (Nike 8+ yrs, SEC EDGAR, Studio 5000, NX), and evidence ledgers."
        },
        "Layer 1": {
            "name": "Target Reconnaissance & ATS DOM Blueprints",
            "directories": ["05_TARGET", "ats_research", "Scout/src/scan.ts"],
            "core_assets": [
                "ats_research/ATS_DOM_REFERENCE.md",
                "Scout/src/scan.ts",
                "jobagent/autonomy/companies.mjs",
            ],
            "description": "Reconnaissance engines harvesting live employer boards, matching candidate vectors, and routing to deep ATS DOM blueprints."
        },
        "Layer 2": {
            "name": "Tactical Positioning & Document Polisher",
            "directories": ["06_POSITIONING", "Scout/src/brief.ts", "tools/formidable_doc_engine.py"],
            "core_assets": [
                "tools/formidable_doc_engine.py",
                "tools/cover_letter_engine.py",
                "Scout/src/brief.ts",
                "Scout/src/narrativeOptimizer.ts",
            ],
            "description": "Transforms role specs into tailored, ATS-certified single-page resumes (zero spill) and executive cover letters with zero hallucination."
        },
        "Layer 3": {
            "name": "Autonomous Hands & Stealth CDP Execution",
            "directories": ["jobagent/autonomy", "tools"],
            "core_assets": [
                "tools/port_sentinel.py",
                "jobagent/autonomy/port_sentinel.mjs",
                "jobagent/autonomy/submit.mjs",
                "tools/submit_driver_direct.py",
                "tools/account_engine.py",
                "tools/otp_resolver.py",
            ],
            "description": "Autonomous browser executor: self-healing port verification, Workday account creation, form filling, 2FA resolution, and submission."
        },
        "Layer 4": {
            "name": "Persistent Memory & Lifecycle Governance",
            "directories": ["09_AUDIT", "jobagent/state", "submitted"],
            "core_assets": [
                "SYSTEM_MANIFEST.json",
                "SYSTEM_MAP.md",
                "jobagent/state/queue.json",
                "tests/production_gate.mjs",
            ],
            "description": "Durable application tracker, 21-day deduplication cooldown backstop, test gates, and system manifest keeping agents informed."
        }
    }


def get_queue_summary() -> dict:
    """Summarize the active application queue."""
    q_path = ROOT / "jobagent" / "state" / "queue.json"
    if not q_path.exists():
        return {"total": 0, "counts": {}}
    try:
        data = json.loads(q_path.read_text(encoding="utf-8"))
        jobs = data.get("jobs", {})
        counts = {}
        for j in jobs.values():
            s = j.get("status", "unknown")
            counts[s] = counts.get(s, 0) + 1
        return {"total": len(jobs), "counts": counts}
    except Exception:
        return {"total": 0, "counts": {}}


def build_manifest() -> dict:
    """Generate the full system manifest."""
    manifest = {
        "system": "FLASHPOINT",
        "version": "3.5-ENTERPRISE",
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "candidate": {
            "name": "Timothy Roessel",
            "title": "Senior Software Engineer — Manufacturing Test Equipment, Automation Systems, Controls & Agentic AI",
            "location": "Portland, OR / SW Washington / Remote",
            "email": "timothyroessel@gmail.com",
            "phone": "(503) 484-0864",
            "portfolio": "https://www.linkedin.com/in/timothy-roessel-eng",
        },
        "layers": get_layer_map(),
        "tools_catalog": get_tools_catalog(),
        "queue_summary": get_queue_summary(),
        "operational_runbook": {
            "verify_health": "python tools/port_sentinel.py --port 9222 --auto-spawn",
            "run_tests": "node tests/production_gate.mjs",
            "discover_roles": "node jobagent/autonomy/pipeline.mjs discover --min-score 45",
            "render_package": "node jobagent/autonomy/pipeline.mjs render <jobId>",
            "apply_auto": "node jobagent/autonomy/pipeline.mjs apply <jobId> --auto",
            "decontaminate": "python tools/context_cleaner.py",
        }
    }
    return manifest


def update_manifest_file():
    """Write SYSTEM_MANIFEST.json at the repository root."""
    manifest = build_manifest()
    out_path = ROOT / "SYSTEM_MANIFEST.json"
    out_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"✓ Updated {out_path.name} ({out_path.stat().st_size / 1024:.1f} KB).")


def sweep_stray_scratch():
    """Silently move any new .internal_resume_*.html files to .cache/renders/."""
    cache_dir = ROOT / ".cache" / "renders"
    count = 0
    for p in ROOT.glob(".internal_resume_*.html"):
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            p.rename(cache_dir / p.name)
            count += 1
        except Exception:
            pass
    if count > 0:
        print(f"✓ Quarantined {count} stray scratch file(s) to .cache/renders/.")


if __name__ == "__main__":
    sweep_stray_scratch()
    update_manifest_file()
