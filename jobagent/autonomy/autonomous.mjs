#!/usr/bin/env node
/**
 * autonomous.mjs â€” FULL-AUTO unattended loop.
 *
 *   scan -> brief -> (policy) approve -> tailor -> render -> submit -> repeat
 *
 * This is the "run while I'm away" mode. It exists ONLY behind an explicit
 * policy, because unattended submission is exactly where an agent can do real
 * damage to your reputation. The default is the strictest safe policy.
 *
 * AUTO-APPROVAL POLICY (what the daemon may do without you):
 *   ALLOWED  auto-approve + tailor + render + submit a job ONLY when ALL hold:
 *     - the brief says `strong-apply` (fit >= 70, no hard-gate concerns)
 *     - the posting is in-lane (no off-lane suppression)
 *     - the ATS strategy is VERIFIED (Greenhouse / Lever) â€” never unverified
 *       platforms, NEVER LinkedIn (account-ban risk)
 *     - under the daily cap, per-run limit, and min-fit floor below
 *   EVERYTHING ELSE is briefed and left `awaiting-approval` for you.
 *
 * HONESTY: outcomes are only submitted | prepared | manual | failed. `prepared`
 * and `manual` are counted as NOT submitted â€” the daemon never treats a form
 * fill as an application. A run manifest is written every pass so you can audit
 * exactly what happened while you were away.
 *
 * USAGE
 *   node jobagent/autonomy/autonomous.mjs --cycles 3 --dry-run     # watch it work
 *   node jobagent/autonomy/autonomous.mjs                          # one pass
 *   node jobagent/autonomy/autonomous.mjs --daemon                 # forever
 *   flags: --min-fit 70  --max-apply 3  --daily-cap 12  --cooldown-s 90
 *          --sources arbeitnow,jobicy  --auto-approve (default true)
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const MANIFEST_DIR = path.join(STATE_DIR, "runs");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const LOCK_PATH = path.join(STATE_DIR, "autonomous.lock");

const args = parseArgs(process.argv.slice(2));
const CFG = {
  minFit: Number(args["min-fit"] ?? 70),          // never auto-apply below this
  maxApply: Number(args["max-apply"] ?? 3),        // per cycle
  dailyCap: Number(args["daily-cap"] ?? 12),       // rolling 24h across cycles
  cooldownS: Number(args["cooldown-s"] ?? 90),     // between submissions
  cycles: args.daemon ? Infinity : Number(args.cycles ?? 1),
  intervalS: Number(args.interval ?? 1800),        // between cycles in daemon mode
  dryRun: !!args["dry-run"],
  autoApprove: args["auto-approve"] !== false,     // default ON with strict gates
  discoverTop: Number(args["discover-top"] ?? 30), // brief the top N each cycle
  skipDiscover: !!args["skip-discover"],
};

function now() { return new Date().toISOString(); }
function log(msg) { console.log(`[${now().slice(11, 19)}] ${msg}`); }

function loadJson(p, fb) { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fb; } }
function saveJson(p, o) {
  fs.mkdirSync(path.dirname(p), { recursive: true });
  const t = p + ".tmp";
  fs.writeFileSync(t, JSON.stringify(o, null, 2));
  fs.renameSync(t, p);
}

// ---------------------------------------------------------------------------
// CONCURRENCY CONTROL & STATE MACHINE
// ---------------------------------------------------------------------------
export function acquireLock() {
  fs.mkdirSync(STATE_DIR, { recursive: true });
  if (fs.existsSync(LOCK_PATH)) {
    try {
      const lockData = JSON.parse(fs.readFileSync(LOCK_PATH, "utf8"));
      const pid = lockData.pid;
      let isRunning = false;
      try {
        process.kill(pid, 0);
        isRunning = true;
      } catch (e) {
        isRunning = false;
      }
      if (isRunning) {
        throw new Error(`Another autonomous daemon (PID ${pid}) is active since ${lockData.time}`);
      } else {
        log(`stale lock detected (dead PID ${pid}), clearing...`);
        try { fs.unlinkSync(LOCK_PATH); } catch {}
      }
    } catch (e) {
      if (e.message.includes("Another autonomous daemon")) throw e;
      try { fs.unlinkSync(LOCK_PATH); } catch {}
    }
  }
  fs.writeFileSync(LOCK_PATH, JSON.stringify({ pid: process.pid, time: now() }, null, 2));
}

export function releaseLock() {
  try {
    if (fs.existsSync(LOCK_PATH)) {
      const lockData = JSON.parse(fs.readFileSync(LOCK_PATH, "utf8"));
      if (lockData.pid === process.pid) fs.unlinkSync(LOCK_PATH);
    }
  } catch {}
}

process.on("exit", releaseLock);
process.on("SIGINT", () => { releaseLock(); process.exit(130); });
process.on("SIGTERM", () => { releaseLock(); process.exit(143); });

/** Explicit state machine transition helper with audit history. */
export function transitionJob(q, jobId, newStatus, reasonCode, detail = "", nextEligibleAt = null) {
  const j = q.jobs[jobId];
  if (!j) return null;
  const oldStatus = j.status;
  j.status = newStatus;
  j.holdReason = reasonCode || null;
  j.holdDetail = detail || null;
  j.next_eligible_at = nextEligibleAt || null;
  j.updatedAt = now();
  if (!Array.isArray(j.history)) j.history = [];
  j.history.push({
    from: oldStatus,
    to: newStatus,
    reason: reasonCode,
    detail: String(detail || "").slice(0, 300),
    timestamp: j.updatedAt,
    actor: "scheduler",
    attempts: j.attempts || 0,
    next_eligible_at: nextEligibleAt,
  });
  return j;
}

/** Run one sibling CLI; returns {code, stdout}. */
function runCli(script, argv, timeoutMs = 600000) {
  const r = spawnSync(process.execPath, [path.join(__dirname, script), ...argv], {
    windowsHide: true,
    cwd: ROOT, encoding: "utf8", timeout: timeoutMs,
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  return { code: r.status ?? 1, out: `${r.stdout || ""}${r.stderr || ""}` };
}

/** Python sibling (board prober, reconciler) — same contract as runCli. */
function runPy(script, argv, timeoutMs = 240000) {
  const r = spawnSync(process.env.JOBAGENT_PYTHON || "python", [path.join(ROOT, script), ...argv], {
    windowsHide: true,
    cwd: ROOT, encoding: "utf8", timeout: timeoutMs,
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  return { code: r.status ?? 1, out: `${r.stdout || ""}${r.stderr || ""}` };
}

/** Rolling 24h submission count from the run manifests. */
function submissionsToday() {
  const cutoff = Date.now() - 24 * 3600 * 1000;
  let n = 0;
  try {
    for (const f of fs.readdirSync(MANIFEST_DIR)) {
      const m = loadJson(path.join(MANIFEST_DIR, f), null);
      if (!m) continue;
      for (const a of m.applied ?? []) {
        if (a.outcome === "submitted" && Date.parse(a.at) > cutoff) n++;
      }
    }
  } catch {}
  return n;
}

function eligibleForAutoApply(job, brief) {
  const reasons = [];
  if (!brief) reasons.push("no brief");
  else {
    if (brief.recommendation !== "strong-apply") reasons.push(`recommendation=${brief.recommendation}`);
    if ((brief.gaps?.hardGateMisses ?? []).length) reasons.push("hard-gate concerns");
    if (brief.narrative?.some((l) => /off-lane/i.test(l))) reasons.push("off-lane");
  }
  if ((job.score ?? 0) < CFG.minFit) reasons.push(`fit ${job.score} < ${CFG.minFit}`);
  const host = String(job.url || "");
  const verifiedPlatform = /greenhouse\.io|lever\.co/i.test(host);
  const isWorkday = /myworkdayjobs|workday\.com|wd\d+\.myworkdayjobs/i.test(host);
  const linkedin = /linkedin\.com/i.test(host);
  if (linkedin) reasons.push("LinkedIn: never auto-submit (ban risk)");
  else if (isWorkday) {
    // Workday is verified for multi-step preparation workflow (stops at review screen)
  } else if (!verifiedPlatform) {
    reasons.push("ATS not verified for unattended submit");
  }
  return reasons;
}

/** Platform gate for jobs the HUMAN already approved. Only the hard bans hold:
 *  LinkedIn is never auto-touched; everything else may at least be PREPARED
 *  (submit.mjs downgrades unverified platforms to prepare-mode itself). */
function eligibleForHumanApprovedSubmit(job) {
  const reasons = [];
  if (/linkedin\.com/i.test(String(job.url || ""))) reasons.push("LinkedIn: never auto-submit (ban risk)");
  return reasons;
}

async function oneCycle(cycleNo) {
  const manifest = {
    cycle: cycleNo, startedAt: now(), dryRun: CFG.dryRun,
    policy: CFG, discovered: 0, briefed: [], approved: [], rendered: [],
    applied: [], followupsDue: 0, notes: [],
  };
  log(`â”€â”€ cycle ${cycleNo} â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€`);

  // 1. DISCOVER
  if (!CFG.skipDiscover) {
    const disc = runCli("pipeline.mjs", ["discover", "--min-score", String(Math.min(30, CFG.minFit - 20)), "--max-new", String(CFG.discoverTop)]);
    const mAdded = disc.out.match(/✓ queue: (\d+) new, (\d+) total/);
    manifest.discovered = mAdded ? Number(mAdded[1]) : 0;
    log(`discover: +${manifest.discovered} new${mAdded ? ` (queue ${mAdded[2]})` : ""}${disc.code !== 0 ? " (warn)" : ""}`);
  } else {
    log("discover: skipped (--skip-discover)");
  }

  // 1b. BOARD AUTO-DISCOVERY (fix #1, 2026-11-03): probe queue companies
  // against the public Greenhouse board API; hits become permanent sources.
  if (!CFG.dryRun) {
    const bp = runPy("tools/discover_boards.py", ["--max-probes", "20"], 180000);
    const bpM = bp.out.match(/(\d+) probe[s]?, (\d+) new board/);
    if (bpM && Number(bpM[2]) > 0) log(`board-discovery: +${bpM[2]} new verified board(s)`);
    manifest.boardProbes = { probes: bpM ? Number(bpM[1]) : 0, added: bpM ? Number(bpM[2]) : 0 };
  }

  // 1c. RECON ENRICHMENT (Directive Decision 5): acquire full description for thin postings
  if (!CFG.dryRun) {
    const en = runCli("pipeline.mjs", ["enrich"], 180000);
    const enM = en.out.match(/(\d+)\/(\d+) jobs successfully enriched/);
    if (enM && Number(enM[1]) > 0) log(`recon-enrich: +${enM[1]} jobs enriched with full descriptions`);
  }

  // 2. BRIEF the strongest un-briefed candidates
  const q = loadJson(QUEUE_PATH, { jobs: {} });
  const unbriefed = Object.values(q.jobs)
    .filter((j) => (j.status === "discovered" || j.status === "enriched" || j.status === "needs_enrichment") && !j.briefedAt)
    .sort((a, b) => (b.score ?? 0) - (a.score ?? 0))
    .slice(0, Math.min(20, CFG.discoverTop));
  for (const j of unbriefed) {
    const b = runCli("brief.mjs", [j.id, "--json"], 240000);
    const ok = b.code === 0;
    const rec = ok ? (loadJson(path.join(STATE_DIR, "briefs", `${j.id}.json`), {})?.recommendation ?? null) : null;
    manifest.briefed.push({ id: j.id, ok, recommendation: rec });
    log(`brief: ${j.id} ${ok ? "✓" : "✖"}${rec ? ` (${rec})` : ""}`);
  }

  // 3. BACKLOG: resume jobs the HUMAN already approved but not yet applied.
  //    These skip the auto-approval policy (the human decided), but the hard
  //    platform bans still hold, and unverified ATS is auto-downgraded to
  //    prepare-mode by the submit layer.
  let appliedThisCycle = 0;
  const todayCount = submissionsToday();

  const q0 = loadJson(QUEUE_PATH, { jobs: {} });
  const backlog = Object.values(q0.jobs).filter((j) => j.status === "tailored" || j.status === "approved" || j.status === "rendered");
  for (const j of backlog) {
    if (appliedThisCycle >= CFG.maxApply) { manifest.notes.push(`cycle cap reached; backlog ${j.id} left`); continue; }
    if (todayCount + appliedThisCycle >= CFG.dailyCap) { break; }
    const bans = eligibleForHumanApprovedSubmit(j);
    if (bans.length) { manifest.notes.push({ id: j.id, held: bans }); continue; }
    if (CFG.dryRun) {
      log(`[dry-run] would submit approved backlog ${j.id} (${j.company} â€” fit ${j.score})`);
      manifest.applied.push({ id: j.id, outcome: "dry-run", reason: "backlog", at: now() });
      continue;
    }
    if (j.status !== "rendered") {
      const rd = runCli("pipeline.mjs", ["render", j.id], 300000);
      if (rd.code !== 0) { manifest.notes.push({ id: j.id, error: "render failed (backlog)" }); continue; }
      manifest.rendered.push({ id: j.id, at: now() });
    }
    const sub = runCli("pipeline.mjs", ["apply", j.id, "--auto"], 600000);
    const mline = sub.out.split(/\r?\n/).reverse().find((l) => l.startsWith("@@APPLY@@"));
    let res = null;
    if (mline) { try { res = JSON.parse(mline.slice("@@APPLY@@".length)); } catch { } }
    if (!res) res = { outcome: "failed", reason: sub.out.slice(-160) };
    manifest.applied.push({ id: j.id, company: j.company, title: j.title, url: j.url, outcome: res.outcome, reason: res.reason, at: now(), backlog: true, confirmationEmail: res.confirmationEmail ?? null });
    log(`backlog apply: ${j.id} â†’ ${res.outcome.toUpperCase()}${res.outcome !== "submitted" ? ` (${String(res.reason || "").slice(0, 80)})` : ""}`);
    if (res.outcome === "submitted") appliedThisCycle++;
  }

  // 3b. SURFACE `prepared` jobs: the engine did everything but the final click
  //     (unverified platform or captcha hand-off). Never re-attempted
  //     automatically — that would hammer the site — but they must be visible.
  const prepared = Object.values(loadJson(QUEUE_PATH, { jobs: {} }).jobs)
    .filter((j) => j.status === "prepared");
  for (const j of prepared) {
    manifest.notes.push({ id: j.id, awaiting: "final click (platform unverified or captcha hand-off)", url: j.url });
    log(`awaiting you: ${j.id} — form is filled, final click is yours (${j.company})`);
  }

  // 3c. EMAIL DEBRIEF — the semi-auto channel the operator chose: for every
  //     fresh qualified find (meets the criteria, not just any job), email the
  //     full debrief with the tailored documents attached. A job is emailed
  //     once (notifiedAt); notification never auto-submits anything.
  try {
    const { default: path } = await import("node:path");
    const nf = await import("./notify.mjs");
    if (nf.emailConfigured()) {
      const qn = loadJson(QUEUE_PATH, { jobs: {} });
      const fresh = Object.values(qn.jobs).filter((j) => !j.notifiedAt && ["briefed", "approved", "tailored"].includes(j.status));
      let emailed = 0;
      for (const j of fresh) {
        const brief = loadJson(path.join(STATE_DIR, "briefs", `${j.id}.json`), null);
        const hold = nf.qualifiesForNotification(j, brief);
        if (hold) continue;
        const deb = nf.buildDebrief(j, brief);
        const att = [];
        for (const f of ["Timothy_Roessel_Resume.pdf", "Timothy_Roessel_Cover_Letter.pdf"]) {
          const p = path.join(ROOT, f);
          if (fs.existsSync(p)) att.push(p);
        }
        const r = nf.sendEmail({
          to: loadJson(path.join(STATE_DIR, "email.json"), {})?.to,
          subject: `[FLASHPOINT ${brief.fitScore}] ${j.title} @ ${j.company}`,
          text: deb.text, html: deb.html, attachments: att,
        });
        if (r.ok) {
          j.notifiedAt = new Date().toISOString();
          emailed++;
          log(`emailed debrief: ${j.id} (${j.company})${att.length ? ` +${att.length} docs` : ""}`);
          manifest.notes.push({ id: j.id, emailed: true });
        } else {
          log(`email failed for ${j.id}: ${String(r.error).slice(0, 80)}`);
          manifest.notes.push({ id: j.id, emailError: String(r.error).slice(0, 160) });
        }
      }
      if (fresh.length) saveJson(QUEUE_PATH, qn);
      manifest.emailed = emailed;
    } else {
      manifest.notes.push("email not configured (jobagent/state/email.json) — debriefs skipped");
    }
  } catch (e) {
    manifest.notes.push(`notify error: ${e.message}`);
  }

  // 5. POLICY: approve only what the strict policy allows
  const q2 = loadJson(QUEUE_PATH, { jobs: {} });
  const candidates = Object.values(q2.jobs)
    .filter((j) => j.status === "briefed")
    .sort((a, b) => (b.score ?? 0) - (a.score ?? 0));

  let queueDirty = false;

  for (const j of candidates) {
    if (appliedThisCycle >= CFG.maxApply) { manifest.notes.push(`cycle cap reached; ${j.id} left for next cycle`); continue; }
    if (todayCount + appliedThisCycle >= CFG.dailyCap) { manifest.notes.push(`daily cap ${CFG.dailyCap} reached`); break; }

    const brief = loadJson(path.join(STATE_DIR, "briefs", `${j.id}.json`), null);
    const blockers = eligibleForAutoApply(j, brief);

    if (blockers.length) {
      // Reason coding:
      let code = "POLICY_HOLD";
      const bStr = blockers.join(" ").toLowerCase();
      const misses = (brief?.gaps?.hardGateMisses ?? []).join(" ").toLowerCase();
      if (bStr.includes("linkedin")) code = "LINKEDIN_POLICY_HOLD";
      else if (misses.includes("clearance") || misses.includes("secret")) code = "CLEARANCE_REQUIRED";
      else if (bStr.includes("hard-gate")) code = "HARD_GATE_MISS";
      else if (bStr.includes("off-lane")) code = "OFF_LANE";
      else if (bStr.includes("ats not verified")) code = "UNVERIFIED_ATS";
      else if (bStr.includes("fit")) code = "SCORE_BELOW_MIN";
      else if (bStr.includes("recommendation")) code = "WEAK_RECOMMENDATION";

      log(`hold: ${j.id} -> policy_held (${code}: ${blockers[0]}${blockers.length > 1 ? ` +${blockers.length - 1}` : ""})`);
      transitionJob(q2, j.id, "policy_held", code, blockers.join("; "), null);
      queueDirty = true;
      manifest.notes.push({ id: j.id, held: blockers, code });
      continue;
    }
    if (!CFG.autoApprove) { manifest.notes.push({ id: j.id, held: "auto-approve disabled" }); continue; }

    const isWorkday = /myworkdayjobs|workday\.com|wd\d+\.myworkdayjobs/i.test(j.url || "");

    if (CFG.dryRun) {
      const modeStr = isWorkday ? "prepare" : "submit";
      log(`[dry-run] would auto-approve + ${modeStr} ${j.id} (${j.company} — fit ${j.score})`);
      manifest.approved.push({ id: j.id, dryRun: true, mode: modeStr });
      continue;
    }

    // 4. APPROVE -> TAILOR -> RENDER
    const ap = runCli("approve.mjs", [j.id, "--note", isWorkday ? "full-auto policy: workday preparation" : "full-auto policy: strong-apply verified-platform"]);
    if (ap.code !== 0) { manifest.notes.push({ id: j.id, error: "approve failed" }); continue; }
    manifest.approved.push({ id: j.id, at: now() });
    log(`approve: ${j.id} (${j.company} — fit ${j.score})`);

    const tl = runCli("pipeline.mjs", ["tailor", j.id]);
    if (tl.code !== 0) { manifest.notes.push({ id: j.id, error: "tailor failed" }); continue; }
    const rd = runCli("pipeline.mjs", ["render", j.id], 300000);
    if (rd.code !== 0) { manifest.notes.push({ id: j.id, error: "render failed" }); continue; }
    manifest.rendered.push({ id: j.id, at: now() });
    log(`render: ${j.id} ✓`);

    // 7. SUBMIT (honest outcomes only: submitted | prepared | manual | failed)
    const sub = runCli("pipeline.mjs", ["apply", j.id, "--auto"], 600000);
    const mline = sub.out.split(/\r?\n/).reverse().find((l) => l.startsWith("@@APPLY@@"));
    let res = null;
    if (mline) { try { res = JSON.parse(mline.slice("@@APPLY@@".length)); } catch { } }
    if (!res) res = { outcome: "failed", reason: sub.out.slice(-160) };

    manifest.applied.push({
      id: j.id, company: j.company, title: j.title, url: j.url,
      outcome: res.outcome, reason: res.reason, at: now(),
      confirmationEmail: res.confirmationEmail ?? null,
    });
    log(`apply: ${j.id} -> ${res.outcome.toUpperCase()}${res.outcome !== "submitted" ? ` (${String(res.reason || "").slice(0, 90)})` : ""}`);

    const diskJob = loadJson(QUEUE_PATH, {})?.jobs?.[j.id];
    if (diskJob) q2.jobs[j.id] = { ...q2.jobs[j.id], ...diskJob };

    if (res.outcome === "submitted") {
      appliedThisCycle++;
      transitionJob(q2, j.id, "submitted", "APPLICATION_SUBMITTED", res.reason || "Submitted and externally verified via employer confirmation email");
      queueDirty = true;
    } else if (res.outcome === "pending_external_confirmation") {
      transitionJob(q2, j.id, "pending_external_confirmation", "AWAITING_EXTERNAL_CONFIRMATION", res.reason || "Page submitted but awaiting external automated email confirmation");
      queueDirty = true;
      manifest.notes.push({ id: j.id, awaiting: "external employer email confirmation", url: j.url });
      log(`awaiting confirmation: ${j.id} — page submitted, awaiting employer email receipt`);
    } else if (res.outcome === "prepared") {
      appliedThisCycle++;
      transitionJob(q2, j.id, "prepared", "APPLICATION_PREPARED", res.reason || "Prepared to final review screen");
      queueDirty = true;
    } else if (res.outcome === "manual") {
      transitionJob(q2, j.id, "manual_review", "MANUAL_INTERACTION_REQUIRED", res.reason || "Manual gate encountered");
      queueDirty = true;
    } else if (res.outcome === "failed") {
      const attempts = (j.attempts || 0) + 1;
      j.attempts = attempts;
      if (attempts >= 3) {
        transitionJob(q2, j.id, "manual_review", "MAX_RETRIES_EXCEEDED", `Failed 3 times: ${res.reason}`);
      } else {
        const backoffMs = 30 * Math.pow(2, attempts - 1) * 60 * 1000 + Math.floor(Math.random() * 300000);
        const nextAt = new Date(Date.now() + backoffMs).toISOString();
        transitionJob(q2, j.id, "technical_deferred", "TECHNICAL_ERROR", res.reason, nextAt);
      }
      queueDirty = true;
    }

    // Per-submission cooldown.
    if (appliedThisCycle > 0 && appliedThisCycle < CFG.maxApply) {
      log(`cooldown ${CFG.cooldownS}s…`);
      await new Promise((r) => setTimeout(r, CFG.cooldownS * 1000));
    }
  }

  if (queueDirty) {
    saveJson(QUEUE_PATH, q2);
  }

  // 8. OUTREACH SWEEP — DISABLED by operator directive (2026-12-03)
  // Automated follow-ups/outreach extinguished to prevent flagging.
  manifest.outreach = { ran: false, disabled: true, touch1: 0, touch2: 0 };
  log(`outreach: disabled by operator directive`);

  // 9. EMAIL-RECEIPT RECONCILER (fix #6, 2026-11-03): employer confirmations
  // that arrived after a run upgrade prepared/failed attempts to submitted —
  // ground truth, from the operator's own inbox. Then the manifest entries are
  // synchronized so queue and manifest tell ONE story.
  let reconciled = 0;
  if (!CFG.dryRun) {
    const rc = runPy("tools/reconcile_confirmations.py", [], 240000);
    const rm = rc.out.match(/queue records updated to submitted:\s*(\d+)/);
    reconciled = rm ? Number(rm[1]) : 0;
    if (rc.code !== 0) manifest.notes.push({ error: `reconciler failed: ${rc.out.slice(-120)}` });
    if (reconciled > 0) {
      const q2 = loadJson(QUEUE_PATH, { jobs: {} });
      for (const a of manifest.applied) {
        const j = q2.jobs[a.id];
        if (j && j.status === "submitted" && a.outcome !== "submitted") {
          a.outcome = "submitted";
          a.reason = "employer email receipt (reconciled)";
          a.confirmationEmail = j.confirmationEmail ?? null;
        }
      }
      log(`reconciler: ${reconciled} attempt(s) upgraded to submitted by employer email`);
    }
  }

  // 9b. INBOX RADAR & NOTIFICATION SWEEP (Social-Media Style Response Tracking)
  // Scans for inbound interview invites, coding assessments, recruiter inquiries,
  // and employer updates. Alerts the operator if unread notifications exist.
  if (!CFG.dryRun) {
    try {
      const rd = runPy("tools/inbox_radar.py", [], 120000);
      const { getUnreadCount } = await import("./notifications.mjs");
      const unreadCount = getUnreadCount();
      if (unreadCount > 0) {
        log(`🔔 NOTIFICATION ALERT: ${unreadCount} unread employer response(s) in Notification Center! Run: node jobagent/autonomy/notifications.mjs`);
      }
    } catch (e) {
      manifest.notes.push({ error: `inbox radar error: ${e.message}` });
    }
  }

  // 10. FUNNEL LINE (fix #10): one line of truth per cycle.
  {
    const applied = manifest.applied.filter((a) => a.outcome !== "dry-run");
    const confirmed = applied.filter((a) => a.outcome === "submitted").length;
    log(`funnel: discovered ${manifest.discovered} -> briefed ${manifest.briefed.length} -> ` +
        `approved ${manifest.approved.length} -> applied ${applied.length} -> employer-confirmed ${confirmed}`);
  }

  manifest.finishedAt = now();
  fs.mkdirSync(MANIFEST_DIR, { recursive: true });
  const mf = path.join(MANIFEST_DIR, `cycle-${cycleNo}-${Date.parse(manifest.startedAt)}.json`);
  saveJson(mf, manifest);
  log(`cycle ${cycleNo} done -> ${path.relative(ROOT, mf)}  (submitted: ${manifest.applied.filter((a) => a.outcome === "submitted").length})`);
  return manifest;
}

async function main() {
  acquireLock();
  try {
    if (CFG.dryRun) log("DRY RUN — nothing will be approved, rendered, or submitted");
    log(`policy: minFit=${CFG.minFit} maxApply=${CFG.maxApply} dailyCap=${CFG.dailyCap} verified-platforms-only=ON`);

    for (let c = 1; c <= CFG.cycles; c++) {
      try {
        await oneCycle(c);
      } catch (e) {
        log(`cycle ${c} error: ${e.message}`);
      }
      if (c < CFG.cycles) {
        log(`next cycle in ${CFG.intervalS}s…`);
        await new Promise((r) => setTimeout(r, CFG.intervalS * 1000));
      }
    }
    log("autonomous run complete");
  } finally {
    releaseLock();
  }
}

main().catch((e) => { console.error(`fatal: ${e.message}`); process.exit(1); });
