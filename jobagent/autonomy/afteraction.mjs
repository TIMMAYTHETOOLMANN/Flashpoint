#!/usr/bin/env node
/**
 * afteraction.mjs — POST-APPLICATION AFTER-ACTION REPORT.
 *
 * Operator directive: replace "candidate found" notifications with an
 * after-action report sent AFTER a submission attempt, breaking down:
 *   - what role it was          - where it was (location + platform + URL)
 *   - the title                 - the pay (when the posting states it)
 *   - a sample of the actual cover letter and resume that were submitted
 *   - what the engine actually did (honest outcome + action log)
 *
 * It reports what HAPPENED, never what we hope happened. A `prepared` outcome
 * says plainly that the final click is still the operator's.
 *
 * Usage:
 *   node jobagent/autonomy/afteraction.mjs <jobId>
 *   node jobagent/autonomy/afteraction.mjs --pending     # all unreported attempts
 *   node jobagent/autonomy/afteraction.mjs <jobId> --dry  # print, don't send
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const APPLICATIONS_DIR = path.join(ROOT, "ajaas", "data", "applications");

function loadJson(p, fb) { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fb; } }

/**
 * Extract pay from a posting body. Real postings state it in many shapes; we
 * only report what is literally present, and say "not stated" otherwise.
 */
export function extractPay(description) {
  const d = String(description || "");
  const patterns = [
    /\$\s?\d{2,3}(?:,\d{3})?\s?(?:-|–|to)\s?\$?\s?\d{2,3}(?:,\d{3})?(?:\s?(?:\/|per\s)?(?:yr|year|hr|hour|annum))?/i,
    /\$\s?\d{2,3}(?:\.\d{2})?\s?(?:\/|per\s)\s?(?:hr|hour|year|yr)/i,
    /(?:salary|compensation|pay|rate|base)\s*(?:range|:)?\s*[:of]*\s*([^\n.]{4,90})/i,
    /(?:USD|EUR|GBP)\s?\d{2,3}(?:,\d{3})?/i,
    /€\s?\d(?:[\d.,]{2,9})\s?(?:-|–|to)?\s?€?\s?\d?[\d.,]{0,9}/i,
  ];
  for (const re of patterns) {
    const m = d.match(re);
    if (m) return m[0].replace(/\s+/g, " ").trim().slice(0, 90);
  }
  return null;
}

/**
 * Extract a stable, unique key for a job from its ATS URL.
 * Greenhouse: gh_jid=1234567890
 * Lever: 1234-5678-90ab-cdef
 * Otherwise: use the job id as fallback
 */
export function requisitionKey(job) {
  const url = job.url || "";
  const ghk = url.match(/gh_jid=(\d+)/i);
  if (ghk) return `GH${ghk[1]}`;
  const lever = url.match(/lever.co\/jobs\/([a-z0-9]+)/i);
  if (lever) return `LV${lever[1]}`;
  const uuid = url.match(/jobs\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i);
  if (uuid) return `UUID${uuid[1].substring(0, 8)}`;
  const tail = url.match(/\/(\d{10,16})\??/);
  if (tail) return `REQ${tail[1]}`;
  return job.id;
}

/** Read the actual submitted artifacts for a job (the tailored slot + PDFs). */
export function collectArtifacts(jobId) {
  const slotPath = path.join(APPLICATIONS_DIR, `${jobId}.json`);
  const slot = loadJson(slotPath, null);
  const out = { slot: slotPath, hasSlot: !!slot, coverLetter: [], headline: "", summary: "", bullets: [], pdfs: [] };

  if (slot) {
    out.coverLetter = slot.cover_letter?.tailored_paragraphs ?? [];
    out.headline = slot.resume?.headline ?? "";
    out.summary = slot.resume?.summary ?? "";
    out.skills = (slot.resume?.skills ?? []).slice(0, 12);
    // A sample of real experience bullets that were submitted.
    out.bullets = (slot.resume?.experience ?? [])
      .slice(0, 2)
      .flatMap((e) => (e.bullets ?? []).slice(0, 2).map((b) => `${e.title} @ ${e.company}: ${b}`));
    out.coverage = slot.surgical?.coverage ?? null;
  }
  // Per-job attachments (2026-10-27 fix): attach THIS job's archived PDFs, not
  // the root clean-named files — those hold whichever job rendered LAST, so a
  // batch of debrief emails all carried the same attachments and read as
  // "the same job applied to a dozen times". The archive is per-job; use it.
  for (const suffix of ["Resume", "Cover_Letter"]) {
    const p = path.join(ROOT, "submitted", `${jobId}__${suffix}.pdf`);
    if (fs.existsSync(p)) out.pdfs.push(p);
  }
  if (!out.pdfs.length) {
    for (const f of ["Timothy_Roessel_Resume.pdf", "Timothy_Roessel_Cover_Letter.pdf"]) {
      const p = path.join(ROOT, f);
      if (fs.existsSync(p)) out.pdfs.push(p);
    }
  }
  return out;
}

export function buildAfterAction(job, artifacts) {
  const T = [];
  const p = (s = "") => T.push(s);
  const rule = () => p("─".repeat(74));

  rule();
  p(`  AFTER-ACTION REPORT — ${job.lastOutcome ? job.lastOutcome.toUpperCase() : (job.status || "").toUpperCase()}`);
  rule();
  p("");
  p("THE ROLE");
  p(`  Title:    ${job.title}`);
  p(`  Company:  ${job.company}`);
  p(`  Location: ${job.location || "not stated in posting"}`);
  p(`  Pay:      ${extractPay(job.description) || "not stated in posting"}`);
  p(`  Source:   ${job.source || "—"}`);
  p(`  Posting:  ${job.url}`);
  p("");
  p("WHAT HAPPENED");
  const o = job.lastOutcome || job.status;
  const meaning = {
    submitted: "SUBMITTED — the engine clicked submit and verified confirmation.",
    prepared:  "PREPARED — form filled and documents attached; the FINAL CLICK IS STILL YOURS.",
    manual:    "HANDED TO YOU — a human gate stopped it (login wall, CAPTCHA, or no form on page).",
    failed:    "FAILED — a real error occurred; reason below.",
  }[o] || `Status: ${o}`;
  p(`  ${meaning}`);
  if (job.lastReason) p(`  Reason:   ${String(job.lastReason).slice(0, 300)}`);
  if (job.confirmationUrl) p(`  Confirmed:${job.confirmationUrl}`);
  if (job.attempts) p(`  Attempts: ${job.attempts}`);
  if (job.lastAttemptAt) p(`  When:     ${job.lastAttemptAt}`);
  p("");

  if (artifacts.coverLetter?.length) {
    p("COVER LETTER SUBMITTED (as sent)");
    artifacts.coverLetter.slice(0, 4).forEach((par) => p(`  ${par.slice(0, 300)}`));
    p("");
  }
  if (artifacts.headline || artifacts.summary) {
    p("RESUME — HEADLINE & SUMMARY (as sent)");
    if (artifacts.headline) p(`  ${artifacts.headline}`);
    if (artifacts.summary) p(`  ${artifacts.summary.slice(0, 400)}`);
    p("");
  }
  if (artifacts.skills?.length) {
    p("RESUME — SKILLS ORDER (as sent, mirrored to this role)");
    p(`  ${artifacts.skills.join(" · ")}`);
    p("");
  }
  if (artifacts.bullets?.length) {
    p("RESUME — SAMPLE EXPERIENCE BULLETS (as sent)");
    artifacts.bullets.slice(0, 4).forEach((b) => p(`  • ${b.slice(0, 220)}`));
    p("");
  }
  if (artifacts.coverage) {
    p(`SURGICAL COVERAGE: ${artifacts.coverage.covered}/${artifacts.coverage.mirrorable} required terms present literally${artifacts.coverage.passed ? " (PASS)" : " (FAIL)"}`);
    p("");
  }
  if (artifacts.pdfs?.length) {
    p(`ATTACHED: ${artifacts.pdfs.map((f) => path.basename(f)).join(", ")}`);
    p("");
  }
  rule();
  return { text: T.join("\n"), html: toHtml(job, artifacts) };
}

function toHtml(job, a) {
  const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const o = job.lastOutcome || job.status;
  const color = o === "submitted" ? "#1a7f37" : o === "prepared" ? "#9a6700" : "#b42318";
  const rows = [
    ["Title", job.title], ["Company", job.company],
    ["Location", job.location || "not stated in posting"],
    ["Pay", extractPay(job.description) || "not stated in posting"],
    ["Source", job.source || "—"], ["Posted", job.postedAt || "—"],
  ];
  return `
<div style="font:14px/1.5 -apple-system,Segoe UI,sans-serif;color:#222;max-width:720px">
  <div style="border:1px solid #ddd;border-left:4px solid ${color};padding:10px 14px;border-radius:6px;margin-bottom:14px">
    <b style="color:${color}">${esc(String(o).toUpperCase())}</b>
    <div style="color:#555;font-size:13px">${esc(String(job.lastReason || "").slice(0, 240))}</div>
  </div>
  <h2 style="margin:0 0 6px">${esc(job.title)}</h2>
  <table style="border-collapse:collapse;font-size:13px">
    ${rows.map(([k, v]) => `<tr><td style="color:#777;padding:2px 12px 2px 0">${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}
    <tr><td style="color:#777;padding:2px 12px 2px 0">Posting</td><td><a href="${esc(job.url)}">${esc(job.url)}</a></td></tr>
  </table>
  ${a.coverLetter?.length ? `<h3>Cover letter submitted</h3>${a.coverLetter.slice(0, 4).map((x) => `<p style="margin:4px 0">${esc(x.slice(0, 400))}</p>`).join("")}` : ""}
  ${a.headline || a.summary ? `<h3>Resume headline &amp; summary</h3><p><b>${esc(a.headline)}</b></p><p>${esc(String(a.summary || "").slice(0, 500))}</p>` : ""}
  ${a.skills?.length ? `<h3>Skills order (mirrored to this role)</h3><p>${esc(a.skills.join(" · "))}</p>` : ""}
  ${a.bullets?.length ? `<h3>Sample experience bullets</h3><ul>${a.bullets.slice(0, 4).map((b) => `<li>${esc(b.slice(0, 240))}</li>`).join("")}</ul>` : ""}
  ${a.coverage ? `<p><b>Surgical coverage:</b> ${a.coverage.covered}/${a.coverage.mirrorable}${a.coverage.passed ? " ✓" : " ✗"}</p>` : ""}
</div>`;
}

async function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);
  const dry = !!args.dry;
  const { sendEmail } = await import("./notify.mjs");
  const cfg = loadJson(path.join(STATE_DIR, "email.json"), {});
  const q = loadJson(QUEUE_PATH, { jobs: {} });

  const REPORTED = new Set(["submitted", "prepared", "manual", "failed"]);
  const id = args._[0] || args.id || args.__command;

  const targets = id
    ? [q.jobs[id]].filter(Boolean)
    : Object.values(q.jobs).filter((j) => REPORTED.has(j.lastOutcome || j.status) && !j.afterActionSentAt);

  if (!targets.length) { console.log("no after-action reports pending"); return; }

  let sent = 0;
  for (const job of targets) {
    const artifacts = collectArtifacts(job.id);
    const report = buildAfterAction(job, artifacts);
    console.log(report.text);
    if (dry) continue;
    const r = sendEmail({
      to: cfg.to,
      // DISAMBIGUATION (operator directive 2026-10-29). Location alone was not
      // enough: Anduril posts 9 near-identical Controls/SCADA titles that are
      // mostly "not stated in posting" for location, so a dozen after-action
      // emails arrived reading as ONE job applied a dozen times — an apparent
      // submission loop. Every after-action subject now carries a stable,
      // unique per-application key: the requisition id parsed from the ATS URL
      // (Greenhouse gh_jid / Lever UUID / numeric tail), falling back to the
      // job id. Same job = same key forever (idempotent); different job =
      // different key, even at the same company with the same title.
      subject: `[${(job.lastOutcome || job.status).toUpperCase()}] ${job.title} @ ${job.company}`
        + `${job.location ? ` — ${job.location}` : ""} [${requisitionKey(job)}]`,
      text: report.text,
      html: report.html,
      attachments: artifacts.pdfs,
    });
    if (r.ok) {
      job.afterActionSentAt = new Date().toISOString();
      sent++;
      console.log(`\n  ✓ after-action report emailed to ${cfg.to}${artifacts.pdfs.length ? ` (+${artifacts.pdfs.length} attachment(s))` : ""}\n`);
    } else {
      console.log(`\n  ✖ email failed: ${r.error}\n`);
    }
  }
  if (!dry) fs.writeFileSync(QUEUE_PATH, JSON.stringify(q, null, 2));
  console.log(`${dry ? "(dry run) " : ""}${sent || targets.length} report(s)`);
}

if (process.argv[1]?.endsWith("afteraction.mjs")) main();
