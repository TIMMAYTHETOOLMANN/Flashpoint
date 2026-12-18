#!/usr/bin/env node
/**
 * followup-email.mjs — LEGACY 4-touch drafter (day 3/7/14/28). SUPERSEDED
 * 2026-10-27 by outreach.mjs, the AUTOMATIC two-touch system the operator
 * directed: touch 1 immediately on confirmed submission, touch 2 on the 5th
 * business day of silence (auto-acks never cancel it, a human reply does,
 * recipients are verified-only, sends are automatic).
 *
 * Kept for reference and manual drafting; the pipeline, daemon, and GUI now
 * all drive outreach.mjs. New cadence: `node jobagent/autonomy/outreach.mjs`
 *
 * DRAFTS follow-up emails (never sends them).
 *
 * Wired to the cadence engine: when a touch is due (day 3/7/14/28), this
 * produces a ready-to-send draft whose tone matches the touch's intent:
 *
 *   touch 1  polite-check-in   short, warm, reference the application
 *   touch 2  value-add         adds a NEW piece of evidence (a real win)
 *   touch 3  direct-followup   asks plainly for a status/decision
 *   touch 4  final-note        graceful close, door left open
 *
 * Every claim in a draft comes from the job record + the profile — no
 * invention, no fabricated "I was in the area" fantasies. The SEND is always
 * the operator's act; the system never mails an employer autonomously.
 *
 * Usage:
 *   node jobagent/autonomy/followup-email.mjs              # drafts for all due
 *   node jobagent/autonomy/followup-email.mjs <jobId>      # draft for one
 *   node jobagent/autonomy/followup-email.mjs --save       # also write .txt files
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const DRAFTS_DIR = path.join(STATE_DIR, "followup-drafts");

const DAY = 86_400_000;
const CADENCE = [
  { index: 1, afterDays: 3, intent: "polite-check-in" },
  { index: 2, afterDays: 7, intent: "value-add" },
  { index: 3, afterDays: 14, intent: "direct-followup" },
  { index: 4, afterDays: 28, intent: "final-note" },
];
const TERMINAL = new Set(["interview", "offer", "rejected", "withdrawn"]);
const TRACKED = new Set(["submitted", "awaiting_response", "following_up"]);

function loadJson(p, fb) { try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fb; } }

function dueTouch(job) {
  if (TERMINAL.has(job.status) || ["failed", "withdrawn", "manual"].includes(job.status)) return null;
  if (!TRACKED.has(job.status)) return null;
  const base = Date.parse(job.submittedAt ?? job.lastAttemptAt ?? "");
  if (Number.isNaN(base)) return null;
  const done = new Set(job.followUpCompleted ?? []);
  const next = CADENCE.find((c) => !done.has(c.index));
  if (!next) return null;
  const dueAt = base + next.afterDays * DAY;
  const now = Date.now();
  if (now < dueAt) return null;
  return { touch: next, daysLate: Math.floor((now - dueAt) / DAY) };
}

/** Real evidence for value-add touches: the strongest metric wins. */
function bestEvidence(profile) {
  const a = profile.summary_atoms ?? {};
  const candidates = [
    a.headline_metric_cost && `a ${a.headline_metric_cost} production-cost reduction`,
    a.headline_metric_reliability && `a ${a.headline_metric_reliability} equipment-reliability improvement`,
    a.headline_metric_reporting && `a ${a.headline_metric_reporting} faster reporting workflow`,
  ].filter(Boolean);
  return candidates[0] ?? "the automation outcomes discussed in my application";
}

export function draftFollowUp(job, profile) {
  const due = dueTouch(job);
  if (!due) return null;
  const { touch } = due;
  const idn = profile.identity ?? {};
  const role = job.title || "the role";
  const company = job.company || "your team";
  const name = idn.name || "";

  const subject = {
    "polite-check-in": `Following up — ${role}`,
    "value-add": `One more data point — ${role}`,
    "direct-followup": `Status check — ${role} application`,
    "final-note": `Last note — ${role}`,
  }[touch.intent];

  const body = {
    "polite-check-in": [
      `Hi ${company} team,`,
      ``,
      `I wanted to briefly follow up on my application for the ${role} position. I remain very interested in the work your posting describes — ${(job.matched?.slice(0, 3) ?? []).join(", ") || "the automation and reliability challenges"} ${(job.matched?.length ?? 0) === 1 ? "is" : "are"} exactly where I do my best work.`,
      ``,
      `Happy to provide anything else that would be useful. Thank you for your time.`,
      ``,
      `Best regards,`,
      name,
    ].join("\n"),
    "value-add": [
      `Hi ${company} team,`,
      ``,
      `Following up on my ${role} application — and adding one concrete data point I didn't want to leave out: at Nike I delivered ${bestEvidence(profile)}, alongside ${profile.summary_atoms?.json_python_phrase ?? "production Python/JSON delivery"}.`,
      ``,
      `If it would help the evaluation, I'm glad to walk through specifics. Thank you for the consideration.`,
      ``,
      `Best regards,`,
      name,
    ].join("\n"),
    "direct-followup": [
      `Hi ${company} team,`,
      ``,
      `I'm following up on my application for the ${role} position and would appreciate a status update when one is available — I'm still very interested, and happy to support anything that moves the process along.`,
      ``,
      `If the role has been filled or the timeline shifted, a quick note would be genuinely appreciated.`,
      ``,
      `Best regards,`,
      name,
    ].join("\n"),
    "final-note": [
      `Hi ${company} team,`,
      ``,
      `This will be my last note on the ${role} application — I know hiring queues get long. I remain interested if the search is still open; either way, I appreciate the time your team spent on my materials.`,
      ``,
      `Wishing you a strong hire.`,
      ``,
      `Best regards,`,
      name,
    ].join("\n"),
  }[touch.intent];

  return {
    jobId: job.id,
    company,
    role,
    touch: touch.index,
    intent: touch.intent,
    daysLate: due.daysLate,
    to: null, // the operator fills the recipient — we never guess it
    subject,
    body,
    note: "DRAFT ONLY — review, fill the recipient, and send from your own account.",
  };
}

function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);
  const profile = loadJson(path.join(ROOT, "ajaas", "data", "profile.json"), {});
  const q = loadJson(QUEUE_PATH, { jobs: {} });

  const save = !!args.save;
  const id = args._[0] || args.id || args.__command;
  const targets = id
    ? [q.jobs[id]].filter(Boolean)
    : Object.values(q.jobs).filter((j) => dueTouch(j));

  if (!targets.length) { console.log("no follow-up drafts due"); return; }
  fs.mkdirSync(DRAFTS_DIR, { recursive: true });

  let n = 0;
  for (const job of targets) {
    const d = draftFollowUp(job, profile);
    if (!d) continue;
    n++;
    console.log(`\n── touch ${d.touch} (${d.intent}) — ${d.company} — ${d.role}`);
    console.log(`   Subject: ${d.subject}`);
    console.log(`   ${d.body.split("\n").slice(2, -4).join("\n   ")}`);
    if (save) {
      const f = path.join(DRAFTS_DIR, `${job.id}-touch${d.touch}.txt`);
      fs.writeFileSync(f, `Subject: ${d.subject}\nTo: \n\n${d.body}\n`);
      console.log(`   saved: ${path.relative(ROOT, f)}`);
      job.followUpDraftedAt = new Date().toISOString();
    }
  }
  if (save) fs.writeFileSync(QUEUE_PATH, JSON.stringify(q, null, 2));
  console.log(`\n${n} draft(s)${save ? " saved to jobagent/state/followup-drafts/" : " (dry — rerun with --save to persist)"}`);
}

if (process.argv[1]?.endsWith("followup-email.mjs")) main();
