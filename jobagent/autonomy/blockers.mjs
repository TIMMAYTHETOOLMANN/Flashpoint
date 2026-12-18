#!/usr/bin/env node
/**
 * blockers.mjs — WHAT NEEDS *YOU*, ACROSS THE WHOLE QUEUE.
 *
 * Full-auto stops on exactly two things: real errors, and questions the engine
 * refuses to answer on your behalf (legal/attestation: export controls, prior
 * employment, conflict of interest, background, salary history).
 *
 * This command aggregates them so you clear them in ONE pass instead of
 * discovering them one failed application at a time.
 *
 * Usage:
 *   node jobagent/autonomy/blockers.mjs            # grouped report
 *   node jobagent/autonomy/blockers.mjs --stage    # stage prepared forms for review
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");

const load = (p, fb) => { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fb; } };

function main() {
  parseArgs(process.argv.slice(2));
  const q = load(QUEUE_PATH, { jobs: {} });

  const manual = Object.values(q.jobs).filter((j) => (j.lastOutcome || j.status) === "manual");
  const prepared = Object.values(q.jobs).filter((j) => (j.lastOutcome || j.status) === "prepared");
  const failed = Object.values(q.jobs).filter((j) => (j.lastOutcome || j.status) === "failed");

  console.log("\n══════════════════════════════════════════════════════════════");
  console.log("  WHAT NEEDS YOU");
  console.log("══════════════════════════════════════════════════════════════");

  if (manual.length) {
    // Group by the underlying reason so legal questions cluster together.
    const groups = new Map();
    for (const j of manual) {
      const r = String(j.lastReason || "unknown");
      const key = /NEEDS YOUR ANSWER/.test(r) ? "LEGAL / ATTESTATION QUESTIONS"
        : /Unfilled required fields/.test(r) ? "MISSING FORM FIELDS"
        : /No file-upload/.test(r) ? "NO UPLOAD FIELD (apply on employer site)"
        : /gateway|gateway unreachable/i.test(r) ? "BROWSER GATEWAY DOWN"
        : "OTHER";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(j);
    }
    for (const [k, jobs] of groups) {
      console.log(`\n▸ ${k}  (${jobs.length})`);
      for (const j of jobs.slice(0, 12)) {
        console.log(`   • ${j.company} — ${String(j.title).slice(0, 54)}`);
        console.log(`     ${String(j.lastReason || "").slice(0, 220)}`);
        console.log(`     ${j.url}`);
      }
      if (jobs.length > 12) console.log(`   … and ${jobs.length - 12} more`);
    }
  } else {
    console.log("\n▸ Nothing is waiting on you. ");
  }

  if (prepared.length) {
    console.log(`\n▸ READY FOR YOUR FINAL CLICK (${prepared.length})`);
    console.log("   Forms filled + documents attached; the submit click is yours by policy:");
    for (const j of prepared.slice(0, 10)) {
      console.log(`   • ${j.company} — ${String(j.title).slice(0, 50)}`);
      console.log(`     ${j.url}`);
    }
  }

  if (failed.length) {
    console.log(`\n▸ FAILED — needs investigation (${failed.length})`);
    for (const j of failed.slice(0, 8)) {
      console.log(`   • ${j.company}: ${String(j.lastReason || "").slice(0, 120)}`);
    }
  }

  console.log("\n── HOW TO CLEAR A LEGAL BLOCKER ──");
  console.log("   Answer it once in jobagent/state/answers.json by giving that rule an");
  console.log('   "answer" value (and removing "requires_human"). The engine then fills');
  console.log("   that question automatically on every future application that asks it.");
  console.log("");
}

main();
