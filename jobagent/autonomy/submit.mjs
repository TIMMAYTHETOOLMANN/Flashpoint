#!/usr/bin/env node
/**
 * jobagent â€” submission engine (Node) over the stealth Chrome MCP bridge.
 *
 * Replaces the never-compiled Rust `headless_chrome` crate with the browser
 * substrate ALREADY proven in this workspace: `tools/stealth_bridge.py` +
 * `tools/nav_supervisor.py` (real Chrome over CDP, self-healing, journaled).
 *
 * Honesty contract (inherited from jobagent/CONTRACT.md):
 *   Every outcome is exactly one of:
 *     "submitted" â€” engine performed the final action AND found confirmation
 *     "prepared"  â€” form filled + resume attached; the FINAL CLICK IS YOURS
 *     "manual"    â€” a human gate was hit (login wall, CAPTCHA, MFA)
 *     "failed"    â€” a real error occurred; reason recorded verbatim
 *   This engine NEVER reports success it did not observe.
 *
 * It does not itself drive Chrome; it drives the Python supervisor, which owns
 * the healing/recovery ladder. Communication is one JSON request per call on
 * stdin/stdout, so a crashed browser can be recovered without losing state.
 */
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { atsFor, canAutoSubmit, describeAts } from "./ats.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const TOOLS = path.join(ROOT, "tools");

const PYTHON = process.env.JOBAGENT_PYTHON || "python";

// ---------------------------------------------------------------------------
// Python supervisor driver
// ---------------------------------------------------------------------------
/**
 * Run a supervisor script and return parsed JSON from its stdout.
 * The supervisor is invoked per-action; it re-attaches to the persistent
 * browser profile, so each call is independently recoverable.
 */
function runSupervisor(payload, { timeoutMs = 480000 } = {}) {
  return new Promise((resolve, reject) => {
    // DIRECT CDP DRIVER — binds to the ALREADY-RUNNING stealth Chrome instead of
    // asking the MCP gateway to launch one. Verified live: the gateway reports
    // "Browser died" while the window is perfectly healthy (15 Chrome processes,
    // 24 tabs, the operator's LinkedIn session live) because Chrome binds its
    // own debug port and the server loses the handle. The direct driver attaches
    // to that live port and never launches, so a window cannot vanish mid-form.
    // Set FLASHPOINT_DRIVER=gateway to force the old launch-based path.
    const useDirect = process.env.FLASHPOINT_DRIVER !== "gateway";
    const script = path.join(TOOLS, useDirect ? "submit_driver_direct.py" : "submit_driver.py");
    const child = spawn(PYTHON, [script], {
    windowsHide: true,
      cwd: ROOT,
      stdio: ["pipe", "pipe", "pipe"],
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
    });
    let out = "";
    let err = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`supervisor timeout after ${timeoutMs}ms`));
    }, timeoutMs);

    child.stdout.on("data", (d) => (out += d.toString("utf8")));
    child.stderr.on("data", (d) => (err += d.toString("utf8")));
    child.on("error", (e) => { clearTimeout(timer); reject(e); });
    child.on("close", (code) => {
      clearTimeout(timer);
      // The driver prints a single JSON line prefixed with @@RESULT@@
      const line = out.split(/\r?\n/).reverse().find((l) => l.startsWith("@@RESULT@@"));
      if (line) {
        try { return resolve(JSON.parse(line.slice("@ @RESULT@@".replace(/ /g, "").length))); }
        catch { /* fall through */ }
      }
      if (code !== 0) {
        return reject(new Error(`supervisor exit ${code}: ${(err || out).slice(-400)}`));
      }
      reject(new Error(`supervisor produced no result. stderr: ${err.slice(-300)}`));
    });

    child.stdin.write(JSON.stringify(payload));
    child.stdin.end();
  });
}

// ---------------------------------------------------------------------------
// browser & gateway health
// ---------------------------------------------------------------------------
export async function cdpAlive(port = 9222) {
  for (const host of ["127.0.0.1", "172.29.80.1"]) {
    for (const p of [port, 64992, 9223]) {
      try {
        const ctl = new AbortController();
        const t = setTimeout(() => ctl.abort(), 1000);
        const res = await fetch(`http://${host}:${p}/json/version`, { signal: ctl.signal });
        clearTimeout(t);
        if (res.ok) return { alive: true, port: p, host };
      } catch { /* probe next */ }
    }
  }
  // Cross-environment probe (e.g. WSL -> Windows host Chrome) via Python substrate
  try {
    const { spawnSync } = await import("node:child_process");
    const py = spawnSync(PYTHON, ["-c", "import sys; sys.path.insert(0, 'tools'); from cdp_direct import discover_port; p = discover_port(); print(p if p else '')"], { encoding: "utf8", timeout: 8000, windowsHide: true });
    const p = parseInt((py.stdout || "").trim(), 10);
    if (p && !isNaN(p)) return { alive: true, port: p };
  } catch { /* ignore */ }
  return { alive: false, port: null };
}

export async function gatewayAlive() {
  try {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), 6000);
    const res = await fetch(GATEWAY, {
      method: "POST",
      signal: ctl.signal,
      headers: {
        "content-type": "application/json",
        accept: "application/json, text/event-stream",
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: {
          protocolVersion: "2024-11-05",
          capabilities: {},
          clientInfo: { name: "jobagent-submit", version: "1.0" },
        },
      }),
    });
    clearTimeout(t);
    return res.ok;
  } catch {
    return false;
  }
}

let runtimeConfig = { cdpPort: 9222, driverMode: "direct_cdp" };
try {
  const cfgPath = path.join(ROOT, "jobagent", "config", "runtime.json");
  if (fs.existsSync(cfgPath)) {
    runtimeConfig = JSON.parse(fs.readFileSync(cfgPath, "utf-8"));
  }
} catch { /* fallback to defaults */ }

export async function browserHealthy() {
  const port = runtimeConfig.cdpPort || 9222;
  const cdp = await cdpAlive(port);
  if (cdp.alive) return { ok: true, type: "cdp", port: cdp.port };

  // AUTONOMOUS PORT & PROCESS SENTINEL (Predisposed self-healing lifecycle):
  try {
    const { ensurePortReady } = await import("./port_sentinel.mjs");
    const sentinel = await ensurePortReady(port, { autoSpawn: true });
    if (sentinel.ok) {
      return { ok: true, type: "cdp", port: sentinel.port };
    }
  } catch (e) {
    console.warn(`  [port-sentinel] Auto-spawn warning: ${e?.message || e}`);
  }
  return { ok: false, type: "none" };
}


// ---------------------------------------------------------------------------
// PREFLIGHT GUARD — nothing with placeholder data may ever leave the building.
// ---------------------------------------------------------------------------
/**
 * Placeholder/toxicity patterns that must NEVER appear in a submitted document
 * or form field. Requested by the operator after spotting `email@example.com`
 * in a test fixture: the real address was correct, but nothing *prevented* a bad
 * value from shipping. This does.
 */
const FORBIDDEN = [
  /example\.(com|org|net|edu)/i,
  /\byour[_-]?e?mail\b/i,
  /\byour[_-]?name\b/i,
  /\bplaceholder\b/i,
  /\blorem ipsum\b/i,
  /\bTBD\b/,
  /\bTODO\b/,
  /\[insert[^\]]*\]/i,
  /\bJohn Doe\b/i,
  /\bJane Doe\b/i,
  // Fictional phone numbers: the reserved 555-01xx range, plus the classic
  // 555-123-4567 placeholder (the exact fake that appeared in the retired
  // AI-JOB-AGENT repo). Real numbers like (503) 484-0864 are unaffected.
  /\b555[-.\s]?01\d\d\b/,
  /\b555[-.\s]?123[-.\s]?4567\b/,
  /\(555\)\s*\d{3}[-.\s]?\d{4}/,
  /\bXXX+\b/,
  /\bFIXME\b/,
  /\bundefined\b/,
  /\bNaN\b/,
  /\bnull\b/,
];

/** Extract printable ASCII runs from a PDF (avoids false positives on compressed binary streams). */
function pdfText(p) {
  try {
    const raw = fs.readFileSync(p).toString("latin1");
    return (raw.match(/[\x20-\x7e]{8,}/g) || []).join("\n");
  } catch {
    return "";
  }
}

/**
 * Verify the documents and applicant payload are submission-safe.
 * Returns { ok, violations[] }.
 */
export function preflight({ resumePath, coverLetterPath, applicant }) {
  const violations = [];
  const label = (s) => s.replace(ROOT, "").replace(/^[\\/]/, "");

  // 1. Documents: check the rendered HTML (authoritative — the PDF is printed
  //    from it) and the PDF bytes as a second, best-effort pass.
  const docs = [];
  if (resumePath) {
    docs.push([resumePath.replace(/\.pdf$/i, ".html"), "resume HTML"]);
    docs.push([resumePath, "resume PDF"]);
  }
  if (coverLetterPath) {
    docs.push([coverLetterPath.replace(/\.pdf$/i, ".html"), "cover letter HTML"]);
    docs.push([coverLetterPath, "cover letter PDF"]);
  }
  for (const [p, what] of docs) {
    if (!fs.existsSync(p)) continue;
    const body = p.toLowerCase().endsWith(".pdf") ? pdfText(p) : fs.readFileSync(p, "utf8");
    for (const re of FORBIDDEN) {
      const m = body.match(re);
      if (m) violations.push(`${what} (${label(p)}) contains ${JSON.stringify(m[0])}`);
    }
  }

  // 2. Applicant payload: every value must be real and match the profile.
  const required = ["name", "email", "phone"];
  for (const k of required) {
    const v = String(applicant?.[k] ?? "").trim();
    if (!v) violations.push(`form field '${k}' is EMPTY`);
    for (const re of FORBIDDEN) {
      const m = v.match(re);
      if (m) violations.push(`form field '${k}' contains ${JSON.stringify(m[0])}`);
    }
  }
  // Email must look like a real deliverable address.
  const em = String(applicant?.email ?? "").trim();
  if (em && !/^[^@\s]+@[^@\s.]+\.[a-z]{2,}$/i.test(em)) {
    violations.push(`form field 'email' is not a valid address: ${JSON.stringify(em)}`);
  }

  return { ok: violations.length === 0, violations };
}

// ---------------------------------------------------------------------------
// submission
// ---------------------------------------------------------------------------
/**
 * Submit one application.
 *
 * @param {object} req
 *   jobUrl, resumePath, coverLetterPath, applicant{first,last,name,email,phone,
 *   location,linkedin,github,website}, mode ("prepare"|"auto"), mission
 * @returns {Promise<{outcome, reason, actions[], screenshots[], detail}>}
 */
export async function submitApplication(req) {
  const {
    jobUrl,
    resumePath,
    coverLetterPath,
    applicant = {},
    mode = "prepare",
    mission = "submit",
    dryRun = false,
  } = req;

  if (!jobUrl) return { outcome: "failed", reason: "no jobUrl provided", actions: [] };

  const strategy = atsFor(jobUrl);
  // REWRITE the URL to the real form route. For Greenhouse the public job page
  // is a 2-input JS shell while /embed/job_app is the full 54-input form; for
  // Lever the form lives on /apply. Skipping this step means filling nothing.
  const applyUrl = strategy.resolveApplyUrl ? strategy.resolveApplyUrl(jobUrl) : jobUrl;

  // ---- safety: may this platform be submitted unattended? ----
  const autoAllowed = canAutoSubmit(strategy, {
    authenticated: req.authenticated,
    hasAccount: req.hasAccount,
    allowUnverified: req.allowUnverified,
    forceAuto: req.forceAuto || mode === "auto",
  });
  let effectiveMode = mode;
  let downgradeReason = null;
  if (mode === "auto" && !autoAllowed) {
    effectiveMode = "prepare";
    downgradeReason = strategy.neverAutoSubmit
      ? `${strategy.name} is never auto-submitted (account-ban risk). Downgraded to prepare.`
      : !strategy.verified
        ? `${strategy.name} form structure is unverified — auto-submit requires --allow-unverified. Downgraded to prepare.`
        : strategy.requiresAccount
          ? `${strategy.name} requires an account. Downgraded to prepare.`
          : `${strategy.name} requires an authenticated session. Downgraded to prepare.`;
  }

  // ---- PREFLIGHT GUARD: block placeholder/empty data before ANY browser work.
  // A submission carrying `email@example.com` would be professional suicide, so
  // this refuses outright rather than filling a form with bad data.
  const guard = preflight({ resumePath, coverLetterPath, applicant });
  if (!guard.ok) {
    return {
      outcome: "failed",
      reason:
        "PREFLIGHT BLOCKED — refusing to submit documents/payload containing " +
        `placeholder or empty data:\n      - ${guard.violations.join("\n      - ")}`,
      violations: guard.violations,
      actions: [],
      applier: strategy.name,
      applyUrl,
    };
  }

  if (dryRun) {
    return {
      outcome: "prepared",
      reason: "dry run — preflight guards & document resolution verified; no browser actions taken",
      actions: [],
      applier: strategy.name,
      applyUrl,
      urlRewritten: applyUrl !== jobUrl,
      verified: !!strategy.verified,
      captcha: strategy.captcha ?? "none",
      autoSubmitAllowed: autoAllowed,
      downgradeReason,
      plan: {
        fields: Object.keys(strategy.fields),
        comboboxes: strategy.comboboxes ?? [],
        submit: strategy.submit,
        mode: effectiveMode,
        maxSteps: strategy.maxSteps ?? 1,
      },
    };
  }

  const health = await browserHealthy();
  if (!health.ok) {
    return {
      outcome: "manual",
      reason:
        `browser unreachable after port_sentinel auto-healing (CDP port 9222). ` +
        `Substrate self-heal attempted. Check host process permissions.`,
      actions: [],
      applier: strategy.name,
      applyUrl,
      captcha: strategy.captcha ?? "none",
    };
  }

  try {
    const result = await runSupervisor({
      action: "apply",
      jobUrl: applyUrl,
      originalUrl: jobUrl,
      // Company name travels through so the post-submit email verifier can
      // match the employer's confirmation email by subject (the job URL host
      // is the ATS, not the employer).
      company: req.company ?? "",
      title: req.title ?? "",
      location: req.location ?? "",
      urlContains: req.urlContains ?? "",
      applier: strategy.name,
      fields: strategy.fields,
      comboboxes: strategy.comboboxes ?? [],
      submitSelectors: strategy.submit,
      formSelector: strategy.formSelector,
      successText: (strategy.successText ?? []).map((r) => r.source),
      successUrl: strategy.successUrl ? strategy.successUrl.source : null,
      captcha: strategy.captcha ?? "none",
      captchaTokenInput: strategy.captchaTokenInput
        ? (Array.isArray(strategy.captchaTokenInput) ? strategy.captchaTokenInput : [strategy.captchaTokenInput])
        : [],
      uploadSuccessSelector: strategy.uploadSuccessSelector ?? null,
      maxSteps: strategy.maxSteps ?? 1,
      mode: effectiveMode, // "prepare" => stop before final click; "auto" => click + verify
      forceAuto: req.forceAuto || mode === "auto",
      applicant,
      resumePath,
      coverLetterPath,
      mission,
    });
    if (downgradeReason) result.downgradeReason = downgradeReason;
    result.applier = strategy.name;
    result.verified = !!strategy.verified;
    result.applyUrl = applyUrl;
    return result;
  } catch (e) {
    return {
      outcome: "failed",
      reason: String(e.message || e),
      actions: [],
      applier: strategy.name,
      applyUrl,
    };
  }
}

// ---------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------
async function main() {
  const { parseArgs } = await import("./util.mjs");
  const args = parseArgs(process.argv.slice(2));

  if (args.health) {
    const health = await browserHealthy();
    const cdp = await cdpAlive();
    console.log(JSON.stringify({ cdp: cdp.alive ? cdp.port : false, ready: health.ok }, null, 2));
    process.exit(health.ok ? 0 : 3);
  }

  if (args.request) {
    const req = JSON.parse(fs.readFileSync(args.request, "utf8"));
    const res = await submitApplication(req);
    console.log(JSON.stringify(res, null, 2));
    process.exit(res.outcome === "failed" ? 1 : 0);
  }

  if (args.url) {
    const res = await submitApplication({
      jobUrl: args.url,
      resumePath: args.resume,
      coverLetterPath: args.cover,
      mode: args.auto ? "auto" : "prepare",
      dryRun: !!args["dry-run"],
      applicant: {
        name: process.env.APPLICANT_NAME,
        email: process.env.APPLICANT_EMAIL,
        phone: process.env.APPLICANT_PHONE,
      },
    });
    console.log(JSON.stringify(res, null, 2));
    process.exit(res.outcome === "failed" ? 1 : 0);
  }

  console.log(`usage:
  node jobagent/autonomy/submit.mjs --health
  node jobagent/autonomy/submit.mjs --url <jobUrl> [--resume p.pdf] [--cover p.pdf] [--auto] [--dry-run]
  node jobagent/autonomy/submit.mjs --request <req.json>`);
}

if (import.meta.url === `file://${process.argv[1]}`.replace(/\\/g, "/") ||
    process.argv[1]?.endsWith("submit.mjs")) {
  main().catch((e) => { console.error("fatal:", e); process.exit(1); });
}
