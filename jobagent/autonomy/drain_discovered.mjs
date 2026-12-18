#!/usr/bin/env node
/**
 * drain_discovered.mjs — Systematically processes all unattempted ('discovered' and 'rendered')
 * roles in flashpoint.db, prioritized by Geo Tier (OR -> CA_ANDURIL -> CA -> WA -> ID -> REMOTE -> US_OTHER),
 * ATS yield (greenhouse -> lever -> ashby -> other), and fit_score DESC.
 */
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import Database from "better-sqlite3";
import { isAlreadyApplied } from "./completed_registry.mjs";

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
  const existingLedger = new Set(ledger.confirmed.map(c => c.id));

  const rows = db.prepare(`
    SELECT job_id, company, title, ats, url, location, track, fit_score, payload_json
    FROM jobs
    WHERE status IN ('discovered', 'rendered')
    ORDER BY
      CASE ats
        WHEN 'greenhouse' THEN 1
        WHEN 'lever' THEN 2
        WHEN 'ashby' THEN 3
        ELSE 4
      END,
      CASE
        WHEN company LIKE '%Anduril%' THEN 1
        WHEN location LIKE '%Oregon%' OR location LIKE '%, OR%' THEN 2
        WHEN location LIKE '%California%' OR location LIKE '%, CA%' THEN 3
        WHEN location LIKE '%Washington%' OR location LIKE '%, WA%' THEN 4
        WHEN location LIKE '%Idaho%' OR location LIKE '%, ID%' THEN 5
        WHEN location LIKE '%Remote%' THEN 6
        ELSE 7
      END,
      fit_score DESC
  `).all();

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  SYSTEMATIC DISCOVERED QUEUE RUN: ${rows.length} ROLES`);
  console.log(`  Current Confirmed Lifetime in DB: ${db.prepare("SELECT count(*) as c FROM jobs WHERE status = 'submitted'").get().c}`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);

  let submitted = 0, manual = 0, closed = 0, dup = 0, failed = 0;

  for (let i = 0; i < rows.length; i++) {
    const job = rows[i];

    // Skip non-US postings quickly if clearly international
    const loc = String(job.location || "");
    if (/\b(united kingdom|london|germany|munich|berlin|france|paris|canada|toronto|vancouver,\s*bc|india|bengaluru|japan|tokyo|singapore|australia|sydney|israel|poland|brazil|mexico|kuwait)\b/i.test(loc) &&
        !/\b(CA|WA|OR|ID|US|USA|United States|Remote)\b/i.test(loc)) {
      db.prepare("UPDATE jobs SET status = 'closed', reason_code = 'Non-US location filtered', updated_at = ? WHERE job_id = ?")
        .run(new Date().toISOString(), job.job_id);
      closed++;
      continue;
    }

    // Anti-duplicate shield
    const prior = isAlreadyApplied({ url: job.url, company: job.company, title: job.title, jobId: job.job_id });
    if (prior.applied) {
      db.prepare("UPDATE jobs SET status = 'archived_confirmed', reason_code = ?, updated_at = ? WHERE job_id = ?")
        .run(`Duplicate shield: ${prior.reason}`, new Date().toISOString(), job.job_id);
      dup++;
      continue;
    }

    console.log(`[${i + 1}/${rows.length}] (${job.ats}|${job.fit_score}) ${job.company} — ${job.title} (${job.location || 'US'})`);

    const tStart = Date.now();
    // Step 1: Render cover letter
    const rRender = spawnSync(
      "node",
      [path.join(ROOT, "jobagent", "autonomy", "pipeline.mjs"), "render", job.job_id],
      { cwd: ROOT, encoding: "utf8", timeout: 90_000, windowsHide: true }
    );
    if (rRender.status !== 0) {
      failed++;
      console.log(`  ✗ render failed`);
      continue;
    }

    // Step 2: Apply --auto
    const rApply = spawnSync(
      "node",
      [path.join(ROOT, "jobagent", "autonomy", "pipeline.mjs"), "apply", job.job_id, "--auto"],
      { cwd: ROOT, encoding: "utf8", timeout: 240_000, windowsHide: true }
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
      console.log(`  ✓ SUBMITTED & VERIFIED [${submitted}] (${elapsed}s) -> ${parsed.confirmationEmail?.subject || "Receipt verified"}`);
      if (!existingLedger.has(job.job_id)) {
        ledger.confirmed.push({
          index: 4000 + ledger.confirmed.length,
          id: job.job_id,
          company: job.company,
          title: job.title,
          location: job.location,
          tier: "DISCOVERED_DRAIN",
          ats: job.ats,
          track: job.track,
          fitScore: job.fit_score || 80,
          url: job.url,
          outcome: "submitted",
          reason: parsed.reason,
          confirmationEmail: parsed.confirmationEmail,
          elapsedSec: elapsed,
          ts: new Date().toISOString(),
          confirmedNum: ledger.confirmed.length + 1
        });
        ledger.confirmedCount = ledger.confirmed.length;
        saveJson(LEDGER_PATH, ledger);
        existingLedger.add(job.job_id);
      }
    } else if (parsed.outcome === "manual") {
      manual++;
      console.log(`  · MANUAL (${elapsed}s): ${parsed.reason}`);
    } else {
      if (String(parsed.reason || "").includes("404") || String(parsed.reason || "").includes("closed") || String(parsed.reason || "").includes("stale")) {
        closed++;
      } else {
        failed++;
      }
      console.log(`  · ${String(parsed.outcome || "failed").toUpperCase()} (${elapsed}s): ${String(parsed.reason || "").slice(0, 140)}`);
    }
  }

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  DISCOVERED QUEUE PASS COMPLETE`);
  console.log(`  Submitted & Verified: ${submitted}`);
  console.log(`  Manual / HITL Gates:  ${manual}`);
  console.log(`  Closed / Non-US:      ${closed}`);
  console.log(`  Duplicate Skipped:    ${dup}`);
  console.log(`  Failed / Other:       ${failed}`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);
  db.close();
}

main().catch(console.error);
