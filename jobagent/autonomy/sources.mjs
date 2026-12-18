#!/usr/bin/env node
/**
 * jobagent - multi-source job ingestion.
 *
 * Normalizes heterogeneous job sources (JSON APIs, RSS 2.0, Atom, and
 * browser-rendered HTML via the stealth MCP bridge) into ONE canonical
 * `Posting` shape so the rest of the pipeline never cares where a job came
 * from.
 *
 * Integrity boundary: this module only ever reports jobs that actually came
 * back from a source. It never synthesizes a posting, a URL, or a company. If
 * a source returns nothing, it returns nothing and says so.
 *
 * Canonical Posting:
 *   { title, company, url, location, description, postedAt, tags[], source }
 */
import { extractJsonObjects, stripHtml } from "./util.mjs";
import fs from "node:fs";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

/**
 * DYNAMIC SOURCES (fix #1, 2026-11-03): auto-discovered boards live in
 * jobagent/state/dynamic_sources.json (written by tools/discover_boards.py)
 * and merge over the static registry at load. Same shape as SOURCES entries.
 * Discovered boards compound discovery: every cycle can grow the verified-
 * platform source list without touching code.
 */
function loadDynamicSources() {
  try {
    const p = path.join(__dirname, "..", "..", "jobagent", "state", "dynamic_sources.json");
    return JSON.parse(fs.readFileSync(p, "utf8"));
  } catch {
    return {};
  }
}

/** Feed registry. `kind` selects the parser; `enabled` is the default state. */
export const SOURCES = {
  // -- Domain-strong sources (manufacturing / industrial / automation) ------
  arbeitnow: {
    kind: "arbeitnow",
    // Large EU/remote board with genuine industrial coverage.
    url: "https://www.arbeitnow.com/api/job-board-api",
    attribution: "Arbeitnow",
    enabled: true,
  },
  jobicy: {
    kind: "json-array-2",
    url: "https://jobicy.com/api/v2/remote-jobs?count=100",
    arrayKey: "jobs",
    attribution: "Jobicy",
    enabled: true,
  },
  himalayas: {
    kind: "json-array-2",
    url: "https://himalayas.app/jobs/api?limit=100",
    arrayKey: "jobs",
    attribution: "Himalayas",
    enabled: true,
  },
  workingnomads: {
    kind: "json-array-2",
    url: "https://www.workingnomads.com/api/exposed_jobs/",
    attribution: "Working Nomads",
    enabled: true,
  },

  // -- General remote boards ------------------------------------------------
  remoteok: {
    kind: "remoteok-json",
    url: "https://remoteok.com/json",
    attribution: "Remote OK",
    enabled: true,
  },
  weworkremotely: {
    kind: "rss",
    url: "https://weworkremotely.com/categories/remote-programming-jobs.rss",
    enabled: false, // heavily software-only; enable per-search
  },
  weworkremotely_all: {
    kind: "rss",
    url: "https://weworkremotely.com/remote-jobs.rss",
    enabled: true,
  },
  remotive: {
    kind: "json-array",
    url: "https://remotive.com/api/remote-jobs?limit=100",
    arrayKey: "jobs",
    enabled: true,
  },
  nodesk: {
    kind: "rss",
    url: "https://nodesk.co/remote-jobs/index.xml",
    enabled: true,
  },

  // -- GREENHOUSE BOARDS (verified-platform DIRECT sourcing) -----------------
  // Operator directive 2026-11-03 ("get outside the recursive loop"): every
  // previous lane was LinkedIn-guest, which the autonomy policy correctly
  // refuses to auto-submit — so every cycle ended in holds. Greenhouse board
  // APIs are PUBLIC JSON (boards-api.greenhouse.io) and their apply URLs are
  // the VERIFIED platform itself, so these postings are auto-submit eligible.
  // Board tokens verified live 2026-11-03 (200 OK):
  //   andurilindustries, formlabs, scaleai, coreweave, databricks
  // coreweave = data centers, scaleai/databricks = AI expert roles — the exact
  // industries the operator asked to amplify.
  gh_anduril: {
    kind: "greenhouse-board",
    url: "https://boards-api.greenhouse.io/v1/boards/andurilindustries/jobs?content=true",
    attribution: "Anduril Industries",
    enabled: true,
  },
  gh_formlabs: {
    kind: "greenhouse-board",
    url: "https://boards-api.greenhouse.io/v1/boards/formlabs/jobs?content=true",
    attribution: "Formlabs",
    enabled: true,
  },
  gh_scaleai: {
    kind: "greenhouse-board",
    url: "https://boards-api.greenhouse.io/v1/boards/scaleai/jobs?content=true",
    attribution: "Scale AI",
    enabled: true,
  },
  gh_coreweave: {
    kind: "greenhouse-board",
    url: "https://boards-api.greenhouse.io/v1/boards/coreweave/jobs?content=true",
    attribution: "CoreWeave",
    enabled: true,
  },
  gh_databricks: {
    kind: "greenhouse-board",
    url: "https://boards-api.greenhouse.io/v1/boards/databricks/jobs?content=true",
    attribution: "Databricks",
    enabled: false, // Handled canonical by companies.mjs (greenhouse_databricks)
  },

  // -- LinkedIn (authenticated = operator's logged-in session) ---------------
  // Operator signed into the stealth profile 2026-11-03 (verified: /in/me/
  // resolves to timothy-roessel-aa1a2758). This source fetches the SAME
  // seeMoreJobPostings card HTML the guest lanes use, but through the live
  // browser with credentials included — authenticated ordering, no guest
  // throttling. Sourcing ONLY: the apply policy still never auto-submits on
  // LinkedIn (account-ban protection); postings whose apply path leads to a
  // verified ATS remain auto-submit eligible.
  li_auth: {
    kind: "linkedin-auth",
    attribution: "LinkedIn",
    enabled: false,
    lanes: {
      automation: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=manufacturing%20automation%20engineer&start=0",
      controls: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=controls%20engineer%20plc&start=0",
      manufacturing: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=manufacturing%20engineer&start=0",
      process: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=process%20engineer%20manufacturing&start=0",
      reliability: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=reliability%20engineer&start=0",
      ai_expert: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=artificial%20intelligence%20engineer&start=0",
      ai_architect: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=ai%20architect&start=0",
      mlops: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=mlops%20engineer&start=0",
      prompt_engineer: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=prompt%20engineer&start=0",
      data_center: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=data%20center%20technician&start=0",
      data_center_ops: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=data%20center%20operations&start=0",
      facilities: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=facilities%20engineer&start=0",
      maintenance_tech: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=maintenance%20technician&start=0",
      field_tech: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=field%20service%20technician&start=0",
      quality: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=quality%20engineer&start=0",
      plc: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=plc%20programmer&start=0",
      scada: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=scada%20engineer&start=0",
      project_engineer: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=project%20engineer%20manufacturing&start=0",
    },
  },

  // -- LinkedIn (guest = no login, no account risk) -------------------------
  // VERIFIED from ats_research/li_guest.html: the guest search API returns real
  // job cards (data-entity-urn, base-search-card__title/subtitle/location).
  // Keywords are the candidate's actual lanes; each is independently disable-able.
  li_automation: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=manufacturing%20automation%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_controls: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=controls%20engineer%20plc&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_process: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=process%20engineer%20manufacturing&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_reliability: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=reliability%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },

  // -- LinkedIn keyword lanes -------------------------------------------------
  // LOCATION FILTERING REMOVED (operator directive 2026-11-02): the previous
  // directive pinned every lane to `location=Portland, Oregon` (plus two Seattle
  // lanes), hard-filtering results geographically at the source. The operator
  // withdrew all geographic criteria, so the `location=` parameter is stripped
  // and these lanes now search globally by keyword.
  //
  // NOTE: these are `linkedin-guest` (the public seeMoreJobPostings endpoint) and
  // do NOT use the operator's logged-in LinkedIn session. Authenticated sourcing
  // is a separate, deliberate upgrade.
  //
  // EXPANDED Lanes (operator directive 2026-11-03):
  // The prior lane list was too narrow. We now include AI expert roles, data center
  // operations, technician positions, and adjacent fields that share core competencies:
  // - AI: expert roles (prompt engineer, AI architect, ML ops) not just entry-level
  // - Data Center: facility, operations, network, power, cooling
  // - Manufacturing Adjacent: quality, reliability, process, tooling
  // - Systems: controls, instrumentation, automation, mechatronics
  // - Management: project, program, delivery across technical domains
  // Note: Still using linkedin-guest (public API), which returns listing URLs not
  // submittable forms. Authenticated LinkedIn would be better but requires session restore.
  li_ai_expert: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=ai%20expert&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_ai_architect: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=ai%20architect&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_mlops: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=ml%20ops&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_prompt_engineer: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=prompt%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_data_center: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=data%20center&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_data_center_tech: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=data%20center%20technician&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_facilities_engineer: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=facilities%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_data_center_ops: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=data%20center%20operations&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_technician: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=field%20technician&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_quality: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=quality%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_reliability: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=reliability%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_process_engineer: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=process%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_automation: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=automation%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_manufacturing: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=manufacturing%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_controls: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=controls%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_plc: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=plc%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_mechatronics: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=mechatronics&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_project_manager: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=project%20manager&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_design_engineer: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=design%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_cnc: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=cnc%20machinist&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_ai_tech: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=ai%20technician&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_power_technician: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=power%20technician&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_network_engineer: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=network%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_seattle_automation: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=manufacturing%20automation&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_controls: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=controls%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_technician: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=manufacturing%20technician&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_maintenance: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=maintenance%20technician&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_project: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=project%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_design: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=design%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_ai: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=machine%20learning%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_cnc: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=cnc%20machinist&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_seattle_automation: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=automation%20engineer&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_pm: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=project%20manager&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_pnw_ai: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=artificial%20intelligence&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_seattle_ml: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=machine%20learning&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },
  li_seattle_pm: {
    kind: "linkedin-guest",
    url: "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=project%20manager&start=0",
    attribution: "LinkedIn",
    enabled: true,
  },

  hn_whoishiring: {
    kind: "hn-algolia",
    // "Ask HN: Who is hiring?" - real comment thread via the Algolia API.
    url: "https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_29258389&hitsPerPage=100",
    enabled: false, // noisy; opt in with --source hn_whoishiring
  },
};
// Merge operator-agnostic auto-discovered boards (fix #1). Later entries win,
// so a dynamic re-probe can refresh a static board's URL if ever needed.
Object.assign(SOURCES, loadDynamicSources());

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

/** Fetch text with a browser-ish UA and a hard timeout. */
async function fetchText(url, { timeoutMs = 20000, accept = "*/*" } = {}) {
  const ctl = new AbortController();
  const t = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const res = await fetch(url, {
      signal: ctl.signal,
      headers: {
        accept,
        "user-agent":
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      },
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.text();
  } finally {
    clearTimeout(t);
  }
}

/** Minimal, dependency-free XML tag reader (handles CDATA + entities). */
function tag(block, name) {
  const m = block.match(new RegExp(`<${name}[^>]*>([\\s\\S]*?)</${name}>`, "i"));
  if (!m) return "";
  let v = m[1].trim();
  const cd = v.match(/^<!\[CDATA\[([\s\S]*?)\]\]>$/);
  if (cd) v = cd[1];
  return decodeEntities(v).trim();
}

function decodeEntities(s) {
  return String(s || "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&nbsp;/g, " ")
    .replace(/&#(\d+);/g, (_, d) => String.fromCharCode(Number(d)))
    .replace(/&amp;/g, "&");
}

function linkHref(block) {
  // Atom: <link href="..."/>  - prefer rel="alternate"
  const alt = block.match(/<link[^>]*rel=["']alternate["'][^>]*href=["']([^"']+)["']/i);
  if (alt) return alt[1];
  const any = block.match(/<link[^>]*href=["']([^"']+)["']/i);
  if (any) return any[1];
  return tag(block, "link");
}

// ---------------------------------------------------------------------------
// parsers - each returns canonical Posting[]
// ---------------------------------------------------------------------------

function parseRemoteOk(text, source) {
  let arr = [];
  try {
    arr = JSON.parse(text);
  } catch {
    arr = extractJsonObjects(text);
  }
  if (!Array.isArray(arr)) return [];
  // The feed leads with a legal/meta object; real postings carry position+slug.
  return arr
    .filter((j) => j && j.position && (j.slug || j.url) && !j.legal)
    .map((j) => ({
      title: j.position,
      company: j.company || "Unknown",
      url: j.url || `https://remoteok.com/remote-jobs/${j.slug}`,
      location: j.location || "Remote",
      description: stripHtml(j.description || ""),
      postedAt: j.date || j.epoch ? new Date((j.epoch || 0) * 1000).toISOString() : null,
      tags: Array.isArray(j.tags) ? j.tags : [],
      source: source.attribution || "remoteok",
    }));
}

/**
 * Arbeitnow job-board-api: { data: [ {slug,title,company_name,location,remote,
 * description,tags,job_types,url,created_at} ] }
 */
function parseArbeitnow(text, source) {
  let obj;
  try {
    obj = JSON.parse(text);
  } catch {
    return [];
  }
  const arr = Array.isArray(obj) ? obj : obj?.data;
  if (!Array.isArray(arr)) return [];
  return arr
    .map((j) => ({
      title: j.title || "",
      company: j.company_name || "Unknown",
      url: j.url || (j.slug ? `https://www.arbeitnow.com/view/${j.slug}` : ""),
      location: j.remote ? `${j.location || "Remote"} (Remote)` : j.location || "",
      description: stripHtml(j.description || ""),
      postedAt: j.created_at ? new Date(j.created_at * 1000).toISOString() : null,
      tags: [...(j.tags ?? []), ...(j.job_types ?? [])].map(String),
      source: source.attribution || "Arbeitnow",
    }))
    .filter((p) => p.title && p.url);
}

/**
 * Generic "second shape" JSON: { jobs: [ {jobTitle, companyName, jobUrl,
 * jobDescription, jobGeo, jobLevel, jobType, pubDate} ] } (Jobicy/Himalayas/
 * WorkingNomads all ship a variant of this).
 */
function parseJsonArray2(text, source) {
  let obj;
  try {
    obj = JSON.parse(text);
  } catch {
    return [];
  }
  const arr = Array.isArray(obj)
    ? obj
    : obj?.[source.arrayKey] ?? obj?.jobs ?? obj?.data ?? obj?.results;
  if (!Array.isArray(arr)) return [];
  return arr
    .map((j) => {
      if (!j || typeof j !== "object") return null;
      const title = j.jobTitle || j.title || j.position || j.name || "";
      const company = j.companyName || j.company_name || j.company || j.employer || "Unknown";
      const url = j.jobUrl || j.url || j.applyUrl || j.link || "";
      const desc = j.jobDescription || j.description || j.jobExcerpt || j.summary || "";
      const loc = j.jobGeo || j.location || j.candidate_required_location || j.region || "Remote";
      const tags = []
        .concat(j.jobIndustry ?? [], j.jobType ?? [], j.tags ?? [], j.jobLevel ?? [])
        .filter(Boolean)
        .map((x) => (typeof x === "string" ? x : String(x?.name ?? x)));
      return {
        title: String(title),
        company: String(company),
        url: String(url),
        location: String(loc),
        description: stripHtml(String(desc)),
        postedAt: j.pubDate || j.publication_date || j.created_at || null,
        tags,
        source: source.attribution || source.kind,
      };
    })
    .filter((p) => p && p.title && p.url);
}

function parseJsonArray(text, source) {
  let obj;
  try {
    obj = JSON.parse(text);
  } catch {
    return [];
  }
  const arr = source.arrayKey ? obj?.[source.arrayKey] : obj;
  if (!Array.isArray(arr)) return [];
  return arr
    .map((j) => ({
      title: j.title || j.position || "",
      company: j.company_name || j.company || "Unknown",
      url: j.url || j.job_url || "",
      location: j.candidate_required_location || j.location || "Remote",
      description: stripHtml(j.description || ""),
      postedAt: j.publication_date || null,
      tags: Array.isArray(j.tags) ? j.tags : [],
      source: source.attribution || source.kind,
    }))
    .filter((p) => p.title && p.url);
}

function parseRss(text, source) {
  // Split into <item> (RSS) or <entry> (Atom) blocks - whichever is present.
  let blocks = text.match(/<item[\s>][\s\S]*?<\/item>/gi) || [];
  if (blocks.length === 0) blocks = text.match(/<entry[\s>][\s\S]*?<\/entry>/gi) || [];
  if (blocks.length === 0) return [];

  return blocks
    .map((b) => {
      const title = tag(b, "title");
      const url = linkHref(b);
      // WWR encodes "Company: Role" in the title.
      let company = "";
      let role = title;
      const m = title.match(/^([^:]{2,60}):\s*(.+)$/);
      if (m) {
        company = m[1].trim();
        role = m[2].trim();
      }
      if (!company) {
        company = tag(b, "dc:creator") || tag(b, "author") || tag(b, "company") || "Unknown";
      }
      const region = tag(b, "region") || tag(b, "location");
      const descRaw =
        tag(b, "description") || tag(b, "content:encoded") || tag(b, "summary") || tag(b, "content");
      const cats = [...b.matchAll(/<category[^>]*>([\s\S]*?)<\/category>/gi)].map((x) =>
        decodeEntities(x[1]).trim(),
      );
      return {
        title: role,
        company: company || "Unknown",
        url,
        location: region || "Remote",
        description: stripHtml(descRaw),
        postedAt: tag(b, "pubDate") || tag(b, "published") || tag(b, "updated") || null,
        tags: cats,
        source: source.attribution || new URL(source.url).hostname,
      };
    })
    .filter((p) => p.title && p.url);
}

function parseHnAlgolia(text) {
  let obj;
  try {
    obj = JSON.parse(text);
  } catch {
    return [];
  }
  const hits = obj?.hits;
  if (!Array.isArray(hits)) return [];
  return hits
    .map((h) => {
      const body = stripHtml(h.comment_text || "");
      // Typical format: "Company | Role | Location | Salary | url"
      const parts = (h.title || "").split("|").map((s) => s.trim());
      const firstLine = body.split("\n")[0] || "";
      const segs = firstLine.split("|").map((s) => s.trim());
      const company = segs[0] || parts[0] || "Unknown";
      const role = segs[1] || parts[1] || "See posting";
      const loc = segs[2] || parts[2] || "See posting";
      const urlm = body.match(/https?:\/\/[^\s<>")]+/);
      return {
        title: role,
        company,
        url: urlm ? urlm[0] : `https://news.ycombinator.com/item?id=${h.objectID}`,
        location: loc,
        description: body.slice(0, 6000),
        postedAt: h.created_at || null,
        tags: ["hn-whoishiring"],
        source: "HN Who is Hiring",
      };
    })
    .filter((p) => p.title && p.url);
}

/**
 * LinkedIn guest job-search cards (VERIFIED against ats_research/li_guest.html).
 *
 * Card shape:
 *   <li>
 *     <a data-entity-urn="urn:li:jobPosting:4425748422"
 *        href="https://www.linkedin.com/jobs/view/<slug>-<id>?position=..&pageNum=..&tracking...">
 *     <h3 class="base-search-card__title">Title</h3>
 *     <h4 class="base-search-card__subtitle">Company</h4>
 *     <span class="job-search-card__location">City, ST</span>
 *     <time class="job-search-card__list-date" datetime="2026-10-20">
 *
 * The href carries tracking params we deliberately strip: the canonical URL is
 * https://www.linkedin.com/jobs/view/<numericId> - stable, dedupable, and the
 * same URL the logged-in Easy Apply flow opens.
 */
function parseLinkedInGuest(text, source) {
  const cards = String(text || "").split(/<li[\s>]/i).filter((c) => c.includes("urn:li:jobPosting:"));
  const out = [];
  for (const card of cards) {
    const urn = card.match(/data-entity-urn=["']urn:li:jobPosting:(\d+)["']/);
    if (!urn) continue;
    const id = urn[1];
    const title = stripHtml((card.match(/class=["'][^"']*base-search-card__title["'][^>]*>([\s\S]*?)<\/h3>/i)?.[1] ?? "")).trim();
    const company = stripHtml((card.match(/class=["'][^"']*base-search-card__subtitle["'][^>]*>([\s\S]*?)<\/h4>/i)?.[1] ?? "")).trim();
    const location = stripHtml((card.match(/class=["'][^"']*job-search-card__location["'][^>]*>([\s\S]*?)<\/span>/i)?.[1] ?? "")).trim();
    const posted = card.match(/<time[^>]*datetime=["']([^"']+)["']/i)?.[1] ?? null;
    if (!title) continue;
    out.push({
      title,
      company: company || "Unknown",
      url: `https://www.linkedin.com/jobs/view/${id}`,
      location: location || "",
      description: "", // detail fetched separately at tailor time
      postedAt: posted,
      tags: [],
      source: source.attribution || "LinkedIn",
    });
  }
  return out;
}

/**
 * GREENHOUSE BOARD API — public JSON from boards-api.greenhouse.io.
 * Shape: { jobs: [{ id, title, absolute_url, location: {name}, content (HTML),
 *                  updated_at, first_published, ... }] }
 * Every `absolute_url` IS the verified Greenhouse platform, so these postings
 * are auto-submit eligible without any redirect chasing.
 */
function parseGreenhouseBoard(text, source) {
  const out = [];
  let data;
  try { data = JSON.parse(text); } catch { return out; }
  for (const j of data?.jobs ?? []) {
    if (!j?.title || !j?.absolute_url) continue;
    let url = String(j.absolute_url);
    // Canonicalize custom-domain board URLs (e.g. coreweave.com/careers/job?ID&board=TOKEN)
    // to the verified Greenhouse host so the verified-platform gate recognizes them.
    const m = url.match(/job\?(\d+)(?:&|&)board=([a-z0-9_-]+)/i);
    if (m && !/greenhouse\.io/i.test(url)) {
      url = `https://job-boards.greenhouse.io/${m[2]}/jobs/${m[1]}`;
    }
    const desc = stripHtml(String(j.content ?? ""));
    out.push({
      title: String(j.title).trim(),
      company: source.attribution || "Unknown",
      url,
      location: String(j.location?.name ?? ""),
      // Truncate: full JDs can exceed 40KB and the queue stores them inline.
      description: desc.slice(0, 8000),
      postedAt: j.first_published || j.updated_at || "",
      tags: [],
      source: source.attribution || "Greenhouse",
    });
  }
  return out;
}

// ---------------------------------------------------------------------------
// public API
// ---------------------------------------------------------------------------

/**
 * LinkedIn AUTHENTICATED lane fetch — shells out to tools/li_auth_fetch.py,
 * which drives the stealth browser (operator's logged-in session) and returns
 * the seeMoreJobPostings card HTML per lane. The existing parseLinkedInGuest
 * parser consumes that HTML unchanged.
 */
function fetchLinkedInAuth(name, src) {
  const py = process.env.JOBAGENT_PYTHON || "python";
  const script = path.join(__dirname, "..", "..", "tools", "li_auth_fetch.py");
  const payload = JSON.stringify({ urls: src.lanes ?? {} });
  let out;
  try {
    out = execFileSync(py, [script], {
      input: payload, encoding: "utf8", timeout: 180000,
      maxBuffer: 256 * 1024 * 1024, env: { ...process.env, PYTHONIOENCODING: "utf-8" },
    });
  } catch (e) {
    return { postings: [], source: name, error: `li_auth fetcher failed: ${String(e.message).slice(0, 140)}` };
  }
  const line = out.split(/\r?\n/).reverse().find((l) => l.startsWith("@@LIAUTH@@"));
  if (!line) return { postings: [], source: name, error: "li_auth fetcher produced no result" };
  let data;
  try { data = JSON.parse(line.slice("@@LIAUTH@@".length)); } catch { return { postings: [], source: name, error: "li_auth result unparseable" }; }
  if (data.error) return { postings: [], source: name, error: data.error };

  const postings = [];
  const notes = [];
  for (const [lane, info] of Object.entries(data.lanes ?? {})) {
    notes.push(`${lane}:${info.cards ?? 0}`);
    for (const p of parseLinkedInGuest(info.html ?? "", src)) postings.push(p);
  }
  console.log(`   [li_auth] signed_in=${data.signed_in} lanes: ${notes.join(" ")}`);
  return { postings, source: name };
}

/**
 * Fetch and normalize one source.
 * Never throws on network/parse failure - returns { postings: [], error }.
 */
export async function fetchSource(name, opts = {}) {
  const src = typeof name === "string" ? SOURCES[name] : name;
  if (!src) return { postings: [], error: `unknown source: ${name}`, source: String(name) };
  try {
    // Authenticated LinkedIn bypasses plain HTTP fetch — it needs the live
    // browser session (credentials + anti-bot posture), not anonymous HTTP.
    if (src.kind === "linkedin-auth") return fetchLinkedInAuth(name, src);
    const text = await fetchText(src.url, opts);
    let postings = [];
    switch (src.kind) {
      case "remoteok-json": postings = parseRemoteOk(text, src); break;
      case "json-array": postings = parseJsonArray(text, src); break;
      case "json-array-2": postings = parseJsonArray2(text, src); break;
      case "arbeitnow": postings = parseArbeitnow(text, src); break;
      case "rss": postings = parseRss(text, src); break;
      case "linkedin-guest": postings = parseLinkedInGuest(text, src); break;
      case "greenhouse-board": postings = parseGreenhouseBoard(text, src); break;
      case "hn-algolia": postings = parseHnAlgolia(text); break;
      default: return { postings: [], error: `unknown kind: ${src.kind}`, source: name };
    }
    return { postings, source: name };
  } catch (e) {
    return { postings: [], error: e.message, source: name };
  }
}

/**
 * Fetch many sources concurrently and return a deduped canonical list.
 * Dedup key = normalized URL.
 */
export async function fetchAll(names, opts = {}) {
  // AUTO-DISABLED sources (fix #3): opts.skipSrc is a Set of source names with
  // persistently zero qualified yield — they are not fetched at all.
  const skip = opts.skipSrc instanceof Set ? opts.skipSrc : null;
  const list = (names && names.length ? names : Object.keys(SOURCES).filter((k) => SOURCES[k].enabled))
    .filter((n) => !(skip && skip.has(n)));
  const settled = await Promise.all(list.map((n) => fetchSource(n, opts)));

  const byUrl = new Map();
  const report = [];
  for (const r of settled) {
    report.push({ source: r.source, count: r.postings.length, error: r.error || null });
    for (const p of r.postings) {
      const key = String(p.url || "").replace(/[?#].*$/, "").replace(/\/+$/, "").toLowerCase();
      if (!key) continue;
      if (!byUrl.has(key)) byUrl.set(key, p);
    }
  }
  return { postings: [...byUrl.values()], report };
}
