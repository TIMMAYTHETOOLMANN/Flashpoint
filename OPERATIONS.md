# FLASHPOINT v4.0 — Operations Guide

How to operate the autonomous career system, manage credential vaults, and verify state integrity.

---

## 0. The Control Room GUI

```bash
node jobagent/autonomy/gui.mjs            # http://127.0.0.1:5178
```

The Obsidian/Gold Control Room provides full visibility into:
- **Pipeline & Queue**: Filter and inspect active missions, tailored documents, and pre-submit audit history.
- **Live Screencast & Takeover Mode**: Real `<canvas id="cdp-live-canvas">` consuming `/ws/screencast` with interactive Turnstile / legal-gate human takeover.
- **2-Touch Outreach Radar**: Itemized business day schedule and RFC 3834 reply classification.
- **Enterprise Credential Vault**: Domain-isolated accounts (strictly zero plaintext secrets transmitted).
- **Answer Bank & Sandbox**: Deterministic first-match regex testing against live questions.
- **Verification Gates**: Automated execution of Gates 1 through 5.

---

## 1. Substrate & Infrastructure Bring-Up

```bash
# 1. Launch Stealth Chrome on canonical direct CDP port 9222
python tools/chrome_launch.py about:blank

# 2. Confirm direct CDP connectivity (Supergateway :8000 is permanently removed)
node jobagent/autonomy/submit.mjs --health
```

---

## 2. Daily Workflow (5 Minutes)

Launch via the Control Room UI or execute directly in shell:

```bash
node jobagent/autonomy/pipeline.mjs run               # scan + brief
node jobagent/autonomy/brief.mjs <jobId>              # read candidate-job fit analysis
node jobagent/autonomy/approve.mjs <jobId>            # approve (or --reject)
node jobagent/autonomy/pipeline.mjs apply <jobId> --auto
```

### Pre-Submit Integrity Audit Gate (`tools/audit_application.py`)
Every automated application undergoes a strict live DOM audit before the final click:
- Inspects all form inputs, radio groups, checkbox groups, native selects, React-Select v5, and Workday `multiSelectContainer`.
- **0-Control Veto**: Hard veto if a form page contains 0 recognized interactive controls.
- **PDF Job ID Matching**: Verifies attached PDF filename contains the mission's exact `job_id`.
- **Error & Alert Scanning**: Asserts zero `[role="alert"]`, `[aria-invalid="true"]`, or required field errors.
- **Human Safety Stop**: Hard block on legal disclosures, criminal history, or felony attestation questions (`requires_human: true`).
- Submit button is **never clicked** unless the audit returns `ok: true`.

---

## 3. Calibrated 2-Touch Outreach & RFC 3834 Radar

Ground truth calibrated against 2026 recruiting response data (Careery median employer first response: 6.7 days).

```bash
# Preview outreach sweep (dry run)
node jobagent/autonomy/outreach.mjs run --dry-run

# Execute due outreach dispatches
node jobagent/autonomy/outreach.mjs run

# Inspect live outreach rollup & business day clock
node jobagent/autonomy/outreach.mjs status
```

### The 2-Touch Smart Cadence Contract:
1. **Touch 1**:
   - Scheduled at **Business Day 4–5** for startups (<200 headcount) or verified direct recruiter addresses.
   - Scheduled at **Business Day 6–7** for large enterprises (Intel, Nike, Blue Origin, Boeing, Amazon, etc.).
   - Dispatched strictly inside **Tuesday–Thursday, 07:00–10:30 AM in the recipient's local timezone** (avoids Monday mornings, Friday afternoons, weekends, and overnight).
   - Dynamically composed under 90 words with 1 track-specific XYZ bullet from `profile.json` lenses (`controls_auto`, `ai_platform`, `physical_ai`). Never hardcoded boilerplate.
   - Outbound RFC 5322 `Message-ID` persisted directly in `flashpoint.db`.
2. **Touch 2**:
   - Exactly one follow-up scheduled **+7 business days** after Touch 1.
   - Dispatched as a threaded reply with exact `In-Reply-To` and `References` headers matching Touch 1's `Message-ID`.
   - Max 2 touches total.
3. **RFC 3834 Inbound Reply Radar (`tools/_check_replies.py`)**:
   - Automated receipts (`Auto-Submitted: auto-replied/auto-generated`, `Precedence: bulk/auto_reply`, `List-Unsubscribe`, `X-Auto-Response-Suppress`, noreply senders) are classified as `auto_ack` and **never** cancel Touch 2.
   - Genuine human replies matching thread headers immediately cancel pending Touch 2 and update job status to `replied`.

---

## 4. Credential Vault & State Plane (`tools/vault_dpapi.py`)

- **State Plane**: Unified SQLite WAL database at `jobagent/state/flashpoint.db` (`PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`). All concurrent Node.js and Python processes coordinate without file lock collisions.
- **Vault Encryption**: 32-byte AES-256 master key protected by Windows Data Protection API (DPAPI via `keyring`). Encrypted payload stored in `jobagent/state/vault.enc`.
- **Zero Plaintext Secrets**: Personal passwords, SMTP tokens, and IMAP credentials never reside in plaintext JSONs, source code, or frontend JavaScript.
- **Social Denylist**: Automation strictly forbidden on LinkedIn, Indeed, Glassdoor, ZipRecruiter, Monster, and Dice.
