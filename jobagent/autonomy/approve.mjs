#!/usr/bin/env node
/**
 * approve.mjs — the APPROVAL GATE.
 *
 * The system never silently changes your resume. It briefs you, proposes
 * changes, and STOPS. This module is the gate that turns a brief into action.
 *
 * State machine per job:
 *
 *    discovered ──brief──► briefed ──approve──► approved ──render──► rendered
 *                            │                                       │
 *                            └──reject──► rejected                   └──apply──► submitted
 *                                                                       │
 *                                                                  pending-approval (auto mode)
 *
 * Approval is explicit and recorded with a timestamp and the exact proposals
 * that were accepted, so you can always reconstruct what shipped and why.
 *
 * Usage:
 *   node jobagent/autonomy/approve.mjs <jobId> [--note "..."]
 *   node jobagent/autonomy/approve.mjs <jobId> --proposals 1,3,5   # partial
 *   node jobagent/autonomy/approve.mjs <jobId> --reject [--note "..."]
 *   node jobagent/autonomy/approve.mjs --list
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const APPROVALS_PATH = path.join(STATE_DIR, "approvals.json");
const BRIEFS_DIR = path.join(STATE_DIR, "briefs");

function loadJson(p, fallback) {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fallback; }
}
function saveJson(p, obj) {
  fs.mkdirSync(path.dirname(p), { recursive: true });
  obj.updatedAt = new Date().toISOString();
  const tmp = p + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2));
  fs.renameSync(tmp, p);
}

/**
 * Record a decision. `acceptedProposals` lists proposal ids that were accepted;
 * an empty array with kind="approve" means "approve the job but apply no
 * document changes" — a legitimate choice.
 */
export function recordDecision(jobId, kind, opts = {}) {
  const approvals = loadJson(APPROVALS_PATH, { version: 1, approvals: {} });
  approvals.approvals[jobId] = {
    kind, // "approve" | "reject"
    at: new Date().toISOString(),
    note: opts.note ?? null,
    acceptedProposals: opts.acceptedProposals ?? [],
    by: opts.by ?? "operator",
  };
  saveJson(APPROVALS_PATH, approvals);
  return approvals.approvals[jobId];
}

export function getDecision(jobId) {
  const approvals = loadJson(APPROVALS_PATH, { version: 1, approvals: {} });
  return approvals.approvals[jobId] ?? null;
}

export function isApproved(jobId) {
  return getDecision(jobId)?.kind === "approve";
}

function cmdList() {
  const q = loadJson(QUEUE_PATH, { jobs: {} });
  const approvals = loadJson(APPROVALS_PATH, { version: 1, approvals: {} });
  const rows = Object.values(q.jobs).sort((a, b) => (b.score ?? 0) - (a.score ?? 0));
  if (!rows.length) { console.log("queue is empty — run: pipeline.mjs discover"); return; }

  console.log(`  ${rows.length} job(s)\n`);
  console.log("  fit  status            decision   company                 title");
  console.log("  " + "─".repeat(96));
  for (const j of rows) {
    const d = approvals.approvals[j.id];
    const decision = d ? d.kind.toUpperCase() : "—";
    console.log(
      `  ${String(j.score ?? 0).padStart(3)}  ${String(j.status).padEnd(16)}  ${decision.padEnd(10)} ${String(j.company).slice(0, 22).padEnd(23)} ${String(j.title).slice(0, 34)}`,
    );
  }
  const pending = rows.filter((j) => j.status === "briefed" && !approvals.approvals[j.id]);
  if (pending.length) {
    console.log(`\n  ${pending.length} awaiting your decision:`);
    for (const p of pending.slice(0, 8)) console.log(`    node jobagent/autonomy/approve.mjs ${p.id}`);
  }
}

function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);

  // `parseArgs` treats the FIRST bare token as the command name. When this
  // script is invoked directly, that first token IS the job id.
  const jobIdArg = args._[0] || args.id || args.__command;

  if (args.list || !jobIdArg) {
    cmdList();
    if (!args.list) console.log("\n  usage: approve.mjs <jobId> [--reject] [--proposals 1,3] [--note \"...\"]");
    return;
  }

  const jobId = jobIdArg;
  const q = loadJson(QUEUE_PATH, { jobs: {} });
  const job = q.jobs[jobId];
  if (!job) throw new Error(`no job with id ${jobId} in the queue`);

  // Load the brief so we can validate the decision against what was proposed.
  const briefPath = path.join(BRIEFS_DIR, `${jobId}.json`);
  const brief = loadJson(briefPath, null);

  if (args.reject) {
    const rec = recordDecision(jobId, "reject", { note: args.note });
    job.status = "rejected";
    job.rejectedAt = rec.at;
    saveJson(QUEUE_PATH, q);
    console.log(`✗ rejected ${jobId}${args.note ? ` — ${args.note}` : ""}`);
    return;
  }

  // Approve (default action).
  if (!brief) {
    throw new Error(`no brief for ${jobId} — run: node jobagent/autonomy/brief.mjs ${jobId}`);
  }

  // Which proposals to accept? Default: all. `--proposals 1,3` selects a subset.
  let accepted = (brief.proposals ?? []).map((p) => p.id);
  if (args.proposals && typeof args.proposals === "string") {
    const wanted = new Set(String(args.proposals).split(",").map((s) => s.trim()).filter(Boolean));
    accepted = accepted.filter((id) => wanted.has(id));
    const unknown = [...wanted].filter((w) => !(brief.proposals ?? []).some((p) => p.id === w));
    if (unknown.length) console.log(`  note: unknown proposal id(s) ignored: ${unknown.join(", ")}`);
  }

  const rec = recordDecision(jobId, "approve", {
    note: args.note,
    acceptedProposals: accepted,
  });

  job.status = "approved";
  job.approvedAt = rec.at;
  job.acceptedProposals = accepted;
  saveJson(QUEUE_PATH, q);

  console.log(`✓ approved ${jobId}`);
  console.log(`  accepted ${accepted.length}/${(brief.proposals ?? []).length} proposed change(s)`);
  if (accepted.length && accepted.length < (brief.proposals ?? []).length) {
    for (const p of (brief.proposals ?? []).filter((x) => accepted.includes(x.id))) {
      console.log(`    · [${p.kind}] ${p.proposed.slice(0, 78)}`);
    }
  }
  console.log(`\n  next:  node jobagent/autonomy/pipeline.mjs render ${jobId}`);
  console.log(`         node jobagent/autonomy/pipeline.mjs apply  ${jobId}`);
}

if (process.argv[1]?.endsWith("approve.mjs")) {
  try { main(); } catch (e) { console.error(`\n✖ ${e.message}`); process.exit(1); }
}
