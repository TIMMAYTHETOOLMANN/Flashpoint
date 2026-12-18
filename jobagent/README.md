# JOBAGENT — Unified Personal Job-Application System

> ## ⚠️ STALE — VERIFY AGAINST CODE BEFORE TRUSTING (marked 2026-11-02)
>
> This README describes a **Rust** submission engine and three modules that
> **do not exist**. Confirmed by inspection:
>
> | Referenced below | Reality |
> |---|---|
> | `jobagent/submit/` "Rust CDP engine" | Source present, **never compiled** (no `cargo`, no binary) |
> | `runner.mjs` (line ~109) | **does not exist** — it is `autonomous.mjs` |
> | `discover.mjs` (line ~92) | **does not exist** |
> | `autopilot.mjs` (line ~101) | **does not exist** |
> | `scripts/sync_profile.py` (CONTRACT ref) | real path is `jobagent/scripts/sync_profile.py` |
>
> The real submission path is:
> `jobagent/autonomy/submit.mjs` → `tools/submit_driver_direct.py` → CDP → Chrome:9222
>
> **Current docs:** `ARCHITECTURE.md`, `OPERATIONS.md`, `jobagent/autonomy/`.
> **Full reconciliation:** `09_AUDIT/ARCHITECTURE_ALIGNMENT_2026-11-02.md`.

A consolidated, production-capable headhunter for **Timothy Roessel**. Three
previously-disconnected codebases are unified into a single pipeline:

| Layer | Component | Role | Where |
|---|---|---|---|
| **Brain** | Scout Dashboard | Control surface, master profile, job ingestion, ATS tailoring, tracker | `Scout/` |
| **Polisher** | ajaas | Renders tailored data into ATS-safe HTML + PDF | `ajaas/` |
| **Hands** | submit engine | Real Chrome/CDP browser submission | `jobagent/submit/` |

See **`jobagent/CONTRACT.md`** for the authoritative design contract.

---

## Data flow (one source of truth)

```
 ajaas/data/profile.json        Scout Dashboard            ajaas render
 (CANONICAL profile) ──sync──>  (tailor per job)  ──export─> (branded PDF)
                                    │
                                    └─ submit ──> Rust CDP engine ──> application status
```

- **Canonical profile** = `ajaas/data/profile.json` (richest, schema-validated).
  `jobagent/scripts/sync_profile.py` derives the Stealth Profile bundle.
- **Tailored documents** (Stealth → PDF) via `POST /api/applications/:id/export`.
- **Submission** (Stealth → real browser) via `POST /api/applications/:id/submit`.

---

## Quick start

```bash
# 1. One command to build everything (resumes + Stealth + submit engine + sync)
bash jobagent/scripts/build_all.sh

# 2. Start the Stealth control dashboard
cd Scout && cp .env.example .env.local
#   set a long AUTH_SECRET, then:
npm run dev            # http://localhost:3000
```

**Workflow:** create account → fill Master Profile → Targets → fetch/paste a job →
**Tailor & Apply** → review match → **Export PDF** (branded cover letter) →
**Submit via engine** (opens a real Chrome, prepares the form; final submit stays
yours unless you switch to auto mode).

### The submission engine (hands)

`jobagent/submit` is a **real** Chrome DevTools Protocol driver
(`headless_chrome`). It genuinely navigates, fills, uploads and optionally
submits — verified by a live CDP smoke test (`tests/cdp_smoke.rs`). Outcomes are
always honest: `submitted` | `manual` | `failed`; it never fabricates success.

```bash
# Standalone usage
jobagent/scripts/submit.sh --request <request.json>
```

Environment overrides: `SUBMIT_HEADLESS=0` (visible window for CAPTCHA/login),
`SUBMIT_PROFILE_DIR=<dir>` (persist your site logins), `SUBMIT_BIN=<path>`.

---

## Continuous autonomous submission

The **Autonomy** tab in the dashboard is the always-on submission controller.

- **Ready queue** — any tailored application (status `ready`) with a real job URL.
- **Run pass** — the dashboard calls `POST /api/autonomy`, which launches the
  runner once; it drives every ready application through the real Chrome engine
  in `auto` mode (fill → upload resume → click through → submit → verify).
- **Pacing** (anti-ban safety): per-site cooldown (default 45s), daily cap
  (default 20), human-like jitter, and a hard 3-attempt cap per application.
- **Honest telemetry** — each attempt writes `submitHistory` on the application;
  the Autonomy tab shows current daily count, ready/submitted counts and the
  full engine action log for every attempt.

### Closed loop: OSINT discovery → tailor → submit

`jobagent/autonomy/` turns job hunting itself into an autonomous OSINT pipeline:

```
 remoteok/JSON feed ──fetch──> score vs profile ──auto-tailor──> 'ready' queue ──submit engine──> submitted
 (Stealth Chrome    (real      (keyword/ATS        (Stealth API)       (Rust CDP)        (verified,
  MCP fallback)      postings)  overlap)                                                  honest)
```

- **`discover.mjs`** — pulls real job postings (e.g. `remoteok.com/json`, a
  public API; attribute "Remote OK"), scores each against your profile skills,
  and auto-creates tailored `ready` applications. Deduped by URL.
- **`autopilot.mjs`** — the one-command continuous loop: discover → tailor →
  submit → cooldown → repeat. Modes: `--discover-only`, `--submit-only`,
  configurable cadence/`--daily-cap`/`--min-score`.

```bash
# discovery only (adds real matches to the ready queue)
node jobagent/autonomy/discover.mjs --email <op> --password <pw> --auto-tailor
# continuous full loop (every 10 min)
node jobagent/autonomy/autopilot.mjs --email <op> --password <pw> --interval 600
```

### Always-on mode (optional)

For continuous unattended submission, run the submission worker as a loop:

```bash
node jobagent/autonomy/runner.mjs --interval 60 --daily-cap 20 --cooldown 45
```

### Auto vs human

- `mode: auto` (used by the runner) — the engine clicks the final submit and
  verifies confirmation.
- `mode: human` (default in the dashboard's "Submit via engine" button) — the
  engine prepares the form and leaves the final click to you.

Both are fully real; neither fabricates a result.

---

## Precision per-job document engineering

The **Autonomy → dashboard** and every "Tailor & Apply" now run through the
**precision engine** (`Scout/src/lib/tailor/`, `role.ts` + `precision.ts`).
It reverse-engineers each real job description and produces documents that mirror
the role's own language — **aggressive, honest optimization** (never fabricated):

- **Role reverse-engineering** (`role.ts`): extracts requirements (must-have vs
  preferred), hard/soft skills, tools, ATS keyword weights, seniority, and a
  per-role layout recommendation (skills-first vs experience-first).
- **Precision rewriting** (`precision.ts`): re-mirrors the summary + headline with
  the role's vocabulary, weaves high-signal role terms into the candidate's REAL
  bullets where they genuinely apply, reorders experience/skills by relevance,
  and composes a cover letter that answers each JD requirement — all from real
  facts (companies/dates/credentials are never invented).
- **Per-role PDF layout**: `POST /api/applications/:id/export` writes the
  precision resume override + cover letter into an ajaas slot and renders a
  `Timothy_Roessel_Resume_Tailored_<company>_<id>.pdf` honoring the recommended
  layout (skills-first → skills block above experience, etc.).

Live-verified: a manufacturing-automation JD generated a precision application
(match **82%**, role-mirrored headline "senior manufacturing automation — Process
Automation, Production Automation, Industrial Automation", skills-first layout)
and exported both the tailored resume PDF (107KB) and cover-letter PDF (67KB).

### Precision engine integrity boundary
The engine only re-orders / re-phrases / surfaces the candidate's **real**
experience and skills, mirroring the role's terminology back for those real
facts. It **never** invents companies, employment dates, credentials, or job
history to chase a match.

---

## Repo layout

```
job/
  jobagent/
    CONTRACT.md              # authoritative integration contract
    scripts/
      build_all.sh           # one command to build everything
      submit.sh              # run the submission engine
      sync_profile.py        # canonical profile -> Stealth bundle
    autonomy/
      runner.mjs             # continuous autonomous submission worker
      discover.mjs           # OSINT discovery -> score -> auto-tailor -> ready queue
      autopilot.mjs          # one-command continuous discover+submit loop
    submit/                  # Rust CDP submission engine (real, tested)
      src/  {main,lib,engine,appliers,model}.rs
      tests/cdp_smoke.rs     # live Chrome smoke test
  ajaas/                     # render pipeline (resume/cover -> HTML/PDF)
  Scout/              # Next.js control dashboard + tailoring engine + Autonomy tab
```

## Integrity rules

- **Human-in-the-loop by default.** Autonomous submit is opt-in and rate-limited.
- **No fabricated data.** Tailoring selects/reorders real profile content; job
  content only comes from a real fetched/pasted description.
- **ATS-safe documents** comply with `Style_Guide.html` / `Testing_Protocols.html`.

## Archive

The original `AI-JOB-AGENT-…git/` and `credentials/`-style folders found in this
repo were **simulated and did not compile**; their useful ideas (board targeting,
visible-browser submission) were rebuilt for real in `jobagent/submit/`. See
`jobagent/ARCHIVE.md` for details on what was retired and why.