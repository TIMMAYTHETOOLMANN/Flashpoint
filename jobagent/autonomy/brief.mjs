#!/usr/bin/env node
/**
 * brief.mjs — SCAN AND BRIEF a target, then wait for your approval.
 *
 * This is the "system scans and briefs" capability. For one queued job it:
 *
 *   1. Reads the real posting text and the canonical profile.
 *   2. Runs the shared fit model + 7-way requirement taxonomy (Scout/lib/tailor).
 *   3. Prints a readable BREAKDOWN: fit, what matched, requirements by class,
 *      transferable strengths, and GENUINE GAPS (never papered over).
 *   4. Proposes concrete modifications to your CORE resume/cover letter —
 *      each grounded in a real profile fact, each with a rationale.
 *   5. Persists the brief and marks the job `briefed` — it applies NOTHING.
 *
 * Approval is a separate, explicit act (`pipeline.mjs approve <jobId>`), which
 * is what turns a brief into rendered documents and an application attempt.
 *
 * Usage:
 *   node jobagent/autonomy/brief.mjs <jobId>
 *   node jobagent/autonomy/brief.mjs --top 5          # brief the top N
 *   node jobagent/autonomy/brief.mjs <jobId> --json   # machine-readable
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "./util.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");

const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const PROFILE_PATH = path.join(ROOT, "ajaas", "data", "profile.json");
const BRIEFS_DIR = path.join(STATE_DIR, "briefs");
const SCOUT = path.join(ROOT, "Scout");

// The brief engine in Scout is TypeScript; run it via tsx so ONE implementation
// of the analysis is shared with the rest of the tailor pipeline.
async function loadBriefEngine() {
  const mod = path.join(SCOUT, "src", "lib", "tailor", "brief.ts");
  if (!fs.existsSync(mod)) throw new Error(`brief engine not found at ${mod}`);
  // tsx is a dev dependency of Scout; it is present in node_modules.
  const tsx = path.join(SCOUT, "node_modules", "tsx", "dist", "cli.mjs");
  const runner = fs.existsSync(tsx) ? tsx : null;
  if (!runner) throw new Error("tsx not installed in Scout/node_modules — run: cd Scout && npm install");
  return { mod, runner };
}

/**
 * Invoke the TS brief engine in a child process and return its JSON result.
 * A subprocess keeps the ESM/TS boundary clean and means a crash in analysis
 * cannot corrupt the queue.
 */
async function runBriefEngine(queueJobs, profile) {
  const { mod, runner } = await loadBriefEngine();
  const payloadPath = path.join(STATE_DIR, "_brief_input.json");
  fs.mkdirSync(STATE_DIR, { recursive: true });
  fs.writeFileSync(payloadPath, JSON.stringify({ jobs: queueJobs, profile }));

  // ESM requires file:// URLs on Windows — a bare "C:\..." specifier fails
  // with ERR_UNSUPPORTED_ESM_URL_SCHEME.
  const { pathToFileURL } = await import("node:url");
  const modUrl = pathToFileURL(mod).href;

  const scriptPath = path.join(STATE_DIR, "_brief_run.mts");
  fs.writeFileSync(
    scriptPath,
    `import fs from "node:fs";
import { buildBrief } from ${JSON.stringify(modUrl)};
const input = JSON.parse(fs.readFileSync(${JSON.stringify(payloadPath)}, "utf8"));
const out = input.jobs.map((j) => {
  try { return buildBrief(j, input.profile); }
  catch (e) { return { jobId: j.id, error: String((e && e.message) || e) }; }
});
process.stdout.write("@@BRIEF@@" + JSON.stringify(out));
`,
  );

  const { spawnSync } = await import("node:child_process");
  const res = spawnSync(process.execPath, [runner, scriptPath], {
    windowsHide: true,
    cwd: SCOUT,
    encoding: "utf8",
    timeout: 120000,
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  try { fs.unlinkSync(scriptPath); } catch {}
  try { fs.unlinkSync(payloadPath); } catch {}

  const out = `${res.stdout || ""}${res.stderr || ""}`;
  const marker = out.indexOf("@@BRIEF@@");
  if (marker === -1) {
    throw new Error(`brief engine produced no result.\n${out.slice(-800)}`);
  }
  return JSON.parse(out.slice(marker + "@@BRIEF@@".length));
}

function loadJson(p, fallback) {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fallback; }
}

function saveQueue(q) {
  fs.mkdirSync(STATE_DIR, { recursive: true });
  q.updatedAt = new Date().toISOString();
  const tmp = QUEUE_PATH + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(q, null, 2));
  fs.renameSync(tmp, QUEUE_PATH);
}

/** Pretty-print one brief for a human. */
function renderBrief(b, job) {
  const L = [];
  const line = (s = "") => L.push(s);
  const rule = () => line("─".repeat(78));

  rule();
  line(`  ${b.role}`);
  line(`  ${b.company}   ·   fit ${b.fitScore}/100   ·   ${b.recommendation.toUpperCase()}`);
  rule();
  line(`  ${job.url}`);
  line();

  line("  WHY IT SCORED THIS WAY");
  if (b.matchedTerms?.length) {
    line(`    Matched real profile terms: ${b.matchedTerms.slice(0, 12).join(", ")}`);
  } else {
    line("    (no direct term matches recorded)");
  }
  line();

  // Requirements by class.
  const order = ["hard_gate", "core_capability", "behavioral_signal", "preferred_stack", "domain_signal", "growth_signal", "contextual"];
  const labels = {
    hard_gate: "FORMAL GATES (can be disqualifying)",
    core_capability: "CORE CAPABILITIES",
    behavioral_signal: "BEHAVIORAL SIGNALS",
    preferred_stack: "THEIR CURRENT STACK (not a deficiency if absent)",
    domain_signal: "DOMAIN / ENVIRONMENT",
    growth_signal: "LEARNING EXPECTATIONS",
    contextual: "CONTEXTUAL",
  };
  line(`  WHAT THE ROLE ASKS FOR  (${b.requirements?.length ?? 0} requirements parsed)`);
  for (const k of order) {
    const items = b.byTaxonomy?.[k] ?? [];
    if (!items.length) continue;
    line(`    ${labels[k]}`);
    for (const it of items.slice(0, 6)) line(`      · ${it.term.slice(0, 88)}`);
    if (items.length > 6) line(`      … +${items.length - 6} more`);
  }
  line();

  if (b.gaps?.transferable?.length) {
    line("  TRANSFERABLE STRENGTHS (you have adjacent real experience)");
    for (const t of b.gaps.transferable.slice(0, 8)) {
      line(`      ✓ ${t.wants.slice(0, 58)}`);
      line(`          -> your real skill: ${t.candidateHas}`);
    }
    line();
  }

  if (b.gaps?.missing?.length) {
    line("  GENUINE GAPS — NOT PROPOSED FOR ADDITION");
    for (const m of b.gaps.missing.slice(0, 10)) line(`      ✗ ${m.slice(0, 84)}`);
    line("      (We will not invent these. Decide whether to address them yourself.)");
    line();
  }
  if (b.gaps?.hardGateMisses?.length) {
    line("  ⚠ HARD GATE CONCERNS");
    for (const m of b.gaps.hardGateMisses) line(`      ! ${m}`);
    line();
  }

  line(`  PROPOSED CHANGES TO YOUR CORE DOCUMENTS (${b.proposals?.length ?? 0})`);
  line("  Nothing is applied until you approve.");
  line();
  (b.proposals ?? []).forEach((p, i) => {
    line(`  [${i + 1}] ${p.kind} -> ${p.target}   (impact ${p.impact})`);
    line(`      NOW:      ${p.current.slice(0, 92)}`);
    line(`      PROPOSED: ${p.proposed.slice(0, 92)}`);
    line(`      BECAUSE:  ${p.rationale.slice(0, 150)}`);
    line(`      GROUNDED IN: ${p.evidence.slice(0, 92)}`);
    line();
  });

  rule();
  line(`  NEXT:  node jobagent/autonomy/pipeline.mjs approve ${b.jobId}`);
  line(`         node jobagent/autonomy/pipeline.mjs reject  ${b.jobId}`);
  rule();
  return L.join("\n");
}

async function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);
  const asJson = !!args.json;

  const profile = loadJson(PROFILE_PATH, null);
  if (!profile) throw new Error(`canonical profile not found: ${PROFILE_PATH}`);
  const q = loadJson(QUEUE_PATH, { jobs: {} });

  // Select targets. When invoked directly, the first bare token is the job id
  // (parseArgs stores it as __command).
  const positional = args._[0] || args.id || (!args.top ? args.__command : null);
  let targets = [];
  if (positional) {
    const id = positional;
    const job = q.jobs[id];
    if (!job) throw new Error(`no job with id ${id}`);
    targets = [job];
  } else {
    const n = Number(args.top ?? 3);
    targets = Object.values(q.jobs)
      .filter((j) => ["discovered", "briefed", "enriched", "needs_enrichment"].includes(j.status))
      .sort((a, b) => b.score - a.score)
      .slice(0, n);
    if (!targets.length) {
      console.log("no un-briefed jobs in the queue — run: pipeline.mjs discover");
      return;
    }
  }

  // ---- ENRICH: description-less postings (LinkedIn guest cards, Workday CXS)
  // get their REAL posting text fetched at brief time, so requirements parse
  // from the actual JD instead of a bare title. Verified live: LinkedIn cards
  // previously briefed with 0 requirements.
  const { spawnSync } = await import("node:child_process");
  for (const j of targets) {
    if ((j.description ?? "").trim().length > 400) continue;
    if (!/^https?:\/\//.test(j.url ?? "")) continue;
    console.log(`  fetching full posting text: ${j.id}`);
    const r = spawnSync("python", [path.join(ROOT, "tools", "smart_fetch_page.py"), j.url], {
    windowsHide: true,
      encoding: "utf8", timeout: 300000,
    });
    const text = `${r.stdout || ""}`.trim();
    if (text.length > 400) {
      j.description = text.slice(0, 12000);
      const q2 = loadJson(QUEUE_PATH, { jobs: {} });
      if (q2.jobs[j.id]) { q2.jobs[j.id].description = j.description; saveQueue(q2); }
      console.log(`    fetched ${j.description.length} chars`);
    } else {
      console.log(`    fetch thin (${text.length} chars) — brief continues on title only`);
    }
  }

  const briefs = await runBriefEngine(
    targets.map((j) => ({
      id: j.id, company: j.company, title: j.title, url: j.url,
      description: j.description ?? "", score: j.score, matched: j.matched ?? [],
    })),
    profile,
  );

  fs.mkdirSync(BRIEFS_DIR, { recursive: true });
  const results = [];

  for (let i = 0; i < targets.length; i++) {
    const job = targets[i];
    const b = briefs[i];
    if (!b || b.error) {
      console.error(`\n✖ brief failed for ${job.id}: ${b?.error ?? "unknown error"}`);
      continue;
    }
    const briefPath = path.join(BRIEFS_DIR, `${job.id}.json`);
    fs.writeFileSync(briefPath, JSON.stringify(b, null, 2));

    job.status = "briefed";
    job.briefPath = path.relative(ROOT, briefPath);
    job.briefedAt = new Date().toISOString();
    job.recommendation = b.recommendation;
    results.push({ job, brief: b });

    if (asJson) {
      console.log(JSON.stringify(b, null, 2));
    } else {
      console.log("\n" + renderBrief(b, job));
    }
  }

  saveQueue(q);

  if (!asJson) {
    const summary = results.map((r) => `${r.job.id} (${r.brief.recommendation}, fit ${r.brief.fitScore}, ${r.brief.proposals.length} proposals)`);
    console.log(`\n✓ ${results.length} brief(s) written to ${path.relative(ROOT, BRIEFS_DIR)}/`);
    for (const s of summary) console.log(`    ${s}`);
  }
}

if (process.argv[1]?.endsWith("brief.mjs")) {
  main().catch((e) => { console.error(`\n✖ ${e.message}`); process.exit(1); });
}
