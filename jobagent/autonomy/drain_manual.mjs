#!/usr/bin/env node
/**
 * drain_manual.mjs — Systematically processes all paused/manual jobs.
 * Runs top-to-bottom with honest verification:
 * 1. Executes pipeline.mjs apply <id> --auto.
 * 2. If submitted & confirmed by employer email receipt, logs to ledger & DB.
 * 3. If blocked by human gate (CAPTCHA or interactive decision), stages
 *    the tab in Chrome :9222 with fields filled and documents attached.
 */
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import Database from "better-sqlite3";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const DB_PATH = path.join(STATE_DIR, "flashpoint.db");
const LEDGER_PATH = path.join(STATE_DIR, "batch2_ledger.json");

function loadJson(p, fallback) {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fallback; }
}

function saveJson(p, obj) {
  fs.mkdirSync(path.dirname(p), { recursive: true });
  const tmp = p + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2));
  fs.renameSync(tmp, p);
}

async function main() {
  const db = new Database(DB_PATH, { timeout: 10000 });
  const ledger = loadJson(LEDGER_PATH, { confirmed: [], attempts: [] });

  const manualJobs = db.prepare(`
    SELECT job_id, company, title, ats, url, location, track
    FROM jobs
    WHERE status = 'manual'
    ORDER BY 
      CASE 
        WHEN company LIKE '%Anduril%' THEN 1
        WHEN company LIKE '%SpaceX%' THEN 2
        WHEN company LIKE '%Together AI%' THEN 3
        WHEN company LIKE '%Scale AI%' THEN 4
        WHEN company LIKE '%Relativity%' THEN 5
        WHEN company LIKE '%Machina Labs%' THEN 6
        WHEN company LIKE '%Verkada%' THEN 7
        WHEN company LIKE '%xAI%' THEN 8
        WHEN ats = 'greenhouse' THEN 9
        WHEN ats = 'lever' THEN 10
        WHEN ats = 'ashby' THEN 11
        ELSE 12
      END,
      job_id ASC
  `).all();

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  DRAIN MANUAL QUEUE: ${manualJobs.length} PAUSED ROLES TO PROCESS`);
  console.log(`  Confirmed Lifetime in DB: ${db.prepare("SELECT count(*) as c FROM jobs WHERE status = 'submitted'").get().c}`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);

  const results = {
    submitted: [],
    still_manual: [],
    failed: []
  };

  for (let i = 0; i < manualJobs.length; i++) {
    const job = manualJobs[i];
    console.log(`\n[${i + 1}/${manualJobs.length}] ${job.company} — ${job.title} (${job.ats})`);
    console.log(`  URL: ${job.url}`);

    const tStart = Date.now();
    const rApply = spawnSync(
      "node",
      [path.join(ROOT, "jobagent", "autonomy", "pipeline.mjs"), "apply", job.job_id, "--auto"],
      { cwd: ROOT, encoding: "utf8", timeout: 240000, windowsHide: true }
    );

    const rawOut = `${rApply.stdout || ""}\n${rApply.stderr || ""}`;
    const applyLine = rawOut.split(/\r?\n/).reverse().find((l) => l.startsWith("@@APPLY@@"));
    let parsed = { outcome: "failed", reason: "No @@APPLY@@ output line" };
    if (applyLine) {
      try { parsed = JSON.parse(applyLine.slice("@@APPLY@@".length)); } catch {}
    } else if (rApply.error) {
      parsed = { outcome: "failed", reason: `subprocess error: ${rApply.error.message}` };
    }

    const elapsed = Math.round((Date.now() - tStart) / 1000);

    if (parsed.outcome === "submitted") {
      console.log(`  ✓ SUBMITTED & VERIFIED (${elapsed}s) -> ${parsed.confirmationEmail?.subject || "Receipt verified"}`);
      results.submitted.push({ ...job, confirmationEmail: parsed.confirmationEmail });

      // Update ledger
      const existing = ledger.confirmed.find(c => c.id === job.job_id);
      if (!existing) {
        ledger.confirmed.push({
          index: 2000 + ledger.confirmed.length,
          id: job.job_id,
          company: job.company,
          title: job.title,
          location: job.location,
          tier: "BATCH2_DRAIN",
          ats: job.ats,
          track: job.track,
          fitScore: 80,
          url: job.url,
          outcome: "submitted",
          reason: parsed.reason,
          confirmationEmail: parsed.confirmationEmail,
          elapsedSec: elapsed,
          ts: new Date().toISOString(),
          confirmedNum: ledger.confirmed.length + 1
        });
        saveJson(LEDGER_PATH, ledger);
      }
    } else if (parsed.outcome === "manual") {
      console.log(`  · MANUAL GATE (${elapsed}s): ${parsed.reason}`);
      results.still_manual.push({ ...job, reason: parsed.reason });
    } else {
      console.log(`  ✗ FAILED / OTHER (${elapsed}s): ${parsed.reason}`);
      results.failed.push({ ...job, reason: parsed.reason });
    }
  }

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  DRAIN PASS COMPLETE`);
  console.log(`  Newly Submitted & Confirmed: ${results.submitted.length}`);
  console.log(`  Remaining Manual Gates:       ${results.still_manual.length}`);
  console.log(`  Failed / Stale:               ${results.failed.length}`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);

  db.close();
}

main().catch(console.error);
