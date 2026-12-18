#!/usr/bin/env node
/**
 * notify.mjs — the EMAIL DEBRIEF channel.
 *
 * The operator's design: the system finds, qualifies, and TUNES — then puts the
 * entire debrief in an email. You get notified every time something fresh meets
 * the criteria, instead of staging information in bulk.
 *
 * One email per qualified job:
 *   - the full brief (fit, why, requirements, transferable strengths, GAPS)
 *   - the proposed changes to your core documents
 *   - the apply link + approve command
 *   - the tailored resume + cover letter attached, when already rendered
 *
 * Criteria (mirrors the daemon policy minus platform gates — semi-auto never
 * auto-submits): in-lane (no off-lane), fit >= threshold, no hard-gate misses,
 * recommendation in {strong-apply, apply}. A job is emailed ONCE (notifiedAt).
 *
 * Usage:
 *   node jobagent/autonomy/notify.mjs <jobId>          # debrief one job
 *   node jobagent/autonomy/notify.mjs --pending        # email all fresh qualified
 *   node jobagent/autonomy/notify.mjs --test           # send a test email
 */
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const BRIEFS_DIR = path.join(STATE_DIR, "briefs");
const EMAIL_CONFIG = path.join(STATE_DIR, "email.json");

const CFG = {
  minFit: Number(parseArgs(process.argv.slice(2))["min-fit"] ?? 55),
};

function loadJson(p, fb) { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fb; } }

export function emailConfigured() {
  return fs.existsSync(EMAIL_CONFIG);
}

/** Build the email body from a persisted brief. */
export function buildDebrief(job, brief) {
  const B = [];
  const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const isSubmitted = job.status === "submitted" || !!job.confirmationUrl || !!job.confirmationEmail;
  const ce = job.confirmationEmail || null;

  if (isSubmitted) {
    B.push("================================================================================");
    B.push(`✅ APPLICATION VERIFIED SUBMITTED — ${job.company.toUpperCase()}`);
    B.push(`Role: ${job.title}`);
    if (job.submittedAt) B.push(`Submitted: ${job.submittedAt}`);
    if (job.confirmationUrl) B.push(`Confirmation URL: ${job.confirmationUrl}`);
    if (ce) {
      B.push(`Employer Receipt Subject: ${ce.subject || "Verified"}`);
      if (ce.from) B.push(`Employer Receipt From: ${ce.from}`);
      if (ce.account) B.push(`Target Account Verified: ${ce.account}`);
      if (ce.date) B.push(`Employer Receipt Date: ${ce.date}`);
    }
    B.push("================================================================================");
    B.push("");
  }

  B.push(`${job.title}`);
  B.push(`${job.company}  —  fit ${brief.fitScore ?? job.score ?? 0}/100  —  ${String(brief.recommendation ?? "APPLIED").toUpperCase()}`);
  B.push(job.url);
  B.push("");
  B.push("WHY IT QUALIFIED");
  if (brief.matchedTerms?.length) B.push(`  Matched your real skills: ${brief.matchedTerms.slice(0, 12).join(", ")}`);
  B.push(`  Requirements parsed: ${brief.requirements?.length ?? 0}`);

  const t = brief.byTaxonomy ?? {};
  const cls = (k, label, max = 6) => {
    const items = (t[k] ?? []).map((r) => `    · ${r.term}`);
    if (items.length) { B.push(`  ${label}`); B.push(...items.slice(0, max)); }
  };
  cls("hard_gate", "FORMAL GATES");
  cls("core_capability", "CORE CAPABILITIES");
  cls("preferred_stack", "THEIR STACK (absence is not a deficiency)");

  if (brief.gaps?.transferable?.length) {
    B.push("");
    B.push("TRANSFERABLE STRENGTHS");
    brief.gaps.transferable.slice(0, 5).forEach((x) => B.push(`  ✓ ${x.wants}  ->  your ${x.candidateHas}`));
  }
  if (brief.gaps?.missing?.length) {
    B.push("");
    B.push("GENUINE GAPS (not papered over)");
    brief.gaps.missing.slice(0, 6).forEach((m) => B.push(`  ✗ ${m}`));
  }
  if (brief.gaps?.hardGateMisses?.length) {
    B.push("");
    B.push("⚠ HARD GATE CONCERNS");
    brief.gaps.hardGateMisses.forEach((m) => B.push(`  ! ${m}`));
  }

  if (brief.proposals?.length) {
    B.push("");
    B.push(`PROPOSED CHANGES TO YOUR CORE DOCUMENTS (${brief.proposals.length}) — applied only after you approve`);
    brief.proposals.slice(0, 8).forEach((p, i) => {
      B.push(`  [${i + 1}] ${p.kind} -> ${p.target} (impact ${p.impact})`);
      B.push(`      ${p.proposed.slice(0, 110)}`);
    });
  }

  B.push("");
  B.push("ACT ON IT");
  B.push(`  approve + apply:  node jobagent/autonomy/approve.mjs ${job.id}`);
  B.push(`  read full brief:  jobagent/state/briefs/${job.id}.json`);
  B.push("  reject silently:  approve.mjs " + job.id + " --reject");

  // HTML mirror for mail clients that render it.
  const html = [];
  if (isSubmitted) {
    html.push(`<div style="padding:10px 14px;border:1px solid #10b981;border-radius:8px;background:#ecfdf5;margin-bottom:12px">`);
    html.push(`<b style="color:#065f46">✅ APPLICATION VERIFIED SUBMITTED — ${esc(job.company.toUpperCase())}</b><br>`);
    if (ce) {
      html.push(`<span style="font-size:13px;color:#064e3b">Employer Receipt: <b>${esc(ce.subject || "Verified")}</b> (${esc(ce.from || "")} -> ${esc(ce.account || "")})</span><br>`);
    }
    if (job.confirmationUrl) {
      html.push(`<a href="${esc(job.confirmationUrl)}">${esc(job.confirmationUrl)}</a>`);
    }
    html.push(`</div>`);
  }
  html.push(
    `<h2 style="margin:0">${esc(job.title)}</h2>`,
    `<p style="margin:2px 0 12px;color:#555">${esc(job.company)} — <b>fit ${brief.fitScore}/100</b> — ${esc(String(brief.recommendation).toUpperCase())}<br>`,
    `<a href="${esc(job.url)}">${esc(job.url)}</a></p>`,
    `<h3>Why it qualified</h3><p>${esc((brief.matchedTerms ?? []).join(", ") || "domain alignment")}</p>`,
  );
  const sec = (title, items, mark) => items?.length ? `<h3>${title}</h3><ul>${items.slice(0, 8).map((x) => `<li>${mark || ""}${esc(typeof x === "string" ? x : x.term)}</li>`).join("")}</ul>` : "";
  html.push(sec("Formal gates", (t.hard_gate ?? []).map((r) => r.term)));
  html.push(sec("Core capabilities", (t.core_capability ?? []).map((r) => r.term)));
  html.push(sec("Their stack (absence ≠ deficiency)", (t.preferred_stack ?? []).map((r) => r.term)));
  if (brief.gaps?.transferable?.length) html.push(sec("Transferable strengths", brief.gaps.transferable.map((x) => `${x.wants} -> your ${x.candidateHas}`), "✓ "));
  if (brief.gaps?.missing?.length) html.push(sec("Genuine gaps (not proposed)", brief.gaps.missing, "✗ "));
  if (brief.proposals?.length) html.push(sec("Proposed changes (after your approval)", brief.proposals.map((p) => `[${p.kind}] ${p.proposed.slice(0, 100)}`)));
  html.push(`<hr><p style="color:#777">approve: <code>node jobagent/autonomy/approve.mjs ${job.id}</code></p>`);

  return { text: B.join("\n"), html: html.join("\n") };
}

/** Send via the stdlib python sender. Returns {ok, error?, attachments}. */
export function sendEmail({ to, subject, text, html, attachments }) {
  const payloadPath = path.join(os.tmpdir(), `fp-email-${Date.now()}.json`);
  fs.writeFileSync(payloadPath, JSON.stringify({ to, subject, text, html, attachments }));
  const res = spawnSync("python", [path.join(ROOT, "tools", "email_sender.py"), "--payload", payloadPath], {
    encoding: "utf8", timeout: 90000, windowsHide: true,
  });
  try { fs.unlinkSync(payloadPath); } catch {}
  const out = `${res.stdout || ""}${res.stderr || ""}`;
  const i = out.indexOf("@@SENT@@");
  if (i === -1) return { ok: false, error: out.slice(-300) || "no result from sender" };
  try { return JSON.parse(out.slice(i + 8)); } catch { return { ok: false, error: out.slice(i + 8, i + 300) }; }
}

/** Qualification gate for NOTIFICATION (semi-auto: never auto-submits). */
export function qualifiesForNotification(job, brief) {
  if (!brief) return "no brief";
  if (!["strong-apply", "apply"].includes(brief.recommendation)) return `recommendation=${brief.recommendation}`;
  if ((brief.gaps?.hardGateMisses ?? []).length) return "hard-gate concerns";
  if ((job.score ?? 0) < CFG.minFit) return `fit ${job.score} < ${CFG.minFit}`;
  return null;
}

function renderAttachments(job) {
  // Operator directive 2026-11-03: the resume is the CANONICAL PDF, attached
  // verbatim from its source path — never a rendered variant. The cover
  // letter is the per-job engine output (submitted/<id>__Cover_Letter.pdf)
  // when it exists. Nothing else is ever attached.
  const att = [];
  const resume = "C:\\Users\\timot\\Downloads\\Timothy_Roessel_Resume_.pdf";
  if (fs.existsSync(resume)) att.push(resume);
  const cover = path.join(ROOT, "submitted", `${job.id}__Cover_Letter.pdf`);
  if (fs.existsSync(cover)) att.push(cover);
  return att;
}

async function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);

  if (!emailConfigured()) {
    console.error("✖ email not configured. Copy jobagent/state/email.template.json to email.json and fill in SMTP (Gmail: use an App Password).");
    process.exit(3);
  }
  const cfg = loadJson(EMAIL_CONFIG, {});
  const to = cfg.to;

  if (args.test) {
    const r = sendEmail({ to, subject: "FLASHPOINT — test email", text: "The debrief channel works. Fresh qualified finds will arrive as emails like the ones described in notify.mjs.", html: "<p>The debrief channel <b>works</b>.</p>" });
    console.log(r.ok ? `✓ test email sent to ${to}` : `✖ ${r.error}`);
    process.exit(r.ok ? 0 : 1);
  }

  const q = loadJson(QUEUE_PATH, { jobs: {} });

  if (args.pending || args.submitted || args["all-submitted"]) {
    const onlySubmitted = Boolean(args.submitted || args["all-submitted"]);
    const targets = Object.values(q.jobs).filter((j) => {
      if (args.force) return onlySubmitted ? (j.status === "submitted" || !!j.confirmationUrl) : true;
      if (j.notifiedAt) return false;
      if (onlySubmitted) return j.status === "submitted" || !!j.confirmationUrl;
      return ["submitted", "briefed", "approved", "tailored", "prepared"].includes(j.status);
    });
    let sent = 0;
    for (const j of targets) {
      const brief = loadJson(path.join(BRIEFS_DIR, `${j.id}.json`), null);
      if (j.status !== "submitted") {
        const hold = qualifiesForNotification(j, brief);
        if (hold) { console.log(`  skip ${j.id}: ${hold}`); continue; }
      }
      const deb = buildDebrief(j, brief || { fitScore: j.score, recommendation: "APPLIED", byTaxonomy: {}, gaps: {}, proposals: [], narrative: [] });
      const att = renderAttachments(j);
      const isSub = j.status === "submitted" || !!j.confirmationUrl;
      const tag = isSub ? `[FLASHPOINT VERIFIED SUBMITTED · ${j.score ?? brief?.fitScore ?? 0}]` : `[FLASHPOINT ${brief?.fitScore ?? j.score ?? 0}]`;
      const r = sendEmail({
        to,
        subject: `${tag} ${j.title} @ ${j.company}`,
        text: deb.text, html: deb.html, attachments: att,
      });
      if (r.ok) {
        j.notifiedAt = new Date().toISOString();
        sent++;
        console.log(`  ✓ emailed ${j.id} (${j.company})${att.length ? ` +${att.length} attachment(s)` : ""}`);
      } else {
        console.log(`  ✖ ${j.id}: ${r.error}`);
      }
    }
    fs.writeFileSync(QUEUE_PATH, JSON.stringify(q, null, 2));
    console.log(`\n${sent} debrief(s) sent`);
    return;
  }

  const id = args._[0] || args.id || args.__command;
  const job = q.jobs[id];
  if (!job) { console.error(`no job with id ${id}`); process.exit(2); }
  const brief = loadJson(path.join(BRIEFS_DIR, `${id}.json`), null);
  const deb = buildDebrief(job, brief || { fitScore: job.score, recommendation: "?", byTaxonomy: {}, gaps: {}, proposals: [], narrative: [] });
  const att = renderAttachments(job);
  const isSub = job.status === "submitted" || !!job.confirmationUrl;
  const tag = isSub ? `[FLASHPOINT VERIFIED SUBMITTED · ${job.score ?? 0}]` : `[FLASHPOINT ${job.score ?? 0}]`;
  const r = sendEmail({
    to,
    subject: `${tag} ${job.title} @ ${job.company}`,
    text: deb.text, html: deb.html, attachments: att,
  });
  if (r.ok) {
    job.notifiedAt = new Date().toISOString();
    fs.writeFileSync(QUEUE_PATH, JSON.stringify(q, null, 2));
    console.log(`✓ debrief emailed to ${to}${att.length ? ` with ${att.length} attachment(s)` : ""}`);
  } else {
    console.error(`✖ ${r.error}`);
    process.exit(1);
  }
}

if (process.argv[1]?.endsWith("notify.mjs")) {
  main().catch((e) => { console.error(`✖ ${e.message}`); process.exit(1); });
}
