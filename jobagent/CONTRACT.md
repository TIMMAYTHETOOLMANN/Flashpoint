# JOBAGENT — Unified Architecture Contract

> ## ⚠️ SUPERSEDED — DO NOT USE AS A DESIGN REFERENCE (marked 2026-11-02)
>
> `ARCHITECTURE.md` explicitly supersedes this document — see its line 4:
> *"Supersedes: `jobagent/CONTRACT.md`"*.
>
> **What is wrong here:** this contract names a **Rust** submission engine
> (`jobagent/submit/`, the `headless_chrome` crate) as the "Hands" layer. That
> engine has **never been compiled** — `cargo` is not installed and
> `jobagent/submit/target/` holds no binary. `jobagent/autonomy/submit.mjs:5`
> states it directly: *"Replaces the never-compiled Rust `headless_chrome` crate."*
>
> The real submission path is:
> `submit.mjs` → `tools/submit_driver_direct.py` → CDP → Chrome:9222
>
> Sections below describing Rust interfaces (`POST /api/submit`,
> `mode: "autonomous"`, the Rust agent outcode) describe a design that was never
> built. Retained for history only.
>
> **See `ARCHITECTURE.md` (current) and `09_AUDIT/ARCHITECTURE_ALIGNMENT_2026-11-02.md`
> (full reconciliation).**

The personal job-application agent is a **three-layer pipeline**. This document is
the single source of truth for how the layers interoperate. If you are adding a
feature, read this first.

## The three layers

| Layer | Existing component | Role | Language |
|---|---|---|---|
| **Brain** (control surface) | `Scout/` | Master profile UI, job ingestion, ATS tailoring engine, application tracker | TypeScript / Next.js |
| **Polisher** (documents) | `ajaas/` | Renders tailored data into ATS-safe HTML + PDF | Python / Jinja2 |
| **Hands** (submission) | `AI-JOB-AGENT-…git/` | Real browser-driven application submission | Rust |

## Data flow

```
 ┌──────────────┐  profile.json  ┌─────────────┐  tailored JS   ┌──────────────┐
 │  ajaas data  │ ─────────────► │  Stealth    │ ─────────────► │  ajaas render │
 │ (source of   │   (sync tool)  │  Dashboard  │   (per-job)    │  (HTML/PDF)   │
 │  truth)      │                └──────┬──────┘                └──────────────┘
 └──────────────┘                       │  job URL + tailored docs (human-gated)
                                        ▼
                                ┌────────────────┐   application out   ┌──────────┐
                                │  Rust Agent    │ ───────────────────► │ Stealth  │
                                │  (submission)  │   (submit result)    │ DB/state │
                                └────────────────┘                     └──────────┘
```

## Canonical schema (single source of truth)

**`ajaas/data/profile.json`** is the canonical profile. It is richer than any
single consumer for the purpose of the resume/cover-letter, and it is already
schema-validated by `ajaas/models`. Do **not** invent profile data in Stealth or
the Rust agent; derive from the canonical profile via the sync tool.

Key identity fields (must always agree across layers):
- `identity.name` → Stealth `Profile.fullName` → Rust name
- `identity.email` → Stealth `Profile.email` → Rust email
- contact: location / phone
- skills (flat list derived from all `skills[].items`)
- experience (from `experience[]`, bullets split on `{…}`-wrapped metrics stripped)
- education / certifications

## Interfaces

### 1. Profile sync (ajaas → Stealth)
Tool: `scripts/sync_profile.py`
- Reads `ajaas/data/profile.json`
- Emits a JSON document matching Stealth `Profile` shape
- Writes into `Scout/data/` bundle consumed at dashboard first-load and
  on demand (kept idempotent — re-running is safe)

### 2. Tailored documents (Stealth → ajaas render)
- Stealth `POST /api/applications` produces `TailoredDocuments` in memory
- A new `POST /api/applications/:id/export` writes a per-application slot into
  `ajaas/data/applications/<company>_<id>.json` and calls
  `python -m ajaas.orchestration.build --application <id>`
- Outputs `Timothy_Roessel_Cover_Letter_<id>.pdf` / `.html` at project root

### 3. Submission (Stealth → Rust Agent → Stealth)
- New `POST /api/submit` on Stealth accepts:
  `{ applicationId, jobUrl, mode: "review" | "autonomous" }`
- `mode: "review"` (default) returns a prepared submission packet; the user
  reviews and confirms. `mode: "autonomous"` hands it to the Rust agent.
- Rust agent returns a structured outcode that Stealth writes back to the
  `Application.status` (`submitted` / `interview` / `rejected` / `failed`).

## Conventions

- **Human-in-the-loop is the default.** Autonomous submission is opt-in per
  application and always rate-limited.
- No fabricated data anywhere. Tailoring selects/reorders real profile content
  only. Job content comes from a real fetched/pasted description only.
- One command to build everything: `scripts/run.sh` (see README).
- Commit messages follow `<layer>: <change>` (e.g. `brain: add export route`).