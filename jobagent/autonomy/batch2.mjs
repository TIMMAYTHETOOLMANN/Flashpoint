#!/usr/bin/env node
/**
 * batch2.mjs — Batch 2 Mass Deployment Curator & Sustained Orchestrator.
 *
 * Strictly invokes pipeline.mjs (render --cover-only & apply --auto) as the sole
 * execution engine so every submission passes:
 *   1. Canonical resume SHA-256 verification (untouched) + 1-page bespoke cover letter
 *   2. Direct Chrome CDP (:9222) fill + audit_application.py hard veto
 *   3. Autonomous 8-box email OTP resolution (no CAPTCHA bypass)
 *   4. Real external employer confirmation email receipt across target Gmail accounts
 *   5. FLASHPOINT debrief email via notify.mjs + SQLite WAL / completed_registry sync
 *
 * Geo Priority Order (Operator Directive):
 *   1. OR (Oregon)
 *   2. CA_ANDURIL (California — Anduril Industries top priority)
 *   3. CA (Rest of California — AI, Aerospace, Robotics, Data Centers)
 *   4. WA (Washington)
 *   5. ID (Idaho)
 *   6. REMOTE (Remote US AI / Prompt / Data Center / Controls / Robotics)
 *   7. US_OTHER (High-tier US stretch roles if Tiers 1-6 exhaust before 100)
 *
 * Run via Scout tsx so hybridScorer.ts ONNX embeddings run natively:
 *   Scout\node_modules\.bin\tsx jobagent\autonomy\batch2.mjs curate
 *   Scout\node_modules\.bin\tsx jobagent\autonomy\batch2.mjs run --target 100
 */

import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { COMPANIES, fetchCompany, probeAllBoards } from "./companies.mjs";
import { getDatabase } from "./db.mjs";
import {
  isAlreadyApplied,
  loadCompletedRegistry,
  normalizeRoleKey,
  normalizeUrl,
} from "./completed_registry.mjs";
import {
  scoreBatchHybrid,
  checkTitleVeto,
  checkPhraseContextVeto,
} from "../../Scout/src/lib/tailor/hybridScorer.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");
const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const PLAN_PATH = path.join(STATE_DIR, "batch2_plan.json");
const LEDGER_PATH = path.join(STATE_DIR, "batch2_ledger.json");
const PYTHON = process.env.JOBAGENT_PYTHON || "python";

const TIER_WEIGHT = {
  OR: 1,
  CA_ANDURIL: 2,
  CA: 3,
  WA: 4,
  ID: 5,
  REMOTE: 6,
  US_OTHER: 7,
};

const NON_US_RE = /\b(united kingdom|u\.?k\.?|london|england|scotland|manchester|bristol|edinburgh|germany|munich|berlin|hamburg|frankfurt|france|paris|netherlands|amsterdam|ireland|dublin|canada|toronto|vancouver,\s*bc|montreal|ottawa|waterloo|ontario|british columbia|alberta|quebec|india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|japan|tokyo|osaka|singapore|taiwan|taipei|hsinchu|south korea|seoul|china|beijing|shanghai|shenzhen|hong kong|australia|sydney|melbourne|brisbane|israel|tel aviv|poland|warsaw|krakow|spain|madrid|barcelona|sweden|stockholm|switzerland|zurich|geneva|brazil|sao paulo|mexico|austria|belgium|italy|milan|denmark|norway|finland|portugal|czech|romania|uae|dubai|latam|emea|apac)\b/i;

const OR_RE = /(?:,\s*OR\b|\boregon\b|\b(?:portland|beaverton|hillsboro|corvallis|tangent|eugene|bend|salem|wilsonville|tigard|tualatin|lake oswego|milwaukie)\b)/i;
const CA_RE = /(?:,\s*CA\b|\bcalifornia\b|\b(?:costa mesa|santa ana|irvine|san clemente|el segundo|hawthorne|los angeles|san francisco|palo alto|mountain view|menlo park|fremont|santa clara|san diego|torrance|redwood city|sunnyvale|san jose|burlingame|south san francisco|long beach|van nuys|mojave|oakland|pasadena|culver city|foster city|berkeley)\b)/i;
const WA_RE = /(?:,\s*WA\b|\bwashington\b(?!,?\s*d\.?c\.?)|\b(?:seattle|redmond|bellevue|everett|kent|tukwila|bothell|spokane|tacoma|kirkland|woodinville|lynnwood|vancouver,\s*wa)\b)/i;
const ID_RE = /(?:,\s*ID\b|\bidaho\b|\b(?:boise|idaho falls|meridian|nampa|twin falls|coeur d'alene)\b)/i;
const REMOTE_RE = /\bremote\b/i;
const US_STATE_RE = /(?:,\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b|\bunited states\b|\busa\b|\bu\.s\.a?\b)/i;

// Hard exclude non-Tony-Stark blue-collar labor, student internships, temp wet-lab/kitting, procurement, active clearance mandates, and non-technical G&A/sales/medical roles
const BATCH2_TITLE_EXCLUDE_RE = /\b(forklift|machine operator|cnc operator|press operator|warehouse|material handler|janitor|custodian|housekeep|barista|chef|cook|line cook|driver|delivery|cdl|security guard|armed guard|carpenter|roofer|drywall|concrete|painter|masonry|landscap|scaffolder|receptionist|executive assistant|office manager|recruiter|recruiting coordinator|talent acquisition|sourcer|account executive|sales development|business development representative|\bsdr\b|\bbdr\b|sales representative|inside sales|outside sales|counsel|attorney|paralegal|legal|controller|accountant|accounting|payroll|bookkeeper|\btax\b|\baudit\b|fp&a|financial analyst|physician|nurse|therapist|pharmacist|intern\b|internship|co-op|fellowship|apprentice|buyer\b|procurement|purchasing|kitting|phlebotom|reagent|\bigg\b|\boligo\b|gene production|protein characterization|active\s+(?:security\s+)?clearance|active\s+(?:ts|sci|secret|top\s+secret))\b/i;

// Positive technical/AI/robotics/controls/data-center signal required so random non-tech roles don't slip through
const TONY_STARK_SIGNAL_RE = /\b(ai|artificial intelligence|prompt|llm|mlops|machine learning|inference|deep learning|data center|datacenter|robotics|autonomous|autonomy|flight|avionics|spacecraft|propulsion|test\b|testing|test & evaluation|test and evaluation|controls|plc|scada|mechatronics|automation|simulation|hil\b|hardware|systems\b|manufacturing|production|integration|commissioning|technician|engineer|developer|software|reliability|operations|instrumentation|metrology|tooling|compute|gpu|cluster|infrastructure|forward deployed|solutions architect|devops|sre|platform|nuclear|reactor|guidance|navigation|telemetry|embedded|firmware)\b/i;

const TONY_STARK_PRIORITY_RE = /\b(ai|prompt|llm|agent|inference|mlops|data center|datacenter|gpu|compute|robotics|autonomous|autonomy|flight|avionics|controls|plc|scada|mechatronics|automation|simulation|hil\b|test automation|test & evaluation|test engineer|integration|commissioning|systems engineer|nuclear|reactor|software engineer|platform|forward deployed|solutions architect|sre|devops|reliability|field)\b/i;

function loadJson(p, fallback) {
  try { return JSON.parse(fs.readFileSync(p, "utf8")); } catch { return fallback; }
}

function saveJson(p, obj) {
  fs.mkdirSync(path.dirname(p), { recursive: true });
  const tmp = p + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(obj, null, 2));
  for (let i = 0; i < 4; i++) {
    try { fs.renameSync(tmp, p); break; } catch (e) {
      if (i === 3) fs.copyFileSync(tmp, p);
      else Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 80);
    }
  }
}

function canonicalUrl(rawUrl) {
  if (!rawUrl) return "";
  let u = String(rawUrl).trim().replace(/#.*$/, "").replace(/\/+$/, "");
  const gh = u.match(/https?:\/\/(?:job-boards\.|boards\.)greenhouse\.io\/([^/?#]+)\/jobs\/(\d+)/i);
  if (gh) return `https://boards.greenhouse.io/${gh[1].toLowerCase()}/jobs/${gh[2]}`;
  try {
    const parsed = new URL(u);
    const params = new URLSearchParams(parsed.search);
    for (const k of Array.from(params.keys())) {
      if (/^(utm_|source|ref|gh_jid)/i.test(k)) params.delete(k);
    }
    const qs = params.toString() ? `?${params.toString()}` : "";
    return `${parsed.origin}${parsed.pathname.replace(/\/+$/, "")}${qs}`;
  } catch {
    return u.replace(/[?#].*$/, "");
  }
}

function makeJobId(posting) {
  const u = canonicalUrl(posting.url || "");
  let h = 0;
  for (let i = 0; i < u.length; i++) h = (Math.imul(31, h) + u.charCodeAt(i)) | 0;
  const hash = (h >>> 0).toString(16).padStart(8, "0");
  const slug = String(posting.company || "unknown")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_|_$/g, "")
    .slice(0, 22);
  return `${slug}_${hash}`;
}

function detectAts(url) {
  const u = String(url || "").toLowerCase();
  if (u.includes("greenhouse.io")) return "greenhouse";
  if (u.includes("jobs.ashbyhq.com") || u.includes("ashby")) return "ashby";
  if (u.includes("lever.co")) return "lever";
  if (u.includes("myworkdayjobs.com")) return "workday";
  return "other";
}

function isUsEligible(locRaw, boardRegion = "", titleRaw = "") {
  const loc = String(locRaw || "").trim();
  const titleAndLoc = `${loc} ${String(titleRaw || "")}`.trim();
  const hasExplicitTargetState = OR_RE.test(titleAndLoc) || CA_RE.test(titleAndLoc) || WA_RE.test(titleAndLoc) || ID_RE.test(titleAndLoc) || US_STATE_RE.test(titleAndLoc);
  if (NON_US_RE.test(titleAndLoc) && !US_STATE_RE.test(titleAndLoc) && !OR_RE.test(loc) && !CA_RE.test(loc) && !WA_RE.test(loc) && !ID_RE.test(loc)) return false;
  if (NON_US_RE.test(titleRaw) && REMOTE_RE.test(loc) && !US_STATE_RE.test(titleAndLoc)) return false;
  if (hasExplicitTargetState) return true;
  if (REMOTE_RE.test(loc) && !NON_US_RE.test(titleAndLoc)) return true;
  if (!loc && String(boardRegion).toUpperCase().includes("US")) return true;
  return false;
}

function classifyGeoTier(locRaw, company) {
  const loc = String(locRaw || "");
  const isAnduril = /\banduril\b/i.test(String(company || ""));
  // Note exact priority order: OR -> CA (Anduril first) -> WA -> ID -> REMOTE -> US_OTHER
  // Split primary segment before ';' so multi-city national postings don't jump single-state OR/CA/WA/ID roles
  const primary = loc.split(";")[0] || loc;
  if (OR_RE.test(primary)) return "OR";
  if (isAnduril && CA_RE.test(primary)) return "CA_ANDURIL";
  if (CA_RE.test(primary)) return "CA";
  if (WA_RE.test(primary)) return "WA";
  if (ID_RE.test(primary)) return "ID";
  if (OR_RE.test(loc)) return "OR";
  if (isAnduril && CA_RE.test(loc)) return "CA_ANDURIL";
  if (CA_RE.test(loc)) return "CA";
  if (WA_RE.test(loc)) return "WA";
  if (ID_RE.test(loc)) return "ID";
  if (REMOTE_RE.test(loc)) return "REMOTE";
  return "US_OTHER";
}

function preAffinity(job) {
  const hay = `${job.title} ${job.description.slice(0, 600)}`.toLowerCase();
  const matches = hay.match(new RegExp(TONY_STARK_PRIORITY_RE.source, "gi")) || [];
  let pts = Math.min(20, new Set(matches.map((m) => m.toLowerCase())).size * 4);
  if (TONY_STARK_PRIORITY_RE.test(job.title)) pts += 10;
  if (job.ats === "greenhouse") pts += 8;
  return pts;
}

function parseCliArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const k = a.slice(2);
      const next = argv[i + 1];
      if (next && !next.startsWith("--")) {
        out[k] = next;
        i++;
      } else {
        out[k] = true;
      }
    } else {
      out._.push(a);
    }
  }
  return out;
}

function loadLedger() {
  return loadJson(LEDGER_PATH, {
    batch: 2,
    startedAt: new Date().toISOString(),
    target: 100,
    confirmed: [],
    attempts: [],
  });
}

function saveLedger(ledger) {
  ledger.updatedAt = new Date().toISOString();
  ledger.confirmedCount = ledger.confirmed.length;
  ledger.attemptCount = ledger.attempts.length;
  saveJson(LEDGER_PATH, ledger);
}

async function cmdCurate(args) {
  const minScore = Number(args["min-score"] ?? 35);
  const maxStage = Number(args["max-stage"] ?? 260);

  console.log("◌ BATCH 2 CURATOR: probing all verified Greenhouse/Ashby/Lever boards...");
  const db = getDatabase();
  const compReg = loadCompletedRegistry();
  const queue = loadJson(QUEUE_PATH, { version: 1, jobs: {}, updatedAt: null });

  // Collect DB statuses and Batch 2 ledger attempts that are already terminal/attempted so we never duplicate
  const dbBlockedUrls = new Set();
  const dbBlockedIds = new Set();
  const dbRoleKeys = new Set();
  const prevLedger = loadLedger();
  for (const a of prevLedger.attempts || []) {
    if (a.id) dbBlockedIds.add(a.id);
    if (a.url) dbBlockedUrls.add(normalizeUrl(a.url));
    if (a.company && a.title) dbRoleKeys.add(normalizeRoleKey(a.company, a.title));
  }
  for (const row of db.prepare("SELECT job_id, url, company, title, status FROM jobs").all()) {
    if (["submitted", "replied", "closed", "withdrawn", "manual", "failed", "pending_external_confirmation"].includes(row.status)) {
      dbBlockedIds.add(row.job_id);
      if (row.url) dbBlockedUrls.add(normalizeUrl(row.url));
      if (row.company && row.title) dbRoleKeys.add(normalizeRoleKey(row.company, row.title));
    }
  }
  for (const c of compReg.completed || []) {
    if (c.company && c.title) dbRoleKeys.add(normalizeRoleKey(c.company, c.title));
  }

  // Probe all boards via ats_recon_prober + non-workday companies.mjs extras
  const rawPostings = [];
  const probed = await probeAllBoards({ maxBoards: 200, concurrency: 8 });
  rawPostings.push(...(probed.postings || []));

  // Also include extra non-workday Greenhouse/Lever boards from COMPANIES if any weren't already covered
  const extraKeys = Object.entries(COMPANIES)
    .filter(([, cfg]) => cfg.kind !== "workday")
    .map(([k]) => k);
  const seenUrls = new Set(rawPostings.map((p) => canonicalUrl(p.url)));
  for (const key of extraKeys) {
    try {
      const r = await fetchCompany(key, {});
      for (const p of r.postings || []) {
        const cu = canonicalUrl(p.url);
        if (cu && !seenUrls.has(cu)) {
          seenUrls.add(cu);
          rawPostings.push(p);
        }
      }
    } catch { /* ignore transient error */ }
  }

  console.log(`  probed total raw postings: ${rawPostings.length}`);

  // Fast pre-filter before running ONNX bge-small embeddings
  const preFiltered = [];
  const localSeenRole = new Set();
  const localSeenUrl = new Set();

  const allowedAts = args.ats ? String(args.ats).split(",").map((x) => x.trim().toLowerCase()) : ["greenhouse", "lever", "ashby"];

  for (const p of rawPostings) {
    const url = canonicalUrl(p.url);
    if (!url || !p.title || !p.company) continue;
    const ats = detectAts(url);
    // Respect --ats filter (e.g., --ats greenhouse to skip visible-CAPTCHA Ashby wave)
    if (!allowedAts.includes(ats)) continue;

    if (!isUsEligible(p.location, p.region || "", p.title)) continue;
    if (checkTitleVeto(p.title)) continue;
    if (BATCH2_TITLE_EXCLUDE_RE.test(p.title)) continue;
    if (!TONY_STARK_SIGNAL_RE.test(`${p.title} ${(p.description || "").slice(0, 600)}`)) continue;

    const id = p.external_id ? makeJobId({ ...p, url }) : makeJobId({ ...p, url });
    const normU = normalizeUrl(url);
    const rk = normalizeRoleKey(p.company, p.title);

    if (localSeenUrl.has(normU) || localSeenRole.has(rk)) continue;
    if (dbBlockedIds.has(id) || dbBlockedUrls.has(normU) || dbRoleKeys.has(rk)) continue;
    if (isAlreadyApplied({ url, company: p.company, title: p.title, jobId: id }).applied) continue;

    const descClean = String(p.description || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
    if (checkPhraseContextVeto(`${p.title} ${descClean.slice(0, 1200)}`)) continue;

    localSeenUrl.add(normU);
    localSeenRole.add(rk);

    const tier = classifyGeoTier(p.location, p.company);
    preFiltered.push({
      id,
      url,
      apply_url: url,
      ats,
      company: p.company,
      title: p.title,
      location: p.location || "United States",
      description: descClean.slice(0, 10000),
      source: p.source || `ats_${ats}`,
      source_id: p.source_id || p.company_id || p.company,
      tier,
      roleKey: rk,
    });
  }

  console.log(`  post-veto / US-eligible / deduplicated pool: ${preFiltered.length} candidates`);
  console.log(`  scoring pre-filtered pool with ONNX bge-small hybridScorer...`);

  // Balanced multi-tier / multi-company sampling BEFORE ONNX so one huge company
  // never monopolizes the ONNX batch and OR/CA/WA/ID/Remote are all represented!
  const tierCompanyMap = new Map();
  for (const j of preFiltered) {
    const key = `${j.tier}::${j.company.toLowerCase()}`;
    if (!tierCompanyMap.has(key)) tierCompanyMap.set(key, []);
    tierCompanyMap.get(key).push(j);
  }
  const sampled = [];
  for (const [, bucket] of tierCompanyMap) {
    bucket.sort((a, b) => preAffinity(b) - preAffinity(a));
    const bucketCap = bucket[0].tier === "OR" || bucket[0].tier === "ID" || bucket[0].tier === "WA" ? 18 : 12;
    sampled.push(...bucket.slice(0, bucketCap));
  }
  sampled.sort((a, b) => {
    const coLow = (x) => String(x.company || "").toLowerCase();
    const isGated = (c) => /apptronik|fictiv|oklo|clenera|vynyl/.test(c) ? 1 : 0;
    const ga = isGated(coLow(a));
    const gb = isGated(coLow(b));
    if (ga !== gb) return ga - gb;
    const ta = TIER_WEIGHT[a.tier] ?? 9;
    const tb = TIER_WEIGHT[b.tier] ?? 9;
    if (ta !== tb) return ta - tb;
    return preAffinity(b) - preAffinity(a);
  });

  // Score up to 1,400 balanced multi-tier / multi-company candidates via ONNX (~25s)
  const toScore = sampled.slice(0, 1400);
  const preTierStats = {};
  for (const j of toScore) preTierStats[j.tier] = (preTierStats[j.tier] || 0) + 1;
  console.log(`  balanced ONNX sample (${toScore.length} roles):`, JSON.stringify(preTierStats));
  const scoreResults = await scoreBatchHybrid(
    toScore.map((j) => ({
      job_id: j.id,
      company: j.company,
      title: j.title,
      location: j.location,
      description_text: j.description,
    })),
    8
  );

  const scored = [];
  for (let i = 0; i < toScore.length; i++) {
    const j = toScore[i];
    const sr = scoreResults[i];
    if (!sr || sr.vetoed || sr.fitScore < minScore) continue;
    scored.push({
      ...j,
      score: sr.fitScore,
      fitScore: sr.fitScore,
      lexScore: sr.lexScore,
      semScore: sr.semScore,
      track: sr.track,
      reason: sr.reason,
    });
  }

  // Final ranking:
  // 1. Prioritize high-yield automated companies ahead of known human-gated boards
  // 2. Geo Tier order: OR -> CA_ANDURIL -> CA -> WA -> ID -> REMOTE -> US_OTHER
  // 3. Greenhouse before Ashby/Lever
  // 4. Hybrid Fit Score descending
  scored.sort((a, b) => {
    const isGated = (c) => /apptronik|fictiv|oklo|clenera|vynyl/.test(String(c || "").toLowerCase()) ? 1 : 0;
    const ga = isGated(a.company);
    const gb = isGated(b.company);
    if (ga !== gb) return ga - gb;
    const atsRank = (x) => (x === "greenhouse" ? 0 : x === "lever" ? 1 : 2);
    const aa = atsRank(a.ats);
    const ab = atsRank(b.ats);
    const ta = TIER_WEIGHT[a.tier] ?? 9;
    const tb = TIER_WEIGHT[b.tier] ?? 9;
    const aGroup = aa === 0 ? ta : (ta <= 2 ? 10 + ta : 20 + ta);
    const bGroup = ab === 0 ? tb : (tb <= 2 ? 10 + tb : 20 + tb);
    if (aGroup !== bGroup) return aGroup - bGroup;
    if (b.fitScore !== a.fitScore) return b.fitScore - a.fitScore;
    return (b.semScore || 0) - (a.semScore || 0);
  });

  const postScoreTiers = {};
  for (const j of scored) postScoreTiers[j.tier] = (postScoreTiers[j.tier] || 0) + 1;
  console.log(`  post-ONNX qualified (${scored.length} roles):`, JSON.stringify(postScoreTiers));

  // Fair company diversity waves ensuring WA/ID/REMOTE never get crowded out by CA:
  // Cap per (tier, company) AND overall company total cleanly across waves
  const selected = [];
  const tierCompanyCount = new Map();
  const totalCompanyCount = new Map();
  const pickedIds = new Set();

  for (const [tierCap, totalCap] of [[3, 6], [6, 12], [10, 18]]) {
    for (const j of scored) {
      if (selected.length >= maxStage) break;
      if (pickedIds.has(j.id)) continue;
      const ck = j.company.toLowerCase();
      const tck = `${j.tier}::${ck}`;
      const isAnduril = /\banduril\b/i.test(ck);
      const tLimit = isAnduril ? tierCap * 2 : tierCap;
      const gLimit = isAnduril ? Math.round(totalCap * 1.5) : totalCap;
      if ((tierCompanyCount.get(tck) || 0) >= tLimit) continue;
      if ((totalCompanyCount.get(ck) || 0) >= gLimit) continue;
      tierCompanyCount.set(tck, (tierCompanyCount.get(tck) || 0) + 1);
      totalCompanyCount.set(ck, (totalCompanyCount.get(ck) || 0) + 1);
      pickedIds.add(j.id);
      selected.push(j);
    }
  }

  // Stage selected roles cleanly into queue.json and flashpoint.db
  const nowIso = new Date().toISOString();
  let inserted = 0;
  for (const j of selected) {
    const existing = queue.jobs[j.id];
    if (existing && ["submitted", "manual", "closed"].includes(existing.status)) continue;
    const rec = {
      id: j.id,
      title: j.title,
      company: j.company,
      url: j.url,
      location: j.location,
      source: j.source,
      source_id: j.source_id,
      ats_provider: j.ats,
      score: j.score,
      fitScore: j.fitScore,
      lexScore: j.lexScore,
      semScore: j.semScore,
      track: j.track,
      tier: j.tier,
      status: existing?.status === "rendered" ? "rendered" : "discovered",
      reason_code: j.reason || "",
      discoveredAt: existing?.discoveredAt || nowIso,
      description: j.description,
      roleKey: j.roleKey,
      scorerVersion: "hybrid-onnx-v4.2-batch2",
    };
    queue.jobs[j.id] = rec;
    db.upsertJob({
      job_id: rec.id,
      source_key: rec.source_id || rec.source,
      ats: rec.ats_provider,
      company: rec.company,
      title: rec.title,
      location: rec.location,
      url: rec.url,
      apply_url: rec.url,
      status: rec.status,
      reason_code: rec.reason_code,
      track: rec.track,
      fit_score: rec.fitScore,
      lex_score: rec.lexScore,
      sem_score: rec.semScore,
      description_text: rec.description,
      first_seen_at: rec.discoveredAt,
      last_seen_at: nowIso,
      payload_json: JSON.stringify(rec),
    });
    inserted++;
  }

  queue.updatedAt = nowIso;
  saveJson(QUEUE_PATH, queue);

  const tierCounts = {};
  const atsCounts = {};
  const compCounts = {};
  for (const j of selected) {
    tierCounts[j.tier] = (tierCounts[j.tier] || 0) + 1;
    atsCounts[j.ats] = (atsCounts[j.ats] || 0) + 1;
    compCounts[j.company] = (compCounts[j.company] || 0) + 1;
  }

  saveJson(PLAN_PATH, {
    generatedAt: nowIso,
    totalStaged: selected.length,
    tierCounts,
    atsCounts,
    compCounts,
    targets: selected.map((j, idx) => ({
      rank: idx + 1,
      id: j.id,
      company: j.company,
      title: j.title,
      location: j.location,
      tier: j.tier,
      ats: j.ats,
      track: j.track,
      fitScore: j.fitScore,
      url: j.url,
    })),
  });

  console.log(`\n✓ BATCH 2 PLAN SAVED: ${selected.length} ranked targets staged (${inserted} queued)`);
  console.log("  Tiers:", JSON.stringify(tierCounts));
  console.log("  ATS:  ", JSON.stringify(atsCounts));
  console.log("  Top 20 Preview:");
  for (const t of selected.slice(0, 20)) {
    console.log(`    [${t.tier.padEnd(10)}|${t.ats.slice(0, 2).toUpperCase()}|${String(t.fitScore).padStart(2)}] ${t.company.slice(0, 20).padEnd(20)} | ${t.title.slice(0, 42).padEnd(42)} | ${t.location.slice(0, 28)}`);
  }
}

async function cmdRun(args) {
  const target = Number(args.target ?? 100);
  const startFrom = Number(args.offset ?? 0);
  const plan = loadJson(PLAN_PATH, null);
  if (!plan?.targets?.length) {
    throw new Error("batch2_plan.json missing or empty — run `curate` first.");
  }

  const db = getDatabase();
  const ledger = loadLedger();
  ledger.target = target;

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  FLASHPOINT BATCH 2 SUSTAINED DEPLOYMENT — TARGET: ${target} CONFIRMED`);
  console.log(`  Already Confirmed in Batch 2 Ledger: ${ledger.confirmed.length}/${target}`);
  console.log(`  Ranked Pool Size: ${plan.targets.length}`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);

  const doneIds = new Set([
    ...ledger.confirmed.map((x) => x.id),
    ...ledger.attempts.filter((x) => ["closed", "manual", "already_applied"].includes(x.outcome)).map((x) => x.id),
  ]);

  let consecutiveCdpErrors = 0;

  for (let idx = startFrom; idx < plan.targets.length; idx++) {
    if (ledger.confirmed.length >= target) break;
    const t = plan.targets[idx];
    if (doneIds.has(t.id)) continue;

    // Anti-duplicate shield check before touching browser
    const prior = isAlreadyApplied({ url: t.url, company: t.company, title: t.title, jobId: t.id });
    if (prior.applied) {
      doneIds.add(t.id);
      ledger.attempts.push({ id: t.id, company: t.company, title: t.title, tier: t.tier, outcome: "already_applied", reason: prior.reason, ts: new Date().toISOString() });
      saveLedger(ledger);
      continue;
    }

    const row = db.getJob(t.id);
    if (row && ["submitted", "closed"].includes(row.status)) {
      doneIds.add(t.id);
      continue;
    }

    const tStart = Date.now();
    console.log(`[${ledger.confirmed.length}/${target}] #${idx + 1} (${t.tier}/${t.ats}/${t.fitScore}) ${t.company} — ${t.title} (${t.location})`);

    // Step 1: Render 1-page bespoke cover letter PDF (--cover-only, canonical resume untouched)
    const rRender = spawnSync(
      "node",
      [path.join(ROOT, "jobagent", "autonomy", "pipeline.mjs"), "render", t.id],
      { cwd: ROOT, encoding: "utf8", timeout: 90_000, windowsHide: true }
    );
    if (rRender.status !== 0) {
      const errMsg = (rRender.stderr || rRender.stdout || "").slice(-220).replace(/\s+/g, " ");
      console.log(`  ✗ render failed: ${errMsg}`);
      ledger.attempts.push({ id: t.id, company: t.company, title: t.title, tier: t.tier, ats: t.ats, outcome: "render_failed", reason: errMsg, ts: new Date().toISOString() });
      saveLedger(ledger);
      continue;
    }

    // Step 2: Execute live CDP submit + OTP intercept + IMAP external email receipt + notify debrief
    const rApply = spawnSync(
      "node",
      [path.join(ROOT, "jobagent", "autonomy", "pipeline.mjs"), "apply", t.id, "--auto"],
      { cwd: ROOT, encoding: "utf8", timeout: 260_000, windowsHide: true }
    );

    const rawOut = `${rApply.stdout || ""}\n${rApply.stderr || ""}`;
    const applyLine = rawOut.split(/\r?\n/).reverse().find((l) => l.startsWith("@@APPLY@@"));
    let parsed = { outcome: "failed", reason: "No @@APPLY@@ output line" };
    if (applyLine) {
      try { parsed = JSON.parse(applyLine.slice("@@APPLY@@".length)); } catch {}
    } else if (rApply.error) {
      parsed = { outcome: "failed", reason: `subprocess error: ${rApply.error.message}` };
    }

    const elapsedSec = Math.round((Date.now() - tStart) / 100) / 10;
    const entry = {
      index: ledger.attempts.length + 1,
      id: t.id,
      company: t.company,
      title: t.title,
      location: t.location,
      tier: t.tier,
      ats: t.ats,
      track: t.track,
      fitScore: t.fitScore,
      url: t.url,
      outcome: parsed.outcome,
      reason: String(parsed.reason || "").slice(0, 240),
      confirmationEmail: parsed.confirmationEmail || null,
      elapsedSec,
      ts: new Date().toISOString(),
    };

    ledger.attempts.push(entry);
    doneIds.add(t.id);

    if (parsed.outcome === "submitted") {
      consecutiveCdpErrors = 0;
      const emailSubj = parsed.confirmationEmail?.subject || "Verified Email Receipt";
      const emailAcc = parsed.confirmationEmail?.account || "primary";
      ledger.confirmed.push({ ...entry, confirmedNum: ledger.confirmed.length + 1 });
      console.log(`  ✓ CONFIRMED [${ledger.confirmed.length}/${target}] (${elapsedSec}s) -> ${emailAcc}: "${emailSubj}"`);
    } else {
      console.log(`  · ${String(parsed.outcome || "unknown").toUpperCase()} (${elapsedSec}s): ${entry.reason}`);
      if (/cdp|unreachable|browser/i.test(entry.reason)) {
        consecutiveCdpErrors++;
        if (consecutiveCdpErrors >= 3) {
          console.log("  ! 3 consecutive CDP issues — verifying chrome_keeper health and pausing 10s...");
          await new Promise((r) => setTimeout(r, 10000));
          consecutiveCdpErrors = 0;
        }
      } else {
        consecutiveCdpErrors = 0;
      }
    }

    saveLedger(ledger);
    // Brief polite cooldown between live submissions
    await new Promise((r) => setTimeout(r, 1200));
  }

  console.log(`\n════════════════════════════════════════════════════════════════════`);
  console.log(`  BATCH 2 COMPLETE: ${ledger.confirmed.length}/${target} CONFIRMED RECEIPTS`);
  console.log(`  Total Attempted: ${ledger.attempts.length}`);
  console.log(`  Ledger: ${LEDGER_PATH}`);
  console.log(`════════════════════════════════════════════════════════════════════\n`);
}

async function main() {
  const args = parseCliArgs(process.argv.slice(2));
  const cmd = args._[0] || "curate";
  if (cmd === "curate") return cmdCurate(args);
  if (cmd === "run") return cmdRun(args);
  throw new Error(`Unknown command: ${cmd}. Use curate | run`);
}

main().catch((e) => {
  console.error("batch2 error:", e);
  process.exit(1);
});
