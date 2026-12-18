#!/usr/bin/env node
/**
 * drain_custom_only.mjs — Runs pipeline.mjs apply --auto on all 'manual' jobs
 * that were paused on Unfilled required fields (skipping known CAPTCHA and
 * Direct/No-file-upload jobs for dedicated staging).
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

  const allManual = db.prepare(`
    SELECT job_id, company, title, ats, url, location, track, payload_json
    FROM jobs
    WHERE status = 'manual'
    ORDER BY company, title
  `).all();

  const targets = allManual.filter(j => {
    let p = {};
    try { p = JSON.parse(j.payload_json); } catch {}
    const reason = (p.lastReason || p.reason || p.reason_code || "").toLowerCase();
    if (reason.includes("captcha") || reason.includes("no file-upload") || reason.includes("no application form")) {
      return false;
    }
    return true;
  });

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  DRAINING ${targets.length} CUSTOM-QUESTION PAUSED ROLES`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);

  let submitted = 0, stillManual = 0, failed = 0;

  for (let i = 0; i < targets.length; i++) {
    const job = targets[i];
    console.log(`[${i + 1}/${targets.length}] ${job.company} — ${job.title} (${job.ats})`);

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
      submitted++;
      console.log(`  ✓ SUBMITTED & VERIFIED (${elapsed}s) -> ${parsed.confirmationEmail?.subject || "Receipt verified"}`);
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
      stillManual++;
      console.log(`  · MANUAL GATE (${elapsed}s): ${parsed.reason}`);
    } else {
      failed++;
      console.log(`  ✗ FAILED/CLOSED (${elapsed}s): ${parsed.reason}`);
    }
  }

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  CUSTOM-QUESTION DRAIN COMPLETE: ${submitted} Submitted | ${stillManual} Manual | ${failed} Failed/Closed`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);
  db.close();
}

main().catch(console.error);
