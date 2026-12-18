#!/usr/bin/env node
/**
 * ats_recon_prober.mjs — Zero-Auth Direct Public ATS Reconnaissance Engine (FLASHPOINT v4.0).
 *
 * Protocols:
 *   - Greenhouse: GET boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
 *                 + pre-flight GET .../jobs/{id}?questions=true&pay_transparency=true
 *   - Ashby:      GET api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
 *   - Lever:      GET api.lever.co/v0/postings/{slug}?mode=json
 *   - Workday:    POST {tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
 *                 (enforces limit<=20, page-0 total/facets capture, looping-offset guard)
 */
import crypto from "node:crypto";

const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

function stripHtml(html = "") {
  return String(html)
    .replace(/</g, "<").replace(/>/g, ">").replace(/&/g, "&").replace(/ /g, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function deterministicJobId(companySlug, externalId) {
  const hash = crypto.createHash("sha256").update(`${companySlug}:${externalId}`).digest("hex").slice(0, 8);
  return `${companySlug.toLowerCase().replace(/[^a-z0-9]+/g, "-")}_${hash}`;
}

async function fetchJson(url, { method = "GET", headers = {}, body = undefined, timeoutMs = 20000 } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, {
      method,
      headers: { Accept: "application/json", "User-Agent": UA, ...headers },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
      redirect: "manual",
    });
    if (res.status === 303 || res.status === 429 || res.status === 503 || res.status === 403) {
      return { maintenance: true, total: 0, jobPostings: [] };
    }
    if (!res.ok) {
      return { maintenance: true, total: 0, jobPostings: [], error: `HTTP ${res.status}` };
    }
    const cType = res.headers.get("content-type") || "";
    if (!cType.includes("application/json")) {
      return { maintenance: true, total: 0, jobPostings: [] };
    }
    return await res.json();
  } catch (err) {
    return { maintenance: true, total: 0, jobPostings: [], error: err.message };
  } finally {
    clearTimeout(timer);
  }
}

export async function probeGreenhouse(slug, companyName) {
  const url = `https://boards-api.greenhouse.io/v1/boards/${encodeURIComponent(slug)}/jobs?content=true`;
  const data = await fetchJson(url);
  return (data.jobs || []).map((j) => ({
    jobId: deterministicJobId(slug, String(j.id)),
    externalId: String(j.id),
    sourceKey: `gh:${slug}`,
    ats: "greenhouse",
    company: companyName,
    title: String(j.title || "").trim(),
    location: j.location?.name || "",
    url: j.absolute_url || "",
    applyUrl: j.absolute_url || "",
    postedAt: j.first_published || j.updated_at || null,
    description: stripHtml(j.content || ""),
    salaryMin: null,
    salaryMax: null,
    salaryCurrency: "USD",
    needsEnrichment: !j.content || stripHtml(j.content).length < 400,
    meta: { boardToken: slug, departments: (j.departments || []).map((d) => d.name) },
  }));
}

export async function preflightGreenhouseQuestions(boardToken, externalJobId) {
  const url = `https://boards-api.greenhouse.io/v1/boards/${encodeURIComponent(boardToken)}/jobs/${encodeURIComponent(externalJobId)}?questions=true&pay_transparency=true`;
  const detail = await fetchJson(url);
  const pay = (detail.pay_input_ranges || [])[0] || null;
  return {
    questions: (detail.questions || []).map((q) => ({
      label: q.label,
      required: Boolean(q.required),
      fields: (q.fields || []).map((f) => ({ name: f.name, type: f.type, values: (f.values || []).map((v) => v.label) })),
    })),
    payRange: pay ? { min: pay.min_cents ? pay.min_cents / 100 : null, max: pay.max_cents ? pay.max_cents / 100 : null, currency: pay.currency_type || "USD" } : null,
  };
}

export async function probeAshby(slug, companyName) {
  const url = `https://api.ashbyhq.com/posting-api/job-board/${encodeURIComponent(slug)}?includeCompensation=true`;
  const data = await fetchJson(url);
  return (data.jobs || [])
    .filter((j) => (j.isListed ?? true) && j.title && (j.jobUrl || j.applyUrl))
    .map((j) => {
      const comp = (j.compensation?.summaryComponents || []).find((c) => c.minValue || c.maxValue) || null;
      const locs = [j.location, ...(j.secondaryLocations || []).map((s) => s.location)].filter(Boolean);
      return {
        jobId: deterministicJobId(slug, String(j.id)),
        externalId: String(j.id),
        sourceKey: `ashby:${slug}`,
        ats: "ashby",
        company: companyName,
        title: String(j.title).trim(),
        location: locs.join(" | ") || (j.isRemote ? "Remote" : ""),
        url: j.jobUrl || j.applyUrl,
        applyUrl: j.applyUrl || j.jobUrl,
        postedAt: j.publishedAt || null,
        description: j.descriptionPlain || stripHtml(j.descriptionHtml || ""),
        salaryMin: comp?.minValue ?? null,
        salaryMax: comp?.maxValue ?? null,
        salaryCurrency: comp?.currencyCode || "USD",
        needsEnrichment: false,
        meta: { workplaceType: j.workplaceType || "", department: j.department || "", team: j.team || "" },
      };
    });
}

export async function probeLever(slug, companyName, eu = false) {
  const host = eu ? "api.eu.lever.co" : "api.lever.co";
  const url = `https://${host}/v0/postings/${encodeURIComponent(slug)}?mode=json`;
  const jobs = await fetchJson(url);
  return (Array.isArray(jobs) ? jobs : []).map((j) => {
    const listText = (j.lists || []).map((l) => `${l.text || ""}: ${stripHtml(l.content || "")}`).join(" ");
    const fullDesc = `${j.descriptionPlain || ""} ${listText}`.trim();
    return {
      jobId: deterministicJobId(slug, String(j.id)),
      externalId: String(j.id),
      sourceKey: `lever:${slug}`,
      ats: "lever",
      company: companyName,
      title: String(j.text || "").trim(),
      location: j.categories?.location || (j.categories?.allLocations || []).join(" | "),
      url: j.hostedUrl || j.applyUrl || "",
      applyUrl: j.applyUrl || j.hostedUrl || "",
      postedAt: j.createdAt ? new Date(j.createdAt).toISOString() : null,
      description: fullDesc,
      salaryMin: j.salaryRange?.min ?? null,
      salaryMax: j.salaryRange?.max ?? null,
      salaryCurrency: j.salaryRange?.currency || "USD",
      needsEnrichment: fullDesc.length < 400,
      meta: { workplaceType: j.workplaceType || "", team: j.categories?.team || "" },
    };
  });
}

export async function probeWorkdayCXS({ tenant, wdCluster, site, companyName, appliedFacets = {}, maxPages = 100 }) {
  // tenant is case-sensitive in path; limit MUST be <= 20; NO locale segment in /wday/cxs/
  const endpoint = `https://${tenant}.wd${wdCluster}.myworkdayjobs.com/wday/cxs/${tenant}/${site}/jobs`;
  const limit = 20;
  let offset = 0;
  let expectedTotal = null;
  let facets = [];
  const seenPaths = new Set();
  const results = [];

  for (let page = 0; page < maxPages; page++) {
    const data = await fetchJson(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: { appliedFacets, limit, offset, searchText: "" },
    });

    if (data.maintenance || !data.jobPostings) {
      break;
    }

    if (page === 0) {
      expectedTotal = Number(data.total || 0);
      facets = data.facets || [];
      if (expectedTotal === 0) break;
    }

    const rows = data.jobPostings || [];
    if (!rows.length) break;

    let addedThisPage = 0;
    for (const row of rows) {
      const extPath = row.externalPath || "";
      if (!extPath || seenPaths.has(extPath)) continue;
      seenPaths.add(extPath);
      addedThisPage += 1;

      const reqId = (row.bulletFields || [])[0] || extPath;
      const publicUrl = `https://${tenant}.wd${wdCluster}.myworkdayjobs.com/en-US/${site}${extPath}`;
      results.push({
        jobId: deterministicJobId(`${tenant}-${site}`, extPath),
        externalId: String(reqId),
        sourceKey: `wd:${tenant}:${site}`,
        ats: "workday",
        company: companyName,
        title: String(row.title || "").trim(),
        location: row.locationsText || "",
        url: publicUrl,
        applyUrl: `${publicUrl}/apply`,
        postedAt: null,
        description: "",
        salaryMin: null,
        salaryMax: null,
        salaryCurrency: "USD",
        needsEnrichment: true,
        meta: { tenant, wdCluster, site, externalPath: extPath, postedOn: row.postedOn || "", remoteType: row.remoteType || "" },
      });
    }

    offset += limit;
    if (addedThisPage === 0 || offset >= Math.min(expectedTotal, 2000)) break;
  }

  return {
    jobs: results,
    totalReported: expectedTotal ?? results.length,
    hitCap2000: (expectedTotal ?? 0) >= 2000,
    facets,
  };
}

export async function enrichWorkdayDetail({ tenant, wdCluster, site, externalPath }) {
  const url = `https://${tenant}.wd${wdCluster}.myworkdayjobs.com/wday/cxs/${tenant}/${site}${externalPath}`;
  const data = await fetchJson(url);
  const info = data.jobPostingInfo || {};
  return {
    description: stripHtml(info.jobDescription || ""),
    postedAt: info.startDate || null,
    jobReqId: info.jobReqId || "",
    location: [info.location, ...(info.additionalLocations || [])].filter(Boolean).join(" | "),
    countryCode: info.jobRequisitionLocation?.country?.alpha2Code || "",
    canApply: info.canApply !== false,
  };
}

// Verified zero-auth direct JSON target boards across OR, CA, WA, ID, Physical AI & Frontier AI
export const VERIFIED_TARGET_BOARDS = [
  // Greenhouse (33)
  { ats: "greenhouse", slug: "agilityrobotics", company: "Agility Robotics" },
  { ats: "greenhouse", slug: "andurilindustries", company: "Anduril Industries" },
  { ats: "greenhouse", slug: "anthropic", company: "Anthropic" },
  { ats: "greenhouse", slug: "coreweave", company: "CoreWeave" },
  { ats: "greenhouse", slug: "databricks", company: "Databricks" },
  { ats: "greenhouse", slug: "figureai", company: "Figure AI" },
  { ats: "greenhouse", slug: "scaleai", company: "Scale AI" },
  { ats: "greenhouse", slug: "togetherai", company: "Together AI" },
  { ats: "greenhouse", slug: "stokespacetechnologies", company: "Stoke Space" },
  { ats: "greenhouse", slug: "spacex", company: "SpaceX" },
  { ats: "greenhouse", slug: "apptronik", company: "Apptronik" },
  { ats: "greenhouse", slug: "relativity", company: "Relativity Space" },
  { ats: "greenhouse", slug: "fictiv", company: "Fictiv" },
  { ats: "greenhouse", slug: "oklo", company: "Oklo" },
  { ats: "greenhouse", slug: "speechify", company: "Speechify" },
  { ats: "greenhouse", slug: "clenera", company: "Clenera" },
  { ats: "greenhouse", slug: "asm", company: "ASM" },
  { ats: "greenhouse", slug: "vynyl", company: "Vynyl" },
  { ats: "greenhouse", slug: "twistbioscience", company: "Twist Bioscience" },
  { ats: "greenhouse", slug: "newrelic", company: "New Relic" },
  { ats: "greenhouse", slug: "xai", company: "xAI" },
  { ats: "greenhouse", slug: "waymo", company: "Waymo" },
  { ats: "greenhouse", slug: "flyzipline", company: "Zipline" },
  { ats: "greenhouse", slug: "verkada", company: "Verkada" },
  { ats: "greenhouse", slug: "vast", company: "Vast" },
  { ats: "greenhouse", slug: "tenstorrent", company: "Tenstorrent" },
  { ats: "greenhouse", slug: "psiquantum", company: "PsiQuantum" },
  { ats: "greenhouse", slug: "ionq", company: "IonQ" },
  { ats: "greenhouse", slug: "nuro", company: "Nuro" },
  { ats: "greenhouse", slug: "epirus", company: "Epirus" },
  { ats: "greenhouse", slug: "redwoodmaterials", company: "Redwood Materials" },
  { ats: "greenhouse", slug: "kodiak", company: "Kodiak" },
  { ats: "greenhouse", slug: "flex", company: "Flex" },
  // Ashby (20)
  { ats: "ashby", slug: "openai", company: "OpenAI" },
  { ats: "ashby", slug: "physicalintelligence", company: "Physical Intelligence" },
  { ats: "ashby", slug: "hadrian-automation", company: "Hadrian Automation" },
  { ats: "ashby", slug: "skydio", company: "Skydio" },
  { ats: "ashby", slug: "cohere", company: "Cohere" },
  { ats: "ashby", slug: "modal", company: "Modal" },
  { ats: "ashby", slug: "anyscale", company: "Anyscale" },
  { ats: "ashby", slug: "temporal", company: "Temporal" },
  { ats: "ashby", slug: "ramp", company: "Ramp" },
  { ats: "ashby", slug: "rivianvw.tech", company: "Rivian & VW Group Tech" },
  { ats: "ashby", slug: "crusoe", company: "Crusoe" },
  { ats: "ashby", slug: "saronic", company: "Saronic" },
  { ats: "ashby", slug: "perplexity", company: "Perplexity" },
  { ats: "ashby", slug: "cursor", company: "Cursor" },
  { ats: "ashby", slug: "langchain", company: "LangChain" },
  { ats: "ashby", slug: "lambda", company: "Lambda" },
  { ats: "ashby", slug: "cerebras", company: "Cerebras" },
  { ats: "ashby", slug: "pinecone", company: "Pinecone" },
  { ats: "ashby", slug: "beyondsoft", company: "Beyondsoft" },
  { ats: "ashby", slug: "impulse", company: "Impulse Space" },
  // Lever (3)
  { ats: "lever", slug: "palantir", company: "Palantir" },
  { ats: "lever", slug: "MachinaLabs", company: "Machina Labs" },
  { ats: "lever", slug: "zoox", company: "Zoox" },
  // Workday CXS (19)
  { ats: "workday", tenant: "intel", wdCluster: 1, site: "External", company: "Intel" },
  { ats: "workday", tenant: "nike", wdCluster: 1, site: "nke", company: "Nike" },
  { ats: "workday", tenant: "nvidia", wdCluster: 5, site: "NVIDIAExternalCareerSite", company: "NVIDIA" },
  { ats: "workday", tenant: "blueorigin", wdCluster: 5, site: "BlueOrigin", company: "Blue Origin" },
  { ats: "workday", tenant: "analogdevices", wdCluster: 1, site: "External", company: "Analog Devices" },
  { ats: "workday", tenant: "formfactor", wdCluster: 1, site: "FFI-Careers", company: "FormFactor" },
  { ats: "workday", tenant: "latticesemi", wdCluster: 5, site: "latticesemiconductorscareers", company: "Lattice Semiconductor" },
  { ats: "workday", tenant: "kla", wdCluster: 1, site: "Search", company: "KLA" },
  { ats: "workday", tenant: "marvell", wdCluster: 1, site: "MarvellCareers", company: "Marvell" },
  { ats: "workday", tenant: "bostondynamics", wdCluster: 1, site: "Boston_Dynamics", company: "Boston Dynamics" },
  { ats: "workday", tenant: "symbotic", wdCluster: 504, site: "symbotic", company: "Symbotic" },
  { ats: "workday", tenant: "boeing", wdCluster: 1, site: "EXTERNAL_CAREERS", company: "Boeing" },
  { ats: "workday", tenant: "amat", wdCluster: 1, site: "External", company: "Applied Materials" },
  { ats: "workday", tenant: "broadcom", wdCluster: 1, site: "External_Career", company: "Broadcom" },
  { ats: "workday", tenant: "rockwellautomation", wdCluster: 1, site: "External_Rockwell_Automation", company: "Rockwell Automation" },
  { ats: "workday", tenant: "microchiphr", wdCluster: 5, site: "External", company: "Microchip" },
  { ats: "workday", tenant: "mksinst", wdCluster: 1, site: "MKSCareersAmericas", company: "MKS" },
  { ats: "workday", tenant: "benchmade", wdCluster: 1, site: "BenchmadeCareers", company: "Benchmade" },
  { ats: "workday", tenant: "columbia", wdCluster: 5, site: "Columbia_Sportswear", company: "Columbia Sportswear" },
];

export async function probeBoard(board) {
  if (board.ats === "greenhouse") {
    return await probeGreenhouse(board.slug, board.company);
  }
  if (board.ats === "ashby") {
    return await probeAshby(board.slug, board.company);
  }
  if (board.ats === "lever") {
    return await probeLever(board.slug, board.company);
  }
  if (board.ats === "workday") {
    const res = await probeWorkdayCXS({
      tenant: board.tenant,
      wdCluster: board.wdCluster,
      site: board.site,
      companyName: board.company,
      maxPages: 3,
    });
    return res.jobs;
  }
  return [];
}

export async function probeAllBoards({ maxBoards = VERIFIED_TARGET_BOARDS.length, concurrency = 4, db = null } = {}) {
  const results = { totalFound: 0, byBoard: {}, errors: [] };
  const boards = VERIFIED_TARGET_BOARDS.slice(0, maxBoards);

  for (let i = 0; i < boards.length; i += concurrency) {
    const chunk = boards.slice(i, i + concurrency);
    await Promise.all(
      chunk.map(async (board) => {
        const bKey = board.slug || `${board.tenant}-${board.site}`;
        try {
          const jobs = await probeBoard(board);
          results.byBoard[bKey] = jobs.length;
          results.totalFound += jobs.length;
          if (db) {
            for (const job of jobs) {
              db.upsertJob(job);
            }
          }
        } catch (err) {
          results.errors.push({ board: bKey, error: err.message });
        }
      })
    );
  }
  return results;
}
