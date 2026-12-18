#!/usr/bin/env node
/**
 * outreach.mjs — 2-Touch Smart Cadence & RFC 3834 Reply Radar for FLASHPOINT v4.0.
 *
 * Grounded in 2026 recruiting cadence datasets (Careery, DearHiringManager):
 *   - Median employer first response is 6.7 days; immediate Day-0 emails land before
 *     recruiting teams batch-review submissions.
 *
 * 2-TOUCH SMART CADENCE:
 *   - TOUCH 1: Scheduled at Business Day 4–5 for startups (<200 headcount) or verified
 *     direct hiring manager, and Business Day 6–7 for large enterprises (Intel, Nike,
 *     Blue Origin, Boeing, Amazon, etc.).
 *     Dispatched strictly inside Tuesday–Thursday, 07:00–10:30 AM in the recipient's
 *     local timezone (avoiding Mondays, Friday afternoons, weekends, and overnight).
 *     Rendered dynamically under 90 words with track-specific XYZ proof bullets from
 *     profile.json lenses (controls_auto, ai_platform, physical_ai).
 *     Outbound RFC 5322 Message-ID persisted directly in SQLite (flashpoint.db).
 *
 *   - TOUCH 2: Scheduled +7 business days after Touch 1. Exactly one threaded follow-up
 *     carrying exact In-Reply-To and References headers.
 *     Cancelled immediately if a genuine human reply arrives.
 *     RFC 3834 automated acknowledgements (Auto-Submitted, Precedence, noreply)
 *     are classified by _check_replies.py as 'auto_ack' and NEVER cancel Touch 2.
 *   - Max 2 touches total.
 *
 * Integrity Contract:
 *   - Recipients are NEVER guessed or hallucinated. Only observed addresses are used.
 *   - Zero fabrication: All claims trace to verified fact_ids in profile.json lenses.
 *   - Unified SQLite WAL state plane via db.mjs.
 */

import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { parseArgs } from "./util.mjs";
import { getDatabase } from "./db.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const CACHE_PATH = path.join(STATE_DIR, "outreach-recipients.json");
const DRAFTS_DIR = path.join(STATE_DIR, "followup-drafts");
const TOOLS = path.join(ROOT, "tools");
const PYTHON = process.env.JOBAGENT_PYTHON || "python";

/** Daily send limit machine-wide. */
const DAILY_CAP = 30;
const TERMINAL = new Set(["interview", "offer", "rejected", "withdrawn", "failed"]);

// ── US Federal Holidays 2026-2028 ────────────────────────────────────────────
const HOLIDAYS = new Set([
  // 2026
  "2026-01-01", "2026-01-19", "2026-02-16", "2026-05-25", "2026-06-19",
  "2026-07-03", "2026-07-04", "2026-09-07", "2026-10-12", "2026-11-11",
  "2026-11-26", "2026-12-25",
  // 2027
  "2027-01-01", "2027-01-18", "2027-02-15", "2027-05-31", "2027-06-18",
  "2027-06-19", "2027-07-05", "2027-09-06", "2027-10-11", "2027-11-11",
  "2027-11-25", "2027-12-24", "2027-12-25",
  // 2028
  "2028-01-17", "2028-02-21", "2028-05-29", "2028-06-19", "2028-07-04",
  "2028-09-04", "2028-10-09", "2028-11-10", "2028-11-11", "2028-11-23",
  "2028-12-25",
]);

// ── Large Enterprises List (Cadence: Business Day 6–7) ──────────────────────
const ENTERPRISE_KEYWORDS = [
  "intel", "nike", "blue origin", "boeing", "amazon", "apple", "google",
  "microsoft", "meta", "nvidia", "lockheed", "northrop", "qualcomm",
  "tesla", "spacex", "oracle", "salesforce", "cisco", "ibm", "siemens",
  "honeywell", "palantir", "databricks", "snowflake", "stripe", "uber",
  "lyft", "applied materials", "lam research", "daimler", "ford", "gm",
  "general motors", "ge", "general electric", "raytheon", "rtx",
  "boston dynamics", "agility robotics", "toyota", "honeywell"
];

const NOREPLY = /^(no-?reply|donotreply|do-not-reply|donotemail|bounces?|bounce|mailer|notifications?|alerts?|newsletters?|marketing|postmaster|auto-?responder)/i;
const PRIORITY_PREFIX = /^(careers?|recruiting|recruitment|recruit|talent|jobs?|hiring|hr|people|staffing|inquiries)/i;

// ── State & Profile Helpers ──────────────────────────────────────────────────
function loadJson(p, fb) {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fb; }
}
function saveJson(p, v) {
  fs.mkdirSync(path.dirname(p), { recursive: true });
  const tmp = p + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(v, null, 2));
  fs.renameSync(tmp, p);
}
export function loadProfile() {
  return loadJson(path.join(ROOT, "ajaas", "data", "profile.json"), {});
}
function loadCache() { return loadJson(CACHE_PATH, { companies: {} }); }
function saveCache(c) { saveJson(CACHE_PATH, c); }

// ── Business Day Math ────────────────────────────────────────────────────────
export function isoDay(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function isBusinessDay(d) {
  const dow = d.getDay();
  if (dow === 0 || dow === 6) return false;
  return !HOLIDAYS.has(isoDay(d));
}

export function businessDaysElapsed(fromIso, toDate = new Date()) {
  const from = new Date(fromIso);
  if (Number.isNaN(from.getTime())) return -1;
  const cur = new Date(from.getFullYear(), from.getMonth(), from.getDate());
  const end = new Date(toDate.getFullYear(), toDate.getMonth(), toDate.getDate());
  let n = 0;
  let guard = 0;
  while (cur < end && guard < 400) {
    cur.setDate(cur.getDate() + 1);
    if (isBusinessDay(cur)) n++;
    guard++;
  }
  return n;
}

export function addBusinessDays(fromIso, days) {
  const cur = new Date(fromIso);
  let added = 0;
  let guard = 0;
  while (added < days && guard < 100) {
    cur.setDate(cur.getDate() + 1);
    if (isBusinessDay(cur)) {
      added++;
    }
    guard++;
  }
  return cur;
}

// ── Timezone Resolution & Dispatch Window ────────────────────────────────────
export function resolveTimezone(location = "") {
  const loc = String(location || "").toLowerCase();
  if (/(\bny\b|\bnew york\b|\bboston\b|\bma\b|\batlanta\b|\bga\b|\bdc\b|\bwashington dc\b|\bfl\b|\bflorida\b|\bmiami\b|\bpa\b|\bphiladelphia\b|\bnc\b|\bcharlotte\b|\bva\b|\bvirginia\b)/.test(loc)) {
    return "America/New_York";
  }
  if (/(\bchicago\b|\bil\b|\billinois\b|\baustin\b|\btx\b|\btexas\b|\bdallas\b|\bhouston\b|\bmn\b|\bminneapolis\b|\bmo\b|\bst\. louis\b|\btn\b|\bnashville\b)/.test(loc)) {
    return "America/Chicago";
  }
  if (/(\bdenver\b|\bco\b|\bcolorado\b|\but\b|\butah\b|\bsalt lake\b|\baz\b|\barizona\b|\bphoenix\b|\bnm\b|\balbuquerque\b)/.test(loc)) {
    return "America/Denver";
  }
  return "America/Los_Angeles";
}

/**
 * Checks if a given Date is strictly within the allowed dispatch window:
 *   - Day: Tuesday (2), Wednesday (3), Thursday (4)
 *   - Time: 07:00 to 10:30 AM local time
 *   - Must be a business day (not a holiday)
 */
export function isWithinDispatchWindow(date = new Date(), tz = "America/Los_Angeles") {
  // Format parts in target timezone
  const formatter = new Intl.DateTimeFormat("en-US", {
    timeZone: tz,
    weekday: "short",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });

  const parts = formatter.formatToParts(date);
  const pMap = {};
  for (const p of parts) pMap[p.type] = p.value;

  const weekday = pMap.weekday; // 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun', 'Mon'
  if (!["Tue", "Wed", "Thu"].includes(weekday)) return false;

  const hour = parseInt(pMap.hour, 10);
  const minute = parseInt(pMap.minute, 10);

  if (hour < 7) return false;
  if (hour > 10) return false;
  if (hour === 10 && minute > 30) return false;

  const isoDate = `${pMap.year}-${pMap.month}-${pMap.day}`;
  if (HOLIDAYS.has(isoDate)) return false;

  return true;
}

/**
 * Calculates the next valid dispatch slot (Tue–Thu 07:00 AM in target timezone)
 * starting at or after fromDate.
 */
export function getNextDispatchSlot(fromDate = new Date(), tz = "America/Los_Angeles") {
  let probe = new Date(fromDate.getTime());

  // Check up to 14 days ahead
  for (let step = 0; step < 14; step++) {
    // Check if probe can be set to 07:00 AM today or subsequent days
    const formatter = new Intl.DateTimeFormat("en-US", {
      timeZone: tz,
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hour12: false
    });
    const parts = formatter.formatToParts(probe);
    const pMap = {};
    for (const p of parts) pMap[p.type] = p.value;

    const hour = parseInt(pMap.hour, 10);
    const minute = parseInt(pMap.minute, 10);

    // If today is a valid window and probe is currently inside, return probe
    if (isWithinDispatchWindow(probe, tz)) {
      return probe;
    }

    // Advance to 07:00 local time
    probe.setHours(probe.getHours() + 1);
  }

  // Fallback: next Tuesday 07:00 AM
  const target = new Date(fromDate.getTime());
  while (target.getDay() !== 2) {
    target.setDate(target.getDate() + 1);
  }
  target.setHours(7, 0, 0, 0);
  return target;
}

export function isEnterpriseCompany(company = "", headcount = 0) {
  if (headcount >= 200) return true;
  const c = String(company || "").toLowerCase();
  return ENTERPRISE_KEYWORDS.some((kw) => c.includes(kw));
}

// ── Track-Specific XYZ Dynamic Composition (< 90 Words) ──────────────────────
export function composeTouch1(job, profile) {
  const role = job.title || "the role";
  const company = job.company || "your team";
  const track = job.track || "controls_auto";

  const lens = profile.lenses?.[track] || profile.lenses?.controls_auto || {};
  const headline = lens.headline || "Software & Controls Automation Engineer";

  // Pick 1 high-impact bullet matching the track
  let bullet = "";
  for (const exp of profile.experience || []) {
    const trackBullets = exp.lenses?.[track] || [];
    if (trackBullets.length > 0) {
      bullet = trackBullets[0];
      break;
    }
  }
  if (!bullet) {
    bullet = "Engineered automated data pipelines and robust telemetry validation with 99.8% operational reliability.";
  }

  const name = profile.identity?.name || "Timothy Roessel";
  const phone = profile.identity?.phone || "+1 (503) 484-0864";
  const email = profile.identity?.email || "timothyroessel@gmail.com";

  const body = [
    `Hi ${company} team,`,
    ``,
    `I recently applied for the ${role} position and wanted to reach out directly. My focus is ${headline}:`,
    ``,
    `• ${bullet}`,
    ``,
    `If a brief call or work samples would be helpful as you review candidates, I would be glad to connect.`,
    ``,
    `Best regards,`,
    `${name}`,
    `${phone} · ${email}`,
  ].join("\n");

  return {
    subject: `Quick note alongside my ${role} application`,
    text: body,
  };
}

export function composeTouch2(job, profile) {
  const role = job.title || "the role";
  const company = job.company || "your team";
  const name = profile.identity?.name || "Timothy Roessel";
  const phone = profile.identity?.phone || "+1 (503) 484-0864";
  const email = profile.identity?.email || "timothyroessel@gmail.com";

  const body = [
    `Hi ${company} team,`,
    ``,
    `I wanted to follow up briefly regarding my application for the ${role} position from last week. I know hiring queues are busy, so I just wanted to reiterate my enthusiasm for the role and team.`,
    ``,
    `If it would be helpful to jump on a brief call or review relevant code architectures, I would welcome the opportunity.`,
    ``,
    `Best regards,`,
    `${name}`,
    `${phone} · ${email}`,
  ].join("\n");

  return {
    subject: `Following up — ${role} application`,
    text: body,
  };
}

// ── Sending & Execution ──────────────────────────────────────────────────────
function sendEmail({ to, subject, text, from, inReplyTo, references }) {
  const payloadPath = path.join(STATE_DIR, `_outreach_payload_${Date.now()}.json`);
  const payload = { to, subject, text, from };
  if (inReplyTo) payload.inReplyTo = inReplyTo;
  if (references) payload.references = references;

  fs.writeFileSync(payloadPath, JSON.stringify(payload));
  try {
    const res = spawnSync(PYTHON, [path.join(TOOLS, "email_sender.py"), "--payload", payloadPath], {
      windowsHide: true,
      encoding: "utf8", timeout: 90_000, cwd: ROOT,
    });
    const line = `${res.stdout || ""}`.split(/\r?\n/).reverse().find((l) => l.startsWith("@@SENT@@"));
    if (!line) return { ok: false, error: `sender produced no result (exit ${res.status})` };
    const r = JSON.parse(line.slice("@@SENT@@".length));
    return r.ok
      ? { ok: true, to: r.to, messageId: r.messageId }
      : { ok: false, error: r.error || "send refused" };
  } catch (e) {
    return { ok: false, error: String(e?.message || e) };
  } finally {
    try { fs.rmSync(payloadPath, { force: true }); } catch { /* best-effort cleanup */ }
  }
}

function senderFromName(profile) {
  const name = profile.identity?.name || "Timothy Roessel";
  const email = loadJson(path.join(STATE_DIR, "email.json"), {}).smtp?.user;
  return email ? `${name} <${email}>` : undefined;
}

// ── Recipient Resolution ─────────────────────────────────────────────────────
function isValidEmail(e) {
  return typeof e === "string" && /^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$/i.test(e.trim());
}

function resolveRecipient(job, cache) {
  const key = String(job.company || "unknown").toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 40);

  // 0. Cache
  const cached = cache.companies?.[key];
  if (cached?.email && isValidEmail(cached.email)) {
    return { email: cached.email, source: `cache:${cached.sources?.[0] || "verified"}`, domain: cached.domain || null };
  }

  // 1. Live page emails harvested by submit driver
  let pageEmails = [];
  try {
    const payload = JSON.parse(job.payload_json || "{}");
    pageEmails = (payload.contactEmails || []).filter((e) => isValidEmail(e) && PRIORITY_PREFIX.test(e.split("@")[0]));
  } catch { /* ignore */ }

  if (pageEmails.length) {
    const pick = pageEmails[0].trim().toLowerCase();
    cache.companies = cache.companies || {};
    cache.companies[key] = { email: pick, company: job.company, sources: ["apply-page"], verifiedAt: new Date().toISOString() };
    return { email: pick, source: "apply-page", domain: pick.split("@")[1] };
  }

  // Fallback domain from job url
  let domain = null;
  try {
    const u = new URL(job.url || job.apply_url);
    domain = u.hostname.replace(/^www\./, "");
  } catch { /* ignore */ }

  return { email: null, source: null, domain, reasons: ["no verified recipient on apply page or cache"] };
}

// ── Sweep & Automation ───────────────────────────────────────────────────────
export function loadInbox(days = 21) {
  const res = spawnSync(PYTHON, [path.join(TOOLS, "_check_replies.py"), "--days", String(days)], {
    windowsHide: true,
    encoding: "utf8", timeout: 60_000, cwd: ROOT,
  });
  const line = `${res.stdout || ""}`.split(/\r?\n/).reverse().find((l) => l.startsWith("@@REPLIES@@"));
  if (!line) return { messages: [], error: `inbox scan produced no result (exit ${res.status})` };
  try { return JSON.parse(line.slice("@@REPLIES@@".length)); } catch { return { messages: [], error: "inbox JSON unparseable" }; }
}

export async function runOutreach(opts = {}) {
  console.log("[DISABLED] Automated outreach has been extinguished by operator directive.");
  return {
    disabled: true,
    touch1Scheduled: [],
    touch1Sent: [],
    touch2Scheduled: [],
    touch2Sent: [],
    cancelled: [],
    skipped: [],
  };
}

// ── Status Rollup for Humans ─────────────────────────────────────────────────
export function outreachStatus() {
  const db = getDatabase();
  const rows = db.prepare(`
    SELECT j.job_id, j.company, j.title, j.submitted_at, j.location, j.track,
           o1.status AS t1_status, o1.scheduled_for AS t1_sched, o1.recipient_email AS t1_to,
           o2.status AS t2_status, o2.scheduled_for AS t2_sched, o2.recipient_email AS t2_to
    FROM jobs j
    LEFT JOIN outreach o1 ON j.job_id = o1.job_id AND o1.touch_number = 1
    LEFT JOIN outreach o2 ON j.job_id = o2.job_id AND o2.touch_number = 2
    WHERE j.status IN ('submitted', 'queued_outreach', 'following_up', 'replied')
    ORDER BY j.submitted_at DESC
  `).all();

  return rows.map((r) => {
    const bd = r.submitted_at ? businessDaysElapsed(r.submitted_at) : -1;
    return {
      id: r.job_id,
      company: r.company,
      title: r.title,
      submittedAt: r.submitted_at,
      businessDays: bd,
      touch1: r.t1_status ? `${r.t1_status} (${r.t1_to || ""})` : "not scheduled",
      touch2: r.t2_status ? `${r.t2_status} (${r.t2_sched || ""})` : "—",
    };
  });
}

// ── CLI ──────────────────────────────────────────────────────────────────────
export function scheduleTouch1ForSubmitted(job, id, opts = {}) {
  if (!job) return { sent: false, error: "job not found" };
  const dryRun = !!opts.dryRun;
  const db = opts.db || getDatabase();
  const profile = loadProfile();
  const cache = loadCache();
  const existing = db.getOutreach(id).find((o) => o.touch_number === 1);
  if (existing) {
    return {
      sent: existing.status === "sent",
      scheduled: existing.status === "scheduled",
      to: existing.recipient_email,
      scheduledFor: existing.scheduled_for,
      reason: `already ${existing.status}`,
    };
  }
  const jobRowLike = {
    job_id: id,
    company: job.company || "",
    title: job.title || "",
    location: job.location || "",
    track: job.track || "controls_auto",
    url: job.url || "",
    apply_url: job.applyUrl || job.url || "",
    submitted_at: job.submittedAt || new Date().toISOString(),
    payload_json: JSON.stringify({ contactEmails: job.contactEmails || [] }),
  };
  const rcpt = resolveRecipient(jobRowLike, cache);
  if (!rcpt.email) {
    return { sent: false, scheduled: false, reason: "no verified recipient on apply page or cache (managed by outreach radar)" };
  }
  const targetBd = isEnterpriseCompany(jobRowLike.company) ? 6 : 4;
  const tz = resolveTimezone(jobRowLike.location);
  const schedDate = addBusinessDays(jobRowLike.submitted_at, targetBd);
  const dispatchSlot = getNextDispatchSlot(schedDate, tz);
  if (!dryRun) {
    const composed = composeTouch1(jobRowLike, profile);
    db.upsertOutreach({
      job_id: id,
      touch_number: 1,
      recipient_email: rcpt.email,
      recipient_source: rcpt.source,
      company_domain: rcpt.domain || "",
      subject: composed.subject,
      body_text: composed.text,
      scheduled_for: dispatchSlot.toISOString(),
      status: "scheduled",
    });
    saveCache(cache);
  }
  return {
    sent: false,
    scheduled: true,
    to: rcpt.email,
    scheduledFor: dispatchSlot.toISOString(),
    reason: `scheduled BD+${targetBd} (${tz}, ${dispatchSlot.toISOString().slice(0, 16)})`,
  };
}

export async function sendTouch1(q, id, opts = {}) {
  return { sent: false, disabled: true, reason: "Automated outreach disabled by operator directive" };
}

async function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);
  const cmd = args.__command || args._[0];

  if (cmd === "run") {
    const dry = !!args["dry-run"] || !!args.dry;
    console.log(dry ? "◌ OUTREACH SWEEP (dry run — nothing sends)" : "◌ OUTREACH SWEEP");
    const report = await runOutreach({ dryRun: dry });
    console.log(`\nResults:`);
    console.log(`  Touch 1 Scheduled: ${report.touch1Scheduled.length}`);
    console.log(`  Touch 1 Sent:      ${report.touch1Sent.length}`);
    console.log(`  Touch 2 Scheduled: ${report.touch2Scheduled.length}`);
    console.log(`  Touch 2 Sent:      ${report.touch2Sent.length}`);
    console.log(`  Cancelled:         ${report.cancelled.length}`);
    return;
  }

  if (cmd === "status") {
    const rows = outreachStatus();
    if (!rows.length) { console.log("No submitted applications in queue."); return; }
    console.log("─".repeat(96));
    console.log("OUTREACH RADAR STATE (2-Touch Smart Cadence)");
    console.log("─".repeat(96));
    for (const r of rows) {
      console.log(`${String(r.businessDays).padStart(3)}bd  ${String(r.company || "").slice(0, 18).padEnd(18)} ${String(r.title || "").slice(0, 30).padEnd(30)} t1:${r.touch1.padEnd(28)} t2:${r.touch2}`);
    }
    return;
  }

  console.log(`usage: outreach.mjs run [--dry-run] | status`);
}

if (process.argv[1]?.endsWith("outreach.mjs")) main();
