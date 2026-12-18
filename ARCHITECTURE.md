# FLASHPOINT v4.0 — Unified Enterprise Architecture

**Status:** Full-stack v4.0 overhaul verified (Phases 1–6 passing 100%).
**Canonical State Plane:** SQLite WAL (`jobagent/state/flashpoint.db`) + Windows DPAPI Encrypted Vault (`vault.enc`).
**Canonical Automation Substrate:** Direct Chrome DevTools Protocol (`cdpPort: 9222`).
**Operational Reference:** See **[OPERATIONS.md](OPERATIONS.md)** and **[NEXT_STEPS.md](NEXT_STEPS.md)**.

---

## 1. System Vision & Core Integrity Invariants

FLASHPOINT is an autonomous, high-integrity Career OS designed for **Timothy Roessel** across three verified technical tracks:
- **Track A**: Controls & Automation Engineering (`controls_auto`)
- **Track B**: AI Platform & Data Infrastructure (`ai_platform`)
- **Track C**: Physical AI & Robotics Hardware-Software Bridges (`physical_ai`)

### Non-Negotiable Integrity Invariants (Enforced in Code):
1. **Zero Fabrication**: All claims in tailored resumes, cover letters, and outreach emails strictly trace to verified `fact_id` records in `ajaas/data/profile.json`. Hallucination is impossible.
2. **Honest Outcomes Only**: Applications are never marked submitted and accounts are never marked verified without observing genuine DOM confirmation signals.
3. **Hard Pre-Submit Audit Veto**: The final submit button is blocked unless `tools/audit_application.py` returns `ok: true` with `controls_total > 0`, matching mission job ID on the attached PDF, zero `[role="alert"]`, and zero `requires_human` flags.
4. **Zero Plaintext Secrets**: Secrets reside exclusively in Windows DPAPI + AES-256-GCM (`tools/vault_dpapi.py`). Passwords are never stored in plaintext git files or sent to frontend JavaScript.
5. **Hard Social Denylist**: Automated account creation and form submission are permanently forbidden on LinkedIn, Indeed, Glassdoor, ZipRecruiter, Monster, and Dice.

---

## 2. End-to-End Pipeline Architecture

```
                          ┌──────────────────────────────────────────┐
                          │  ajaas/data/profile.json                 │
                          │  Single Source of Truth (3 Lenses)       │
                          └──────────────────┬───────────────────────┘
                                             │
    ┌────────────────┐   43 Direct Boards    ▼
    │ ATS Recon      │  ────────────────► ┌────────────────────────────────────────┐
    │ Greenhouse,    │   JSON Adapters    │ Scout Hybrid Scorer                    │
    │ Ashby, Lever,  │                    │ local ONNX bge-small + RRF Dual-Track  │
    │ Workday CXS    │                    └──────────────────┬─────────────────────┘
    └────────────────┘                                       │
                                                             ▼
                                          ┌────────────────────────────────────────┐
                                          │ Unified State Plane: flashpoint.db     │
                                          │ SQLite WAL (sync=NORMAL, timeout=5000) │
                                          └──────────────────┬─────────────────────┘
                                                             │
                                                             ▼
                                          ┌────────────────────────────────────────┐
                                          │ Formidable Resume Forge                │
                                          │ Single-column Tagged PDF (pypdf gate)  │
                                          └──────────────────┬─────────────────────┘
                                                             │
                                                             ▼
                                          ┌────────────────────────────────────────┐
                                          │ Direct CDP Substrate (Port 9222)       │
                                          │ submit_driver_direct.py + Deep DOM     │
                                          └──────────────────┬─────────────────────┘
                                                             │
                                                             ▼
                                          ┌────────────────────────────────────────┐
                                          │ Pre-Submit Audit Gate                  │
                                          │ audit_application.py (0-control veto)  │
                                          └──────────────────┬─────────────────────┘
                                                             │
                                                             ▼
                                                  CONFIRMED SUBMISSION
                                                             │
                                                             ▼
                                          ┌────────────────────────────────────────┐
                                          │ 2-Touch Smart Cadence & RFC 3834 Radar │
                                          │ outreach.mjs (BD 4–5 / 6–7 Tue–Thu)    │
                                          └────────────────────────────────────────┘
```

---

## 3. Subsystem Breakdown

| Subsystem | Core Files | Responsibility |
|---|---|---|
| **State Plane** | `tools/db_state.py`, `jobagent/autonomy/db.mjs` | Unified SQLite WAL (`flashpoint.db`) eliminating cross-process JSON file races. |
| **Encrypted Vault** | `tools/vault_dpapi.py` | 32-byte AES-256 master key via Windows DPAPI `keyring`, encrypting `vault.enc`. |
| **Config Plane** | `jobagent/config/runtime.json` | Single source of truth for canonical ports (`cdpPort: 9222`, `guiPort: 5178`) and Tier 1–4 domain policies. |
| **Form Filler & Auditor** | `tools/account_engine.py`, `tools/audit_application.py` | Multi-select container resolution, segmented OTP entry, 0-control page veto, PDF verification. |
| **ATS Recon Prober** | `jobagent/autonomy/ats_recon_prober.mjs` | Zero-auth JSON probers for Greenhouse, Ashby, Lever, and Workday CXS (looping-offset guard). |
| **Hybrid Scorer** | `Scout/src/lib/tailor/hybridScorer.ts` | Local ONNX `Xenova/bge-small-en-v1.5` 384-dim semantic embeddings + RRF dual-track ranking. |
| **Document Engine** | `tools/formidable_doc_engine.py`, `tools/pdf_parse_gate.py` | Single-column, tagged PDF generator with pypdf AST heading and skills-in-context validation. |
| **2-Touch Outreach** | `jobagent/autonomy/outreach.mjs` | Business Day 4–5 / 6–7 smart scheduling inside Tue–Thu 07:00–10:30 AM local time, dynamic XYZ proof bullets (<90 words). |
| **Inbound Reply Radar** | `tools/_check_replies.py` | RFC 3834 auto-reply filter (`Auto-Submitted`, `Precedence: bulk`, `noreply`). Genuine human replies cancel Touch 2. |
| **Control Room GUI** | `jobagent/autonomy/gui.mjs`, `jobagent/autonomy/dashboard.html` | Obsidian/gold control room hydrated via SQLite REST endpoints + `/ws/screencast` live canvas with Takeover Mode. |

---

## 4. Architectural Ground Truth & Permanent Removals

1. **Supergateway :8000 Permanently Removed**: All browser automation communicates directly with Chrome DevTools Protocol on port 9222 (`tools/cdp_direct.py`). No intermediary node proxies or gateway processes exist.
2. **JSON State Files Replaced**: Legacy `queue.json`, `accounts.json`, and `notifications.json` have been migrated into SQLite WAL `flashpoint.db`.
3. **Plaintext Secrets Shredded**: Secret passwords and credentials are encrypted under Windows DPAPI and never appear in source code or API responses.
4. **Single Outreach Policy**: The legacy 3/7/14/28 and Day 0/5/12/20 cadences are superseded by the calibrated **2-Touch Smart Cadence**:
   - Touch 1: Business Day 4–5 (startups) or 6–7 (enterprises), Tue–Thu 07:00–10:30 AM local time.
   - Touch 2: +7 business days later (max 2 touches total).
   - Inbound RFC 3834 auto-acknowledgements are recorded but never prematurely silence Touch 2.

---

## 5. Automated Verification Gates

The system enforces 6 sequential automated verification gates:
- **Gate 1**: `tests/test_gate1_concurrency.py` — Concurrent SQLite WAL transactions & DPAPI vault encryption.
- **Gate 2**: `tests/test_gate2_fixtures.py` — Form filler, Workday multi-select, 0-control veto, PDF matching, and OTP resolution.
- **Gate 3**: `tests/test_gate3_scoring_probers.mjs` — Live zero-auth ATS JSON probers and ONNX semantic hybrid scoring.
- **Gate 4**: `tests/test_gate4_tailored_renders.py` — Dual-track XYZ tailored PDF generation & pypdf parse gate clearance.
- **Gate 5**: `tests/test_gate5_outreach_radar.py` — RFC 3834 auto-reply detection, human reply cancellation, timezone window scheduler.
- **Gate 6**: Full system integration suite (REST APIs, WebSockets, XSS sanitization, TypeScript check).
