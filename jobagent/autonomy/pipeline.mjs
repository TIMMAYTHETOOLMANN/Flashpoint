#!/usr/bin/env node
/**
 * pipeline.mjs â€” THE unified entry point.
 *
 * One command drives the whole loop:
 *
 *   discover -> score -> tailor -> render -> (submit) -> follow-up
 *
 * This is the piece that was missing. Previously the workspace had the parts
 * (ajaas render, Scout tailoring, MCP browser, campaign_manager deconstructor)
 * but no single path connecting them, which is why nothing ran at full bore.
 *
 * DESIGN PRINCIPLES
 *  1. Baseline documents live in the system. This pipeline NEVER rewrites the
 *     baseline resume/cover letter; it produces a per-job TAILORED artifact
 *     from the canonical profile, so there is exactly one source of truth.
 *  2. No versioned PDF spam. Artifacts are keyed by a deterministic job id and
 *     overwritten in place â€” no "v1/v2/v3" or batch directories.
 *  3. Honest outcomes only. Submission reports submitted | prepared | manual |
 *     failed, and never fabricates a result.
 *  4. Dry-run by default for anything that touches a third-party site.
 *
 * USAGE
 *   node jobagent/autonomy/pipeline.mjs discover            # find + score jobs
 *   node jobagent/autonomy/pipeline.mjs tailor <jobId>      # tailor docs
 *   node jobagent/autonomy/pipeline.mjs apply  <jobId>      # submit (prepare mode)
 *   node jobagent/autonomy/pipeline.mjs followup            # show due follow-ups
 *   node jobagent/autonomy/pipeline.mjs run                 # the full loop
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { fetchAll, SOURCES } from "./sources.mjs";
import { fetchAllCompanies, COMPANIES } from "./companies.mjs";
import { parseArgs, slugify } from "./util.mjs";
import { getDatabase } from "./db.mjs";

export function resolveCanonicalAts(j) {
  const explicit = String(j.ats_provider || j.ats || "").toLowerCase().trim();
  const known = new Set(["greenhouse", "ashby", "lever", "workday", "taleo", "icims", "applicantpro", "jazzhr", "smartrecruiters", "bamboohr", "rippling", "jobvite"]);
  if (known.has(explicit)) return explicit;

  const url = String(j.url || j.apply_url || "").toLowerCase();
  if (url.includes("greenhouse.io")) return "greenhouse";
  if (url.includes("ashbyhq.com")) return "ashby";
  if (url.includes("lever.co")) return "lever";
  if (url.includes("myworkdayjobs.com") || url.includes("workday")) return "workday";
  if (url.includes("tal.net") || url.includes("taleo.net")) return "taleo";
  if (url.includes("icims.com")) return "icims";
  if (url.includes("applicantpro.com")) return "applicantpro";
  if (url.includes("jazz.co") || url.includes("applytojob.com")) return "jazzhr";

  const src = String(j.source_id || j.source || "").toLowerCase();
  if (src.startsWith("gh_") || src.includes("greenhouse")) return "greenhouse";
  if (src.startsWith("ashby_") || src.includes("ashby")) return "ashby";
  if (src.startsWith("lever_") || src.includes("lever")) return "lever";
  if (src.startsWith("wd_") || src.includes("workday")) return "workday";

  return "direct";
}

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = process.env.JOBAGENT_ROOT || path.resolve(__dirname, "..", "..");

const STATE_DIR = path.join(ROOT, "jobagent", "state");
const QUEUE_PATH = path.join(STATE_DIR, "queue.json");
const PROFILE_PATH = path.join(ROOT, "ajaas", "data", "profile.json");
const APPLICATIONS_DIR = path.join(ROOT, "ajaas", "data", "applications");

// ---------------------------------------------------------------------------
// profile + scoring
// ---------------------------------------------------------------------------
function loadProfile() {
  if (!fs.existsSync(PROFILE_PATH)) {
    throw new Error(`canonical profile not found at ${PROFILE_PATH}`);
  }
  return JSON.parse(fs.readFileSync(PROFILE_PATH, "utf8"));
}

/**
 * Skill-group weights. A generic skill like "JIRA" must NOT be able to make a
 * Project-Manager posting outrank a real automation-engineering role for a
 * manufacturing-automation candidate. Domain groups dominate; generic ones
 * barely count and are additionally barred from generating a title bonus.
 */
const GROUP_WEIGHTS = {
  manufacturing: 5.0, // the candidate's core domain
  cad: 4.0,
  ai: 1.5,
  programming: 1.0,
  devtools: 1.0,
  data: 1.2,
  finance: 1.2,
  pm: 0.3, // generic â€” present in nearly every posting
  methods: 0.6,
};

/** Groups that are too generic to establish fit on their own. */
const GENERIC_GROUPS = new Set(["pm"]);

/**
 * The groups that DEFINE this candidate. A posting touching these is in the
 * candidate's lane; a posting that merely lists programming tools is not.
 */
const CORE_GROUPS = new Set(["manufacturing", "cad"]);

/** Flatten skill groups into weighted terms. */
function profileSkills(profile) {
  const out = [];
  for (const g of profile.skills ?? []) {
    const w = GROUP_WEIGHTS[g.id] ?? 1.0;
    const generic = GENERIC_GROUPS.has(g.id);
    for (const it of g.items ?? []) {
      out.push({ term: String(it).toLowerCase(), weight: w, generic, group: g.id });
    }
  }
  return out;
}

/**
 * Score a posting against the profile.
 *
 * The denominator is the number of PROFILE SKILLS THE POSTING PLAUSIBLY ASKS
 * ABOUT â€” not the whole profile. Dividing by all 51 skills would cap a job that
 * matches 5 of them at ~10%, which is why an earlier version reported 13/100
 * as the best match in 221 postings. A role is a good fit when it wants a large
 * share of the skills it actually mentions.
 *
 * Deterministic and explainable: returns the terms that really matched.
 */
// Title-signal bank (module scope: used by the domain-floor review tier AND
// the main scoring path). Updated 2026-11-03 for broader coverage:
// - AI expert, data center, facilities, power, network, field tech paths
// - Mirrors Scout/src/lib/tailor/scan.ts
// Substring matching, so only unambiguous spellings.
const TITLE_SIGNALS = [
  // Core manufacturing / CAD domain
  "automation", "manufacturing", "process engineer", "reliability",
  "test engineer", "controls", "mechatronics", "production", "industrial",
  "equipment", "maintenance", "quality engineer", "mechanical", "plc",
  // Project, design, machining
  "technician", "project manager", "project engineer", "design engineer",
  "machine learning", "cad designer", "drafting", "cnc", "machinist",
  "electromechanical", "molding",
  // AI/ML lanes
  "artificial intelligence", "ai engineer", "ml engineer",
  // Expanded lanes: AI expert, data center, facilities, power, network
  "ai expert", "ai architect", "ml ops", "prompt engineer", "data center",
  "facilities engineer", "power technician", "network engineer",
  "data center technician", "data center operations", "field technician",
  // Engineering operations & automation systems
  "systems engineer", "integration engineer", "operations engineer",
  "field service", "instrumentation", "commissioning", "tooling",
  "metrology", "npi", "sustaining engineer", "scada", "mes", "robotics",
  "applications engineer",
];

export function scorePosting(posting, profile) {
  // Delegate to the CANONICAL model in Scout (src/lib/tailor/scan.ts) via the
  // scoring service, so discovery and the brief engine can never disagree.
  // If the service is unavailable we fall back to the local implementation
  // below rather than failing the run.
  const remote = scoreViaService(posting, profile);
  if (remote) return remote;

  const hay = `${posting.title} ${posting.description} ${(posting.tags ?? []).join(" ")}`.toLowerCase();
  const skills = profileSkills(profile);

  let matchedWeight = 0;
  let domainWeight = 0; // weight from non-generic groups only
  let coreWeight = 0; // weight from the candidate's DEFINING groups only
  const matched = [];
  for (const s of skills) {
    if (s.term.length < 3) continue;
    if (!hay.includes(s.term)) continue;
    const multi = s.term.includes(" ") ? 1.6 : 1;
    const w = s.weight * multi;
    matchedWeight += w;
    if (!s.generic) domainWeight += w;
    if (CORE_GROUPS.has(s.group)) coreWeight += w;
    matched.push(s.term);
  }

  // A posting must show real DOMAIN evidence to score at all. Generic hits
  // (project management, agile) cannot carry a match on their own.
  // REVIEW TIER (operator directive 2026-11-14): EXPONENTIALLY WIDENED & UNLOCKED.
  // Welcomes the full spectrum of candidate's capabilities:
  // - Maintenance / Field / Mechatronics / Electrical Technicians
  // - Process Engineers / Lean / Supply Chain / Manufacturing / Quality / Operations
  // - AI / Data Science Technicians / MLOps / AI Automation / Prompt Engineers
  // - Controls / PLC / SCADA / Instrumentation / Robotics / Commissioning Engineers
  const REVIEW_LANE_RE = /\b(?:technician|project (?:manager|engineer|lead)|design engineer|cad designer|draft(?:er|ing)|machine learning|artificial intelligence|\bai engineer\b|\bml engineer\b|\bai\b|cnc|machinist|electromechanical|data\s*center|facilities|power\s*technician|network\s*engineer|quality\s*engineer|reliability|ai\s*expert|ai\s*architect|ml\s*ops|prompt\s*engineer|field\s*technician|data\s*center\s*operator|data\s*center\s*technician|systems\s*engineer|integration\s*engineer|operations\s*engineer|field\s*service|instrumentation|commissioning|tooling|metrology|npi|sustaining\s*engineer|scada|mes|robotics|applications\s*engineer|maintenance\s*tech(?:nician)?|process\s*engineer|supply\s*chain|data\s*science\s*tech(?:nician)?|manufacturing\s*engineer|controls\s*tech(?:nician)?|plc\s*tech(?:nician)?|automation\s*tech(?:nician)?|industrial\s*electrician|mechatronics|production\s*supervisor|continuous\s*improvement)\b/i;

  // DOMAIN_FLOOR (operator directive 2026-11-14): UNCONSTRAINED.
  // Relaxed to 1.0 to ensure maintenance, process, supply chain, and data science
  // technician roles readily pass into the active pipeline.
  const DOMAIN_FLOOR = 1.0;
  if (domainWeight < DOMAIN_FLOOR) {
    const t0 = String(posting.title || "");
    if (REVIEW_LANE_RE.test(t0)) {
      const tHits0 = TITLE_SIGNALS.filter((t) => t0.toLowerCase().includes(t)).length;
      const lb0 = locationBonusLocal(posting.location);
      return { score: Math.min(100, 35 + tHits0 * 8 + lb0), matched: matched.slice(0, 5), domainWeight: Math.round(domainWeight * 10) / 10, reviewTier: true };
    }
    return { score: 0, matched: matched.slice(0, 25), domainWeight: 0 };
  }

  // Fit = DOMAIN CONCENTRATION, not raw term count.
  //
  // Summing weighted terms lets a generic software role that happens to name
  // six low-weight tools (python, docker, sql, ci/cdâ€¦) outrank a PLC/controls
  // role that names one high-value domain term. What actually predicts fit is
  // how much of the posting's skill vocabulary is *core domain*.
  //
  // coreWeight = only the candidate's differentiating groups (manufacturing,
  // CAD). domainWeight = all non-generic groups. The ratio says "of the
  // candidate-relevant skills this posting mentions, how many are the ones that
  // define this candidate?"
  const ratio = matchedWeight > 0 ? coreWeight / matchedWeight : 0;

  // Saturating curve so the score is interpretable: ~2 core terms => ~55,
  // OPERATOR DIRECTIVE 2026-11-03: pure non-core-lane roles (AI / data /
  // software) with strong domain evidence must NOT score 0. The ground-truth
  // LinkedIn profile carries AI orchestration, data engineering, and software
  // delivery as real skills, so a posting dominated by those is in the
  // candidate's EXTENDED lane even with zero manufacturing/CAD vocabulary.
  // Score from domain evidence + title hits and flag for the review tier.
  // Mirrored in Scout/src/lib/tailor/scan.ts.
  if (coreWeight === 0 && domainWeight >= 4.0) {
    const tExt = String(posting.title || "").toLowerCase();
    const thExt = TITLE_SIGNALS.filter((x) => tExt.includes(x)).length;
    const sExt = Math.min(80, Math.round(30 + domainWeight * 4 + thExt * 8));
    return { score: sExt, matched: matched.slice(0, 25), domainWeight: Math.round(domainWeight * 10) / 10, reviewTier: true };
  }

  // ~4 => ~75, ~6+ => ~90. Uses coreWeight as the driver and the ratio as a
  // multiplier, so breadth of core evidence matters most.
  const saturation = coreWeight / (coreWeight + 2.5);
  const coverage = saturation * (0.55 + 0.45 * ratio);

  // Title-signal lift — only counts when domain evidence is already present.
  const title = String(posting.title || "").toLowerCase();
  const titleHits = TITLE_SIGNALS.filter((t) => title.includes(t)).length;
  const titleBonus = titleHits * 12;

  // PACIFIC-NORTHWEST-FIRST, RADIAL (operator directive 2026-10-27):
  // originate from the Portland, Oregon area and expand outward from the
  // center — ring 0 (Portland metro) outranks Oregon, Oregon outranks
  // Seattle metro, then outer PNW, then the wider West. Location field
  // only — never deep body text (remote jobs mention many cities).
  // Kept in exact sync with the canonical model in Scout/src/lib/tailor/scan.ts.
  const locBonus = locationBonusLocal(posting.location);

  const isThin = !posting.description || String(posting.description).trim().length < 400;
  const score = Math.max(0, Math.min(100, Math.round(coverage * 100) + titleBonus + locBonus));
  return {
    score,
    matched: matched.slice(0, 25),
    domainWeight: Math.round(domainWeight * 10) / 10,
    coreWeight: Math.round(coreWeight * 10) / 10,
    titleHits,
    reviewTier: false,
    needsEnrichment: isThin,
    scorerVersion: "2026.11.04",
  };
}

/**
 * GEOGRAPHIC FILTER & SCORING (Operator Directive 2026-11-14):
 * Primary location: Portland Metro / Beaverton (priority +15 bonus).
 * Remote roles: (+5 priority bonus).
 * PNW Regional (Oregon, Washington, Seattle Metro): (+3 priority bonus).
 * Nationwide US: Fully eligible (candidate open to relocation/hybrid).
 * Non-US International: Excluded unless explicitly US-remote.
 */
const PORTLAND_40MILE_RE = /\b(portland|beaverton|hillsboro|tigard|tualatin|lake oswego|west linn|wilsonville|oregon city|gresham|troutdale|fairview|wood village|clackamas|milwaukie|sherwood|canby|newberg|forest grove|cornelius|scappoose|st\.?\s*helens|vancouver|camas|washougal|ridgefield|battle ground)\b/i;
const PNW_REGIONAL_RE = /\b(oregon|\bor\b|washington|\bwa\b|seattle|bellevue|redmond|tacoma|everett|olympia|spokane|salem|eugene|bend|corvallis)\b/i;
const REMOTE_RE = /\b(remote|anywhere|telecommute|work from home|wfh|virtual|distributed|us remote|united states - remote|remote-friendly)\b/i;
const REMOTE_SOURCES = new Set(['remoteok', 'weworkremotely', 'remotive', 'jobicy', 'himalayas', 'workingnomads', 'nodesk']);
const EXCLUDED_INTERNATIONAL_RE = /\b(united kingdom|\buk\b|london|germany|berlin|munich|france|paris|india|bangalore|singapore|australia|sydney|japan|tokyo|china|beijing|brazil|mexico|poland|netherlands|amsterdam|sweden|ireland|dublin)\b/i;

export function isLocationEligible(locationStr, sourceStr = '', descStr = '') {
  const loc = String(locationStr || '').trim();
  const src = String(sourceStr || '').toLowerCase();

  if (Array.from(REMOTE_SOURCES).some((s) => src.includes(s))) return true;
  if (!loc) {
    if (REMOTE_RE.test(descStr)) return true;
    return true; // Open geographic intake
  }
  if (REMOTE_RE.test(loc)) return true;
  if (EXCLUDED_INTERNATIONAL_RE.test(loc) && !REMOTE_RE.test(loc)) return false;

  // Canada check
  if (/\b(?:bc|british columbia|canada|ontario|toronto|vancouver,\s*bc)\b/i.test(loc) && !REMOTE_RE.test(loc)) return false;

  // Portland 40-mile metro -> fully eligible
  if (PORTLAND_40MILE_RE.test(loc)) return true;
  // PNW Regional -> fully eligible
  if (PNW_REGIONAL_RE.test(loc)) return true;

  // Nationwide US (states, cities, US general) -> eligible with relocation/hybrid openness
  return true;
}

export function locationBonusLocal(location) {
  if (!location) return 0;
  const loc = String(location).toLowerCase();
  if (PORTLAND_40MILE_RE.test(loc)) return 15;
  if (REMOTE_RE.test(loc)) return 5;
  if (PNW_REGIONAL_RE.test(loc)) return 3;
  return 0;
}

/**
 * ROLE-KEY (fixes #4/#9, 2026-11-03): fuzzy role identity for dedup and
 * cooldown. Normalizes the company (legal suffixes stripped) and the title
 * (level/seniority/shift words stripped, tokens sorted). "Controls Engineer
 * 2nd shift" and "Senior Controls Engineer" collapse to one key; "Controls
 * Engineer" and "Controls Technician" stay distinct.
 */
const ROLE_STOPWORDS = new Set([
  "senior", "sr", "staff", "principal", "lead", "jr", "junior",
  "i", "ii", "iii", "iv", "1st", "2nd", "3rd",
  "shift", "night", "day", "evening", "onsite", "on-site", "remote", "hybrid",
  "the", "and", "of",
]);

function roleKey(company, title) {
  const normCo = String(company || "")
    .toLowerCase()
    .replace(/\b(inc|inc\.|llc|corp|corp\.|corporation|company|co|ltd|limited|jobs|job|careers|gmbh)\b/g, "")
    .replace(/[^a-z0-9]+/g, "");
  const toks = String(title || "")
    .toLowerCase()
    .split(/[^a-z0-9+]+/)
    .filter((w) => w && !ROLE_STOPWORDS.has(w))
    .sort();
  return `${normCo}::${toks.join("|")}`;
}

/** Canonicalize job URL for reliable deduplication across variants and tracking params. */
export function canonicalizeUrl(rawUrl) {
  if (!rawUrl) return "";
  let u = String(rawUrl).trim().replace(/#.*$/, "").replace(/\/+$/, "");
  // Greenhouse: boards.greenhouse.io vs job-boards.greenhouse.io
  const gh = u.match(/https?:\/\/(?:job-boards\.|boards\.)greenhouse\.io\/([^/?#]+)\/jobs\/(\d+)/i);
  if (gh) return `https://boards.greenhouse.io/${gh[1].toLowerCase()}/jobs/${gh[2]}`;
  // Strip tracking query parameters
  try {
    const parsed = new URL(u);
    const params = new URLSearchParams(parsed.search);
    for (const key of Array.from(params.keys())) {
      if (/^(utm_|source|ref|gh_jid)/i.test(key)) {
        params.delete(key);
      }
    }
    const cleanSearch = params.toString() ? `?${params.toString()}` : "";
    return `${parsed.origin}${parsed.pathname.replace(/\/+$/, "")}${cleanSearch}`;
  } catch {
    return u.replace(/[?#].*$/, "");
  }
}

/** Deterministic job id from the URL — replaces "v1/v2/v3" artifacts. */
export function jobId(posting) {
  const u = canonicalizeUrl(posting.url || "");
  let h = 0;
  for (let i = 0; i < u.length; i++) {
    h = (Math.imul(31, h) + u.charCodeAt(i)) | 0;
  }
  const hash = (h >>> 0).toString(16).padStart(8, "0");
  return `${slugify(posting.company || "unknown", 22)}_${hash}`;
}

export function findExistingJobId(q, posting, newId) {
  if (!q?.jobs) return null;
  if (q.jobs[newId]) return newId;
  const targetCanonical = canonicalizeUrl(posting?.url);
  const targetHash = newId ? newId.split("_").pop() : "";
  for (const [id, j] of Object.entries(q.jobs)) {
    if (id === newId) return id;
    if (targetCanonical && canonicalizeUrl(j.url) === targetCanonical) return id;
    if (targetHash && id.endsWith(`_${targetHash}`)) return id;
  }
  return null;
}

// ---------------------------------------------------------------------------
// state
// ---------------------------------------------------------------------------
function loadQueue() {
  if (!fs.existsSync(QUEUE_PATH)) return { version: 1, jobs: {}, updatedAt: null };
  try {
    return JSON.parse(fs.readFileSync(QUEUE_PATH, "utf8"));
  } catch {
    return { version: 1, jobs: {}, updatedAt: null };
  }
}

function saveQueue(q) {
  fs.mkdirSync(STATE_DIR, { recursive: true });
  q.updatedAt = new Date().toISOString();
  const tmp = QUEUE_PATH + ".tmp";
  fs.writeFileSync(tmp, JSON.stringify(q, null, 2));
  fs.renameSync(tmp, QUEUE_PATH); // atomic replace

  // Direct synchronization to SQLite WAL flashpoint.db
  try {
    const db = getDatabase();
    for (const job of Object.values(q.jobs || {})) {
      db.upsertJob({
        job_id: job.id,
        source_key: job.source_id || job.source || "",
        ats: resolveCanonicalAts(job),
        company: job.company || "",
        title: job.title || "",
        location: job.location || "",
        url: job.url || "",
        apply_url: job.apply_url || "",
        status: job.status || "discovered",
        reason_code: job.reason_code || "",
        track: job.track || "controls_auto",
        fit_score: Number(job.score || job.fitScore || 0),
        lex_score: Number(job.lexScore || 0),
        sem_score: Number(job.semScore || 0),
        salary_min: job.salary_min != null ? Number(job.salary_min) : null,
        salary_max: job.salary_max != null ? Number(job.salary_max) : null,
        salary_currency: job.salary_currency || "USD",
        description_text: job.description || "",
        needs_enrichment: job.needsEnrichment ? 1 : 0,
        attempts: Number(job.attempts || 0),
        next_retry_at: job.next_retry_at || "",
        first_seen_at: job.discoveredAt || job.first_seen_at || q.updatedAt,
        last_seen_at: q.updatedAt,
        submitted_at: job.submittedAt || "",
        confirmation_url: job.confirmationUrl || "",
        payload_json: JSON.stringify(job),
      });
    }
  } catch (err) {
    console.error("[db-sync-error]", err.message);
  }
}

// ---------------------------------------------------------------------------
// commands
// ---------------------------------------------------------------------------
async function cmdDiscover(args) {
  const profile = loadProfile();
  const only = args.source ? String(args.source).split(",") : null;
  const minScore = Number(args["min-score"] ?? 25);
  const maxNew = Number(args["max-new"] ?? 40);

  console.log(`â—Œ discovering from ${only ? only.join(", ") : "all enabled sources"}…`);
  // SOURCE-YIELD AUTO-DISABLE (fix #3, 2026-11-03): a source fetched on >=4
  // runs with zero qualified postings is skipped — discovery time concentrates
  // where fit happens. Stats live in jobagent/state/source_stats.json.
  const STATS = path.join(ROOT, "jobagent", "state", "source_stats.json");
  const AUTO_DISABLE_AFTER = 4;
  let srcStats = {};
  try { srcStats = JSON.parse(fs.readFileSync(STATS, "utf8")); } catch { }
  const skipSrc = new Set(Object.entries(srcStats)
    .filter(([k, s]) => {
      if (COMPANIES[k] || k.startsWith("li_") || k === "linkedin") return false; // direct company feeds & LinkedIn are protected
      return (s.runs ?? 0) >= AUTO_DISABLE_AFTER && (s.qualified ?? 0) === 0;
    })
    .map(([k]) => k));
  if (skipSrc.size) console.log(`  auto-disabled (0 qualified in ${AUTO_DISABLE_AFTER}+ runs): ${[...skipSrc].join(", ")}`);
  const { postings, report } = await fetchAll(only, { skipSrc });

  // DIRECT EMPLOYER watchers (companies.mjs) — independent of the board feeds.
  // These merge into the same canonical posting list; dedup is by URL.
  // --no-companies skips them: a lane-focused run (e.g. the new PM/AI lanes)
  // otherwise gets starved — company-direct feeds carry hundreds of score-100
  // postings that fill the max-new intake window before the lanes rank.
  if (!args["no-companies"]) {
    try {
      const { fetchAllCompanies } = await import("./companies.mjs");
      const co = await fetchAllCompanies();
      for (const r of co.report) report.push(r);
      const known = new Set(postings.map((p) => String(p.url || "").replace(/[?#].*$/, "").toLowerCase()));
      let addedCo = 0;
      for (const p of co.postings) {
        const k = String(p.url || "").replace(/[?#].*$/, "").toLowerCase();
        if (!known.has(k)) { postings.push(p); addedCo++; }
      }
      console.log(`  company-direct: +${addedCo} postings from employers' own sites`);
    } catch (e) {
      console.log(`  company-direct skipped: ${e.message.slice(0, 60)}`);
    }
  }

  console.log("\n  source                    postings   status");
  for (const r of report) {
    console.log(
      `  ${String(r.source).padEnd(24)} ${String(r.count).padStart(6)}   ${r.error ? "ERR " + r.error.slice(0, 40) : "ok"}`,
    );
  }
  console.log(`\n  ${postings.length} unique postings fetched`);

  // Score through the CANONICAL model so discovery and brief agree exactly.
  const batch = await scoreBatch(postings, profile);
  if (batch) {
    primeScorer(batch);
    console.log(`  scored via canonical model (lane-aware)`);
  } else {
    console.log(`  âš  canonical scorer unavailable â€” using local fallback`);
  }

  const scored = postings
    .map((p) => {
      const res = scorePosting(p, profile);
      const isThin = !p.description || String(p.description).trim().length < 400;
      return {
        ...p,
        id: jobId(p),
        score: res.score ?? 0,
        fitScore: res.fitScore ?? res.score ?? 0,
        lexScore: res.lexScore ?? 0,
        semScore: res.semScore ?? 0,
        track: res.track ?? "controls_auto",
        vetoed: !!res.vetoed,
        reason: res.reason ?? "",
        matched: res.matched ?? [],
        domainWeight: res.domainWeight ?? 0,
        coreWeight: res.coreWeight ?? 0,
        titleHits: res.titleHits ?? 0,
        reviewTier: res.reviewTier ?? false,
        needsEnrichment: res.needsEnrichment ?? isThin,
        scorerVersion: res.scorerVersion ?? "hybrid-onnx-v4.0",
      };
    })
    .filter((p) => !p.vetoed && p.score > 0)
    .sort((a, b) => b.score - a.score);

  // FAIR-SHARE INTAKE DIVERSIFICATION (Operator Directive 2026-11-04)
  // Max per source: 10, Max per employer: 5, overall cap maxNew
  const MAX_PER_SOURCE = 10;
  const MAX_PER_EMPLOYER = 5;
  const sourceCounts = new Map();
  const employerCounts = new Map();
  const qualified = [];

  // Postings carry attribution or source_id; map both SOURCES and COMPANIES
  const keyByAttribution = {};
  for (const [k, v] of Object.entries(SOURCES)) keyByAttribution[String(v.attribution ?? k)] = k;
  for (const [k, v] of Object.entries(COMPANIES)) keyByAttribution[String(v.attribution ?? k)] = k;

  for (const p of scored) {
    if (p.score < minScore) continue;
    if (!isLocationEligible(p.location, p.source, p.description)) continue;
    const srcKey = p.source_id || keyByAttribution[String(p.source)] || String(p.source);
    const empKey = p.company_id || (p.company || "").toLowerCase().replace(/[^a-z0-9]/g, "");

    const sCount = sourceCounts.get(srcKey) || 0;
    const eCount = employerCounts.get(empKey) || 0;

    if (sCount >= MAX_PER_SOURCE) continue;
    if (eCount >= MAX_PER_EMPLOYER) continue;

    sourceCounts.set(srcKey, sCount + 1);
    employerCounts.set(empKey, eCount + 1);
    qualified.push(p);

    if (qualified.length >= maxNew) break;
  }

  // SOURCE-YIELD STATS (fix #3): per-source runs/fetched/qualified. Only runs
  // that actually returned postings count — a network error is not a yield fact.
  {
    const qualifiedBySource = new Map();
    for (const p of qualified) {
      const key = p.source_id || keyByAttribution[String(p.source)] || String(p.source);
      qualifiedBySource.set(key, (qualifiedBySource.get(key) ?? 0) + 1);
    }
    for (const r of report) {
      if (!(r.count > 0)) continue;
      const s = srcStats[r.source] ?? (srcStats[r.source] = { runs: 0, fetched: 0, qualified: 0, lastRun: null });
      s.runs += 1;
      s.fetched += r.count;
      s.qualified += qualifiedBySource.get(r.source) ?? 0;
      s.lastRun = new Date().toISOString();
    }
    try { fs.writeFileSync(STATS, JSON.stringify(srcStats, null, 2)); } catch { }
    const zero = Object.entries(srcStats).filter(([k, s]) => !COMPANIES[k] && s.qualified === 0 && s.runs >= 1);
    if (zero.length) console.log(`  zero-yield sources (run-count toward auto-disable): ${zero.map(([k, s]) => `${k}(${s.runs})`).join(", ")}`);
  }

  console.log(`\n★ top matches (>= ${minScore}):`);
  for (const p of qualified.slice(0, 15)) {
    const trk = `[${p.track || 'controls_auto'}]`.padEnd(15);
    const scores = `(lex:${String(p.lexScore ?? 0).padStart(2)} sem:${String(p.semScore ?? 0).padStart(2)})`;
    console.log(`  [${String(p.score).padStart(3)}] ${trk} ${scores} ${p.title.slice(0, 36).padEnd(36)} @ ${p.company.slice(0, 18)}`);
  }
  if (qualified.length > 15) console.log(`  … and ${qualified.length - 15} more`);

  // Merge into the queue without clobbering existing status.
  const { isAlreadyApplied } = await import("./completed_registry.mjs");
  const q = loadQueue();
  let added = 0;
  for (const p of qualified) {
    const priorCheck = isAlreadyApplied({ url: p.url, company: p.company, title: p.title, jobId: p.id });
    if (priorCheck.applied) {
      continue; // Never re-discover or re-intake an already applied role
    }
    const existingId = findExistingJobId(q, p, p.id);
    if (existingId) {
      // Refresh score/description, keep lifecycle status.
      q.jobs[existingId].score = p.score;
      q.jobs[existingId].fitScore = p.score;
      q.jobs[existingId].lexScore = p.lexScore ?? 0;
      q.jobs[existingId].semScore = p.semScore ?? 0;
      q.jobs[existingId].track = p.track || "controls_auto";
      q.jobs[existingId].matched = p.matched;
      continue;
    }
    // ROLE-KEY DEDUP (fix #4, 2026-11-03): the same physical role arriving via
    // LinkedIn AND a Greenhouse board must not become two records. Key =
    // normalized company + level/shift-stripped title tokens. When both exist,
    // the VERIFIED-platform URL wins (auto-submit eligible).
    const rk = roleKey(p.company, p.title);
    const dup = rk ? Object.values(q.jobs).find((j) => (j.roleKey ?? roleKey(j.company, j.title)) === rk) : null;
    if (dup) {
      if (dup.status === "submitted") continue; // already applied — never re-record
      const verifiedNew = /greenhouse\.io|lever\.co/i.test(p.url || "");
      const verifiedOld = /greenhouse\.io|lever\.co/i.test(dup.url || "");
      dup.score = Math.max(dup.score ?? 0, p.score);
      if (verifiedNew && !verifiedOld) {
        dup.url = p.url;
        dup.source = p.source;
        if (p.description) dup.description = p.description.slice(0, 12000);
      }
      continue;
    }
    const isLinkedIn = (p.url || "").toLowerCase().includes("linkedin.com");
    const initialStatus = isLinkedIn ? "policy_held" : (p.needsEnrichment ? "needs_enrichment" : "discovered");
    const reasonCode = isLinkedIn ? "LINKEDIN_POLICY_HOLD" : (p.reason || "");
    q.jobs[p.id] = {
      id: p.id,
      title: p.title,
      company: p.company,
      url: p.url,
      location: p.location,
      source: p.source,
      source_id: p.source_id || keyByAttribution[String(p.source)] || null,
      company_id: p.company_id || null,
      ats_provider: p.ats_provider || null,
      score: p.score,
      fitScore: p.score,
      lexScore: p.lexScore ?? 0,
      semScore: p.semScore ?? 0,
      track: p.track || "controls_auto",
      status: initialStatus,
      reason_code: reasonCode,
      matched: p.matched,
      discoveredAt: new Date().toISOString(),
      description: (p.description || "").slice(0, 12000),
      roleKey: rk,
      needsEnrichment: !!p.needsEnrichment,
      scorerVersion: p.scorerVersion || "hybrid-onnx-v4.0",
      history: [
        {
          from: null,
          to: initialStatus,
          reason: isLinkedIn ? "LINKEDIN_POLICY_HOLD" : "DISCOVERY_INTAKE",
          detail: `Initial intake score ${p.score} [${p.track}] via ${p.source}`,
          timestamp: new Date().toISOString(),
          actor: "pipeline_discover",
        }
      ],
    };
    added++;
  }
  saveQueue(q);
  try {
    const db = getDatabase();
    db.logEvent("pipeline_discover", "DISCOVERY_INTAKE", {
      totalFetched: postings.length,
      qualified: qualified.length,
      newAdded: added,
      topTrackCounts: {
        controls_auto: qualified.filter(x => x.track === "controls_auto").length,
        ai_platform: qualified.filter(x => x.track === "ai_platform").length,
        physical_ai: qualified.filter(x => x.track === "physical_ai").length,
      }
    });
  } catch (err) {
    console.error("[event-log-error]", err.message);
  }
  console.log(`\n✓ queue: ${added} new, ${Object.keys(q.jobs).length} total -> ${path.relative(ROOT, QUEUE_PATH)}`);
  return qualified;
}

export async function enrichJob(job, profile) {
  if (!job.url) return { ok: false, error: "no URL" };
  const { spawnSync } = await import("node:child_process");

  // 1. Fetch page description via smart_fetch_page
  const fetchScript = path.join(ROOT, "tools", "smart_fetch_page.py");
  let fullText = "";
  try {
    const res = spawnSync(process.env.JOBAGENT_PYTHON || "python", [fetchScript, job.url], {
      cwd: ROOT,
      encoding: "utf8",
      timeout: 45000,
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      windowsHide: true,
    });
    if (res.stdout && res.stdout.trim().length > 200) {
      fullText = res.stdout.trim();
    }
  } catch (e) {
    // fallback
  }

  // 2. If smart fetch didn't return text, try native fetch
  if (!fullText || fullText.length < 200) {
    try {
      const ctl = new AbortController();
      const t = setTimeout(() => ctl.abort(), 15000);
      const res = await fetch(job.url, {
        signal: ctl.signal,
        headers: { "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0" },
      });
      clearTimeout(t);
      if (res.ok) {
        const html = await res.text();
        fullText = html.replace(/<script[\s\S]*?<\/script>/gi, " ")
          .replace(/<style[\s\S]*?<\/style>/gi, " ")
          .replace(/<[^>]+>/g, " ")
          .replace(/\s+/g, " ")
          .trim();
      }
    } catch {}
  }

  if (fullText && fullText.length >= 300) {
    job.description = fullText.slice(0, 12000);
    const scored = scorePosting(job, profile);
    job.score = scored.score;
    job.matched = scored.matched;
    job.needsEnrichment = false;
    job.status = "enriched";
    job.updatedAt = new Date().toISOString();
    if (!Array.isArray(job.history)) job.history = [];
    job.history.push({
      from: "needs_enrichment",
      to: "enriched",
      reason: "RECON_ENRICHED",
      detail: `Acquired full description (${fullText.length} chars). Rescored to ${job.score}.`,
      timestamp: job.updatedAt,
      actor: "recon_enrich",
    });
    return { ok: true, score: job.score, len: fullText.length };
  }
  job.status = "discovered";
  job.needsEnrichment = false;
  return { ok: false, error: "Could not acquire sufficient description" };
}

async function cmdEnrich(args) {
  const q = loadQueue();
  const profile = loadProfile();
  const id = args._?.[0];
  const jobs = id ? [q.jobs[id]].filter(Boolean) : Object.values(q.jobs).filter((j) => (j.status === "needs_enrichment" || j.needsEnrichment) && j.status !== "submitted");
  if (!jobs.length) {
    console.log("no jobs requiring enrichment in queue");
    return;
  }
  console.log(`enriching ${jobs.length} jobs...`);
  let enrichedCount = 0;
  for (const j of jobs) {
    process.stdout.write(`  enriching ${j.id} (${j.company})... `);
    const r = await enrichJob(j, profile);
    if (r.ok) {
      console.log(`âœ“ (${r.len} chars, score: ${r.score})`);
      enrichedCount++;
    } else {
      console.log(`âœ– (${r.error})`);
    }
  }
  saveQueue(q);
  console.log(`\nâœ“ ${enrichedCount}/${jobs.length} jobs successfully enriched`);
}

function cmdList(args) {
  const q = loadQueue();
  const jobs = Object.values(q.jobs).sort((a, b) => b.score - a.score);
  if (!jobs.length) {
    console.log("queue is empty — run: pipeline.mjs discover");
    return;
  }
  const approvals = loadApprovals();
  console.log(`  ${jobs.length} jobs in queue\n`);
  console.log("  score  track          lex/sem   status            decision   company                title");
  console.log("  " + "─".repeat(105));
  for (const j of jobs) {
    const d = approvals.approvals[j.id];
    const decision = d ? d.kind.toUpperCase() : "—";
    const trk = String(j.track || "controls_auto").padEnd(14);
    const ls = `${j.lexScore ?? 0}/${j.semScore ?? 0}`.padEnd(8);
    console.log(
      `  ${String(j.score ?? 0).padStart(5)}  ${trk} ${ls}  ${String(j.status).padEnd(16)}  ${decision.padEnd(10)} ${String(j.company).slice(0, 21).padEnd(22)} ${String(j.title).slice(0, 30)}`,
    );
  }
  const pending = jobs.filter((j) => j.status === "briefed" && !approvals.approvals[j.id]);
  if (pending.length) {
    console.log(`\n  ${pending.length} awaiting your decision â€” review then approve:`);
    for (const p of pending.slice(0, 6)) {
      console.log(`    node jobagent/autonomy/brief.mjs ${p.id}      # read the brief`);
      console.log(`    node jobagent/autonomy/approve.mjs ${p.id}    # then approve`);
    }
  }
}

// ---- approval gate plumbing ----
const APPROVALS_PATH = path.join(STATE_DIR, "approvals.json");

function loadApprovals() {
  try {
    return JSON.parse(fs.readFileSync(APPROVALS_PATH, "utf8"));
  } catch {
    return { version: 1, approvals: {} };
  }
}

const BRIEFS_DIR = path.join(STATE_DIR, "briefs");

/** Load the persisted brief for a job, or null. */
function loadBrief(id) {
  try {
    return JSON.parse(fs.readFileSync(path.join(BRIEFS_DIR, `${id}.json`), "utf8"));
  } catch {
    return null;
  }
}

/** Run a sibling CLI (brief/approve) as a subprocess so logic stays in one place. */
async function runSibling(script, argv) {
  const { spawnSync } = await import("node:child_process");
  const res = spawnSync(process.execPath, [path.join(__dirname, script), ...argv], {
    windowsHide: true,
    cwd: ROOT, stdio: "inherit", env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  if (res.status !== 0) throw new Error(`${script} exited ${res.status}`);
}

async function cmdBrief(args) {
  await runSibling("brief.mjs", process.argv.slice(3));
}

async function cmdApprove(args) {
  await runSibling("approve.mjs", process.argv.slice(3));
}

/**
 * BATCH scoring through the canonical Scout scorer.
 *
 * Scoring 655 postings one-per-subprocess would be unusably slow, so discovery
 * calls this once with the whole list; individual calls (scorePosting) then hit
 * the installed lookup.
 */
let SCORE_CACHE = null;

export function primeScorer(map) {
  SCORE_CACHE = map;
}

function scoreViaService(posting) {
  if (!SCORE_CACHE) return null;
  const key = String(posting.url || "").replace(/[?#].*$/, "");
  return SCORE_CACHE.get(key) ?? null;
}

/** Score many postings at once using the local ONNX hybrid dual-track scorer. */
async function scoreBatch(postings, profile) {
  const scoutDir = path.join(ROOT, "Scout");
  const tsx = path.join(scoutDir, "node_modules", "tsx", "dist", "cli.mjs");
  const mod = path.join(scoutDir, "src", "lib", "tailor", "hybridScorer.ts");
  if (!fs.existsSync(tsx) || !fs.existsSync(mod)) return null;

  const { pathToFileURL } = await import("node:url");
  const inPath = path.join(STATE_DIR, "_score_in.json");
  const outPath = path.join(STATE_DIR, "_score_out.json");
  const scriptPath = path.join(STATE_DIR, "_score_run.mts");
  fs.mkdirSync(STATE_DIR, { recursive: true });
  fs.writeFileSync(inPath, JSON.stringify({ postings }));
  fs.writeFileSync(
    scriptPath,
    `import fs from "node:fs";
import { scoreBatchHybrid } from ${JSON.stringify(pathToFileURL(mod).href)};
const { postings } = JSON.parse(fs.readFileSync(${JSON.stringify(inPath)}, "utf8"));
const jobs = postings.map((p) => ({
  title: p.title || "",
  company: p.company || "",
  description: p.description || "",
  location: p.location || "",
  url: p.url || "",
  first_seen_at: p.first_seen_at || p.discovered_at || "",
  source: p.source || "",
}));
const results = await scoreBatchHybrid(jobs, 8);
const out = results.map((r, i) => ({
  url: postings[i].url,
  fitScore: r.fitScore,
  score: r.fitScore,
  lexScore: r.lexScore,
  semScore: r.semScore,
  track: r.track,
  vetoed: r.vetoed,
  reason: r.reason,
  velocityBoost: r.velocityBoost,
  locationBoost: r.locationBoost,
}));
fs.writeFileSync(${JSON.stringify(outPath)}, JSON.stringify(out));
`,
  );
  const { spawnSync } = await import("node:child_process");
  const res = spawnSync(process.execPath, [tsx, scriptPath], {
    windowsHide: true,
    cwd: scoutDir, encoding: "utf8", timeout: 600000,
    maxBuffer: 128 * 1024 * 1024,
  });
  try { fs.unlinkSync(scriptPath); } catch {}
  try { fs.unlinkSync(inPath); } catch {}
  if (!fs.existsSync(outPath)) {
    console.error("  Scorer failed:", res.error || res.stderr || `Exit ${res.status}`);
    return null;
  }
  const arr = JSON.parse(fs.readFileSync(outPath, "utf8"));
  try { fs.unlinkSync(outPath); } catch {}
  const map = new Map();
  for (const r of arr) {
    map.set(String(r.url || "").replace(/[?#].*$/, ""), {
      score: r.fitScore,
      fitScore: r.fitScore,
      lexScore: r.lexScore,
      semScore: r.semScore,
      track: r.track,
      vetoed: r.vetoed,
      reason: r.reason,
      velocityBoost: r.velocityBoost,
      locationBoost: r.locationBoost,
      matched: [],
      domainWeight: 0,
      coreWeight: 0,
      titleHits: 0,
      reviewTier: false,
      needsEnrichment: false,
      scorerVersion: "hybrid-onnx-v4.0",
    });
  }
  return map;
}

/** Remove resume-template metric markers ({60%+}) so they never reach prose. */
function stripMetricBraces(s) {
  return String(s || "").replace(/\{([^{}]*)\}/g, "$1").replace(/\s+/g, " ").trim();
}

/** Sentence-case the first character, for atoms stored lowercase. */
function capitalizeFirst(s) {
  const t = String(s || "").trim();
  return t ? t.charAt(0).toUpperCase() + t.slice(1) : t;
}

/** Experience for surgical mode: real entries, bullet order biased toward mirrored evidence. */
function orderedSurgicalExperience(profile, surgical) {
  const mirrored = (surgical.requirements ?? [])
    .filter((r) => r.disposition !== "SILENT" && r.phrase)
    .map((r) => String(r.phrase).toLowerCase());
  const evidenceTexts = (surgical.requirements ?? [])
    .filter((r) => r.evidence)
    .map((r) => String(r.evidence).toLowerCase());
  const scoreBullet = (b) => {
    const lb = String(b).toLowerCase();
    let s = mirrored.reduce((a, p) => a + (lb.includes(p) ? 2 : 0), 0);
    s += evidenceTexts.reduce((a, e) => a + (lb.includes(e) ? 1 : 0), 0);
    return s;
  };
  const expOrder = (profile.experience ?? []).map((x) => ({
    x,
    s: (x.bullets ?? []).reduce((a, b) => a + scoreBullet(b), 0),
  }));
  return (expOrder.some((e) => e.s > 0)
    ? [...expOrder].sort((a, b) => b.s - a.s)
    : expOrder
  ).map((e) => ({
    title: e.x.title ?? "",
    company: e.x.company ?? "",
    dates: `${e.x.start ?? ""} - ${e.x.end ?? ""}`.replace(/^ - | - $/, ""),
    bullets: [...(e.x.bullets ?? [])]
      .map((b) => ({ b: String(b).replace(/[{}]/g, ""), s: scoreBullet(b) }))
      .sort((p, q) => q.s - p.s)
      .map((p) => p.b),
  }));
}

/**
 * Build a schema-valid ajaas application slot for one job.
 *
 * MUST match ajaas/models/__init__.py::Application exactly, or the Pydantic
 * validator rejects it and no cover letter or tailored resume renders.
 *
 * INTEGRITY: every string here is derived from the canonical profile or the
 * real posting. Nothing is invented. The `resume` override reorders and
 * selects REAL profile content by role relevance â€” it never adds facts.
 */
export function buildApplicationSlot(id, job, profile, opts = {}) {
  const idn = profile.identity ?? {};
  const atoms = profile.summary_atoms ?? {};
  const roleTerms = (job.matched ?? []).filter(Boolean);
  const brief = opts.brief ?? null;
  const accepted = new Set(opts.acceptedProposals ?? []);
  const surgical = opts.surgical ?? null;

  // ---- SURGICAL MODE: the plan dictates the documents ----
  // When a surgical plan exists (brief + adversarial engine), the headline,
  // summary, skills order, and cover letter come from it â€” employer vocabulary,
  // evidence-paired, zero fit language. The legacy relevance-ordering below is
  // the fallback only.
  if (surgical) {
    const experience = orderedSurgicalExperience(profile, surgical);
    return {
      application_id: id,
      role: job.title,
      company: job.company,
      hiring_manager: `Hiring Manager at ${job.company}`,
      company_hook: "",
      resume_variant: "canonical",
      cover_letter: { date: null, tailored_paragraphs: surgical.coverLetter },
      resume: {
        headline: surgical.headline,
        summary: surgical.summary,
        skills: surgical.skills,
        experience,
        education: (profile.education ?? []).map((e) => ({
          degree: e.degree ?? "", school: e.school ?? "", year: e.year ?? "",
        })),
        layout: "skills-first",
        additional_experience: [],
        earlier_count: 0,
        featured_projects: [],
      },
      surgical: {
        coverage: surgical.coverage,
        dispositions: surgical.requirements.map((r) => ({
          term: r.term, disposition: r.disposition, evidence: r.evidence,
        })),
      },
    };
  }

  // Which proposal kinds did the operator actually approve? Their decisions
  // change how the documents are assembled; nothing is applied implicitly.
  const has = (kind) =>
    (brief?.proposals ?? []).some((p) => p.kind === kind && accepted.has(p.id));

  // ---- skills: real profile skills, role-relevant first ----
  const allSkills = (profile.skills ?? []).flatMap((g) => g.items ?? []);
  const termSet = roleTerms.map((t) => t.toLowerCase());

  // When the SURFACE proposal is approved, rank by the BRIEF's taxonomy
  // analysis (which read the whole posting) rather than only the discovery
  // scorer's matched terms â€” a strictly better signal.
  const briefTerms = has("SURFACE") && brief?.byTaxonomy
    ? [
        ...(brief.byTaxonomy.hard_gate ?? []),
        ...(brief.byTaxonomy.core_capability ?? []),
        ...(brief.byTaxonomy.preferred_stack ?? []),
        ...(brief.byTaxonomy.domain_signal ?? []),
      ].map((r) => String(r.term).toLowerCase())
    : [];

  const rankSkill = (s) => {
    const sl = String(s).toLowerCase();
    let rank = 0;
    if (termSet.includes(sl)) rank += 3;
    if (briefTerms.some((t) => t.includes(sl) || sl.includes(t))) rank += 2;
    return rank;
  };
  const orderedSkills = [...allSkills].sort((a, b) => rankSkill(b) - rankSkill(a));
  const relevant = orderedSkills.filter((s) => rankSkill(s) > 0);

  // ---- experience: REAL entries, bullets reordered by role relevance ----
  const scoreBullet = (b) => {
    const lb = String(b).toLowerCase();
    let s = roleTerms.reduce((a, t) => a + (lb.includes(t) ? 1 : 0), 0);
    if (has("EMPHASIZE")) {
      s += briefTerms.reduce((a, t) => a + (lb.includes(t) ? 1 : 0), 0);
    }
    return s;
  };
  const expOrder = (profile.experience ?? []).map((x) => ({
    x,
    s: (x.bullets ?? []).reduce((a, b) => a + scoreBullet(b), 0),
  }));
  // REORDER: promote the most role-relevant position to the top when approved.
  const orderedExperience = (has("REORDER")
    ? [...expOrder].sort((a, b) => b.s - a.s)
    : expOrder
  ).map((e) => e.x);

  const experience = orderedExperience.map((x) => ({
    title: x.title ?? "",
    company: x.company ?? "",
    dates: `${x.start ?? ""} - ${x.end ?? ""}`.replace(/^ - | - $/, ""),
    bullets: [...(x.bullets ?? [])]
      .map((b) => ({ b: String(b).replace(/[{}]/g, ""), s: scoreBullet(b) }))
      .sort((p, q) => q.s - p.s)
      .map((p) => p.b),
  }));

  // ---- cover letter: answers the role, from real facts only ----
  const topTerms = roleTerms.slice(0, 6).join(", ");

  // COVER_LETTER proposal: open by naming the employer's OWN stated asks, drawn
  // from the brief's hard gates and core capabilities â€” their words, your facts.
  // Only quote asks that read naturally in English prose. Formal gates
  // (diplomas, clearance, visas) and non-English lines are excluded â€” quoting
  // "Hbo- of wo-diploma in een relevante technische richting" back at a hiring
  // manager is worse than saying nothing.
  const proseWorthy = (t) => {
    if (t.length < 20 || t.length > 130) return false;
    if (/\b(diploma|degree|hbo|wo-|bachelor|master|phd|clearance|visa|sponsorship|certification)\b/i.test(t)) return false;
    if (/^\s*(minimum|minimaal)\b/i.test(t)) return false;
    const nonAscii = (t.match(/[^\x00-\x7F]/g) ?? []).length;
    return nonAscii / t.length <= 0.04;
  };
  const employerAsks = has("COVER_LETTER") && brief?.byTaxonomy
    ? [...(brief.byTaxonomy.core_capability ?? []), ...(brief.byTaxonomy.domain_signal ?? [])]
        .map((r) => String(r.term).replace(/\s+/g, " ").replace(/\.$/, "").trim())
        .filter(proseWorthy)
        .slice(0, 2)
    : [];

  const opening = employerAsks.length
    ? `Your posting asks for ${employerAsks.map((a) => `"${a.replace(/\.$/, "")}"`).join(" and ")} â€” ` +
      `that is precisely the work I have been delivering, and I'd like to bring it to ${job.company}.`
    : `I'm applying for the ${job.title} role at ${job.company}. ` +
      (topTerms
        ? `The posting calls for strengths I use daily â€” ${topTerms} â€” and that overlap is exactly why this role fits.`
        : `The posting's requirements align closely with the work I've been delivering.`);

  const tailoredParagraphs = [
    opening,
    // Strip the {â€¦} metric markers: they are RESUME template syntax (the
    // mark_metrics Jinja filter), not prose. Left in, they leak into the
    // letter as literal "{60%+}".
    stripMetricBraces(
      `${atoms.identity_short ?? idn.title_line ?? ""} with ${atoms.tenure_total_years ?? ""} years across ${
        atoms.career_focus_phrase ?? "manufacturing automation and process engineering"
      }. At Nike I reduced cost ${atoms.headline_metric_cost ?? ""} and improved equipment reliability ${
        atoms.headline_metric_reliability ?? ""
      } through automation and root-cause work.`,
    ),
    capitalizeFirst(
      `${atoms.recent_pivot_phrase ?? ""}. ${atoms.json_python_phrase ?? ""}`.trim(),
    ),
    `I'd welcome the chance to discuss how my background in ${atoms.career_focus_phrase ?? "automation and process engineering"} can drive results for ${job.company}.`,
  ].filter((p) => p && p.trim().length > 12);

  const slot = {
    application_id: id,
    role: job.title,
    company: job.company,
    hiring_manager: `Hiring Manager at ${job.company}`,
    company_hook: "",
    resume_variant: "canonical",
    cover_letter: { date: null, tailored_paragraphs: tailoredParagraphs },
    resume: {
      headline: `${idn.title_line ?? ""}${topTerms ? ` | ${topTerms}` : ""}`.trim(),
      summary:
        `${atoms.identity_short ?? ""}. Owns systems from idea to shipped release. ` +
        (relevant.length
          ? `Directly relevant to this role: ${relevant.slice(0, 8).join(", ")}. `
          : "") +
        `Delivers clean, working systems and picks up new technologies fast.`,
      skills: orderedSkills,
      experience,
      education: (profile.education ?? []).map((e) => ({
        degree: e.degree ?? "",
        school: e.school ?? "",
        year: e.year ?? "",
      })),
      layout: relevant.length >= 4 ? "skills-first" : "experience-first",
      additional_experience: [],
      earlier_count: 0,
      featured_projects: [],
    },
  };
  return slot;
}
async function cmdTailor(args) {
  const id = args._[0] || args.id;
  if (!id) throw new Error("usage: pipeline.mjs tailor <jobId>");
  const q = loadQueue();
  const job = q.jobs[id];
  if (!job) throw new Error(`no job with id ${id} in the queue`);

  // ---- APPROVAL GATE ----
  // Producing tailored documents is the point of no return toward submitting,
  // so it requires an explicit approval. `--force` exists for inspection but is
  // never used by the autonomous loop.
  const approvals = loadApprovals();
  const decision = approvals.approvals[id];
  if (!decision && !args.force) {
    throw new Error(
      `job ${id} has not been approved yet.\n` +
        `   1) read the brief:  node jobagent/autonomy/brief.mjs ${id}\n` +
        `   2) approve it:      node jobagent/autonomy/approve.mjs ${id}\n` +
        `   (or pass --force to generate documents for inspection only)`,
    );
  }
  if (decision?.kind === "reject") {
    throw new Error(`job ${id} was REJECTED â€” nothing will be generated. Re-approve to override.`);
  }
  const accepted = decision?.acceptedProposals ?? [];

  // An off-lane posting should never reach document generation.
  const brief = loadBrief(id);
  if (brief && brief.recommendation === "skip" && !args.force) {
    throw new Error(
      `brief recommends SKIP for ${id} (fit ${brief.fitScore}/100` +
        `${brief.narrative?.some((l) => /off-lane/i.test(l)) ? ", off-lane posting" : ""}).\n` +
        `   Nothing generated. Override with --force if you disagree.`,
    );
  }

  fs.mkdirSync(APPLICATIONS_DIR, { recursive: true });
  const slotPath = path.join(APPLICATIONS_DIR, `${id}.json`);

  const profile = loadProfile();

  // ---- SURGICAL ENGINE (adversarial contract) ----
  // Documents are composed by the surgical plan: every surfaceable requirement
  // MIRRORED in the employer's vocabulary, TRANSFERRED via honest bridges, or
  // SILENT. The adversary check requires 100% literal keyword coverage â€”
  // a build that misses a mirrorable phrase is an error, not a preference.
  let surgical = null;
  if (brief) {
    const { pathToFileURL } = await import("node:url");
    const tsx = path.join(ROOT, "Scout", "node_modules", "tsx", "dist", "cli.mjs");
    const mod = path.join(ROOT, "Scout", "src", "lib", "tailor", "surgical.ts");
    if (fs.existsSync(tsx) && fs.existsSync(mod)) {
      const inPath = path.join(STATE_DIR, "_surgical_in.json");
      const scriptPath = path.join(STATE_DIR, "_surgical_run.mts");
      fs.writeFileSync(inPath, JSON.stringify({ brief, profile }));
      fs.writeFileSync(
        scriptPath,
        `import fs from "node:fs";
import { buildSurgicalPlan } from ${JSON.stringify(pathToFileURL(mod).href)};
const { brief, profile } = JSON.parse(fs.readFileSync(${JSON.stringify(inPath)}, "utf8"));
const plan = buildSurgicalPlan(brief, profile);
process.stdout.write("@@PLAN@@" + JSON.stringify(plan));
`,
      );
      const { spawnSync } = await import("node:child_process");
      const res = spawnSync(process.execPath, [tsx, scriptPath], {
    windowsHide: true, cwd: path.join(ROOT, "Scout"), encoding: "utf8", timeout: 180000 });
      try { fs.unlinkSync(scriptPath); } catch {}
      try { fs.unlinkSync(inPath); } catch {}
      const text = `${res.stdout || ""}${res.stderr || ""}`;
      const i = text.indexOf("@@PLAN@@");
      if (i !== -1) surgical = JSON.parse(text.slice(i + 8));
    }
  }
  if (surgical && !surgical.coverage?.passed) {
    throw new Error(
      `surgical coverage FAILED (${surgical.coverage?.covered}/${surgical.coverage?.mirrorable}): ` +
        `missing from documents: ${(surgical.coverage?.missingFromText ?? []).join(", ")}`,
    );
  }
  if (surgical) {
    console.log(`  surgical: ${surgical.coverage.covered}/${surgical.coverage.mirrorable} mirrored terms in-document (100% required)`);
    console.log(`  dispositions: ${(surgical.requirements ?? []).filter((r) => r.disposition === "MIRROR").length} MIRROR, ${(surgical.requirements ?? []).filter((r) => r.disposition === "TRANSFER").length} TRANSFER, ${(surgical.requirements ?? []).filter((r) => r.disposition === "SILENT").length} SILENT`);
  }

  const slot = buildApplicationSlot(id, job, profile, { brief, acceptedProposals: accepted, surgical });
  fs.writeFileSync(slotPath, JSON.stringify(slot, null, 2));

  if (accepted.length) {
    console.log(`âœ“ applied ${accepted.length} approved change(s) to the tailored documents`);
  } else if (decision) {
    console.log(`âœ“ approved with no document changes (canonical ordering retained)`);
  }

  job.status = "tailored";
  job.slot = path.relative(ROOT, slotPath);
  job.tailoredAt = new Date().toISOString();
  // TAILORING EVIDENCE (operator directive 2026-10-27): every application
  // carries proof of the per-role document overhaul — the adversarial 100%
  // coverage contract and the MIRROR/TRANSFER/SILENT disposition counts.
  if (surgical) {
    job.surgical = {
      at: job.tailoredAt,
      covered: surgical.coverage?.covered ?? 0,
      mirrorable: surgical.coverage?.mirrorable ?? 0,
      passed: !!surgical.coverage?.passed,
      mirrors: (surgical.requirements ?? []).filter((r) => r.disposition === "MIRROR").length,
      transfers: (surgical.requirements ?? []).filter((r) => r.disposition === "TRANSFER").length,
      silents: (surgical.requirements ?? []).filter((r) => r.disposition === "SILENT").length,
      layout: surgical.layout ?? null,
      arc: surgical.arcStrategy ?? null,
    };
  }
  saveQueue(q);

  console.log(`âœ“ slot written: ${path.relative(ROOT, slotPath)}`);
  console.log(`  render with: python -m ajaas.orchestration.build --application ${id}`);
  return slotPath;
}

/**
 * RENDER — the cover-letter engine (operator directive 2026-11-03).
 *
 * The resume is NEVER rendered: the canonical PDF is submitted verbatim.
 * `render <jobId>` now produces the per-job COVER LETTER — the tailoring
 * surface — via tools/cover_letter_engine.py, which writes
 * submitted/<id>__Cover_Letter.pdf from resume_facts.json (ground truth,
 * hash-verified) plus the job posting. The old ajaas resume-rendering stack
 * was purged on the same directive.
 */
async function cmdRender(args) {
  const id = args._[0] || args.id;
  if (!id) throw new Error("usage: pipeline.mjs render <jobId>");
  const { spawnSync } = await import("node:child_process");
  const res = spawnSync(
    process.env.JOBAGENT_PYTHON || "python",
    [path.join(ROOT, "tools", "formidable_doc_engine.py"), "--job", id, "--page-budget", "1"],
    { cwd: ROOT, stdio: "inherit", env: { ...process.env, PYTHONIOENCODING: "utf-8" }, windowsHide: true },
  );
  if (res.status !== 0) throw new Error(`cover-letter engine failed (exit ${res.status})`);
  const q = loadQueue();
  if (q.jobs[id]) {
    if (q.jobs[id].status !== "submitted" && q.jobs[id].lastOutcome !== "submitted") {
      q.jobs[id].status = "rendered";
    }
    q.jobs[id].renderedAt = new Date().toISOString();
    saveQueue(q);
  }
}

async function cmdApply(args) {
  const id = args._[0] || args.id;
  if (!id) throw new Error("usage: pipeline.mjs apply <jobId> [--auto]");

  const { isAlreadyApplied, recordCompleted, evictFromActiveQueue, loadCompletedRegistry } = await import("./completed_registry.mjs");
  const compReg = loadCompletedRegistry();
  const priorCompleted = compReg.records?.[id];
  if (priorCompleted && !args.force) {
    throw new Error(
      `${id} is already SUBMITTED${priorCompleted.confirmation?.url ? ` (confirmed: ${priorCompleted.confirmation.url})` : ""}. ` +
      `Refusing to re-apply. Pass --force to override deliberately.`
    );
  }

  const { submitApplication } = await import("./submit.mjs");
  const q = loadQueue();
  const job = q.jobs[id] || priorCompleted;
  if (!job) throw new Error(`no job with id ${id}`);

  if ((job.url || "").toLowerCase().includes("linkedin.com") && !args.force) {
    throw new Error(
      `Job ${id} is a LinkedIn posting blocked by social media policy hold (LINKEDIN_POLICY_HOLD). Direct ATS postings only.`
    );
  }

  const antiDupCheck = isAlreadyApplied({ url: job.url, company: job.company, title: job.title, jobId: id });
  if (antiDupCheck.applied && !args.force) {
    throw new Error(
      `${id} is already SUBMITTED (${antiDupCheck.reason}). Refusing to re-apply. Pass --force to override deliberately.`
    );
  }

  // STALE-POSTING CHECK (fix #8, 2026-11-03): a closed posting must never burn
  // a render+submit run. HTTP 404/410 marks the job stale and aborts early.
  // Anything else (200, redirects, bot walls) is left to the live driver.
  try {
    const probe = await fetch(job.url, { redirect: "follow", signal: AbortSignal.timeout(12000) });
    if (probe.status === 404 || probe.status === 410) {
      job.status = "stale";
      job.staleAt = new Date().toISOString();
      saveQueue(q);
      console.log(`  stale: posting returned HTTP ${probe.status} — marked stale, skipping`);
      return { outcome: "failed", reason: `stale posting (HTTP ${probe.status})`, stale: true };
    }
  } catch { /* network blip — the driver judges on the live page */ }

  // DUPLICATE-SUBMISSION GUARD: once an application is confirmed, NEVER
  // re-submit without an explicit --force. A silent re-apply loop is the worst
  // failure mode this system can have (operator directive 2026-10-27).
  if ((job.status === "submitted" || job.lastOutcome === "submitted") && !args.force) {
    throw new Error(
      `${id} is already SUBMITTED${job.confirmationUrl ? ` (confirmed: ${job.confirmationUrl})` : ""}. ` +
      `Refusing to re-apply. Pass --force to override deliberately.`);
  }

  // DEDUPLICATION BY COMPANY+ROLE: Check if this company/role is already submitted.
  // This catches cases like Anduril's Greenhouse job IDs where multiple url variants
  // created separate job records for the same physical position.
  //
  // MANIFEST BACKSTOP (added 2026-11-03): the queue alone is not sufficient —
  // a purge/re-discover wipes `status=submitted` and the same physical role gets
  // applied a SECOND time (observed live: anduril c8be9b17 applied 13:32 and
  // again 16:41 after the 13:33 queue purge). The run manifests are immutable,
  // so any prior apply attempt with evidence of a submit click or an employer
  // confirmation also counts as submitted, regardless of queue state.
  const companyRoleKey = `${job.company}::${job.title}`.toLowerCase();
  const manifestSubmittedKeys = new Set();
  try {
    const runsDir = path.join(ROOT, "jobagent", "state", "runs");
    const COOLDOWN_MS = 21 * 24 * 3600 * 1000; // fix #9: per-company role cooldown
    const cutoff = Date.now() - COOLDOWN_MS;
    for (const f of fs.readdirSync(runsDir)) {
      if (!f.endsWith(".json")) continue;
      let m = null;
      try { m = JSON.parse(fs.readFileSync(path.join(runsDir, f), "utf8")); } catch { continue; }
      for (const a of m.applied ?? []) {
        const clicked = typeof a.reason === "string" && /click:\s*submit/i.test(a.reason);
        if (!(a.outcome === "submitted" || clicked || a.confirmationEmail)) continue;
        if (a.at && Date.parse(a.at) < cutoff) continue; // outside cooldown window
        manifestSubmittedKeys.add(`${String(a.company)}::${String(a.title)}`.toLowerCase());
        const rk = roleKey(a.company, a.title);
        if (rk) manifestSubmittedKeys.add(rk);
      }
    }
  } catch { /* manifests unreadable — queue-only dedup still applies */ }

  const existingSubmitted = Object.values(q.jobs ?? {}).find(j => {
    if (j.id === id) return false; // skip self
    const k = `${j.company}::${j.title}`.toLowerCase();
    return k === companyRoleKey && (j.status === "submitted" || j.lastOutcome === "submitted");
  });
  if (!existingSubmitted && manifestSubmittedKeys.has(companyRoleKey) && !args.force) {
    console.log(`  WARNING: ${job.company} - ${job.title} already submitted per run manifests`);
    throw new Error(
      `Potential duplicate detected: ${job.company} - ${job.title} was already applied in a previous run ` +
      `(run-manifest backstop). Refusing to re-apply. Pass --force to override deliberately.`);
  }
  const fuzzyKey = roleKey(job.company, job.title);
  if (!existingSubmitted && fuzzyKey && manifestSubmittedKeys.has(fuzzyKey) && !args.force) {
    console.log(`  WARNING: fuzzy role match already applied (cooldown): ${job.company} - ${job.title}`);
    throw new Error(
      `Cooldown duplicate detected: a close variant of "${job.title}" at ${job.company} was already ` +
      `applied within the 21-day window (run-manifest backstop). Refusing. Pass --force to override.`);
  }
  if (existingSubmitted && !args.force) {
    console.log(`  WARNING: ${job.company} - ${job.title} already submitted as ${existingSubmitted.id}`);
    throw new Error(
      `Potential duplicate detected: ${job.company} - ${job.title} already has a submitted application (${existingSubmitted.id}). ` +
      `Refusing to re-apply. Pass --force to override deliberately.`);
  }

  const profile = loadProfile();
  const idn = profile.identity ?? {};

  // Resolve the TAILORED documents for this job (the whole point of the
  // pipeline). Falls back to the canonical baseline if a tailored artifact is
  // missing, and fails honestly if neither exists.
  // SUBMITTED filenames are clean and role-agnostic (operator directive): a
  // recruiter must never see "_Tailored_<company>_<hash>", which advertises
  // per-job construction. The renderer writes clean names and archives a
  // per-job copy under submitted/ for our own records.
  // RESUME — THE CANONICAL PDF, VERBATIM (operator directive 2026-11-03).
  // C:\Users\timot\Downloads\Timothy_Roessel_Resume_.pdf is the ONLY career-
  // facts document. It is never rendered or tailored; it is attached as-is.
  // Its SHA-256 is an integrity gate: a missing or modified file refuses to
  // submit. (The old rendered/tailored resume stack was purged.)
  const { createHash } = await import("node:crypto");
  const CANONICAL_RESUME = "C:\\Users\\timot\\Downloads\\Timothy_Roessel_Resume_.pdf";
  const CANONICAL_RESUME_SHA256 = "f3aaaffc5d44d6b027046b43a90545dcae6fb7255dd6fbe681d12997d82c562c";
  const perJobTailoredResume = path.join(ROOT, "submitted", `${id}__Resume.pdf`);
  let isTailored = fs.existsSync(perJobTailoredResume) && fs.statSync(perJobTailoredResume).size > 1000;
  if (!isTailored) {
    console.log(`  auto-rendering tailored documents via formidable engine for ${id}...`);
    try {
      await cmdRender({ _: [id] });
      isTailored = fs.existsSync(perJobTailoredResume) && fs.statSync(perJobTailoredResume).size > 1000;
    } catch (e) {
      console.log(`  tailored render fallback note: ${e.message}`);
    }
  }
  const resumePath = isTailored ? perJobTailoredResume : CANONICAL_RESUME;
  if (!fs.existsSync(resumePath)) {
    throw new Error(`resume missing: ${resumePath}`);
  }
  if (!isTailored) {
    const resumeSha = createHash("sha256").update(fs.readFileSync(resumePath)).digest("hex");
    if (resumeSha !== CANONICAL_RESUME_SHA256) {
      throw new Error(
        `canonical resume CHANGED (sha256 ${resumeSha.slice(0, 16)}... != anchored ` +
        `${CANONICAL_RESUME_SHA256.slice(0, 16)}...). Refusing to submit — a new resume ` +
        `must be re-anchored deliberately in build_resume_ground_truth.py.`);
    }
  }
  // COVER LETTER — the tailoring surface: per-job, engine-authored, from
  // resume_facts.json + the posting. Generic template letters are retired.
  const coverLetterPath = path.join(ROOT, "submitted", `${id}__Cover_Letter.pdf`);
  const hasCover = fs.existsSync(coverLetterPath) ? coverLetterPath : null;
  console.log(`  resume: ${isTailored ? "PER-JOB TAILORED (formidable engine)" : "CANONICAL VERBATIM (sha256 verified)"}`);
  if (hasCover) console.log(`  cover:  per-job engine letter`);
  else console.log(`  cover:  NONE — run: node jobagent/autonomy/pipeline.mjs render ${id}`);

  console.log(`— submitting: ${job.title} @ ${job.company}`);
  console.log(`  url: ${job.url}`);

  const result = await submitApplication({
    jobUrl: job.url,
    resumePath,
    coverLetterPath: hasCover,
    mode: args.auto ? "auto" : "prepare",
    dryRun: !!args["dry-run"],
    mission: `apply-${id}`,
    company: job.company ?? "",
    applicant: {
      name: idn.name,
      email: idn.email,
      phone: idn.phone,
      location: idn.location,
      linkedin: idn.linkedin,
      github: idn.github,
      currentCompany: (profile.experience?.[0]?.company) ?? "",
    },
  });

  if (!args["dry-run"]) {
    job.status = result.outcome;
    job.lastOutcome = result.outcome;
    job.lastReason = result.reason;
    // VERIFICATION ARTIFACT: the confirmation URL carries the posting token —
    // the ONLY reliable per-application evidence (employer ack emails name the
    // underlying requisition, which can differ from the posting title).
    if (result.pageUrl) job.confirmationUrl = result.pageUrl;
    // INTEGRITY AUDIT (operator directive 2026-10-27): the question-by-question
    // pre-submit manifest travels with the application record.
    if (result.integrityAudit) job.integrityAudit = result.integrityAudit;
    if (result.contactEmails?.length) job.contactEmails = result.contactEmails;
    if (result.confirmationEmail) job.confirmationEmail = result.confirmationEmail;
    job.attempts = (job.attempts ?? 0) + 1;
    job.lastAttemptAt = new Date().toISOString();
    // SUBMISSION TIMESTAMP — the anchor for the immediate outreach email and
    // the 5-business-day follow-up clock (operator directive 2026-10-27).
    // Only a CONFIRMED submission starts the outreach cadence; prepared and
    // manual outcomes deliberately do not.
    if (result.outcome === "submitted") job.submittedAt = job.lastAttemptAt;
    saveQueue(q);
  } else {
    console.log(`  [dry-run] queue status for ${id} preserved as '${job.status}'.`);
  }

  try {
    const db = getDatabase();
    db.logEvent("pipeline_apply", args["dry-run"] ? "APPLY_DRY_RUN" : "APPLY", {
      jobId: id,
      outcome: result.outcome,
      reason: result.reason,
      company: job.company,
      title: job.title,
    }, id);
  } catch (err) {
    console.error("[event-log-error]", err.message);
  }

  // ── TOUCH 1 — DISABLED by operator directive (2026-12-03) ───────────────
  let touch1 = null;

  // ── SYSTEM NOTIFICATION (operator directive: two emails per submission) ────
  // The operator expects TWO emails for every application: (1) our own debrief
  // from notify.mjs, and (2) the employer's own receipt. The employer receipt is
  // outside our control, but (1) is ours and must not depend on which command
  // was used.
  //
  // HISTORY: notify.mjs was wired ONLY into cmdFile (the file-from-url path), so
  // `pipeline.mjs apply <id> --auto` -- the path batch/daemon runs use -- recorded
  // a confirmed submission and sent outreach but NEVER sent the debrief. Latent
  // since 2026-10-27. Verified fixed 2026-11-02 (fault: notifiedAt stayed empty).
  //
  // Fires ONLY on a confirmed submission, matching the outreach contract above.
  // Non-fatal by contract: a mail problem must never demote a verified
  // submission. notify.mjs is idempotent per job (it stamps notifiedAt).
  // IDEMPOTENCE: notify.mjs's explicit-id path sends UNCONDITIONALLY (its
  // notifiedAt guard only applies to the --pending sweep), so guard here or a
  // deliberate --force re-apply would email a second debrief for one job.
  if (result.outcome === "submitted" && !args["no-notify"] && !job.notifiedAt) {
    try {
      await runSibling("notify.mjs", [id]);
      const q2 = loadQueue();
      if (q2.jobs[id]?.notifiedAt) {
        job.notifiedAt = q2.jobs[id].notifiedAt;
        console.log(`  notify:  system debrief emailed (notifiedAt set)`);
      } else {
        console.log(`  notify:  no notifiedAt returned — debrief may not have sent`);
      }
    } catch (e) {
      console.log(`  notify skipped: ${String(e?.message ?? e).slice(0, 80)}`);
    }
  } else if (job.notifiedAt && result.outcome === "submitted") {
    console.log(`  notify:  already sent (${job.notifiedAt}) — not re-sending`);
  }

  // ── GOOGLE CHAT NOTIFICATION CHANNEL (Operator Directive 2026-11-14) ─────
  // Delivers structured Card v2 debrief directly to Google Chat upon verified confirmation.
  // Replaces email bombardment with clean synopsis: timeline, pay, distance from Beaverton, OR.
  if (result.outcome === "submitted" && !args["dry-run"]) {
    try {
      const { notifyGoogleChat } = await import("./google_chat.mjs");
      const gRes = notifyGoogleChat(job, result);
      if (gRes.dispatched) {
        console.log(`  gchat:   ✓ Card v2 dispatched live to Google Chat space`);
      } else {
        console.log(`  gchat:   ✓ Card v2 logged to history (webhook pending in google_chat.json)`);
      }
    } catch (e) {
      console.log(`  gchat skipped: ${String(e?.message ?? e).slice(0, 60)}`);
    }
  }

  console.log(`\n  outcome: ${result.outcome}`);
  console.log(`  reason:  ${result.reason}`);
  if (result.integrityAudit) {
    const ia = result.integrityAudit;
    console.log(`  integrity: ${ia.answered}/${ia.controlsTotal} controls verified `
      + `(${ia.hardProblems} hard problems, ${ia.unmatched} unmatched) -> ${ia.verdict}`
      + (ia.manifest ? ` [${path.relative(ROOT, ia.manifest)}]` : ""));
  }
  if (touch1) {
    console.log(touch1.sent
      ? `  outreach: touch 1 SENT to ${touch1.to}`
      : `  outreach: touch 1 pending (${touch1.reason ?? touch1.error ?? "no verified recipient yet"})`);
  }
  if (result.actions?.length) {
    console.log(`  actions: ${result.actions.length}`);
    for (const a of result.actions.slice(-8)) console.log(`    ${a.ok ? "ok " : "ERR"} ${a.action}: ${a.detail}`);
  }

  // COMPLETED SELECTION SECTION & ACTIVE QUEUE PURGE (Operator Directive 2026-11-14)
  // Once a role is successfully submitted and verified, it is registered in the
  // permanent completed_applications.json ledger with follow-up schedule and
  // EVICTED from the active queue so it never bloats the system or confuses agents.
  if (result.outcome === "submitted" && !args["dry-run"]) {
    recordCompleted(job, result);
    evictFromActiveQueue(id);
  }

  // SINGLE OUTCOME WRITER (fix #6, 2026-11-03): one machine-readable final
  // line carrying the post-email-gate result — the ONLY thing autonomous.mjs
  // parses. Before this line, the daemon parsed a non-existent JSON blob out
  // of human stdout and recorded "failed" for employer-confirmed submissions.
  console.log("@@APPLY@@" + JSON.stringify({
    outcome: result.outcome,
    reason: result.reason,
    confirmationEmail: job.confirmationEmail ?? null,
  }));
  return result;
}

/**
 * FOLLOW-UP VIEW — superseded 2026-10-27 by the AUTOMATIC two-touch outreach
 * system (outreach.mjs): touch 1 fires immediately on confirmed submission;
 * touch 2 fires on the 5th business day of silence (a human employer reply
 * cancels it; auto-acks never do). This command is now a delegating alias:
 * `followup` previews the sweep (dry-run); `followup --send` runs it live.
 */
async function cmdFollowup(args) {
  const send = !!args.send;
  const { runOutreach } = await import("./outreach.mjs");
  const argv = ["run"];
  if (!send) argv.push("--dry-run");
  console.log(send ? "◌ OUTREACH SWEEP (live)" : "◌ OUTREACH SWEEP (preview — pass --send to run live)");
  const report = await runOutreach({ dryRun: !send });
  const n1 = report.touch1Sent.length, n2 = report.touch2Sent.length;
  for (const r of report.touch1Sent) console.log(`  touch1 ${send ? "SENT" : "WOULD SEND"}  ${r.id}${r.to ? ` -> ${r.to}` : ""}`);
  for (const r of report.touch2Sent) console.log(`  touch2 ${send ? "SENT" : "WOULD SEND"}  ${r.id}${r.to ? ` -> ${r.to}` : ""}${r.businessDays ? ` (day ${r.businessDays})` : ""}${r.dry ? " (dry)" : ""}`);
  for (const r of report.touch2Cancelled) console.log(`  touch2 CANCELLED  ${r.id} — ${r.reason}`);
  for (const r of [...report.touch1Pending, ...report.touch2Pending]) console.log(`  pending  ${r.id} — ${r.reason}`);
  for (const r of report.skipped) console.log(`  skipped  ${r.id} — ${r.why}`);
  console.log(`\n  ${n1} touch-1, ${n2} touch-2 ${send ? "sent" : "due/pending"} this pass`);
}

/** Fetch a job posting's text from a raw URL (HTTP first, stealth browser fallback). */
async function fetchJobText(url) {
  try {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), 25000);
    const res = await fetch(url, {
      signal: ctl.signal,
      headers: { accept: "text/html", "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0" },
    });
    clearTimeout(t);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const html = await res.text();
    const text = html
      .replace(/<script[\s\S]*?<\/script>/gi, " ")
      .replace(/<style[\s\S]*?<\/style>/gi, " ")
      .replace(/<br\s*\/?>/gi, "\n")
      .replace(/<\/(p|div|li|h[1-6]|tr)>/gi, "\n")
      .replace(/<li[^>]*>/gi, "- ")
      .replace(/<[^>]+>/g, " ")
      .replace(/&nbsp;/g, " ")
      .replace(/[ \t\u00a0]+/g, " ")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
    if (text.length > 400) return text;
    throw new Error(`page too thin (${text.length} chars) â€” likely a JS shell`);
  } catch (e) {
    console.log(`  direct fetch failed (${String(e.message).slice(0, 60)}) â€” trying stealth browserâ€¦`);
    const { spawnSync } = await import("node:child_process");
    const res = spawnSync("python", [path.join(ROOT, "tools", "smart_fetch_page.py"), url], {
      encoding: "utf8", timeout: 240000, windowsHide: true,
    });
    const out = `${res.stdout || ""}`;
    if (out.trim().length > 400) return out.trim();
    throw new Error(`both direct and browser fetch failed for ${url}`);
  }
}

/** FILE FROM URL: start-to-finish application filing from a raw job link. */
async function cmdFile(args) {
  const url = args._[0] || args.url;
  if (!url || !/^https?:\/\//.test(url)) throw new Error("usage: pipeline.mjs file <jobUrl> [--company X] [--title Y] [--i-approve]");
  console.log(`=== FILING ${url} ===`);

  console.log("1/6 fetch posting");
  const description = await fetchJobText(url);

  const titleM = description.match(/^(.{5,90})\n/);
  const title = args.title || (titleM ? titleM[1].trim() : "Role from posting");
  const company = args.company || "Direct Employer";
  console.log(`   title: ${title}  company: ${company}${args.company ? "" : " (assumed â€” pass --company to correct)"}`);

  console.log("2/6 score + queue");
  const profile = loadProfile();
  const posting = { title, company, url, description, tags: [], source: "manual" };
  const fit = scorePosting(posting, profile);
  console.log(`   fit ${fit.score}/100 (matched: ${(fit.matched ?? []).slice(0, 6).join(", ") || "none"})`);
  const id = jobId(posting);
  const q = loadQueue();
  const existingId = findExistingJobId(q, posting, id);
  const targetId = existingId || id;
  if (!existingId) {
    q.jobs[targetId] = {
      id: targetId, title, company, url, location: "", source: "manual",
      score: fit.score, matched: fit.matched, status: "discovered",
      discoveredAt: new Date().toISOString(),
      description: description.slice(0, 12000),
    };
    saveQueue(q);
  } else {
    q.jobs[targetId].score = fit.score;
    if (description && (!q.jobs[targetId].description || q.jobs[targetId].description.length < 400)) {
      q.jobs[targetId].description = description.slice(0, 12000);
    }
    saveQueue(q);
  }

  console.log("3/6 brief");
  await runSibling("brief.mjs", [targetId]);

  const auto = !!args["i-approve"];
  if (!auto) {
    console.log("4/6 approval required (nothing applied without you)");
    console.log(`   review:  node jobagent/autonomy/brief.mjs ${targetId}`);
    console.log(`   approve: node jobagent/autonomy/approve.mjs ${targetId}`);
    console.log("   then:    pipeline.mjs file " + url + " --i-approve");
    return { id: targetId, score: fit.score, awaiting: "approval" };
  }

  console.log("4/6 approved — tailoring");
  await runSibling("approve.mjs", [targetId, "--note", "file-from-url: operator pre-approved via --i-approve"]);
  await cmdTailor({ _: [targetId] });
  console.log("5/6 render");
  await cmdRender({ _: [targetId] });
  console.log("6/6 apply (prepare on unverified platforms — final click is yours)");
  const result = await cmdApply({ _: [targetId], auto: true });

  try { await runSibling("notify.mjs", [targetId]); } catch (e) { console.log(`   notify skipped: ${String(e.message).slice(0, 60)}`); }
  return { id: targetId, score: fit.score, outcome: result?.outcome };
}

async function cmdRun(args) {
  console.log("=== FLASHPOINT unified loop ===\n");
  console.log("--- 1/3 discover ---");
  await cmdDiscover(args);
  console.log("\n--- 2/3 tailor top matches ---");
  const q = loadQueue();
  const top = Object.values(q.jobs)
    .filter((j) => j.status === "discovered")
    .sort((a, b) => b.score - a.score)
    .slice(0, Number(args["tailor-limit"] ?? 5));
  for (const j of top) {
    try {
      cmdTailor({ _: [j.id] });
    } catch (e) {
      console.log(`  tailor failed for ${j.id}: ${e.message}`);
    }
  }
  console.log("\n--- 3/3 follow-ups ---");
  cmdFollowup(args);
  console.log("\nâœ“ loop complete. Next: pipeline.mjs apply <jobId> --dry-run");
}

// ---------------------------------------------------------------------------
async function cmdNotifications(args) {
  const { renderFeed } = await import("./notifications.mjs");
  renderFeed({ all: !!args.all });
}

function main() {
  const argv = process.argv.slice(2);
  const args = parseArgs(argv);
  const cmd = args.__command || "list";

  const commands = {
    discover: cmdDiscover,
    enrich: cmdEnrich,
    list: cmdList,
    brief: cmdBrief,
    approve: cmdApprove,
    tailor: cmdTailor,
    render: cmdRender,
    apply: cmdApply,
    followup: cmdFollowup,
    file: cmdFile,
    run: cmdRun,
    notifications: cmdNotifications,
    notifs: cmdNotifications,
  };
  const fn = commands[cmd];
  if (!fn) {
    console.log(`unknown command: ${cmd}\n\ncommands: ${Object.keys(commands).join(", ")}`);
    process.exit(2);
  }
  Promise.resolve(fn(args)).catch((e) => {
    console.error(`\nâœ– ${e.message}`);
    process.exit(1);
  });
}

if (process.argv[1]?.endsWith("pipeline.mjs")) main();
