#!/usr/bin/env node
/**
 * batch.mjs — run a small supervised batch of applications.
 *
 * Operator directive: "a small batch of five applications, with a debrief email
 * sent to my main email on file." Each application goes through the full path:
 *
 *   approve -> tailor (surgical) -> render -> apply (preflight-guarded) -> debrief email
 *
 * SAFETY / RELIABILITY
 *   - A browser watchdog before EVERY job: the stealth Chrome is the weakest
 *     link (it has died between runs), so we verify a live CDP port and relaunch
 *     if it is gone, rather than failing the whole batch.
 *   - The preflight guard inside submit.mjs blocks any document/payload with
 *     placeholder data.
 *   - Honest outcomes only; a failure is recorded and the batch continues.
 *
 * USAGE
 *   node jobagent/autonomy/batch.mjs --ids id1,id2,id3,id4,id5
 *   node jobagent/autonomy/batch.mjs --auto --count 5 [--dry-run]
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");

const args = parseArgs(process.argv.slice(2));
const DRY = !!args["dry-run"];

const load = (p, fb) => { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fb; } };
const save = (p, o) => fs.writeFileSync(p, JSON.stringify(o, null, 2));
const log = (m) => console.log(`[${new Date().toISOString().slice(11, 19)}] ${m}`);

/** Run a sibling CLI, streaming nothing, returning {code, out}. */
function run(script, argv, timeoutMs = 600000) {
  const r = spawnSync(process.execPath, [path.join(__dirname, script), ...argv], {
    cwd: ROOT, encoding: "utf8", timeout: timeoutMs,
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  return { code: r.status ?? 1, out: `${r.stdout || ""}${r.stderr || ""}` };
}

/**
 * BROWSER WATCHDOG. Verify a live Chrome CDP port; relaunch if it is gone.
 * Chrome has died between runs more than once — without this, the first failure
 * would cascade through the whole batch.
 */
function ensureBrowser() {
  const probe = spawnSync("python", ["-c",
    "import sys;sys.path.insert(0,'tools');from cdp_direct import discover_port;print(discover_port() or '')",
  ], { cwd: ROOT, encoding: "utf8", timeout: 60000 });
  const port = (probe.stdout || "").trim();
  if (port && port !== "None") {
    log(`  browser OK (CDP port ${port})`);
    return true;
  }
  log("  browser GONE — relaunching stealth Chrome…");
  spawnSync("python", [path.join(ROOT, "tools", "open_session.py"), "about:blank"],
    { cwd: ROOT, encoding: "utf8", timeout: 300000 });
  const again = spawnSync("python", ["-c",
    "import sys;sys.path.insert(0,'tools');from cdp_direct import discover_port;print(discover_port() or '')",
  ], { cwd: ROOT, encoding: "utf8", timeout: 60000 });
  const p2 = (again.stdout || "").trim();
  if (p2 && p2 !== "None") { log(`  browser relaunched (port ${p2})`); return true; }
  log("  BROWSER UNAVAILABLE — cannot proceed");
  return false;
}

/** Choose a diverse batch: distinct role families, spread across locations. */
function pickBatch(count) {
  const q = load(QUEUE_PATH, { jobs: {} });
  const pool = Object.values(q.jobs)
    .filter((j) => /greenhouse/.test(j.url || "") && (j.score ?? 0) >= 70 && (j.lastOutcome || j.status) !== "submitted")
    .sort((a, b) => (b.score ?? 0) - (a.score ?? 0));

  const chosen = [];
  const usedFamily = new Set();
  const usedLoc = new Map();
  // Pass 1: one per ROLE FAMILY (Controls / SCADA / Test / Robotics / Mechanical…)
  for (const j of pool) {
    if (chosen.length >= count) break;
    const fam = String(j.title).replace(/\b(senior|staff|principal|lead|\d+nd|\d+rd|shift)\b/gi, "")
      .replace(/[^a-z ]/gi, "").trim().toLowerCase().split(/\s+/).slice(0, 3).join(" ");
    const loc = String(j.location || "unknown").split(",")[0].trim();
    if (usedFamily.has(fam)) continue;
    if ((usedLoc.get(loc) ?? 0) >= 2) continue; // at most 2 per location
    chosen.push(j); usedFamily.add(fam); usedLoc.set(loc, (usedLoc.get(loc) ?? 0) + 1);
  }
  // Pass 2: fill remaining slots by score, still respecting 2-per-location.
  for (const j of pool) {
    if (chosen.length >= count) break;
    if (chosen.includes(j)) continue;
    const loc = String(j.location || "unknown").split(",")[0].trim();
    if ((usedLoc.get(loc) ?? 0) >= 2) continue;
    chosen.push(j); usedLoc.set(loc, (usedLoc.get(loc) ?? 0) + 1);
  }
  return chosen;
}

function main() {
  const q = load(QUEUE_PATH, { jobs: {} });
  let targets;
  if (args.ids) {
    targets = String(args.ids).split(",").map((id) => q.jobs[id.trim()]).filter(Boolean);
  } else {
    targets = pickBatch(Number(args.count ?? 5));
  }
  if (!targets.length) { log("no targets selected"); return; }

  log(`BATCH of ${targets.length}${DRY ? " (DRY RUN)" : ""}`);
  for (const t of targets) log(`  • [${t.score}] ${t.company} — ${t.title} — ${t.location || "?"}`);

  const results = [];
  for (const [i, job] of targets.entries()) {
    console.log(`\n${"═".repeat(72)}`);
    log(`JOB ${i + 1}/${targets.length}: ${job.title} @ ${job.company}`);
    console.log("═".repeat(72));

    if (DRY) { results.push({ id: job.id, outcome: "dry-run" }); continue; }

    // DUPLICATE-SUBMISSION GUARD (operator directive 2026-10-27): never
    // re-apply to a confirmed submission inside a batch.
    if (job.status === "submitted" || job.lastOutcome === "submitted") {
      results.push({ id: job.id, outcome: "skipped", reason: "already submitted (duplicate guard)" });
      log("  SKIP — already SUBMITTED (duplicate guard)");
      continue;
    }

    if (!ensureBrowser()) {
      results.push({ id: job.id, outcome: "failed", reason: "browser unavailable" });
      continue;
    }

    // 1. approve (operator delegated autonomy for this batch)
    let r = run("approve.mjs", [job.id, "--note", "supervised batch: operator-delegated autonomy"]);
    if (r.code !== 0) { results.push({ id: job.id, outcome: "failed", reason: "approve" }); log("  approve FAILED"); continue; }

    // 2. tailor (surgical engine enforces 100% keyword coverage)
    r = run("pipeline.mjs", ["tailor", job.id], 300000);
    if (r.code !== 0) {
      results.push({ id: job.id, outcome: "failed", reason: "tailor: " + r.out.slice(-160) });
      log("  tailor FAILED — skipping"); continue;
    }

    // 3. render
    r = run("pipeline.mjs", ["render", job.id], 300000);
    if (r.code !== 0) { results.push({ id: job.id, outcome: "failed", reason: "render" }); log("  render FAILED — skipping"); continue; }

    // 4. apply (preflight-guarded inside submit.mjs)
    r = run("pipeline.mjs", ["apply", job.id, "--auto"], 600000);
    let res = {};
    // FIX (2026-10-27): the old lastIndexOf("{") JSON scrape poisoned every
    // manifest with outcome="failed" even for confirmed submissions, because
    // pipeline.mjs prints human-readable text, not one JSON blob. Parse the
    // authoritative outcome/reason lines the pipeline actually prints.
    const oc = r.out.match(/^\s*outcome:\s*(\w+)\s*$/m);
    if (oc) {
      const rs = r.out.match(/^\s*reason:\s*(.*)$/m);
      res = { outcome: oc[1], reason: rs ? rs[1] : "" };
    } else {
      try { res = JSON.parse(r.out.slice(r.out.lastIndexOf("{"))); }
      catch { res = { outcome: "failed", reason: r.out.slice(-200) }; }
    }
    log(`  APPLY -> ${String(res.outcome).toUpperCase()}${res.outcome !== "submitted" ? ` (${String(res.reason || "").slice(0, 110)})` : ""}`);
    results.push({ id: job.id, company: job.company, title: job.title, location: job.location, outcome: res.outcome, reason: res.reason });

    // 5. debrief email (post-application after-action report)
    if (res.outcome) {
      const a = run("afteraction.mjs", [job.id], 300000);
      const sent = /after-action report emailed|report\(s\)/i.test(a.out) && !/email failed/i.test(a.out);
      log(`  debrief email: ${sent ? "SENT" : "not sent — " + a.out.slice(-120).replace(/\n/g, " ")}`);
    }
  }

  // summary
  console.log(`\n${"═".repeat(72)}\nBATCH SUMMARY\n${"═".repeat(72)}`);
  const byOutcome = {};
  for (const r of results) byOutcome[r.outcome] = (byOutcome[r.outcome] ?? 0) + 1;
  for (const [k, v] of Object.entries(byOutcome)) console.log(`  ${k}: ${v}`);
  console.log();
  for (const r of results) {
    const mark = r.outcome === "submitted" ? "✓" : r.outcome === "prepared" ? "◐" : "✗";
    console.log(`  ${mark} ${String(r.outcome).toUpperCase().padEnd(10)} ${String(r.company || "").slice(0, 20).padEnd(21)} ${String(r.title || "").slice(0, 44)}`);
    if (r.reason && r.outcome !== "submitted") console.log(`      ${String(r.reason).slice(0, 150)}`);
  }

  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const out = path.join(STATE_DIR, "runs", `batch-${stamp}.json`);
  fs.mkdirSync(path.dirname(out), { recursive: true });
  save(out, { startedAt: stamp, dryRun: DRY, results });
  console.log(`\nmanifest: ${path.relative(ROOT, out)}`);
}

main();
