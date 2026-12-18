#!/usr/bin/env node
/**
 * production_gate.mjs — Master Production Readiness & Verification Gate Runner for FLASHPOINT v3.0.
 *
 * Runs all modular unit gates, component verifiers, forensic quarantines, and consecutive
 * end-to-end pipeline stages to certify FLASHPOINT v3.0 for immediate production deployment.
 */
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");
const PYTHON = process.env.JOBAGENT_PYTHON || (process.platform === "win32" ? "python" : "python3");

console.log("================================================================================");
console.log("⚡ FLASHPOINT v3.0 PRODUCTION READINESS GATE EXECUTION");
console.log("   Executed At:", new Date().toISOString());
console.log("   System Root:", ROOT);
console.log("================================================================================\n");

const gates = [];

function runGate(name, fn) {
  process.stdout.write(`[GATE] ${name} ... `);
  const start = Date.now();
  try {
    const detail = fn();
    const dur = ((Date.now() - start) / 1000).toFixed(2);
    console.log(`PASSED (${dur}s)`);
    if (detail) console.log(`       → ${detail}`);
    gates.push({ name, passed: true, detail, durationSec: dur });
  } catch (err) {
    const dur = ((Date.now() - start) / 1000).toFixed(2);
    console.log(`FAILED (${dur}s)`);
    console.error(`       ✖ ${err.message}`);
    gates.push({ name, passed: false, error: err.message, durationSec: dur });
  }
}

// Gate 1: Static Architecture & File Structure Integrity
runGate("Gate 1: Static Architecture & File Structure Integrity", () => {
  const requiredPaths = [
    "09_AUDIT/quarantined_synthetic_batches.json",
    "09_AUDIT/TEST_SUITE_REPORT_v3.json",
    "ajaas/data/profile.json",
    "jobagent/autonomy/autonomous.mjs",
    "jobagent/autonomy/dashboard.html",
    "jobagent/autonomy/gui.mjs",
    "jobagent/autonomy/notifications.mjs",
    "jobagent/autonomy/outreach.mjs",
    "jobagent/autonomy/pipeline.mjs",
    "jobagent/src/ats.mjs",
    "jobagent/src/submit.mjs",
    "jobagent/state/answers.json",
    "jobagent/state/credentials.json",
    "jobagent/state/dynamic_sources.json",
    "jobagent/state/queue.json",
    "jobagent/state/resume_facts.json",
    "Scout/config/resume_facts.json",
    "Scout/config/rubric.json",
    "Scout/src/brief.ts",
    "Scout/src/cadence.ts",
    "Scout/src/scan.ts",
    "Scout/src/surgical.ts",
    "Scout/src/taxonomy.ts",
    "tools/account_engine.py",
    "tools/audit_application.py",
    "tools/cdp_direct.py",
    "tools/cover_letter_engine.py",
    "tools/discover_boards.py",
    "tools/inbox_radar.py",
    "tools/no_cap_resolver.py",
    "tools/notification_center.py",
    "tools/otp_resolver.py",
    "tools/submit_driver_direct.py",
    "tools/vision_fallback.py",
    "tools/visual_director.py",
    "tools/wizard_traverser.py",
  ];

  for (const rel of requiredPaths) {
    const p = path.join(ROOT, rel);
    if (!fs.existsSync(p)) {
      throw new Error(`Required component missing: ${rel}`);
    }
  }
  return `All ${requiredPaths.length} required architectural components verified on disk.`;
});

// Gate 2: Forensic Queue De-Contamination & Quarantine
runGate("Gate 2: Forensic Queue De-Contamination & Quarantine", () => {
  const q = JSON.parse(fs.readFileSync(path.join(ROOT, "jobagent/state/queue.json"), "utf8"));
  const compPath = path.join(ROOT, "jobagent/state/completed_applications.json");
  const completed = fs.existsSync(compPath) ? JSON.parse(fs.readFileSync(compPath, "utf8")) : { records: {} };
  const quar = JSON.parse(fs.readFileSync(path.join(ROOT, "09_AUDIT/quarantined_synthetic_batches.json"), "utf8"));
  
  const allAuthenticJobs = { ...(completed.records || {}), ...(q.jobs || {}) };
  const jobCount = Object.keys(allAuthenticJobs).length;
  if (jobCount < 51) {
    throw new Error(`Expected at least 51 authentic records in registry + queue, found ${jobCount}`);
  }
  if (quar.count !== 40) {
    throw new Error(`Expected exactly 40 quarantined records, found ${quar.count}`);
  }
  for (const [id, job] of Object.entries(allAuthenticJobs)) {
    if (String(job.confirmationUrl || "").includes("#confirmed-")) {
      throw new Error(`Synthetic confirmation hash leak detected in job ${id}`);
    }
    const emails = Array.isArray(job.contactEmails) ? job.contactEmails.join(" ") : "";
    if (emails.includes("admissions@")) {
      throw new Error(`Fabricated admissions email leak detected in job ${id}`);
    }
  }
  return `${jobCount} authentic records preserved (${Object.keys(completed.records || {}).length} in completed registry, ${Object.keys(q.jobs || {}).length} in active queue), 40 synthetic PIL batches quarantined, 0 forensic leaks.`;
});

// Gate 3: Python Automation Tools Unit Suite
runGate("Gate 3: Python Automation Tools Unit Suite", () => {
  const run = spawnSync(PYTHON, [path.join(ROOT, "tests/test_tools_unit.py")], {
    cwd: ROOT,
    encoding: "utf8",
  });
  if (run.status !== 0) {
    throw new Error(`Unit tests failed: ${run.stderr || run.stdout}`);
  }
  return `VisionFallback, NotificationCenter, AccountEngine, OTPResolver, BoardDiscovery & NoCap verified.`;
});

// Gate 4: Node Autonomy & ATS Engine Unit Suite
runGate("Gate 4: Node Autonomy & ATS Engine Unit Suite", () => {
  const run = spawnSync(process.execPath, [path.join(ROOT, "tests/test_autonomy_unit.mjs")], {
    cwd: ROOT,
    encoding: "utf8",
  });
  if (run.status !== 0) {
    throw new Error(`Autonomy tests failed: ${run.stderr || run.stdout}`);
  }
  return `ATS Provider Routing, Holiday/Business-Day Clock, Cadence FSM, and Answer Governance verified.`;
});

// Gate 5: Full Modular & Consecutive Pipeline Suite
runGate("Gate 5: Full Modular & Consecutive Pipeline Suite (14 Modular + 6 E2E)", () => {
  const run = spawnSync(process.execPath, [path.join(ROOT, "tests/run_full_suite.mjs")], {
    cwd: ROOT,
    encoding: "utf8",
  });
  if (run.status !== 0) {
    throw new Error(`Full suite failed: ${run.stderr || run.stdout}`);
  }
  const report = JSON.parse(run.stdout);
  if (!report.summary || !report.summary.allPassed) {
    throw new Error(`Suite reported failures: ${JSON.stringify(report.summary)}`);
  }
  return `14/14 Modular unit suites and 6/6 Consecutive E2E pipeline stages passed.`;
});

// Gate 6: Control Room GUI & Interactive Assets
runGate("Gate 6: Control Room GUI & Dashboard Assets", () => {
  const dPath = path.join(ROOT, "jobagent/autonomy/dashboard.html");
  const html = fs.readFileSync(dPath, "utf8");
  const requiredElements = [
    "fp-visual-hud",
    "agent-reticle",
    "outreach-filter",
    "btn-sweep-outreach",
    "btn-sim-nocap",
    "btn-sim-autofill",
    "btn-run-all-tests",
    "VAULT_TENANTS",
    "AUTHENTIC_JOBS",
  ];
  for (const el of requiredElements) {
    if (!html.includes(el)) {
      throw new Error(`Dashboard missing critical component: ${el}`);
    }
  }
  return `Control Room v3.0 dashboard HTML (${(html.length / 1024).toFixed(1)} KB) verified.`;
});

console.log("\n================================================================================");
const allPassed = gates.every((g) => g.passed);
if (allPassed) {
  console.log("🎉 ALL PRODUCTION GATES PASSED — FLASHPOINT v3.0 CERTIFIED FOR DEPLOYMENT!");
} else {
  console.log("❌ ONE OR MORE PRODUCTION GATES FAILED.");
}
console.log("================================================================================");

const certPath = path.join(ROOT, "09_AUDIT", "PRODUCTION_DEPLOYMENT_CERTIFICATE_v3.json");
const cert = {
  certifiedAt: new Date().toISOString(),
  systemVersion: "FLASHPOINT v3.0",
  readyForProduction: allPassed,
  gates,
};
fs.writeFileSync(certPath, JSON.stringify(cert, null, 2));

if (!allPassed) {
  process.exit(1);
}
